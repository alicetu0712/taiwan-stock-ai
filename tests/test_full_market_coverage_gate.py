"""
Tests for the dynamic coverage gate (Section 4, AUTH-78C11-C-FINAL).

All tests use in-memory SQLite to avoid production DB dependencies.
"""

import sqlite3
from datetime import date

import pytest

from src.research.full_market_freshness_gate import (
    MIN_COVERED_STOCKS,
    CoverageGateConfig,
    FreshnessStatus,
    FullCoverageReport,
    check_market_coverage,
    check_market_freshness,
)

TRADE_DATE = date(2026, 12, 3)
PREV_DATE = date(2026, 12, 2)
OLD_DATE = date(2026, 11, 20)


def _make_test_db() -> sqlite3.Connection:
    """In-memory SQLite with minimal schema."""
    conn = sqlite3.connect(":memory:")
    conn.execute("""
        CREATE TABLE stocks (
            stock_id TEXT PRIMARY KEY,
            name TEXT,
            market TEXT,
            is_excluded INTEGER DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE daily_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT,
            date TEXT,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            amount REAL
        )
    """)
    conn.commit()
    return conn


def _add_stock(conn, stock_id, name="TestStock", market="TWSE"):
    conn.execute(
        "INSERT OR IGNORE INTO stocks (stock_id, name, market) VALUES (?, ?, ?)",
        (stock_id, name, market),
    )


def _add_price(conn, stock_id, d, open_=100.0, close=100.0, high=101.0, low=99.0):
    conn.execute(
        "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume, amount) "
        "VALUES (?, ?, ?, ?, ?, ?, 1000, 100000)",
        (stock_id, str(d), open_, high, low, close),
    )


def _populate_full_market(conn, trade_date, n_twse=800, n_tpex=900, include_ref=True):
    """Populate a full-market scenario with benchmark + TWSE + TPEx stocks."""
    _add_stock(conn, "0050", "元大台灣50", "TWSE")
    _add_price(conn, "0050", trade_date)

    for i in range(n_twse):
        sid = f"{2000 + i:04d}"
        _add_stock(conn, sid)
        _add_price(conn, sid, trade_date)

    # TPEx stocks (not in stocks table)
    for i in range(n_tpex):
        sid = f"{6000 + i:04d}"
        _add_price(conn, sid, trade_date)

    if include_ref:
        _populate_reference_window(conn, trade_date, n_twse, n_tpex)

    conn.commit()


def _populate_reference_window(conn, trade_date, n_twse, n_tpex):
    """Add reference data for 5 prior dates so the TPEx denominator is established."""
    from datetime import timedelta

    for offset in range(1, 6):
        ref_date = trade_date - timedelta(days=offset + 1)
        _add_price(conn, "0050", ref_date)
        for i in range(n_twse):
            _add_price(conn, f"{2000 + i:04d}", ref_date)
        for i in range(n_tpex):
            _add_price(conn, f"{6000 + i:04d}", ref_date)


# ── Tests ─────────────────────────────────────────────────────────────────────


def test_full_market_fresh():
    conn = _make_test_db()
    _populate_full_market(conn, TRADE_DATE, n_twse=800, n_tpex=900)
    rpt = check_market_coverage(conn, TRADE_DATE, is_trading_day=True)
    assert rpt.status == FreshnessStatus.FULL_MARKET_FRESH
    assert not rpt.is_blocked
    assert rpt.observed_count == 1700
    assert rpt.coverage_ratio >= 0.95


def test_partial_market_twse_only():
    """TWSE-only (~723 stocks) gives ~45% coverage — below 95% threshold."""
    conn = _make_test_db()
    _add_stock(conn, "0050", "元大台灣50", "TWSE")
    _add_price(conn, "0050", TRADE_DATE)

    for i in range(723):
        sid = f"{2000 + i:04d}"
        _add_stock(conn, sid)
        _add_price(conn, sid, TRADE_DATE)

    # Provide reference window so TPEx ref is established
    _populate_reference_window(conn, TRADE_DATE, n_twse=723, n_tpex=872)
    conn.commit()

    rpt = check_market_coverage(conn, TRADE_DATE, is_trading_day=True)
    assert rpt.status == FreshnessStatus.PARTIAL_MARKET_UPDATE
    assert rpt.is_blocked
    assert rpt.tpex_observed == 0
    assert rpt.coverage_ratio < 0.95


def test_benchmark_missing():
    conn = _make_test_db()
    for i in range(1000):
        sid = f"{2000 + i:04d}"
        _add_stock(conn, sid)
        _add_price(conn, sid, TRADE_DATE)
    conn.commit()
    rpt = check_market_coverage(conn, TRADE_DATE, is_trading_day=True)
    assert rpt.status == FreshnessStatus.UNKNOWN
    assert not rpt.benchmark_present


def test_stale_data():
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", OLD_DATE)
    conn.commit()
    # is_trading_day not passed → STALE (not MARKET_CLOSED)
    rpt = check_market_coverage(conn, TRADE_DATE)
    assert rpt.status == FreshnessStatus.STALE


def test_provider_not_ready():
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", PREV_DATE)
    conn.commit()
    rpt = check_market_coverage(conn, TRADE_DATE, is_trading_day=True)
    assert rpt.status == FreshnessStatus.PROVIDER_NOT_READY


def test_market_closed_explicit():
    conn = _make_test_db()
    _populate_full_market(conn, TRADE_DATE)
    rpt = check_market_coverage(conn, TRADE_DATE, is_trading_day=False)
    assert rpt.status == FreshnessStatus.MARKET_CLOSED
    assert not rpt.is_blocked


def test_duplicate_detection():
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", TRADE_DATE)
    _add_stock(conn, "2330")
    _add_price(conn, "2330", TRADE_DATE)
    # Insert a duplicate for 2330
    conn.execute(
        "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume, amount) "
        "VALUES ('2330', ?, 100, 101, 99, 100, 1000, 100000)",
        (str(TRADE_DATE),),
    )
    conn.commit()
    rpt = check_market_coverage(conn, TRADE_DATE)
    assert rpt.duplicate_count >= 1


def test_invalid_ohlcv():
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", TRADE_DATE)
    _add_stock(conn, "2330")
    conn.execute(
        "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume, amount) "
        "VALUES ('2330', ?, NULL, 101, 99, NULL, 1000, 100000)",
        (str(TRADE_DATE),),
    )
    conn.commit()
    rpt = check_market_coverage(conn, TRADE_DATE)
    assert rpt.invalid_ohlcv_count >= 1


def test_missing_known_stock():
    """A TWSE stock in stocks table that has no price for trade_date appears in missing_known."""
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", TRADE_DATE)
    _add_stock(conn, "2330")  # in stocks table but no price on TRADE_DATE
    conn.commit()
    rpt = check_market_coverage(conn, TRADE_DATE)
    assert "2330" in rpt.missing_known


def test_threshold_boundary_at_exactly_95pct():
    """Coverage at exactly 95% of reference → FULL_MARKET_FRESH (>= threshold).

    Uses floor-based reference: stocks table entries have no prices (so TWSE ref = floor),
    no prior-window TPEx data (so TPEx ref = floor).
    Total reference = twse_floor + tpex_floor = 500 + 800 = 1300.
    95% of 1300 = 1235. We add 1235 non-stocks-table (TPEx-side) prices for today.
    """
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", TRADE_DATE)

    # stocks table has entries, but NO daily_prices for them → TWSE ref falls to floor 500
    for i in range(50):
        _add_stock(conn, f"{2000 + i:04d}")  # no price added

    config = CoverageGateConfig(
        overall_threshold=0.95,
        twse_ref_floor=500,
        tpex_ref_floor=800,
    )
    # reference = max(0, 500) + max(0, 800) = 1300; 95% = 1235
    # Add exactly 1235 stocks NOT in stocks table (counted as TPEx/other)
    for i in range(1235):
        conn.execute(
            "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume, amount) "
            "VALUES (?, ?, 10, 11, 9, 10, 100, 1000)",
            (f"{6000 + i:04d}", str(TRADE_DATE)),
        )
    conn.commit()

    rpt = check_market_coverage(conn, TRADE_DATE, config=config)
    assert rpt.status == FreshnessStatus.FULL_MARKET_FRESH, f"expected FRESH, got {rpt.status}: {rpt.detail}"
    assert rpt.coverage_ratio >= 0.95


def test_threshold_boundary_one_below_95pct():
    """Coverage at exactly 95% - 1 → PARTIAL_MARKET_UPDATE."""
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", TRADE_DATE)

    for i in range(50):
        _add_stock(conn, f"{2000 + i:04d}")  # no price added

    config = CoverageGateConfig(
        overall_threshold=0.95,
        twse_ref_floor=500,
        tpex_ref_floor=800,
    )
    # reference = 1300, 95% threshold = 1235. Add 1234 → one below.
    for i in range(1234):
        conn.execute(
            "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume, amount) "
            "VALUES (?, ?, 10, 11, 9, 10, 100, 1000)",
            (f"{6000 + i:04d}", str(TRADE_DATE)),
        )
    conn.commit()

    rpt = check_market_coverage(conn, TRADE_DATE, config=config)
    assert rpt.status == FreshnessStatus.PARTIAL_MARKET_UPDATE
    assert rpt.coverage_ratio < 0.95


def test_benchmark_date_mismatch_stale():
    """0050 date < trade_date with is_trading_day unset → STALE."""
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", OLD_DATE)
    conn.commit()
    rpt = check_market_coverage(conn, TRADE_DATE)
    # is_trading_day not passed → not explicitly True → STALE (not PROVIDER_NOT_READY)
    assert rpt.status == FreshnessStatus.STALE
    assert rpt.benchmark_date == OLD_DATE
    assert not rpt.benchmark_date_matches


def test_no_reference_data_uses_floor():
    """Empty DB (no prior dates) falls back to floor values for reference."""
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", TRADE_DATE)
    # Only a few stocks today, no reference window data
    for i in range(5):
        sid = f"{2000 + i:04d}"
        _add_stock(conn, sid)
        _add_price(conn, sid, TRADE_DATE)
    conn.commit()

    config = CoverageGateConfig(twse_ref_floor=500, tpex_ref_floor=800)
    rpt = check_market_coverage(conn, TRADE_DATE, config=config)
    # reference_count should be at least floor values (500 + 800 = 1300)
    assert rpt.reference_count >= 1300
    # 5 stocks out of 1300 → PARTIAL
    assert rpt.status == FreshnessStatus.PARTIAL_MARKET_UPDATE


def test_warrant_exclusion():
    """5-digit stock_ids (warrants) in daily_prices are NOT counted as TWSE stocks."""
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", TRADE_DATE)
    # Add a 5-digit warrant-style stock to daily_prices (not in stocks table)
    conn.execute(
        "INSERT INTO daily_prices (stock_id, date, open, high, low, close) "
        "VALUES ('28035', ?, 10, 11, 9, 10)",
        (str(TRADE_DATE),),
    )
    # Add a normal 4-digit TWSE stock
    _add_stock(conn, "2330")
    _add_price(conn, "2330", TRADE_DATE)
    conn.commit()

    rpt = check_market_coverage(conn, TRADE_DATE)
    # 2330 is in stocks table → counted as TWSE
    assert rpt.twse_observed == 1
    # 28035 is NOT in stocks table → counted as TPEx (not TWSE)
    # Total observed = 1 (TWSE) + 1 (TPEx/unknown)
    assert rpt.observed_count == 2


def test_is_blocked_property():
    conn = _make_test_db()
    _populate_full_market(conn, TRADE_DATE, n_twse=800, n_tpex=900)
    rpt_fresh = check_market_coverage(conn, TRADE_DATE, is_trading_day=True)
    assert not rpt_fresh.is_blocked

    conn2 = _make_test_db()
    _add_stock(conn2, "0050")
    _add_price(conn2, "0050", PREV_DATE)
    conn2.commit()
    rpt_stale = check_market_coverage(conn2, TRADE_DATE, is_trading_day=True)
    assert rpt_stale.is_blocked


# ── Backward compat: check_market_freshness still works ───────────────────────


def test_check_market_freshness_backward_compat_fresh():
    conn = _make_test_db()
    _populate_full_market(conn, TRADE_DATE, n_twse=800, n_tpex=900)
    rpt = check_market_freshness(conn, TRADE_DATE, is_trading_day=True)
    assert rpt.status == FreshnessStatus.FULL_MARKET_FRESH
    assert not rpt.is_blocked
    assert rpt.non_benchmark_count > 0


def test_check_market_freshness_backward_compat_stale():
    conn = _make_test_db()
    _add_stock(conn, "0050")
    _add_price(conn, "0050", OLD_DATE)
    conn.commit()
    rpt = check_market_freshness(conn, TRADE_DATE)
    assert rpt.status == FreshnessStatus.STALE


def test_min_covered_stocks_constant_updated():
    """MIN_COVERED_STOCKS = 1,516 = ceil(1595×0.95), the true 95% secondary safety floor."""
    assert MIN_COVERED_STOCKS == 1_516
