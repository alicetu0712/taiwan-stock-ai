"""
test_per_position_freshness.py — Tests for resolve_per_position_freshness() (P1)
and ORM timezone alignment for computed_at / revised_at (P0).

All tests use SQLite in-memory; no Neon connection required.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Taipei")

# Known trading dates for deterministic tests
_TD_DEC17 = date(2026, 12, 17)  # Thursday, trading day
_TD_DEC16 = date(2026, 12, 16)  # Wednesday, trading day
_TD_DEC15 = date(2026, 12, 15)  # Tuesday, trading day
_NON_TD_DEC20 = date(2026, 12, 20)  # Saturday, non-trading day

_BEFORE_PIPELINE = datetime(2026, 12, 17, 15, 0, 0, tzinfo=CST)  # 15:00 < 16:30
_IN_WINDOW = datetime(2026, 12, 17, 17, 0, 0, tzinfo=CST)  # 17:00 in [16:30,17:30]
_AFTER_PIPELINE = datetime(2026, 12, 17, 18, 0, 0, tzinfo=CST)  # 18:00 > 17:30


# ── Fixture helpers ────────────────────────────────────────────────────────────


def _make_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.database import Base

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _make_pos(pid: int, stock_id: str = "2412", remaining: int = 1000) -> dict:
    return {"id": pid, "stock_id": stock_id, "remaining_shares": remaining}


def _insert_snapshot(session, position_id: int, snap_date: date):
    """Insert a minimal PositionDailySnapshot row for a given position_id and date."""
    from src.database import PositionDailySnapshot

    row = PositionDailySnapshot(
        position_id=position_id,
        snapshot_date=snap_date,
        status_code="ACTIVE",
        computed_at=datetime.now(timezone.utc),
    )
    session.add(row)
    session.flush()
    return row


# ── P0: ORM timezone alignment ────────────────────────────────────────────────


class TestOrmTimezoneAlignment:
    def test_computed_at_roundtrip(self):
        """computed_at: write tz-aware UTC datetime, read back non-None value."""
        s = _make_session()
        row = _insert_snapshot(s, position_id=1, snap_date=_TD_DEC17)
        s.commit()

        from src.database import PositionDailySnapshot

        saved = s.query(PositionDailySnapshot).filter_by(id=row.id).one()
        assert saved.computed_at is not None

    def test_revised_at_roundtrip(self):
        """revised_at: write tz-aware UTC datetime, read back non-None value."""
        s = _make_session()
        _insert_snapshot(s, position_id=1, snap_date=_TD_DEC17)
        s.commit()

        import json

        from src.database import PositionDailySnapshot, PositionSnapshotRevision

        snap = s.query(PositionDailySnapshot).first()
        rev = PositionSnapshotRevision(
            snapshot_id=snap.id,
            reason="test",
            changes=json.dumps({"field": "val"}),
            revised_at=datetime.now(timezone.utc),
        )
        s.add(rev)
        s.commit()

        saved_rev = s.query(PositionSnapshotRevision).first()
        assert saved_rev.revised_at is not None


# ── P1: resolve_per_position_freshness ───────────────────────────────────────


class TestResolvePerPositionFreshness:

    def _call(
        self, positions, snap_date_by_pid=None, today=_TD_DEC17, now=_AFTER_PIPELINE
    ):
        """
        Helper: build in-memory session, optionally insert snapshots, then call resolver.
        snap_date_by_pid: {position_id: date | None}  — None means no snapshot inserted.
        """
        from dashboard.freshness import resolve_per_position_freshness

        s = _make_session()
        if snap_date_by_pid:
            for pid, d in snap_date_by_pid.items():
                if d is not None:
                    _insert_snapshot(s, pid, d)
            s.commit()
        result = resolve_per_position_freshness(
            positions, today=today, session=s, now_taiwan=now
        )
        s.close()
        return result

    # ── Single position ──────────────────────────────────────────────────────

    def test_single_position_snapshot_current(self):
        """Single position with today's snapshot after pipeline → updated=1/1."""
        pos = [_make_pos(1)]
        res = self._call(pos, snap_date_by_pid={1: _TD_DEC17}, now=_AFTER_PIPELINE)
        assert res["total"] == 1
        assert res["updated"] == 1
        assert res["by_position"][1]["is_current"] is True
        assert res["expected_date"] == _TD_DEC17

    def test_single_position_no_snapshot(self):
        """Single position with no snapshot → updated=0/1."""
        pos = [_make_pos(1)]
        res = self._call(pos, snap_date_by_pid={1: None}, now=_AFTER_PIPELINE)
        assert res["total"] == 1
        assert res["updated"] == 0
        assert res["by_position"][1]["is_current"] is False
        assert res["by_position"][1]["snapshot_date"] is None

    def test_single_position_stale_snapshot(self):
        """Single position with snapshot from yesterday after pipeline → not current."""
        pos = [_make_pos(1)]
        res = self._call(pos, snap_date_by_pid={1: _TD_DEC16}, now=_AFTER_PIPELINE)
        # After pipeline on Dec 17, expected = Dec 17; Dec 16 snapshot < Dec 17 → not current
        assert res["updated"] == 0
        assert res["by_position"][1]["is_current"] is False

    # ── Before pipeline window ───────────────────────────────────────────────

    def test_expected_date_before_pipeline(self):
        """Before pipeline on a trading day → expected = prev trading day (Dec 16)."""
        pos = [_make_pos(1)]
        res = self._call(pos, snap_date_by_pid={1: _TD_DEC16}, now=_BEFORE_PIPELINE)
        # expected = Dec 16 (prev trading day), snapshot Dec 16 >= Dec 16 → current
        assert res["updated"] == 1
        assert res["expected_date"] == _TD_DEC16

    def test_in_window_no_pipeline_complete(self):
        """In-window but before SNAPSHOT_SCHEDULE_COMPLETE → expected = prev trading day."""
        pos = [_make_pos(1)]
        # 17:00 < 17:30, so pipeline not completed yet
        res = self._call(pos, snap_date_by_pid={1: _TD_DEC16}, now=_IN_WINDOW)
        # expected = Dec 16, snapshot Dec 16 >= Dec 16 → current
        assert res["updated"] == 1
        assert res["expected_date"] == _TD_DEC16

    # ── Multiple positions ───────────────────────────────────────────────────

    def test_multiple_positions_all_current(self):
        pos = [_make_pos(1), _make_pos(2, "2330")]
        res = self._call(
            pos, snap_date_by_pid={1: _TD_DEC17, 2: _TD_DEC17}, now=_AFTER_PIPELINE
        )
        assert res["total"] == 2
        assert res["updated"] == 2

    def test_multiple_positions_partial_update(self):
        """2 positions, only 1 has current snapshot → updated=1/2."""
        pos = [_make_pos(1), _make_pos(2, "2330")]
        res = self._call(
            pos, snap_date_by_pid={1: _TD_DEC17, 2: None}, now=_AFTER_PIPELINE
        )
        assert res["total"] == 2
        assert res["updated"] == 1
        assert res["by_position"][1]["is_current"] is True
        assert res["by_position"][2]["is_current"] is False

    def test_multiple_positions_none_current(self):
        pos = [_make_pos(1), _make_pos(2, "2330")]
        res = self._call(
            pos, snap_date_by_pid={1: _TD_DEC15, 2: _TD_DEC15}, now=_AFTER_PIPELINE
        )
        assert res["total"] == 2
        assert res["updated"] == 0

    # ── Partial exit (remaining_shares > 0 still active) ────────────────────

    def test_partial_exit_still_counted(self):
        """Position with remaining_shares=100 (partial exit) is still counted."""
        pos = [_make_pos(1, remaining=100)]
        res = self._call(pos, snap_date_by_pid={1: _TD_DEC17}, now=_AFTER_PIPELINE)
        assert res["total"] == 1
        assert res["updated"] == 1

    def test_zero_remaining_excluded(self):
        """Position with remaining_shares=0 is excluded from freshness tracking."""
        pos = [_make_pos(1, remaining=0)]
        res = self._call(pos, snap_date_by_pid={1: _TD_DEC17}, now=_AFTER_PIPELINE)
        assert res["total"] == 0
        assert res["updated"] == 0

    def test_none_remaining_treated_as_active(self):
        """Position with remaining_shares=None → treated as active (counted)."""
        pos = [{"id": 1, "stock_id": "2412"}]  # no remaining_shares key
        res = self._call(pos, snap_date_by_pid={1: _TD_DEC17}, now=_AFTER_PIPELINE)
        assert res["total"] == 1

    # ── Holiday ──────────────────────────────────────────────────────────────

    def test_holiday_expected_is_prev_trading_day(self):
        """On a Saturday (non-trading day), expected = last trading day before it."""
        sat_now = datetime(2026, 12, 20, 10, 0, 0, tzinfo=CST)
        pos = [_make_pos(1)]
        # Insert snapshot for Dec 18 (last trading day before Dec 20 weekend)
        res = self._call(
            pos,
            snap_date_by_pid={1: date(2026, 12, 18)},
            today=_NON_TD_DEC20,
            now=sat_now,
        )
        # expected = dec 18 or dec 19 (depending on calendar); either way Dec 18 >= expected
        assert res["expected_date"] is not None
        # On a Saturday, expected <= Dec 19 (prev trading day)
        assert res["expected_date"] <= date(2026, 12, 19)
        # Snapshot Dec 18 >= expected (Friday or earlier) → current
        assert res["updated"] == 1

    # ── Empty positions list ─────────────────────────────────────────────────

    def test_empty_positions_list(self):
        res = self._call([], snap_date_by_pid={}, now=_AFTER_PIPELINE)
        assert res["total"] == 0
        assert res["updated"] == 0
        assert res["by_position"] == {}

    # ── Stock ID propagated ──────────────────────────────────────────────────

    def test_stock_id_in_per_position_result(self):
        pos = [_make_pos(1, "2412")]
        res = self._call(pos, snap_date_by_pid={1: _TD_DEC17}, now=_AFTER_PIPELINE)
        assert res["by_position"][1]["stock_id"] == "2412"
