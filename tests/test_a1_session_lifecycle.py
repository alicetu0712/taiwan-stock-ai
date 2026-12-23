"""
A1 Session Lifecycle Tests — SL01-SL08

Verifies that run_pipeline() closes the Neon session BEFORE the external price
fetch and reopens a fresh session AFTER, preventing idle-connection timeouts.

Root cause context: Dec 21 session held open for 2h46m of Yahoo fallback, then
Neon server closed the idle connection, causing Step 1b/chip_persist/9i to fail.

Patches:
  src.database.connect_db        — returns mock engine
  src.database.get_session       — tracks orig (1st call) vs. new (2nd call)
  src.collectors.price_collector.fetch_all_prices   — fast stub returning test df
  src.collectors.price_collector.fetch_market_summary — returns dict
  src.validators.data_validator.DataValidator        — fails fast to abort early
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
from freezegun import freeze_time

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

# Fixed known Taiwan trading day with SQLite data.  freeze_time ensures
# date.today() == _FIXED_TRADE_DATE inside tests, so is_backfill stays False.
_FIXED_TRADE_DATE = date(2026, 12, 22)

_MARKET_SUMMARY = {
    "index_close": None,
    "index_change_pct": None,
    "total_volume": None,
    "up_count": None,
    "down_count": None,
}


def _dummy_df(trade_date: date = date(2026, 12, 22)) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "stock_id": ["2330", "0050"],
            "date": [trade_date] * 2,
            "close": [1000.0, 200.0],
            "open": [990.0, 198.0],
            "high": [1005.0, 202.0],
            "low": [985.0, 197.0],
            "volume": [5000.0, 3000.0],
            "amount": [5_000_000.0, 600_000.0],
            "change_pct": [1.0, 0.5],
        }
    )


def _make_session(name: str, log: list[str]) -> MagicMock:
    s = MagicMock(name=name)
    s.close.side_effect = lambda: log.append(f"{name}.close")
    s.query.return_value.filter.return_value.all.return_value = []
    s.query.return_value.filter_by.return_value.first.return_value = None
    return s


@freeze_time("2026-12-22")
def _run_live_pipeline_to_fetch(trade_date: date = _FIXED_TRADE_DATE):
    """
    Call run_pipeline in live (non-dry-run) mode; abort after the price-validation
    step (DataValidator returns failure) so we don't execute the full pipeline.

    Time is frozen to _FIXED_TRADE_DATE so date.today() == trade_date, keeping
    is_backfill=False on any calendar day (weekday, weekend, or holiday).
    force=True additionally bypasses the DATA_READY (pre-15:30 CST) guard.

    Returns the call_log that records session lifecycle events.
    """
    import main as m

    log: list[str] = []
    orig_session = _make_session("orig", log)
    new_session = _make_session("new", log)
    call_n = [0]

    def _get_session(eng=None):
        call_n[0] += 1
        n = call_n[0]
        log.append(f"get_session({n})")
        return orig_session if n == 1 else new_session

    def _fetch_all_prices(td):
        log.append("fetch_all_prices")
        return _dummy_df(td), td

    with (
        patch("src.database.connect_db", return_value=MagicMock()),
        patch("src.database.get_session", side_effect=_get_session),
        patch(
            "src.collectors.price_collector.fetch_all_prices",
            side_effect=_fetch_all_prices,
        ),
        patch(
            "src.collectors.price_collector.fetch_market_summary",
            return_value=_MARKET_SUMMARY,
        ),
        patch("src.validators.data_validator.DataValidator") as MockDV,
    ):
        MockDV.return_value.validate_price_data.return_value = (False, "abort_in_test")
        m.run_pipeline(trade_date=trade_date, dry_run=False, force=True)

    return log, orig_session, new_session


# ---------------------------------------------------------------------------
# SL01  orig session closed BEFORE fetch_all_prices
# ---------------------------------------------------------------------------


def test_SL01_orig_close_before_fetch():
    """session.close() must precede fetch_all_prices in the call log."""
    log, _, _ = _run_live_pipeline_to_fetch()
    assert "orig.close" in log, "orig_session.close() was never called"
    assert "fetch_all_prices" in log
    assert log.index("orig.close") < log.index(
        "fetch_all_prices"
    ), f"close must precede fetch. log={log}"


# ---------------------------------------------------------------------------
# SL02  new session opened AFTER fetch_all_prices
# ---------------------------------------------------------------------------


def test_SL02_new_session_after_fetch():
    """get_session(engine) second call must follow fetch_all_prices."""
    log, _, _ = _run_live_pipeline_to_fetch()
    assert "get_session(2)" in log, "New session was never opened"
    assert "fetch_all_prices" in log
    assert log.index("fetch_all_prices") < log.index(
        "get_session(2)"
    ), f"fetch must precede new session open. log={log}"


# ---------------------------------------------------------------------------
# SL03  orig session closed exactly once before fetch
# ---------------------------------------------------------------------------


def test_SL03_orig_close_exactly_once():
    """orig_session.close() should fire exactly once (before fetch)."""
    log, _, _ = _run_live_pipeline_to_fetch()
    closes_before_fetch = [
        e for e in log[: log.index("fetch_all_prices")] if e == "orig.close"
    ]
    assert (
        len(closes_before_fetch) == 1
    ), f"Expected exactly 1 orig.close before fetch, got {closes_before_fetch}. log={log}"


# ---------------------------------------------------------------------------
# SL04  full sequence: get_session(1) → orig.close → fetch → get_session(2)
# ---------------------------------------------------------------------------


def test_SL04_full_sequence():
    """
    The expected lifecycle events must appear in order:
    get_session(1) → orig.close → fetch_all_prices → get_session(2)
    """
    log, _, _ = _run_live_pipeline_to_fetch()
    expected = ["get_session(1)", "orig.close", "fetch_all_prices", "get_session(2)"]
    for ev in expected:
        assert ev in log, f"Expected '{ev}' in log. log={log}"
    indices = [log.index(ev) for ev in expected]
    assert indices == sorted(indices), f"Events not in expected order. log={log}"


# ---------------------------------------------------------------------------
# SL05  backfill path does NOT close session before reading DailyPrice
# ---------------------------------------------------------------------------


def test_SL05_backfill_no_early_close():
    """
    In backfill mode (is_backfill=True), the session must NOT be closed early.
    The pipeline reads DailyPrice from DB using the original session.
    A past date (2026-01-01) triggers backfill mode.
    """
    import main as m

    log: list[str] = []
    orig_session = _make_session("orig", log)

    def _get_session(eng=None):
        log.append("get_session(1)")
        return orig_session

    def _query(*args, **kwargs):
        log.append("session.query")
        # Return empty → pipeline returns None early (no price data for 2026-01-01)
        q = MagicMock()
        q.filter.return_value.all.return_value = []
        return q

    orig_session.query.side_effect = _query

    with (
        patch("src.database.connect_db", return_value=MagicMock()),
        patch("src.database.get_session", side_effect=_get_session),
        patch(
            "src.collectors.price_collector.fetch_all_prices",
            side_effect=AssertionError("must not call fetch in backfill mode"),
        ),
    ):
        m.run_pipeline(trade_date=date(2026, 1, 1), dry_run=False)

    if "orig.close" in log and "session.query" in log:
        assert log.index("session.query") < log.index("orig.close"), (
            "In backfill mode, session must stay open during DailyPrice query. "
            f"log={log}"
        )


# ---------------------------------------------------------------------------
# SL06  dry_run path does NOT call fetch_all_prices
# ---------------------------------------------------------------------------


def test_SL06_dry_run_no_fetch():
    """dry_run=True skips external price fetch entirely."""
    import main as m

    fetch_calls: list[str] = []

    def _fake_fetch(*a, **kw):
        fetch_calls.append("called")
        return _dummy_df(), date(2026, 12, 22)

    with (
        patch("src.database.connect_db", return_value=MagicMock()),
        patch("src.database.get_session", return_value=MagicMock()),
        patch(
            "src.collectors.price_collector.fetch_all_prices",
            side_effect=_fake_fetch,
        ),
        patch("src.validators.data_validator.DataValidator") as MockDV,
        patch("main._sample_price_data") as MockSample,
    ):
        MockSample.return_value = (_dummy_df(), {})
        MockDV.return_value.validate_price_data.return_value = (False, "abort")
        m.run_pipeline(trade_date=date(2026, 12, 22), dry_run=True)

    assert (
        not fetch_calls
    ), f"fetch_all_prices must not be called in dry_run mode. calls={fetch_calls}"


# ---------------------------------------------------------------------------
# SL07  exception during fetch → session=None guard prevents crash
# ---------------------------------------------------------------------------


@freeze_time("2026-12-22")
def test_SL07_exception_during_fetch_no_crash():
    """
    If fetch_all_prices raises, session may remain None.
    The except block must guard session.close() to prevent AttributeError.
    force=True + frozen time keeps is_backfill=False on any calendar day.
    """
    import main as m

    log: list[str] = []
    orig_session = _make_session("orig", log)
    call_n = [0]

    def _get_session(eng=None):
        call_n[0] += 1
        log.append(f"get_session({call_n[0]})")
        if call_n[0] == 1:
            return orig_session
        raise RuntimeError("Neon unreachable after fetch")

    def _fetch_raises(td):
        log.append("fetch_raises")
        raise RuntimeError("Yahoo API unavailable")

    with (
        patch("src.database.connect_db", return_value=MagicMock()),
        patch("src.database.get_session", side_effect=_get_session),
        patch(
            "src.collectors.price_collector.fetch_all_prices",
            side_effect=_fetch_raises,
        ),
        patch(
            "src.collectors.price_collector.fetch_market_summary",
            return_value=_MARKET_SUMMARY,
        ),
    ):
        result = m.run_pipeline(trade_date=_FIXED_TRADE_DATE, dry_run=False, force=True)

    assert result is None, "Pipeline must return None on exception"
    assert (
        "orig.close" in log
    ), "orig_session must have been closed before the fetch attempt"


# ---------------------------------------------------------------------------
# SL08  new session is live after fetch (no DetachedInstanceError risk)
# ---------------------------------------------------------------------------


@freeze_time("2026-12-22")
def test_SL08_new_session_receives_save_call():
    """
    _save_execution_log must use the new session (not the closed orig session).
    Verified by checking that new_session.add() is called, orig_session.add() is not.
    force=True + frozen time keeps is_backfill=False on any calendar day.
    """
    import main as m

    log: list[str] = []
    orig_session = _make_session("orig", log)
    new_session = _make_session("new", log)

    orig_session.add.side_effect = lambda obj: log.append("orig.add")
    new_session.add.side_effect = lambda obj: log.append("new.add")

    call_n = [0]

    def _get_session(eng=None):
        call_n[0] += 1
        log.append(f"get_session({call_n[0]})")
        return orig_session if call_n[0] == 1 else new_session

    def _fetch(td):
        log.append("fetch")
        return _dummy_df(td), td

    with (
        patch("src.database.connect_db", return_value=MagicMock()),
        patch("src.database.get_session", side_effect=_get_session),
        patch(
            "src.collectors.price_collector.fetch_all_prices",
            side_effect=_fetch,
        ),
        patch(
            "src.collectors.price_collector.fetch_market_summary",
            return_value=_MARKET_SUMMARY,
        ),
        patch("src.validators.data_validator.DataValidator") as MockDV,
    ):
        MockDV.return_value.validate_price_data.return_value = (False, "abort_test")
        m.run_pipeline(trade_date=_FIXED_TRADE_DATE, dry_run=False, force=True)

    # _save_execution_log writes to the new session
    assert "new.add" in log, f"new_session.add must be called. log={log}"
    # orig_session must not receive DB calls after it was closed
    if "orig.close" in log and "orig.add" in log:
        assert log.index("orig.add") < log.index(
            "orig.close"
        ), "orig_session.add must not be called after close. log={log}"
