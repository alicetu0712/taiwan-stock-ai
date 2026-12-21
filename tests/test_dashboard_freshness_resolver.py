"""
C2 — tests for dashboard/freshness.resolve_snapshot_freshness().

Focus: the resolver uses the OFFICIAL trading calendar with the correct
MarketStatus.TRADING_DAY enum member, so a real trading day is NEVER reported as
"cannot_confirm" (the prior bug used a non-existent MarketStatus.TRADING, which
raised and defaulted every day to cannot_confirm).

No production DB is used: ExecutionLog reads go through a passed-in session=None or
an in-memory session, and the calendar is a pure in-process computation.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from dashboard.freshness import (
    _is_trading_day,
    _last_expected_trading_day,
    resolve_snapshot_freshness,
)

CST = ZoneInfo("Asia/Taipei")


class TestCalendarWiring:
    def test_trading_day_true_for_known_trading_day(self):
        # 2026-12-17 is a Thursday trading day.
        assert _is_trading_day(date(2026, 12, 17)) is True

    def test_trading_day_false_for_weekend(self):
        # 2026-12-19 is a Saturday.
        assert _is_trading_day(date(2026, 12, 19)) is False

    def test_prev_trading_day_resolves(self):
        d = _last_expected_trading_day(date(2026, 12, 19))  # Saturday
        assert d is not None
        assert d <= date(2026, 12, 18)


class TestResolverNoCannotConfirmOnTradingDay:
    def test_trading_day_never_cannot_confirm(self):
        # Before the schedule window on a real trading day, with no ExecutionLog,
        # the state must be a real state (not_yet_update_time), NOT cannot_confirm.
        state, caption = resolve_snapshot_freshness(
            latest_snapshot_date=None,
            today=date(2026, 12, 17),
            session=None,
            now_taiwan=datetime(2026, 12, 17, 9, 0, tzinfo=CST),
        )
        assert state == "not_yet_update_time"
        assert state != "cannot_confirm"

    def test_trading_day_in_window_waiting(self):
        state, _ = resolve_snapshot_freshness(
            latest_snapshot_date=None,
            today=date(2026, 12, 17),
            session=None,  # no ExecutionLog available
            now_taiwan=datetime(2026, 12, 17, 17, 0, tzinfo=CST),
        )
        # No ExecutionLog → cannot claim running; must be the unconfirmed waiting state.
        assert state == "waiting_or_running_unconfirmed"

    def test_weekend_is_holiday_family(self):
        state, _ = resolve_snapshot_freshness(
            latest_snapshot_date=date(2026, 12, 18),
            today=date(2026, 12, 19),  # Saturday
            session=None,
            now_taiwan=datetime(2026, 12, 19, 10, 0, tzinfo=CST),
        )
        assert state in ("holiday", "snapshot_not_updated")


class TestResolverWithExecLog:
    def _mem_session_with_execlog(self, status: str, d: date):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from src.database import Base, ExecutionLog

        engine = create_engine("sqlite:///:memory:", future=True)
        Base.metadata.create_all(engine)
        s = sessionmaker(bind=engine, future=True)()
        s.add(
            ExecutionLog(
                date=d,
                start_time=datetime(d.year, d.month, d.day, 16, 30),
                status=status,
                total_stocks=648,
                qualified_stocks=1,
                recommended_stocks=0,
            )
        )
        s.commit()
        return s

    def test_exec_log_failed_surfaces(self):
        d = date(2026, 12, 17)
        s = self._mem_session_with_execlog("failed", d)
        try:
            state, _ = resolve_snapshot_freshness(
                latest_snapshot_date=None,
                today=d,
                session=s,
                now_taiwan=datetime(2026, 12, 17, 17, 0, tzinfo=CST),
            )
            assert state == "scheduler_failed"
        finally:
            s.close()

    def test_exec_log_success_no_snapshot(self):
        d = date(2026, 12, 17)
        s = self._mem_session_with_execlog("success", d)
        try:
            state, _ = resolve_snapshot_freshness(
                latest_snapshot_date=None,
                today=d,
                session=s,
                now_taiwan=datetime(2026, 12, 17, 18, 0, tzinfo=CST),
            )
            assert state == "snapshot_not_updated"
        finally:
            s.close()

    def test_exec_log_success_with_today_snapshot(self):
        d = date(2026, 12, 17)
        s = self._mem_session_with_execlog("success", d)
        try:
            state, _ = resolve_snapshot_freshness(
                latest_snapshot_date=d,
                today=d,
                session=s,
                now_taiwan=datetime(2026, 12, 17, 18, 0, tzinfo=CST),
            )
            assert state == "snapshot_updated"
        finally:
            s.close()
