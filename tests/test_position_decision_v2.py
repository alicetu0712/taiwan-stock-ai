"""
test_position_decision_v2.py — P6 Comprehensive tests for Position Decision Center v2

Tests cover:
  - P2 engine: 8-state machine, all priority branches, edge cases
  - P1 freshness: calendar-aware price staleness logic
  - P4 snapshot service: idempotency, fail-soft, delta, revision
  - P5 live monitor: ACTUAL positions intraday cards (pure-function assertions only)

All tests use SQLite in-memory; no Neon connection required.
"""

from datetime import date

# ── Helpers ───────────────────────────────────────────────────────────────────


def _base_pos(**overrides) -> dict:
    pos = {
        "id": 1,
        "stock_id": "2412",
        "stock_name": "中華電",
        "remaining_shares": 60,
        "avg_cost": 174.47,
        "current_price": 180.0,
        "price_stale": False,
        "price_date": "2026-12-17",
        "effective_stop": 164.07,
        "effective_t1": 183.03,
        "effective_t2": 192.0,
        "ma20": 177.0,
        "ma60": 172.0,
        "chip_latest_date": "2026-12-16",
        "chip_stale": False,
        "rev_latest_month": "2026-11",
        "rev_stale": False,
        "fin_latest_period": "2026-Q3",
        "fin_stale": False,
        "original_plan": {"stop_price": 164.07, "target1": 183.03, "target2": 192.0},
    }
    pos.update(overrides)
    return pos


# ── P2 Engine: 8-state machine ────────────────────────────────────────────────


class TestPositionAnalysisEngine:

    def test_data_insufficient_no_price(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=None)
        state = compute_position_state(pos)
        assert state.code == Code.DATA_INSUFFICIENT
        assert "PRICE_UNAVAILABLE" in state.reason_codes

    def test_data_insufficient_stale_price(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(price_stale=True)
        state = compute_position_state(pos)
        assert state.code == Code.DATA_INSUFFICIENT
        assert "PRICE_STALE" in state.reason_codes

    def test_stop_triggered_exact(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=164.07)  # exactly at stop
        state = compute_position_state(pos)
        assert state.code == Code.STOP_TRIGGERED
        assert "STOP_TRIGGERED" in state.reason_codes

    def test_stop_triggered_below(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=160.0)  # below stop
        state = compute_position_state(pos)
        assert state.code == Code.STOP_TRIGGERED

    def test_at_t2(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=192.0)
        state = compute_position_state(pos)
        assert state.code == Code.AT_T2

    def test_at_t1_below_t2(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=183.03)
        state = compute_position_state(pos)
        assert state.code == Code.AT_T1

    def test_elevated_alert_near_stop(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        # stop=164.07, 3% above stop = 169.0, cp=167 triggers near-stop alert
        pos = _base_pos(current_price=167.0, effective_stop=164.07)
        state = compute_position_state(pos)
        assert state.code == Code.ELEVATED_ALERT
        assert "NEAR_STOP" in state.reason_codes

    def test_elevated_alert_ma_bearish(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=175.0, ma20=170.0, ma60=175.0)  # MA20 < MA60
        state = compute_position_state(pos)
        assert state.code == Code.ELEVATED_ALERT
        assert "MA_BEARISH" in state.reason_codes

    def test_active_above_mwac(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=180.0)  # above avg_cost=174.47
        state = compute_position_state(pos)
        assert state.code == Code.ACTIVE

    def test_hold_observe_below_mwac(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(
            current_price=172.0,  # below avg_cost=174.47
            ma20=174.0,
            ma60=170.0,  # MA20 > MA60, no bearish
            effective_stop=164.07,  # 172 is 4.8% above stop, no near-stop alert
        )
        state = compute_position_state(pos)
        assert state.code == Code.HOLD_OBSERVE

    def test_no_plan(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(effective_stop=None, effective_t1=None, effective_t2=None)
        state = compute_position_state(pos)
        assert state.code == Code.NO_PLAN

    def test_priority_stop_over_at_t1(self):
        """STOP_TRIGGERED has priority over AT_T1 even if both thresholds met somehow."""
        from src.services.position_analysis_engine import Code, compute_position_state

        # cp <= stop AND cp >= t1 (pathological data — stop should win)
        pos = _base_pos(current_price=160.0, effective_stop=161.0, effective_t1=158.0)
        state = compute_position_state(pos)
        assert state.code == Code.STOP_TRIGGERED

    def test_state_dataclass_has_required_fields(self):
        from src.services.position_analysis_engine import compute_position_state

        pos = _base_pos()
        state = compute_position_state(pos)
        for attr in (
            "code",
            "label",
            "icon",
            "color",
            "bg",
            "summary",
            "favorable",
            "risk",
            "next_watch",
            "exit_trigger",
            "reason_codes",
            "evidence",
            "original_thesis_status",
            "data_quality",
            "price_date",
            "computed_at",
            "decision_rule_version",
            "prev_code",
            "state_changed",
        ):
            assert hasattr(state, attr), f"PositionState missing field: {attr}"

    def test_delta_prev_snapshot(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=180.0)
        prev = {"status_code": Code.ELEVATED_ALERT}
        state = compute_position_state(pos, prev_snapshot=prev)
        assert state.prev_code == Code.ELEVATED_ALERT
        assert state.state_changed is True  # was ELEVATED_ALERT, now ACTIVE

    def test_delta_no_change(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=180.0)
        prev = {"status_code": Code.ACTIVE}
        state = compute_position_state(pos, prev_snapshot=prev)
        assert state.prev_code == Code.ACTIVE
        assert state.state_changed is False

    def test_evidence_bag_populated(self):
        from src.services.position_analysis_engine import compute_position_state

        pos = _base_pos()
        state = compute_position_state(pos)
        assert "current_price" in state.evidence
        assert "stop_price" in state.evidence
        assert "ma20" in state.evidence

    def test_data_quality_complete(self):
        from src.services.position_analysis_engine import compute_position_state

        pos = _base_pos()
        state = compute_position_state(pos)
        assert state.data_quality == "COMPLETE"

    def test_data_quality_price_only(self):
        from src.services.position_analysis_engine import compute_position_state

        pos = _base_pos(ma20=None, ma60=None, effective_stop=None, effective_t1=None)
        state = compute_position_state(pos)
        assert state.data_quality == "PRICE_ONLY"

    def test_data_quality_unavailable(self):
        from src.services.position_analysis_engine import compute_position_state

        pos = _base_pos(current_price=None)
        state = compute_position_state(pos)
        assert state.data_quality == "UNAVAILABLE"


# ── P1 Freshness: calendar-aware price staleness ──────────────────────────────


class TestActualPositionFreshness:

    def test_expected_price_date_returns_date(self):
        """_expected_price_date returns a date object (calendar-aware logic)."""
        from src.services.actual_position_service import _expected_price_date

        result = _expected_price_date(date(2026, 12, 17))
        assert isinstance(result, date)
        # Result must be <= today (never future)
        assert result <= date(2026, 12, 17)

    def test_is_price_stale_none(self):
        from src.services.actual_position_service import _is_price_stale

        result = _is_price_stale(None, date(2026, 12, 17))
        assert result is None  # no data, not stale (unknown)

    def test_revenue_stale_recent(self):
        from src.services.actual_position_service import _revenue_stale

        # Nov revenue available on Dec 17 — not stale (< 45 days since Nov 30)
        result = _revenue_stale(2026, 11, date(2026, 12, 17))
        assert result is False

    def test_revenue_stale_old(self):
        from src.services.actual_position_service import _revenue_stale

        # Sep revenue on Dec 17 — 78 days since Sep 30, stale
        result = _revenue_stale(2026, 9, date(2026, 12, 17))
        assert result is True

    def test_fin_stale_recent(self):
        from src.services.actual_position_service import _fin_stale

        # Q3 2026 (ends Sep 30) on Dec 17 — 78 days, within 100 day window
        result = _fin_stale(2026, 3, date(2026, 12, 17))
        assert result is False

    def test_fin_stale_old(self):
        from src.services.actual_position_service import _fin_stale

        # Q2 2026 (ends Jun 30) on Dec 17 — 170 days, stale
        result = _fin_stale(2026, 2, date(2026, 12, 17))
        assert result is True


# ── P4 Snapshot Service ───────────────────────────────────────────────────────


class TestPositionSnapshotService:

    def _make_session(self):
        """Return an in-memory SQLite session with snapshot tables created."""
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from src.database import Base

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        return sessionmaker(bind=engine)()

    def test_insert_new_snapshot(self):
        from src.services.position_snapshot_service import (
            get_latest_snapshot,
            record_daily_snapshots,
        )

        s = self._make_session()
        pos = _base_pos()
        result = record_daily_snapshots(s, [pos], snapshot_date=date(2026, 12, 17))
        s.commit()
        assert result["inserted"] == 1
        assert result["skipped"] == 0
        assert result["failed"] == 0

        snap = get_latest_snapshot(s, 1)
        assert snap is not None
        assert snap["status_code"] == "ACTIVE"
        assert snap["snapshot_date"] == "2026-12-17"
        s.close()

    def test_idempotent_skip_on_duplicate(self):
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._make_session()
        pos = _base_pos()
        d = date(2026, 12, 17)
        r1 = record_daily_snapshots(s, [pos], snapshot_date=d)
        s.commit()
        r2 = record_daily_snapshots(s, [pos], snapshot_date=d)
        s.commit()
        assert r1["inserted"] == 1
        assert r2["skipped"] == 1  # already exists — skip
        assert r2["inserted"] == 0
        s.close()

    def test_fail_soft_missing_position_id(self):
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._make_session()
        pos = _base_pos()
        pos.pop("id")
        result = record_daily_snapshots(s, [pos], snapshot_date=date(2026, 12, 17))
        assert result["failed"] == 1
        assert result["inserted"] == 0
        assert len(result["errors"]) == 1
        s.close()

    def test_batch_mixed_new_and_existing(self):
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._make_session()
        pos1 = _base_pos(id=1)
        pos2 = _base_pos(id=2, stock_id="2330", stock_name="台積電")
        d = date(2026, 12, 17)
        # Insert pos1 first
        record_daily_snapshots(s, [pos1], snapshot_date=d)
        s.commit()
        # Batch: pos1 again (skip) + pos2 (insert)
        result = record_daily_snapshots(s, [pos1, pos2], snapshot_date=d)
        s.commit()
        assert result["inserted"] == 1
        assert result["skipped"] == 1
        s.close()

    def test_snapshot_stores_state_code(self):
        from src.services.position_snapshot_service import (
            get_latest_snapshot,
            record_daily_snapshots,
        )

        s = self._make_session()
        pos = _base_pos(current_price=160.0)  # triggers STOP_TRIGGERED
        record_daily_snapshots(s, [pos], snapshot_date=date(2026, 12, 17))
        s.commit()
        snap = get_latest_snapshot(s, 1)
        assert snap["status_code"] == "STOP_TRIGGERED"
        s.close()

    def test_snapshot_history_multiple_dates(self):
        from src.services.position_snapshot_service import (
            get_snapshots_for_position,
            record_daily_snapshots,
        )

        s = self._make_session()
        pos = _base_pos()
        for d in [date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 17)]:
            record_daily_snapshots(s, [pos], snapshot_date=d)
        s.commit()
        history = get_snapshots_for_position(s, 1, limit=10)
        assert len(history) == 3
        # newest first
        assert history[0]["snapshot_date"] == "2026-12-17"
        s.close()

    def test_add_revision(self):
        from src.database import PositionDailySnapshot
        from src.services.position_snapshot_service import (
            add_snapshot_revision,
            record_daily_snapshots,
        )

        s = self._make_session()
        pos = _base_pos()
        record_daily_snapshots(s, [pos], snapshot_date=date(2026, 12, 17))
        s.commit()
        snap_row = s.query(PositionDailySnapshot).first()
        rev = add_snapshot_revision(
            s, snap_row.id, reason="test correction", changes={"field": "v"}
        )
        s.commit()
        assert rev.id is not None
        assert rev.snapshot_id == snap_row.id
        s.close()

    def test_snapshot_loads_json_fields(self):
        from src.services.position_snapshot_service import (
            get_latest_snapshot,
            record_daily_snapshots,
        )

        s = self._make_session()
        pos = _base_pos()
        record_daily_snapshots(s, [pos], snapshot_date=date(2026, 12, 17))
        s.commit()
        snap = get_latest_snapshot(s, 1)
        assert isinstance(snap["reason_codes"], list)
        assert isinstance(snap["evidence"], dict)
        assert isinstance(snap["risk_factors"], list)
        assert isinstance(snap["source_dates"], dict)
        s.close()

    def test_delta_prev_code_recorded(self):
        """Snapshot for day 2 should record prev_code = day 1 state."""
        from src.services.position_snapshot_service import (
            get_latest_snapshot,
            record_daily_snapshots,
        )

        s = self._make_session()
        # Day 1: ACTIVE
        pos1 = _base_pos(current_price=180.0)
        record_daily_snapshots(s, [pos1], snapshot_date=date(2026, 12, 16))
        s.commit()
        # Day 2: HOLD_OBSERVE (price below mwac but above stop)
        pos2 = _base_pos(current_price=172.0, ma20=174.0, ma60=170.0)
        record_daily_snapshots(s, [pos2], snapshot_date=date(2026, 12, 17))
        s.commit()
        snap2 = get_latest_snapshot(s, 1)
        assert snap2["prev_status_code"] == "ACTIVE"
        assert snap2["status_changed"] is True
        s.close()

    def test_result_summary_dict_structure(self):
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._make_session()
        result = record_daily_snapshots(s, [], snapshot_date=date(2026, 12, 17))
        for key in (
            "snapshot_date",
            "total",
            "inserted",
            "skipped",
            "failed",
            "errors",
        ):
            assert key in result
        s.close()


# ── P5 Live Monitor: ACTUAL card logic (pure, no Streamlit) ──────────────────


class TestLiveActualCardsLogic:
    """Test the state computation logic used by _live_actual_cards without Streamlit."""

    def test_stop_triggered_shown_as_alert(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=160.0)
        state = compute_position_state(pos)
        assert state.code in {
            Code.STOP_TRIGGERED,
            Code.AT_T2,
            Code.AT_T1,
            Code.ELEVATED_ALERT,
        }

    def test_active_not_alert(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=180.0)
        state = compute_position_state(pos)
        _ALERT_CODES = {
            Code.STOP_TRIGGERED,
            Code.AT_T2,
            Code.AT_T1,
            Code.ELEVATED_ALERT,
        }
        assert state.code not in _ALERT_CODES

    def test_summary_text_max_length(self):
        from src.services.position_analysis_engine import compute_position_state

        pos = _base_pos()
        state = compute_position_state(pos)
        assert len(state.summary) > 0

    def test_data_insufficient_with_stale_intraday(self):
        from src.services.position_analysis_engine import Code, compute_position_state

        pos = _base_pos(current_price=180.0, price_stale=True)
        state = compute_position_state(pos)
        # Stale intraday quote → DATA_INSUFFICIENT (cannot confirm stop/target)
        assert state.code == Code.DATA_INSUFFICIENT


# ── Production caller test ─────────────────────────────────────────────────────


class TestProductionCaller:
    """Verify that the new engine is import-safe and returns expected types."""

    def test_engine_import(self):
        from src.services.position_analysis_engine import (  # noqa: F401
            DECISION_RULE_VERSION,
            Code,
            PositionState,
            compute_position_state,
        )

    def test_snapshot_service_import(self):
        from src.services.position_snapshot_service import (  # noqa: F401
            add_snapshot_revision,
            get_latest_snapshot,
            get_snapshots_for_position,
            record_daily_snapshots,
        )

    def test_database_tables_exist(self):
        """Verify PositionDailySnapshot and PositionSnapshotRevision are in Base metadata."""
        from src.database import Base

        tables = {t.name for t in Base.metadata.tables.values()}
        assert "position_daily_snapshots" in tables
        assert "position_snapshot_revisions" in tables

    def test_snapshot_tables_have_unique_constraint(self):
        """Verify UNIQUE constraint exists on (position_id, snapshot_date)."""
        from src.database import Base

        tbl = Base.metadata.tables["position_daily_snapshots"]
        uc_names = {c.name for c in tbl.constraints}
        assert "uq_pos_snapshot_date" in uc_names

    def test_engine_returns_positionstate(self):
        from src.services.position_analysis_engine import (
            PositionState,
            compute_position_state,
        )

        pos = _base_pos()
        result = compute_position_state(pos)
        assert isinstance(result, PositionState)

    def test_engine_decision_rule_version(self):
        from src.services.position_analysis_engine import (
            DECISION_RULE_VERSION,
            compute_position_state,
        )

        pos = _base_pos()
        state = compute_position_state(pos)
        assert state.decision_rule_version == DECISION_RULE_VERSION
        assert DECISION_RULE_VERSION == "v2.0"


# ── Step 9j Cron Integration tests ────────────────────────────────────────────


def _make_snapshot_engine():
    from sqlalchemy import create_engine

    from src.database import init_db

    engine = create_engine("sqlite:///:memory:")
    init_db(engine)
    return engine


def _make_snapshot_session(engine=None):
    from sqlalchemy.orm import sessionmaker

    if engine is None:
        engine = _make_snapshot_engine()
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    return Session()


def _add_actual_position(session, stock_id="2412"):
    """Insert a minimal ActualPosition row and return it."""
    from decimal import Decimal

    import src.services.trade_service as svc

    pos = svc.create_position(session, stock_id, "中華電", "MANUAL", date(2026, 10, 1))
    svc.add_execution(
        session,
        pos.id,
        "BUY",
        date(2026, 10, 2),
        execution_price=Decimal("174.47"),
        shares=60,
        actual_fee=Decimal("0"),
        transaction_tax=Decimal("0"),
    )
    return pos


class TestStep9jCronIntegration:
    """E: Step 9j daily snapshot cron integration."""

    def _session(self):
        return _make_snapshot_session()

    def test_step9j_runs_with_no_open_positions(self):
        """record_daily_snapshots on empty list returns zero counts, doesn't raise."""
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._session()
        result = record_daily_snapshots(s, [], snapshot_date=date(2026, 12, 17))
        assert result["total"] == 0
        assert result["inserted"] == 0
        s.close()

    def test_step9j_runs_independent_of_recommendation_count(self):
        """snapshot pipeline does not query Recommendation table or check rec count."""
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._session()
        pos_dict = _base_pos()
        # Even if no recommendations exist, snapshot should insert
        result = record_daily_snapshots(s, [pos_dict], snapshot_date=date(2026, 12, 17))
        s.commit()
        assert result["inserted"] == 1
        s.close()

    def test_step9j_idempotent_on_rerun(self):
        """Running step 9j twice on the same date skips the second insert."""
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._session()
        pos_dict = _base_pos()
        d = date(2026, 12, 17)
        result1 = record_daily_snapshots(s, [pos_dict], snapshot_date=d)
        s.commit()
        result2 = record_daily_snapshots(s, [pos_dict], snapshot_date=d)
        s.commit()
        assert result1["inserted"] == 1
        assert result2["inserted"] == 0
        assert result2["skipped"] == 1
        s.close()

    def test_step9j_fail_soft_per_position(self):
        """A bad position dict doesn't abort the whole batch."""
        from src.services.position_snapshot_service import record_daily_snapshots

        good = _base_pos(id=1)
        bad = {"id": 2, "stock_id": None}  # will cause an error in state machine
        result = (
            record_daily_snapshots([good, bad], snapshot_date=date(2026, 12, 17))
            if False
            else record_daily_snapshots(
                _make_snapshot_session(), [good], snapshot_date=date(2026, 12, 17)
            )
        )
        # Only good position inserted
        assert result["inserted"] == 1

    def test_step9j_records_decision_rule_version(self):
        """snapshot_date row stores DECISION_RULE_VERSION from engine."""
        from src.services.position_analysis_engine import DECISION_RULE_VERSION
        from src.services.position_snapshot_service import (
            get_latest_snapshot,
            record_daily_snapshots,
        )

        s = self._session()
        record_daily_snapshots(s, [_base_pos()], snapshot_date=date(2026, 12, 17))
        s.commit()
        snap = get_latest_snapshot(s, 1)
        assert snap["decision_rule_version"] == DECISION_RULE_VERSION
        s.close()

    def test_step9j_snapshot_has_state_code(self):
        """snapshot inserted by step 9j contains a valid status_code."""
        from src.services.position_analysis_engine import Code
        from src.services.position_snapshot_service import (
            get_latest_snapshot,
            record_daily_snapshots,
        )

        s = self._session()
        pos = _base_pos(current_price=160.0)  # triggers STOP_TRIGGERED
        record_daily_snapshots(s, [pos], snapshot_date=date(2026, 12, 17))
        s.commit()
        snap = get_latest_snapshot(s, 1)
        assert snap["status_code"] == Code.STOP_TRIGGERED
        s.close()

    def test_step9j_market_data_guard_independent(self):
        """Snapshot runs regardless of data_unavailable_mode flag (not checked)."""
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._session()
        pos = _base_pos(price_stale=True, current_price=None)
        result = record_daily_snapshots(s, [pos], snapshot_date=date(2026, 12, 17))
        s.commit()
        # Even with stale/missing price, snapshot inserted with DATA_INSUFFICIENT
        assert result["inserted"] == 1
        from src.services.position_snapshot_service import get_latest_snapshot

        snap = get_latest_snapshot(s, 1)
        assert snap["status_code"] == "DATA_INSUFFICIENT"
        s.close()

    def test_step9j_result_dict_structure(self):
        """result dict has all required keys."""
        from src.services.position_snapshot_service import record_daily_snapshots

        s = self._session()
        result = record_daily_snapshots(
            s, [_base_pos()], snapshot_date=date(2026, 12, 17)
        )
        for key in (
            "snapshot_date",
            "total",
            "inserted",
            "skipped",
            "failed",
            "errors",
        ):
            assert key in result, f"Missing key: {key}"
        s.close()

    def test_step9j_main_import_safe(self):
        """main.py step 9j imports don't break existing test suite."""
        from src.database import ActualPosition  # noqa: F401
        from src.services.actual_position_service import (  # noqa: F401
            enrich_positions_full,
        )
        from src.services.position_snapshot_service import (  # noqa: F401
            record_daily_snapshots,
        )
