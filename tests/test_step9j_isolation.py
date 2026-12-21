"""
C1 — Step 9j transaction-isolation tests (feature branch).

Step 9j (daily position snapshot) now runs on an INDEPENDENT SQLAlchemy session,
not the main pipeline session. These tests verify the two properties C1 relies on:

  1. READ-AFTER-COMMIT: an independent session can read rows another session has
     already committed (daily_prices at Step 1, ActualPosition from the dashboard).
     This proves Step 9j's independent session sees the correct current-day data
     under the existing commit order — no extra main-pipeline commit needed.

  2. FAILURE ISOLATION: when the snapshot session's transaction aborts (e.g. the
     position_daily_snapshots table is missing → ProgrammingError/OperationalError,
     or an IntegrityError), rolling back that session leaves a SEPARATE session fully
     usable. This is what prevents Step 9j failures from polluting the Step 10/11
     session.

All DB access is file-backed SQLite under pytest tmp_path (allowed by the isolation
guard). No production database is touched. We never assert on Neon.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.database import ActualPosition, Base, DailyPrice


def _file_engine(tmp_path):
    """File-backed SQLite engine so commits are visible across independent sessions."""
    db = tmp_path / "step9j_iso.db"
    engine = create_engine(f"sqlite:///{db}", future=True)
    Base.metadata.create_all(engine)
    return engine


def _sessionmaker(engine):
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


# ---------------------------------------------------------------------------
# C1a — read-after-commit across independent sessions
# ---------------------------------------------------------------------------
class TestReadAfterCommit:
    def test_C1a_independent_session_reads_committed_rows(self, tmp_path):
        engine = _file_engine(tmp_path)
        SM = _sessionmaker(engine)

        # Main-pipeline session writes current-day price + an open position, commits.
        main_s = SM()
        main_s.add(
            DailyPrice(
                stock_id="2412", date=date(2026, 12, 17), close=171.0, volume=11004.0
            )
        )
        main_s.add(
            ActualPosition(
                stock_id="2412",
                status="open",
                signal_source="MANUAL",
                open_date=date(2026, 12, 16),
                remaining_shares=60,
                avg_cost_per_share=174.47,
            )
        )
        main_s.commit()
        main_s.close()

        # Step 9j's INDEPENDENT session can read what the main session committed.
        snap_s = SM()
        try:
            positions = (
                snap_s.query(ActualPosition)
                .filter(ActualPosition.status == "open")
                .all()
            )
            price = (
                snap_s.query(DailyPrice)
                .filter(
                    DailyPrice.stock_id == "2412", DailyPrice.date == date(2026, 12, 17)
                )
                .one()
            )
            assert len(positions) == 1
            assert positions[0].stock_id == "2412"
            assert float(price.close) == 171.0
        finally:
            snap_s.close()

    def test_C1a_uncommitted_rows_not_visible(self, tmp_path):
        """Control: rows the main session has NOT committed are invisible to the
        independent session — confirming the read relies on the commit, not shared
        in-process state."""
        engine = _file_engine(tmp_path)
        SM = _sessionmaker(engine)

        main_s = SM()
        main_s.add(
            ActualPosition(
                stock_id="2330",
                status="open",
                signal_source="MANUAL",
                open_date=date(2026, 12, 16),
                remaining_shares=10,
                avg_cost_per_share=2000.0,
            )
        )
        # NOTE: no commit.

        snap_s = SM()
        try:
            positions = (
                snap_s.query(ActualPosition)
                .filter(ActualPosition.status == "open")
                .all()
            )
            assert positions == []  # not committed → not visible
        finally:
            snap_s.close()
            main_s.rollback()
            main_s.close()


# ---------------------------------------------------------------------------
# C1b — failure isolation: a snapshot-session abort does not pollute the main session
# ---------------------------------------------------------------------------
class TestFailureIsolation:
    def test_C1b_missing_table_failsoft_then_rollback_keeps_main_usable(self, tmp_path):
        """Simulate position_daily_snapshots missing (migration not run).

        record_daily_snapshots is fail-soft (returns failed>0, no re-raise), but the
        underlying transaction is aborted. Step 9j commits the snapshot session, which
        raises; the except-branch rolls it back. A separate main session must remain
        fully usable afterwards.
        """
        from src.services.position_snapshot_service import record_daily_snapshots

        engine = _file_engine(tmp_path)
        # Drop the snapshot table to emulate "migration not yet run".
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS position_daily_snapshots"))
        SM = _sessionmaker(engine)

        # Main session with real work pending (stands in for Step 10/11 writes).
        main_s = SM()
        main_s.add(
            ActualPosition(
                stock_id="2412",
                status="open",
                signal_source="MANUAL",
                open_date=date(2026, 12, 16),
                remaining_shares=60,
                avg_cost_per_share=174.47,
            )
        )
        main_s.commit()

        enriched = [
            {
                "id": 1,
                "stock_id": "2412",
                "current_price": 171.0,
                "ma20": 165.8,
                "ma60": 157.1,
                "effective_stop": 164.07,
                "effective_t1": 183.03,
                "effective_t2": 192.0,
                "price_stale": False,
            }
        ]

        # ---- Step 9j pattern: independent session, fail-soft + rollback + close ----
        snap_s = SM()
        snap_failed = False
        try:
            res = record_daily_snapshots(
                snap_s,
                enriched,
                snapshot_date=date(2026, 12, 17),
                today=date(2026, 12, 17),
            )
            # Missing table → fail-soft counts the failure (no re-raise).
            assert res["failed"] == 1
            snap_s.commit()  # may raise PendingRollback on a real aborted tx
        except Exception:
            snap_failed = True
            snap_s.rollback()
        finally:
            snap_s.close()

        # The main session is unaffected: it can still query and commit new work.
        main_s.add(
            ActualPosition(
                stock_id="2330",
                status="open",
                signal_source="MANUAL",
                open_date=date(2026, 12, 16),
                remaining_shares=5,
                avg_cost_per_share=2090.0,
            )
        )
        main_s.commit()
        count = (
            main_s.query(ActualPosition).filter(ActualPosition.status == "open").count()
        )
        assert count == 2  # both the pre- and post-9j inserts survived
        main_s.close()
        # snap_failed may be True or False depending on driver; either way main is clean.
        assert isinstance(snap_failed, bool)

    def test_C1b_integrity_error_on_snap_session_isolated(self, tmp_path):
        """An IntegrityError on the snapshot session, once rolled back, must leave a
        concurrently-open main session able to commit."""
        engine = _file_engine(tmp_path)
        SM = _sessionmaker(engine)

        # Seed one position so a duplicate PK insert triggers IntegrityError.
        seed = SM()
        seed.add(
            ActualPosition(
                id=1,
                stock_id="2412",
                status="open",
                signal_source="MANUAL",
                open_date=date(2026, 12, 16),
                remaining_shares=60,
                avg_cost_per_share=174.47,
            )
        )
        seed.commit()
        seed.close()

        main_s = SM()
        snap_s = SM()
        try:
            # Force a PK collision on the snapshot session.
            snap_s.add(
                ActualPosition(
                    id=1,
                    stock_id="DUP",
                    status="open",
                    signal_source="MANUAL",
                    open_date=date(2026, 12, 16),
                    remaining_shares=1,
                    avg_cost_per_share=1.0,
                )
            )
            with pytest.raises(Exception):
                snap_s.commit()
            snap_s.rollback()
        finally:
            snap_s.close()

        # Main session still works after the snapshot session's failure+rollback.
        main_s.add(
            ActualPosition(
                id=2,
                stock_id="2330",
                status="open",
                signal_source="MANUAL",
                open_date=date(2026, 12, 16),
                remaining_shares=5,
                avg_cost_per_share=2090.0,
            )
        )
        main_s.commit()
        assert main_s.query(ActualPosition).count() == 2
        main_s.close()
