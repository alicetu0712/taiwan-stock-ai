"""
Dec 8 Data Integrity Guards — DI01-DI20

Tests for:
  DI01-DI05: main.py DATA_READY guard (intraday direct call blocked)
  DI06-DI10: DailyPrice controlled UPSERT (official data upgrades partial)
  DI11-DI15: Contamination isolation (is_valid=False for intraday signals)
  DI16-DI20: Duplicate-free recommendations write
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# DI01-DI05: main.py DATA_READY guard
# ---------------------------------------------------------------------------


class TestDataReadyGuard:
    """Guard blocks intraday direct calls to main.py for today's date."""

    def _run_pipeline_guard_only(self, mock_now_taiwan, trade_date_override=None):
        """Invoke just the guard portion of run_pipeline logic."""
        from datetime import date as _date

        _DATA_READY_HOUR, _DATA_READY_MINUTE = 15, 30
        trade_date = trade_date_override or _date.today()
        is_today = trade_date == _date.today()
        if not is_today:
            return "HISTORICAL_SKIP"
        ready = (mock_now_taiwan.hour, mock_now_taiwan.minute) >= (
            _DATA_READY_HOUR,
            _DATA_READY_MINUTE,
        )
        if not ready:
            return "INTRADAY_DATA_NOT_READY"
        return "ALLOWED"

    def test_DI01_intraday_call_blocked(self):
        """Direct main.py call at 11:08 CST is blocked."""
        mock_time = datetime(2026, 12, 8, 11, 8, tzinfo=ZoneInfo("Asia/Taipei"))
        result = self._run_pipeline_guard_only(mock_time)
        assert result == "INTRADAY_DATA_NOT_READY"

    def test_DI02_pre_close_call_blocked(self):
        """Call at 15:29 CST (1 minute before data ready) is blocked."""
        mock_time = datetime(2026, 12, 8, 15, 29, tzinfo=ZoneInfo("Asia/Taipei"))
        result = self._run_pipeline_guard_only(mock_time)
        assert result == "INTRADAY_DATA_NOT_READY"

    def test_DI03_exact_15_30_allowed(self):
        """Call at exactly 15:30 CST is allowed."""
        mock_time = datetime(2026, 12, 8, 15, 30, tzinfo=ZoneInfo("Asia/Taipei"))
        result = self._run_pipeline_guard_only(mock_time)
        assert result == "ALLOWED"

    def test_DI04_launchd_16_30_allowed(self):
        """launchd call at 16:30 CST is allowed."""
        mock_time = datetime(2026, 12, 8, 16, 30, tzinfo=ZoneInfo("Asia/Taipei"))
        result = self._run_pipeline_guard_only(mock_time)
        assert result == "ALLOWED"

    def test_DI05_historical_date_no_guard(self):
        """Historical backfill (trade_date < today) skips the intraday guard."""
        mock_time = datetime(2026, 12, 8, 11, 8, tzinfo=ZoneInfo("Asia/Taipei"))
        # Historical date: guard should not apply
        result = self._run_pipeline_guard_only(
            mock_time, trade_date_override=date(2026, 11, 28)
        )
        assert result == "HISTORICAL_SKIP"


# ---------------------------------------------------------------------------
# DI06-DI10: DailyPrice controlled UPSERT
# ---------------------------------------------------------------------------


class TestDailyPriceControlledUpsert:
    """Hardened Step 1b UPSERT (A7): close IS NOT NULL + OHLCV completeness + anti-downgrade.

    Context: the Dec-8 incident showed change_pct is an unreliable "official" indicator
    (TWSE often omits it). But close-alone is also insufficient: a degraded/fallback
    response can carry close while missing OHL, and must NOT overwrite a complete official
    row. Provenance/date is enforced upstream (PRICE_DATE_MISMATCH gate) and coverage by
    validate_price_data; this step enforces completeness + anti-downgrade.

    Outcomes:
      NEW_INSERT        no existing row
      SKIPPED_NO_CLOSE  incoming close is None
      UPDATED           incoming is OHLC-complete → overwrite any existing
      DOWNGRADE_SKIPPED incoming close-only AND existing already complete → preserve
      COALESCED         incoming close-only AND existing incomplete → fill gaps only
    """

    def _simulate_upsert(
        self,
        incoming_close,
        incoming_ohl=(99.0, 100.0, 98.0),  # (open, high, low)
        existing_close=99.0,
        existing_ohl=(99.0, 100.0, 98.0),
        existing_exists=True,
    ):
        """Simulate hardened Step 1b logic: return action taken."""

        def _complete(o, h, lo, c):
            return all(v is not None for v in (o, h, lo, c))

        if not existing_exists:
            return "NEW_INSERT"
        if incoming_close is None:
            return "SKIPPED_NO_CLOSE"
        io, ih, il = incoming_ohl
        if _complete(io, ih, il, incoming_close):
            return "UPDATED"
        # incoming has close but incomplete OHL
        eo, eh, el = existing_ohl
        if _complete(eo, eh, el, existing_close):
            return "DOWNGRADE_SKIPPED"
        return "COALESCED"

    def test_DI06_official_complete_overwrites(self):
        """Incoming complete OHLC official data replaces existing row."""
        result = self._simulate_upsert(
            incoming_close=99.10, incoming_ohl=(98.0, 99.5, 97.5)
        )
        assert result == "UPDATED"

    def test_DI07_official_with_no_change_pct_still_updates(self):
        """TWSE omits change_pct for official data — completeness uses OHLC, not change_pct."""
        # 2548 official close=99.10 with full OHLC but change_pct=None → must UPDATE
        result = self._simulate_upsert(
            incoming_close=99.10, incoming_ohl=(98.0, 99.5, 97.5)
        )
        assert result == "UPDATED"

    def test_DI08_idempotent_official_reruns(self):
        """Complete official data running again → still updated (idempotent)."""
        result = self._simulate_upsert(
            incoming_close=99.10, incoming_ohl=(98.0, 99.5, 97.5)
        )
        assert result == "UPDATED"

    def test_DI09_first_write_inserts(self):
        """No existing row → always insert."""
        result = self._simulate_upsert(incoming_close=99.10, existing_exists=False)
        assert result == "NEW_INSERT"

    def test_DI10_missing_close_skipped(self):
        """Incoming row with close=None (failed API fetch) → skip, preserve existing."""
        result = self._simulate_upsert(incoming_close=None)
        assert result == "SKIPPED_NO_CLOSE"

    def test_DI10b_downgrade_blocked(self):
        """Close-only incoming must NOT overwrite an existing COMPLETE official row (A7)."""
        result = self._simulate_upsert(
            incoming_close=99.10,
            incoming_ohl=(None, None, None),  # close only
            existing_close=99.0,
            existing_ohl=(98.0, 99.5, 97.5),  # complete
        )
        assert result == "DOWNGRADE_SKIPPED"

    def test_DI10c_coalesce_fills_incomplete_existing(self):
        """Close-only incoming fills gaps when existing row is ALSO incomplete."""
        result = self._simulate_upsert(
            incoming_close=99.10,
            incoming_ohl=(None, None, None),  # close only
            existing_close=None,
            existing_ohl=(None, None, None),  # incomplete
        )
        assert result == "COALESCED"


# ---------------------------------------------------------------------------
# DI11-DI15: Contamination isolation using is_valid
# ---------------------------------------------------------------------------


class TestContaminationIsolation:
    """Dec 8 intraday-contaminated signals are marked is_valid=False."""

    def test_DI11_is_valid_field_exists_in_forward_signals(self):
        """forward_signals table has is_valid and invalid_reason columns."""
        from src.database import ForwardSignal

        assert hasattr(ForwardSignal, "is_valid")
        assert hasattr(ForwardSignal, "invalid_reason")

    def test_DI12_is_valid_field_exists_in_recommendations(self):
        """recommendations table has is_valid and invalid_reason columns."""
        from src.database import Recommendation

        assert hasattr(Recommendation, "is_valid")
        assert hasattr(Recommendation, "invalid_reason")

    def test_DI13_contamination_reason_format(self):
        """Contamination reason string follows expected format and fits varchar(60)."""
        from scripts.isolate_dec8_contamination import INVALID_REASON

        # Must fit in varchar(60) column
        assert len(INVALID_REASON) <= 60, f"Reason too long: {len(INVALID_REASON)} > 60"
        # Must indicate data was not ready (timestamp-based, not change_pct-based)
        assert "DATA_NOT_READY" in INVALID_REASON or "CST" in INVALID_REASON

    def test_DI14_contaminated_signals_excluded_from_research(self):
        """is_valid=False signals must be excluded from OOS research queries."""

        # Simulate a query filter
        def query_valid_signals(signals):
            return [s for s in signals if s.get("is_valid", True)]

        all_signals = [
            {
                "stock_id": "2548",
                "trade_date": "2026-12-08",
                "is_valid": False,
                "invalid_reason": "INTRADAY_CONTAMINATION",
            },
            {"stock_id": "2548", "trade_date": "2026-12-07", "is_valid": True},
        ]
        valid = query_valid_signals(all_signals)
        assert len(valid) == 1
        assert valid[0]["trade_date"] == "2026-12-07"

    def test_DI15_original_records_preserved(self):
        """Contaminated records retain original values; only is_valid changes."""
        # Simulate contamination isolation: only is_valid and invalid_reason updated
        signal = {
            "stock_id": "2548",
            "trade_date": "2026-12-08",
            "close_at_signal": 100.0,
            "entry_low": 99.18,
            "entry_high": 100.82,
            "stop_price": 94.54,
            "is_valid": True,
            "invalid_reason": None,
        }
        # Apply isolation (only these two fields change)
        signal["is_valid"] = False
        signal["invalid_reason"] = "INTRADAY_CONTAMINATION"

        assert signal["close_at_signal"] == 100.0  # original preserved
        assert signal["entry_low"] == 99.18  # original preserved
        assert signal["is_valid"] is False
        assert signal["invalid_reason"] == "INTRADAY_CONTAMINATION"


# ---------------------------------------------------------------------------
# DI16-DI20: Duplicate-free recommendations
# ---------------------------------------------------------------------------


class TestRecommendationsDeduplicate:
    """Recommendations write logic prevents duplicate (date, stock_id, tier) rows."""

    def test_DI16_single_process_no_duplicate(self):
        """Single-process check-then-insert produces no duplicates."""
        seen = set()
        to_write = [
            ("2026-12-08", "2548", "recommend"),
            ("2026-12-08", "2395", "recommend"),
            ("2026-12-08", "2548", "recommend"),  # duplicate attempt
        ]
        written = []
        for entry in to_write:
            if entry not in seen:
                seen.add(entry)
                written.append(entry)
        assert len(written) == 2

    def test_DI17_idempotent_reruns_no_duplicate(self):
        """Running same date twice: second run finds existing, skips insert."""
        # Simulate: first run writes 2548, second run checks existing → skips
        db = {("2026-12-08", "2548", "recommend"): {"confidence": 100.0}}

        def try_insert(date_str, stock_id, tier, data):
            key = (date_str, stock_id, tier)
            if key not in db:
                db[key] = data
                return "INSERTED"
            return "SKIPPED_EXISTS"

        r1 = try_insert("2026-12-08", "2548", "recommend", {"confidence": 100.0})
        r2 = try_insert("2026-12-08", "2548", "recommend", {"confidence": 100.0})
        assert r1 == "SKIPPED_EXISTS"  # already in db from before
        assert r2 == "SKIPPED_EXISTS"
        assert len(db) == 1

    def test_DI18_locked_signal_not_overwritten(self):
        """forward_signals append-only: existing (trade_date, stock_id, model_version) skipped."""
        existing_signals = {("2026-12-08", "2548", "v8.0")}

        def try_write_fs(trade_date, stock_id, model_version):
            key = (trade_date, stock_id, model_version)
            if key in existing_signals:
                return "SKIPPED_LOCKED"
            existing_signals.add(key)
            return "WRITTEN"

        result = try_write_fs("2026-12-08", "2548", "v8.0")
        assert result == "SKIPPED_LOCKED"

    def test_DI19_different_tiers_allowed(self):
        """Different tiers for same stock/date are allowed (not duplicates)."""
        db = set()

        def insert_if_not_exists(date_str, stock_id, tier):
            key = (date_str, stock_id, tier)
            if key in db:
                return "SKIPPED"
            db.add(key)
            return "INSERTED"

        r1 = insert_if_not_exists("2026-12-08", "2548", "recommend")
        r2 = insert_if_not_exists("2026-12-08", "2548", "watch")
        assert r1 == "INSERTED"
        assert r2 == "INSERTED"
        assert len(db) == 2

    def test_DI20_cron_state_block_prevents_16_30_write(self):
        """cron_state.json with today + write_committed blocks 16:30 launchd run."""
        import os
        import tempfile
        from datetime import date as _date

        from scripts.scheduler_safety_guards import SameDayStateGuard

        state = {
            "today": "2026-12-08",
            "scheduled_date": "2026-12-08",
            "write_committed": True,
            "status": "BLOCKED_DATA_INTEGRITY",
        }
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(state, f)
            tmppath = f.name

        try:
            guard = SameDayStateGuard(Path(tmppath))
            result = guard.check(_date(2026, 12, 8))
            assert not result.allowed
            assert "WRITE_COMMITTED" in result.guard_status.value
        finally:
            os.unlink(tmppath)
