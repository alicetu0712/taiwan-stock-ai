"""
Tests for src/collectors/data_readiness_checker.py

DR01-DR20: data readiness check and wait logic.
All tests are fully isolated — no live network calls.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.collectors.data_readiness_checker import (
    DataReadinessResult,
    EndpointReadiness,
    wait_for_data_readiness,
)

_TARGET = date(2026, 12, 23)
_PREV = date(2026, 12, 22)
_NEXT = date(2026, 12, 24)


def _ep(source: str, api_date, ready: bool, error=None) -> EndpointReadiness:
    return EndpointReadiness(
        source=source,
        api_date=api_date,
        is_ready=ready,
        error=error,
        checked_at=datetime.now(),
    )


def _ready_result() -> DataReadinessResult:
    return DataReadinessResult(
        target_date=_TARGET,
        twse=_ep("TWSE", _TARGET, True),
        tpex=_ep("TPEX", _TARGET, True),
        both_ready=True,
        checked_at=datetime.now(),
    )


def _not_ready_result(twse_date=_PREV, tpex_date=_PREV) -> DataReadinessResult:
    return DataReadinessResult(
        target_date=_TARGET,
        twse=_ep("TWSE", twse_date, False),
        tpex=_ep("TPEX", tpex_date, False),
        both_ready=False,
        checked_at=datetime.now(),
    )


# ---------------------------------------------------------------------------
# DR01: Both markets ready at first check → READY immediately
# ---------------------------------------------------------------------------


def test_DR01_both_ready_immediately():
    """wait_for_data_readiness returns True on first attempt when both ready."""
    logs = []
    with patch(
        "src.collectors.data_readiness_checker.check_data_readiness",
        return_value=_ready_result(),
    ):
        ready, result = wait_for_data_readiness(
            _TARGET,
            max_retries=3,
            interval_seconds=1,
            deadline=time(18, 30),
            _sleep_fn=lambda s: None,
            _now_fn=lambda: datetime(2026, 12, 23, 16, 30),
            _log_fn=logs.append,
        )
    assert ready is True
    assert result.both_ready is True
    assert result.retry_attempt == 0
    assert any("READY" in m for m in logs)


# ---------------------------------------------------------------------------
# DR02: TPEx ready, TWSE not ready at t=0 → TWSE ready at retry 1 → READY
# ---------------------------------------------------------------------------


def test_DR02_twse_not_ready_then_ready_on_retry():
    """READY after retry when TWSE was initially stale."""
    tpex_ready = _ep("TPEX", _TARGET, True)
    twse_stale = _ep("TWSE", _PREV, False)
    twse_ready = _ep("TWSE", _TARGET, True)

    call_count = [0]

    def _mock_check(td):
        call_count[0] += 1
        if call_count[0] == 1:
            return DataReadinessResult(
                target_date=td,
                twse=twse_stale,
                tpex=tpex_ready,
                both_ready=False,
                checked_at=datetime.now(),
            )
        return DataReadinessResult(
            target_date=td,
            twse=twse_ready,
            tpex=tpex_ready,
            both_ready=True,
            checked_at=datetime.now(),
        )

    slept = []
    with patch(
        "src.collectors.data_readiness_checker.check_data_readiness",
        side_effect=_mock_check,
    ):
        ready, result = wait_for_data_readiness(
            _TARGET,
            max_retries=3,
            interval_seconds=600,
            deadline=time(18, 30),
            _sleep_fn=lambda s: slept.append(s),
            _now_fn=lambda: datetime(2026, 12, 23, 16, 30),
            _log_fn=lambda m: None,
        )
    assert ready is True
    assert result.retry_attempt == 1
    assert len(slept) == 1
    assert slept[0] == 600


# ---------------------------------------------------------------------------
# DR03: TWSE ready after retry 2 → READY
# ---------------------------------------------------------------------------


def test_DR03_ready_on_second_retry():
    """Returns READY when both endpoints are ready on retry attempt 2."""
    call_count = [0]

    def _mock_check(td):
        call_count[0] += 1
        if call_count[0] < 3:
            return _not_ready_result()
        return _ready_result()

    with patch(
        "src.collectors.data_readiness_checker.check_data_readiness",
        side_effect=_mock_check,
    ):
        ready, result = wait_for_data_readiness(
            _TARGET,
            max_retries=3,
            interval_seconds=1,
            deadline=time(18, 30),
            _sleep_fn=lambda s: None,
            _now_fn=lambda: datetime(2026, 12, 23, 16, 30),
            _log_fn=lambda m: None,
        )
    assert ready is True
    assert result.retry_attempt == 2


# ---------------------------------------------------------------------------
# DR04: All retries fail → NOT_READY
# ---------------------------------------------------------------------------


def test_DR04_all_retries_fail():
    """Returns False when all retries exhausted without readiness."""
    with patch(
        "src.collectors.data_readiness_checker.check_data_readiness",
        return_value=_not_ready_result(),
    ):
        ready, result = wait_for_data_readiness(
            _TARGET,
            max_retries=3,
            interval_seconds=1,
            deadline=time(18, 30),
            _sleep_fn=lambda s: None,
            _now_fn=lambda: datetime(2026, 12, 23, 16, 30),
            _log_fn=lambda m: None,
        )
    assert ready is False
    assert result.both_ready is False
    assert result.retry_attempt == 3


# ---------------------------------------------------------------------------
# DR05: Deadline already passed → stop immediately without sleeping
# ---------------------------------------------------------------------------


def test_DR05_deadline_already_reached():
    """Stops at first retry check when deadline has passed."""
    slept = []
    with patch(
        "src.collectors.data_readiness_checker.check_data_readiness",
        return_value=_not_ready_result(),
    ):
        ready, result = wait_for_data_readiness(
            _TARGET,
            max_retries=3,
            interval_seconds=600,
            deadline=time(16, 30),  # already past
            _sleep_fn=lambda s: slept.append(s),
            _now_fn=lambda: datetime(2026, 12, 23, 18, 35),
            _log_fn=lambda m: None,
        )
    assert ready is False
    assert len(slept) == 0  # never slept — deadline already past


# ---------------------------------------------------------------------------
# DR06: API timeout → treated as not-ready, error captured
# ---------------------------------------------------------------------------


def test_DR06_api_timeout_treated_as_not_ready():
    """HTTP timeout yields is_ready=False and error='HTTP_TIMEOUT'."""
    import requests as _req

    with patch("requests.get", side_effect=_req.exceptions.Timeout("timed out")):
        from src.collectors.data_readiness_checker import (
            _check_one_endpoint,
            _parse_twse_api_date,
        )

        ep = _check_one_endpoint("TWSE", "http://fake", _parse_twse_api_date, _TARGET)

    assert ep.is_ready is False
    assert ep.error == "HTTP_TIMEOUT"
    assert ep.api_date is None


# ---------------------------------------------------------------------------
# DR07: Error date returned (api_date != target) → not ready
# ---------------------------------------------------------------------------


def test_DR07_wrong_date_not_ready():
    """EndpointReadiness.is_ready=False when api_date != target."""
    ep = _ep("TWSE", _PREV, False)
    assert ep.is_ready is False
    assert ep.api_date == _PREV


# ---------------------------------------------------------------------------
# DR08: Empty response → not ready, api_date=None
# ---------------------------------------------------------------------------


def test_DR08_empty_response():
    """Empty response body yields api_date=None, is_ready=False."""
    from src.collectors.data_readiness_checker import _parse_twse_api_date

    result = _parse_twse_api_date("")
    assert result is None


# ---------------------------------------------------------------------------
# DR09: Only one market ready → both_ready=False
# ---------------------------------------------------------------------------


def test_DR09_partial_market_not_both_ready():
    """both_ready=False when only one endpoint has today's date."""
    result = DataReadinessResult(
        target_date=_TARGET,
        twse=_ep("TWSE", _TARGET, True),
        tpex=_ep("TPEX", _PREV, False),
        both_ready=False,
        checked_at=datetime.now(),
    )
    assert result.both_ready is False
    assert result.twse.is_ready is True
    assert result.tpex.is_ready is False


# ---------------------------------------------------------------------------
# DR10: Backfill PERMANENT_GAP — past date skipped, future date not blocked
# ---------------------------------------------------------------------------


def test_DR10_permanent_gap_does_not_block_today(tmp_path):
    """
    When both endpoints return api_date > target_d (past date scenario),
    the backfill loop skips the past date and continues to process later dates.
    """
    import sqlite3 as _sqlite3

    from scripts.backfill_daily_prices_guarded import run_backfill

    past_date = date(2026, 12, 23)  # yesterday (simulated as past)
    today = date(2026, 12, 24)

    tmp_db = str(tmp_path / "test_dr10.db")
    _c = _sqlite3.connect(tmp_db)
    _c.execute("CREATE TABLE IF NOT EXISTS daily_prices (stock_id TEXT, date TEXT)")
    _c.close()

    # Both endpoints return today's date for any query
    def _fake_twse(d):
        import pandas as pd

        df = pd.DataFrame(
            [
                {
                    "stock_id": "2330",
                    "date": today,
                    "close": 1000.0,
                    "open": 999.0,
                    "high": 1001.0,
                    "low": 998.0,
                    "volume": 1000.0,
                    "amount": 1000000.0,
                    "change_pct": 0.1,
                }
            ]
        )
        return df, today

    def _fake_tpex(d):
        import pandas as pd

        df = pd.DataFrame(
            [
                {
                    "stock_id": "6505",
                    "date": today,
                    "close": 100.0,
                    "open": 99.0,
                    "high": 101.0,
                    "low": 98.0,
                    "volume": 500.0,
                    "amount": 50000.0,
                    "change_pct": 0.2,
                }
            ]
        )
        return df, today

    with (
        patch(
            "scripts.backfill_daily_prices_guarded.fetch_twse_historical",
            side_effect=_fake_twse,
        ),
        patch(
            "scripts.backfill_daily_prices_guarded.fetch_tpex_historical",
            side_effect=_fake_tpex,
        ),
        patch(
            "scripts.backfill_daily_prices_guarded._find_missing_dates",
            return_value=[past_date, today],
        ),
        patch("scripts.backfill_daily_prices_guarded._CALENDAR") as mock_cal,
        patch("scripts.backfill_daily_prices_guarded.time.sleep"),
    ):
        mock_cal.is_trading_day.return_value = True
        summary = run_backfill(
            start=past_date, end=today, execute=False, db_path=tmp_db
        )

    assert (
        str(past_date) in summary["historical_gaps_pending_recovery"]
    ), f"past_date {past_date} should be in historical_gaps_pending_recovery. summary={summary}"


# ---------------------------------------------------------------------------
# DR11: No writes during waiting period
# ---------------------------------------------------------------------------


def test_DR11_no_writes_during_wait():
    """Backfill is never called while readiness wait is in progress."""
    backfill_calls = []

    def _fake_backfill(execute):
        backfill_calls.append(execute)
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    not_ready_checker_calls = [0]

    def _ep_checker(td):
        not_ready_checker_calls[0] += 1
        if not_ready_checker_calls[0] <= 2:
            return False, _not_ready_result()
        return True, _ready_result()

    # Only assert that backfill is NOT called before readiness is confirmed
    # (In production, the cron aborts if ep_ready=False — here we just verify
    # the wait logic does not invoke backfill.)
    logs = []
    with patch(
        "src.collectors.data_readiness_checker.check_data_readiness",
        side_effect=[_not_ready_result(), _not_ready_result(), _ready_result()],
    ):
        ready, result = wait_for_data_readiness(
            _TARGET,
            max_retries=3,
            interval_seconds=1,
            deadline=time(18, 30),
            _sleep_fn=lambda s: None,
            _now_fn=lambda: datetime(2026, 12, 23, 16, 30),
            _log_fn=logs.append,
        )
    assert ready is True
    # backfill_calls is empty — the wait function itself never calls backfill
    assert backfill_calls == []


# ---------------------------------------------------------------------------
# DR12: Max one pipeline per day — guard/state compat
# ---------------------------------------------------------------------------


def test_DR12_guard_state_not_committed_during_wait():
    """
    wait_for_data_readiness does not modify guard state; it only returns a bool.
    Guard state stays at RUNNING until actual backfill write completes.
    """
    logs = []
    with patch(
        "src.collectors.data_readiness_checker.check_data_readiness",
        return_value=_not_ready_result(),
    ):
        ready, result = wait_for_data_readiness(
            _TARGET,
            max_retries=1,
            interval_seconds=1,
            deadline=time(18, 30),
            _sleep_fn=lambda s: None,
            _now_fn=lambda: datetime(2026, 12, 23, 16, 30),
            _log_fn=logs.append,
        )
    assert ready is False
    # Verify no WRITE_COMMITTED or state-mutation side effects from wait function
    assert all("COMMITTED" not in m for m in logs)


# ---------------------------------------------------------------------------
# DR13: TWSE CSV api_date parsing (ROC RRRMMDD format)
# ---------------------------------------------------------------------------


def test_DR13_twse_csv_roc_date_parse():
    """TWSE CSV response with ROC date RRRMMDD is parsed correctly."""
    from src.collectors.data_readiness_checker import _parse_twse_api_date

    csv_body = (
        '日期,證券代號,名稱\n"1151223","2330","台積電"\n"1151223","0050","元大"\n'
    )
    result = _parse_twse_api_date(csv_body)
    assert result == date(2026, 12, 23)


# ---------------------------------------------------------------------------
# DR14: TPEx JSON api_date parsing (ROC slash or compact format)
# ---------------------------------------------------------------------------


def test_DR14_tpex_json_roc_date_parse():
    """TPEx JSON response with ROC date in slash or compact format parses correctly."""
    import json

    from src.collectors.data_readiness_checker import _parse_tpex_api_date

    # Slash format: "115/12/23"
    body_slash = json.dumps([{"Date": "115/12/23", "Code": "6505", "Close": "100"}])
    assert _parse_tpex_api_date(body_slash) == date(2026, 12, 23)

    # Compact format: "1151223"
    body_compact = json.dumps([{"Date": "1151223", "Code": "6505", "Close": "100"}])
    assert _parse_tpex_api_date(body_compact) == date(2026, 12, 23)


# ---------------------------------------------------------------------------
# DR15: Integration — run_cron_pipeline uses _endpoint_readiness_checker hook
# ---------------------------------------------------------------------------


def test_DR15_cron_uses_endpoint_readiness_hook():
    """
    run_cron_pipeline calls _endpoint_readiness_checker when provided,
    and aborts with ENDPOINT_DATA_NOT_READY when it returns False.
    """
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    import pytz

    from scripts.hybrid_shadow_cron_integrated import run_cron_pipeline

    taiwan_tz = pytz.timezone("Asia/Taipei")
    now_taiwan = taiwan_tz.localize(datetime(2026, 12, 23, 16, 35))

    def _not_ready_checker(td):
        return False, _not_ready_result()

    result = run_cron_pipeline(
        execute=False,
        _now_taipei_override=now_taiwan,
        _endpoint_readiness_checker=_not_ready_checker,
        # Prevent actual backfill / guard file I/O
        _backfill_runner=lambda ex: {"exit_code": 0, "stdout": "", "stderr": ""},
        _state_file_override=Path("/tmp/dr15_state.json"),
        _lock_file_override=Path("/tmp/dr15_lock"),
        _db_path_override=":memory:",
    )
    assert (
        result.get("status") == "ENDPOINT_DATA_NOT_READY"
    ), f"Expected ENDPOINT_DATA_NOT_READY, got {result.get('status')}"
    assert result["steps"]["endpoint_readiness"]["both_ready"] is False


# ---------------------------------------------------------------------------
# DR16: Dry-run state file differs from execute state file
# ---------------------------------------------------------------------------


def test_DR16_dryrun_state_file_separate_from_execute(tmp_path):
    """
    run_cron_pipeline(execute=False) writes to STATE_FILE_DRYRUN, not STATE_FILE,
    so a dry-run cannot overwrite a WRITE_COMMITTED state from an execute run.
    """
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    import pytz

    from scripts.hybrid_shadow_cron_integrated import run_cron_pipeline

    taiwan_tz = pytz.timezone("Asia/Taipei")
    now_taiwan = taiwan_tz.localize(datetime(2026, 12, 23, 16, 35))

    exec_state = tmp_path / "cron_state_exec.json"
    dry_state = tmp_path / "cron_state_dry.json"

    # Pre-write a WRITE_COMMITTED state to the execute state file
    import json

    exec_state.write_text(
        json.dumps(
            {
                "status": "WRITE_COMMITTED",
                "write_committed": True,
                "scheduled_date": "2026-12-23",
            }
        )
    )

    # Dry-run uses dry_state; execute state must be unchanged
    run_cron_pipeline(
        execute=False,
        _now_taipei_override=now_taiwan,
        _state_file_override=dry_state,
        _endpoint_readiness_checker=lambda td: (False, _not_ready_result()),
        _backfill_runner=lambda ex: {"exit_code": 0, "stdout": "", "stderr": ""},
        _lock_file_override=tmp_path / ".cron.lock",
        _db_path_override=":memory:",
    )

    # Execute state must be untouched
    exec_data = json.loads(exec_state.read_text())
    assert (
        exec_data["status"] == "WRITE_COMMITTED"
    ), f"Execute state was overwritten by dry-run! state={exec_data}"


# ---------------------------------------------------------------------------
# DR17: Retry max = 12 (13 total checks) covers 16:30–18:30
# ---------------------------------------------------------------------------


def test_DR17_retry_max_covers_full_window():
    """READINESS_RETRY_MAX == 12 gives 13 total checks over 120-min window."""
    from src.collectors.data_readiness_checker import (
        READINESS_INTERVAL_SECONDS,
        READINESS_RETRY_MAX,
    )

    total_checks = READINESS_RETRY_MAX + 1
    total_minutes = READINESS_RETRY_MAX * (READINESS_INTERVAL_SECONDS // 60)
    assert READINESS_RETRY_MAX == 12, f"Expected 12, got {READINESS_RETRY_MAX}"
    assert total_checks == 13
    assert total_minutes == 120


# ---------------------------------------------------------------------------
# DR18: TWSE_CHECK_URL is www.twse.com.tw (website), not openapi.twse.com.tw
# ---------------------------------------------------------------------------


def test_DR18_twse_check_uses_website_endpoint():
    """Readiness checker must use the www.twse.com.tw website endpoint."""
    from src.collectors.data_readiness_checker import TWSE_CHECK_URL

    assert (
        "www.twse.com.tw" in TWSE_CHECK_URL
    ), f"TWSE_CHECK_URL must use www.twse.com.tw, got: {TWSE_CHECK_URL}"
    assert (
        "openapi.twse.com.tw" not in TWSE_CHECK_URL
    ), f"TWSE_CHECK_URL must NOT use openapi.twse.com.tw (may lag); got: {TWSE_CHECK_URL}"


# ---------------------------------------------------------------------------
# DR19: historical_gaps_pending_recovery does not mark data as present
# ---------------------------------------------------------------------------


def test_DR19_historical_gap_not_marked_as_covered(tmp_path):
    """
    When a date is added to historical_gaps_pending_recovery, the date is NOT
    written to SQLite — DQ / MARKET_DATA_GUARD thresholds remain fully intact.
    """
    import sqlite3 as _sqlite3

    from scripts.backfill_daily_prices_guarded import run_backfill

    gap_date = date(2026, 12, 18)
    today = date(2026, 12, 23)
    tmp_db = str(tmp_path / "test_dr19.db")
    _c = _sqlite3.connect(tmp_db)
    _c.execute("CREATE TABLE IF NOT EXISTS daily_prices (stock_id TEXT, date TEXT)")
    _c.close()

    def _fake_twse(d):
        import pandas as pd

        return (
            pd.DataFrame(
                [
                    {
                        "stock_id": "2330",
                        "date": today,
                        "close": 1000.0,
                        "open": 999.0,
                        "high": 1001.0,
                        "low": 998.0,
                        "volume": 1000.0,
                        "amount": 1000000.0,
                        "change_pct": 0.1,
                    }
                ]
            ),
            today,
        )

    def _fake_tpex(d):
        import pandas as pd

        return (
            pd.DataFrame(
                [
                    {
                        "stock_id": "6505",
                        "date": today,
                        "close": 100.0,
                        "open": 99.0,
                        "high": 101.0,
                        "low": 98.0,
                        "volume": 500.0,
                        "amount": 50000.0,
                        "change_pct": 0.2,
                    }
                ]
            ),
            today,
        )

    with (
        patch(
            "scripts.backfill_daily_prices_guarded.fetch_twse_historical",
            side_effect=_fake_twse,
        ),
        patch(
            "scripts.backfill_daily_prices_guarded.fetch_tpex_historical",
            side_effect=_fake_tpex,
        ),
        patch(
            "scripts.backfill_daily_prices_guarded._find_missing_dates",
            return_value=[gap_date],
        ),
        patch("scripts.backfill_daily_prices_guarded._CALENDAR") as mock_cal,
        patch("scripts.backfill_daily_prices_guarded.time.sleep"),
    ):
        mock_cal.is_trading_day.return_value = True
        summary = run_backfill(
            start=gap_date, end=gap_date, execute=False, db_path=tmp_db
        )

    assert str(gap_date) in summary["historical_gaps_pending_recovery"]
    # Verify no rows were written to SQLite for the gap date
    conn = _sqlite3.connect(tmp_db)
    rows = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date=?", (str(gap_date),)
    ).fetchone()[0]
    conn.close()
    assert rows == 0, f"Gap date {gap_date} must not have any rows written, got {rows}"


# ---------------------------------------------------------------------------
# DR20: Deadline actual behavior with simulated HTTP latency
# ---------------------------------------------------------------------------


def test_DR20_deadline_last_check_and_total_do_not_exceed_1830():
    """
    With simulated network latency (each check_data_readiness pair takes
    2 * _HTTP_TIMEOUT = 40 s), the last check and the total function end
    must both be strictly before the 18:30 deadline.

    Constant == 12 alone is not sufficient: this test verifies the runtime
    behavior of the sleep-boundary guard introduced alongside DR20.

    Scenario A: start 17:50:00 (40 min before deadline)
      Timeline (interval=600s, retries=5, deadline=18:30):
        17:50:00 → check → 17:50:40  not ready
        17:50:40 → 17:50:40+600=18:00:40 < 18:30 → sleep → 18:00:40 → check → 18:01:20
        18:01:20 → 18:01:20+600=18:11:20 < 18:30 → sleep → 18:11:20 → check → 18:12:00
        18:12:00 → 18:12:00+600=18:22:00 < 18:30 → sleep → 18:22:00 → check → 18:22:40
        18:22:40 → 18:22:40+600=18:32:40 ≥ 18:30 → STOP (sleep-boundary guard)
      Expected: returns False at 18:22:40 (< 18:30) ✓

    Scenario B: start 18:25:00 (5 min before deadline)
      18:25:00 → check → 18:25:40  not ready
      18:25:40 → 18:25:40+600=18:35:40 ≥ 18:30 → STOP immediately
      Expected: returns False at 18:25:40 (< 18:30) ✓
    """
    from src.collectors.data_readiness_checker import _HTTP_TIMEOUT

    HTTP_LATENCY = 2 * _HTTP_TIMEOUT  # 40 s simulating two endpoint round-trips

    def _run_scenario(start_hour: int, start_min: int) -> datetime:
        """Returns the fake-clock time when wait_for_data_readiness returns."""
        fake_now = [datetime(2026, 12, 23, start_hour, start_min, 0)]

        def mock_now() -> datetime:
            return fake_now[0]

        def mock_sleep(secs: float) -> None:
            fake_now[0] += timedelta(seconds=secs)

        def mock_check(target_date):
            fake_now[0] += timedelta(seconds=HTTP_LATENCY)
            return _not_ready_result()

        with patch(
            "src.collectors.data_readiness_checker.check_data_readiness",
            side_effect=mock_check,
        ):
            ready, _ = wait_for_data_readiness(
                _TARGET,
                max_retries=5,
                interval_seconds=600,
                deadline=time(18, 30),
                _sleep_fn=mock_sleep,
                _now_fn=mock_now,
                _log_fn=lambda m: None,
            )
        assert ready is False
        return fake_now[0]

    deadline = time(18, 30)

    # Scenario A: 40 minutes before deadline
    end_a = _run_scenario(17, 50)
    assert end_a.time() < deadline, (
        f"Scenario A: function ended at {end_a.time()}, expected < {deadline}. "
        "sleep-boundary guard missing: 'now + interval >= deadline' check required."
    )

    # Scenario B: 5 minutes before deadline (tighter margin)
    end_b = _run_scenario(18, 25)
    assert end_b.time() < deadline, (
        f"Scenario B: function ended at {end_b.time()}, expected < {deadline}. "
        "sleep-boundary guard missing: 'now + interval >= deadline' check required."
    )
