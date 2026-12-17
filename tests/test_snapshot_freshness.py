"""
Tests for snapshot_freshness_state() in dashboard/components.py.
Covers all 5 states + holiday variant + cross-weekend.
"""
import pytest
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Taipei")


def _now(hour: int, minute: int, day: int = 17, month: int = 12, year: int = 2026):
    """Helper: return a CST datetime on 2026-12-17 (Wednesday, trading day) by default."""
    return datetime(year, month, day, hour, minute, 0, tzinfo=CST)


def _today(day: int = 17, month: int = 12, year: int = 2026):
    return date(year, month, day)


# ---------------------------------------------------------------------------
# Import the function under test
# ---------------------------------------------------------------------------
from dashboard.components import (
    snapshot_freshness_state,
    SNAPSHOT_SCHEDULE_START,
    SNAPSHOT_SCHEDULE_COMPLETE,
)


# ---------------------------------------------------------------------------
# State 1: not_yet_update_time — before 16:30 on trading day
# ---------------------------------------------------------------------------
class TestNotYetUpdateTime:
    def test_before_schedule_start_no_snapshot(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(10, 0),
            is_trading_day=True,
        )
        assert state == "not_yet_update_time"
        assert "16:30" in caption

    def test_just_before_schedule_start_has_old_snapshot(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=_today(16),  # yesterday's snapshot
            today=_today(17),
            now_taiwan=_now(16, 29),
            is_trading_day=True,
        )
        assert state == "not_yet_update_time"
        assert "16:30" in caption

    def test_midnight_is_before_schedule(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(0, 0),
            is_trading_day=True,
        )
        assert state == "not_yet_update_time"


# ---------------------------------------------------------------------------
# State 2: scheduler_running — 16:30 <= time < 17:30
# ---------------------------------------------------------------------------
class TestSchedulerRunning:
    def test_at_schedule_start(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(16, 30),
            is_trading_day=True,
        )
        assert state == "scheduler_running"
        assert "16:30" in caption
        assert "17:30" in caption

    def test_during_schedule_window(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=_today(16),
            today=_today(17),
            now_taiwan=_now(17, 0),
            is_trading_day=True,
        )
        assert state == "scheduler_running"

    def test_just_before_schedule_complete(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(17, 29),
            is_trading_day=True,
        )
        assert state == "scheduler_running"


# ---------------------------------------------------------------------------
# State 3: snapshot_not_updated — after 17:30, snapshot missing
# ---------------------------------------------------------------------------
class TestSnapshotNotUpdated:
    def test_after_schedule_no_snapshot_ever(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(18, 0),
            is_trading_day=True,
        )
        assert state == "snapshot_not_updated"
        assert "⚠️" in caption

    def test_after_schedule_old_snapshot_shows_last_date(self):
        last = _today(16)  # Dec 16
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=last,
            today=_today(17),
            now_taiwan=_now(18, 0),
            is_trading_day=True,
        )
        assert state == "snapshot_not_updated"
        assert "2026-12-16" in caption
        assert "最後更新" in caption

    def test_exactly_at_schedule_complete(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(17, 30),
            is_trading_day=True,
        )
        assert state == "snapshot_not_updated"


# ---------------------------------------------------------------------------
# State 4: holiday — non-trading day
# ---------------------------------------------------------------------------
class TestHoliday:
    def test_saturday_is_holiday(self):
        # Dec 19, 2026 = Saturday
        sat = date(2026, 12, 19)
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=sat,
            now_taiwan=_now(10, 0, day=19),
            is_trading_day=False,
        )
        assert state == "holiday"
        assert "非交易日" in caption

    def test_holiday_at_any_time(self):
        # Time of day doesn't matter for holiday
        for hour in [9, 16, 18]:
            state, _ = snapshot_freshness_state(
                latest_snapshot_date=date(2026, 12, 18),
                today=date(2026, 12, 20),  # Sunday
                now_taiwan=_now(hour, 0, day=20),
                is_trading_day=False,
            )
            assert state == "holiday"

    def test_cross_weekend_friday_then_saturday(self):
        """Friday after 17:30: snapshot_not_updated. Saturday: holiday."""
        fri = date(2026, 12, 18)
        sat = date(2026, 12, 19)

        fri_state, _ = snapshot_freshness_state(
            latest_snapshot_date=date(2026, 12, 17),
            today=fri,
            now_taiwan=_now(18, 0, day=18),
            is_trading_day=True,
        )
        sat_state, _ = snapshot_freshness_state(
            latest_snapshot_date=date(2026, 12, 17),
            today=sat,
            now_taiwan=_now(10, 0, day=19),
            is_trading_day=False,
        )
        assert fri_state == "snapshot_not_updated"
        assert sat_state == "holiday"


# ---------------------------------------------------------------------------
# State 5: cannot_confirm — calendar unavailable
# ---------------------------------------------------------------------------
class TestCannotConfirm:
    def test_none_is_trading_day(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(18, 0),
            is_trading_day=None,
        )
        assert state == "cannot_confirm"
        assert "無法確認" in caption

    def test_cannot_confirm_at_any_time(self):
        for hour in [9, 16, 18]:
            state, _ = snapshot_freshness_state(
                latest_snapshot_date=None,
                today=_today(),
                now_taiwan=_now(hour, 0),
                is_trading_day=None,
            )
            assert state == "cannot_confirm"


# ---------------------------------------------------------------------------
# Config thresholds: custom schedule
# ---------------------------------------------------------------------------
class TestCustomSchedule:
    def test_custom_start_affects_boundary(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(16, 30),
            is_trading_day=True,
            schedule_start=(17, 0),  # custom: start at 17:00
            schedule_complete=(18, 0),
        )
        # 16:30 < 17:00 → not_yet_update_time
        assert state == "not_yet_update_time"

    def test_custom_complete_affects_boundary(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(17, 30),
            is_trading_day=True,
            schedule_start=(16, 30),
            schedule_complete=(18, 0),  # custom: complete at 18:00
        )
        # 17:30 is still in running window
        assert state == "scheduler_running"


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
def test_default_schedule_constants():
    assert SNAPSHOT_SCHEDULE_START == (16, 30)
    assert SNAPSHOT_SCHEDULE_COMPLETE == (17, 30)
