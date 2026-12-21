"""
Tests for snapshot_freshness_state() in dashboard/components.py (C2 redesign).

The state now depends on today's ExecutionLog status, not the clock alone:
  - "scheduler_running" requires ExecutionLog status="running".
  - "scheduler_failed" requires ExecutionLog status="failed".
  - "snapshot_not_updated" (排程完成但快照未更新) requires success/data_unavailable.
  - In the window with no conclusive ExecutionLog → "waiting_or_running_unconfirmed".
  - "snapshot_updated" when today's snapshot already exists.
  - Holiday still checks the last expected trading day's back-snapshot.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Taipei")


def _now(hour: int, minute: int, day: int = 17, month: int = 12, year: int = 2026):
    """CST datetime on 2026-12-17 (Wednesday, trading day) by default."""
    return datetime(year, month, day, hour, minute, 0, tzinfo=CST)


def _today(day: int = 17, month: int = 12, year: int = 2026):
    return date(year, month, day)


from dashboard.components import (
    SNAPSHOT_SCHEDULE_COMPLETE,
    SNAPSHOT_SCHEDULE_START,
    snapshot_freshness_state,
)


# ---------------------------------------------------------------------------
# State: not_yet_update_time — before 16:30 on a trading day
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
            latest_snapshot_date=_today(16),
            today=_today(17),
            now_taiwan=_now(16, 29),
            is_trading_day=True,
        )
        assert state == "not_yet_update_time"

    def test_midnight_is_before_schedule(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(0, 0),
            is_trading_day=True,
        )
        assert state == "not_yet_update_time"


# ---------------------------------------------------------------------------
# State: waiting_or_running_unconfirmed — in/after window, no conclusive ExecutionLog
# (the clock window alone must NOT claim "running")
# ---------------------------------------------------------------------------
class TestWaitingOrRunningUnconfirmed:
    def test_in_window_no_exec_log(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(17, 0),
            is_trading_day=True,
            exec_log_status=None,
        )
        assert state == "waiting_or_running_unconfirmed"
        assert "無法確認" in caption

    def test_after_window_no_exec_log(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(18, 0),
            is_trading_day=True,
            exec_log_status=None,
        )
        assert state == "waiting_or_running_unconfirmed"

    def test_at_schedule_start_no_exec_log(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(16, 30),
            is_trading_day=True,
            exec_log_status=None,
        )
        assert state == "waiting_or_running_unconfirmed"


# ---------------------------------------------------------------------------
# State: scheduler_running — ONLY when ExecutionLog says running
# ---------------------------------------------------------------------------
class TestSchedulerRunning:
    def test_exec_log_running(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(16, 35),
            is_trading_day=True,
            exec_log_status="running",
        )
        assert state == "scheduler_running"
        assert "ExecutionLog" in caption

    def test_running_even_after_window(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(18, 0),
            is_trading_day=True,
            exec_log_status="running",
        )
        assert state == "scheduler_running"


# ---------------------------------------------------------------------------
# State: scheduler_failed — ONLY from a written ExecutionLog failure
# ---------------------------------------------------------------------------
class TestSchedulerFailed:
    def test_exec_log_failed(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(17, 0),
            is_trading_day=True,
            exec_log_status="failed",
        )
        assert state == "scheduler_failed"
        assert "失敗" in caption

    def test_failed_takes_priority_over_window(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=_today(16),
            today=_today(17),
            now_taiwan=_now(16, 45),
            is_trading_day=True,
            exec_log_status="failed",
        )
        assert state == "scheduler_failed"


# ---------------------------------------------------------------------------
# State: snapshot_not_updated — pipeline completed but snapshot missing
# ---------------------------------------------------------------------------
class TestSnapshotNotUpdated:
    def test_success_but_no_snapshot(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(18, 0),
            is_trading_day=True,
            exec_log_status="success",
        )
        assert state == "snapshot_not_updated"
        assert "排程已完成" in caption

    def test_data_unavailable_but_no_snapshot_shows_last_date(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=_today(16),
            today=_today(17),
            now_taiwan=_now(18, 0),
            is_trading_day=True,
            exec_log_status="data_unavailable",
        )
        assert state == "snapshot_not_updated"
        assert "2026-12-16" in caption

    def test_success_at_window_start(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(16, 30),
            is_trading_day=True,
            exec_log_status="success",
        )
        assert state == "snapshot_not_updated"


# ---------------------------------------------------------------------------
# State: snapshot_updated — today's snapshot already present
# ---------------------------------------------------------------------------
class TestSnapshotUpdated:
    def test_today_snapshot_present(self):
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=_today(17),
            today=_today(17),
            now_taiwan=_now(18, 0),
            is_trading_day=True,
            exec_log_status="success",
        )
        assert state == "snapshot_updated"
        assert "已更新" in caption

    def test_today_snapshot_present_before_window(self):
        # Even before the window, a present snapshot wins.
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=_today(17),
            today=_today(17),
            now_taiwan=_now(9, 0),
            is_trading_day=True,
        )
        assert state == "snapshot_updated"


# ---------------------------------------------------------------------------
# State: holiday (+ back-snapshot check)
# ---------------------------------------------------------------------------
class TestHoliday:
    def test_saturday_is_holiday_when_backsnapshot_present(self):
        sat = date(2026, 12, 19)  # Saturday
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=date(2026, 12, 18),
            today=sat,
            now_taiwan=_now(10, 0, day=19),
            is_trading_day=False,
            last_expected_trading_day=date(2026, 12, 18),
        )
        assert state == "holiday"
        assert "非交易日" in caption

    def test_holiday_with_missing_backsnapshot(self):
        sat = date(2026, 12, 19)
        state, caption = snapshot_freshness_state(
            latest_snapshot_date=date(2026, 12, 15),
            today=sat,
            now_taiwan=_now(10, 0, day=19),
            is_trading_day=False,
            last_expected_trading_day=date(2026, 12, 18),
        )
        assert state == "snapshot_not_updated"
        assert "非交易日" in caption and "缺" in caption

    def test_holiday_without_backsnapshot_hint(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=date(2026, 12, 20),
            now_taiwan=_now(10, 0, day=20),
            is_trading_day=False,
        )
        assert state == "holiday"


# ---------------------------------------------------------------------------
# State: cannot_confirm — calendar unavailable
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
# Config thresholds
# ---------------------------------------------------------------------------
class TestCustomSchedule:
    def test_custom_start_affects_boundary(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(16, 30),
            is_trading_day=True,
            exec_log_status=None,
            schedule_start=(17, 0),
            schedule_complete=(18, 0),
        )
        assert state == "not_yet_update_time"  # 16:30 < custom 17:00

    def test_custom_complete_in_window(self):
        state, _ = snapshot_freshness_state(
            latest_snapshot_date=None,
            today=_today(),
            now_taiwan=_now(17, 30),
            is_trading_day=True,
            exec_log_status=None,
            schedule_start=(16, 30),
            schedule_complete=(18, 0),
        )
        assert state == "waiting_or_running_unconfirmed"  # in extended window, no log


def test_default_schedule_constants():
    assert SNAPSHOT_SCHEDULE_START == (16, 30)
    assert SNAPSHOT_SCHEDULE_COMPLETE == (17, 30)
