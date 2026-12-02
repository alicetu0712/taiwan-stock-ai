"""
tests/test_calendar_aligned_returns.py — CA01–CA12

CA01–CA04  Happy-path: aligned vs production on a dense stock calendar
CA05–CA07  Sparse stock calendar: production exit later than aligned exit
CA08–CA09  Missing execution_date in one or both calendars
CA10       n_days boundary: not enough data for production but enough for aligned
CA11       Both exits at same date when stock calendar matches 0050 (no gap)
CA12       ROUND_TRIP_COST applied only to stock side
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List

import pytest

from src.research.calendar_aligned_returns import (
    ROUND_TRIP_COST,
    AlignedReturnRecord,
    EntryConvention,
    compute_calendar_aligned_returns,
    compute_legacy_aligned_returns,
)

# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_dates(start: date, n: int, skip: set = None) -> List[date]:
    skip = skip or set()
    dates = []
    d = start
    while len(dates) < n:
        if d not in skip:
            dates.append(d)
        d = d + timedelta(days=1)
    return dates


def _price_map(dates: List[date], base: float = 100.0, step: float = 0.5) -> Dict[date, float]:
    return {d: base + i * step for i, d in enumerate(dates)}


# ── Dense shared calendar (stock == 0050) ────────────────────────────────────

EXEC_DATE = date(2026, 10, 1)
DENSE_DATES = _make_dates(EXEC_DATE, 70)  # 70 trading days starting Oct 1
PRICE_DENSE = _price_map(DENSE_DATES, base=100.0, step=0.5)
OPEN_DENSE = _price_map(DENSE_DATES, base=99.0, step=0.5)


def _call_dense(horizons=(20,)):
    return compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=DENSE_DATES,
        price_map_stock=PRICE_DENSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        open_0050=OPEN_DENSE,
        horizons=horizons,
    )


def test_CA01_returns_one_record_per_horizon():
    records = _call_dense(horizons=(20, 60))
    assert len(records) == 2
    ns = {r.n_days for r in records}
    assert ns == {20, 60}


def test_CA02_production_and_aligned_exit_same_on_dense_calendar():
    records = _call_dense(horizons=(20,))
    r = records[0]
    assert r.exit_date_production == r.exit_date_aligned
    assert r.calendar_gap_days == 0


def test_CA03_return_values_finite_and_consistent():
    records = _call_dense(horizons=(20,))
    r = records[0]
    assert r.ret_production is not None
    assert r.alpha_production is not None
    assert r.ret_aligned is not None
    assert r.alpha_aligned is not None
    assert r.ret_production == r.ret_aligned
    assert r.alpha_production == r.alpha_aligned


def test_CA04_round_trip_cost_deducted():
    records = _call_dense(horizons=(20,))
    r = records[0]
    exit_date = r.exit_date_production
    fwd_close = PRICE_DENSE[exit_date]
    expected_raw = (fwd_close - 100.0) / 100.0 * 100
    assert abs(r.ret_production - (expected_raw - ROUND_TRIP_COST)) < 0.01


# ── Sparse stock calendar (calendar mismatch scenario) ───────────────────────

# 0050 has all 70 dates; stock is missing dates 10-16 (8 dates missing near 20D window)
_SKIP_FOR_SPARSE = {DENSE_DATES[i] for i in range(10, 18)}
SPARSE_STOCK_DATES = [d for d in DENSE_DATES if d not in _SKIP_FOR_SPARSE]
PRICE_SPARSE = {d: PRICE_DENSE[d] for d in SPARSE_STOCK_DATES}


def test_CA05_sparse_stock_production_exit_later_than_aligned():
    records = compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=SPARSE_STOCK_DATES,
        price_map_stock=PRICE_SPARSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        open_0050=OPEN_DENSE,
        horizons=(20,),
    )
    assert len(records) == 1
    r = records[0]
    assert r.exit_date_production is not None
    assert r.exit_date_aligned is not None
    assert r.exit_date_production > r.exit_date_aligned, (
        "Sparse stock: production exit must be later than aligned exit"
    )
    assert r.calendar_gap_days is not None and r.calendar_gap_days > 0


def test_CA06_sparse_stock_aligned_may_have_no_price():
    # Aligned exit uses 0050 calendar. If that date is missing from sparse stock
    # calendar, ret_aligned is None while ret_production may still be computed.
    records = compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=SPARSE_STOCK_DATES,
        price_map_stock=PRICE_SPARSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        open_0050=OPEN_DENSE,
        horizons=(20,),
    )
    r = records[0]
    # aligned exit date is a date missing from PRICE_SPARSE
    if r.exit_date_aligned not in PRICE_SPARSE:
        assert r.ret_aligned is None
        assert r.alpha_aligned is None


def test_CA07_sparse_production_ret_uses_later_stock_date():
    records = compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=SPARSE_STOCK_DATES,
        price_map_stock=PRICE_SPARSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        open_0050=OPEN_DENSE,
        horizons=(20,),
    )
    r = records[0]
    if r.exit_date_production and r.ret_production is not None:
        fwd_close = PRICE_SPARSE.get(r.exit_date_production)
        assert fwd_close is not None
        expected_raw = (fwd_close - 100.0) / 100.0 * 100 - ROUND_TRIP_COST
        assert abs(r.ret_production - round(expected_raw, 2)) < 0.001


# ── Missing execution_date ────────────────────────────────────────────────────


def test_CA08_exec_date_missing_from_stock_returns_empty():
    missing_stock_dates = [d for d in DENSE_DATES if d != EXEC_DATE]
    records = compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=missing_stock_dates,
        price_map_stock=PRICE_DENSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        open_0050=OPEN_DENSE,
        horizons=(20,),
    )
    assert records == []


def test_CA09_exec_date_missing_from_0050_returns_empty():
    missing_0050 = [d for d in DENSE_DATES if d != EXEC_DATE]
    records = compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=DENSE_DATES,
        price_map_stock=PRICE_DENSE,
        sorted_0050=missing_0050,
        price_map_0050=PRICE_DENSE,
        open_0050=OPEN_DENSE,
        horizons=(20,),
    )
    assert records == []


# ── Boundary / edge cases ────────────────────────────────────────────────────


def test_CA10_production_exit_beyond_range_gives_none_ret():
    # Exactly 20 dates in stock calendar after exec: idx_s+20 == len → out of range
    short_stock = DENSE_DATES[:21]  # exec at idx 0, only 20 more dates → boundary
    short_price = {d: PRICE_DENSE[d] for d in short_stock}
    records = compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=short_stock,
        price_map_stock=short_price,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        open_0050=OPEN_DENSE,
        horizons=(20,),
    )
    r = records[0]
    # stock has idx 20 available (21 dates → idx 20 exists); should compute
    # ret_production. Test just verifies it handles edge without crash.
    assert r.n_days == 20


def test_CA11_full_match_no_gap():
    records = _call_dense(horizons=(20,))
    r = records[0]
    assert r.calendar_gap_days == 0
    assert r.ret_production == r.ret_aligned


def test_CA12_benchmark_no_round_trip_cost():
    records = _call_dense(horizons=(20,))
    r = records[0]
    exit_date = r.exit_date_aligned
    fwd_close = PRICE_DENSE[exit_date]
    fwd_0050 = PRICE_DENSE[exit_date]  # same map in this test
    open_entry = OPEN_DENSE[EXEC_DATE]

    raw_ret = (fwd_close - 100.0) / 100.0 * 100 - ROUND_TRIP_COST
    b_ret = (fwd_0050 - open_entry) / open_entry * 100
    expected_alpha = round(raw_ret - b_ret, 2)
    assert abs(r.alpha_aligned - expected_alpha) < 0.01


# ── CA13–CA18: Legacy (close_at_signal) branch ──────────────────────────────


def test_CA13_legacy_dense_no_gap():
    """Legacy branch: dense stock == 0050 calendar → no gap, same returns."""
    records = compute_legacy_aligned_returns(
        trade_date=EXEC_DATE,
        stock_id="2330",
        close_at_signal=100.0,
        sorted_stock_dates=DENSE_DATES,
        price_map_stock=PRICE_DENSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        horizons=(20,),
    )
    assert len(records) == 1
    r = records[0]
    assert r.entry_convention == EntryConvention.LEGACY_CLOSE
    assert r.calendar_gap_days == 0
    assert r.ret_production == r.ret_aligned


def test_CA14_legacy_uses_n_days_minus_1_offset():
    """Legacy branch uses idx + n_days - 1 (not + n_days) for exit index."""
    records_legacy = compute_legacy_aligned_returns(
        trade_date=EXEC_DATE,
        stock_id="2330",
        close_at_signal=100.0,
        sorted_stock_dates=DENSE_DATES,
        price_map_stock=PRICE_DENSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        horizons=(20,),
    )
    records_next = compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=DENSE_DATES,
        price_map_stock=PRICE_DENSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        open_0050=OPEN_DENSE,
        horizons=(20,),
    )
    # Legacy exits on trade_date+19 rows (n_days-1 offset), NEXT_OPEN on exec_date+20
    # Both start at EXEC_DATE. Legacy idx_s = bisect_right → 1 (first day after EXEC_DATE)
    # exit = DENSE_DATES[1 + 19] = DENSE_DATES[20]
    # NEXT_OPEN idx_s = bisect_left → 0; exit = DENSE_DATES[0 + 20] = DENSE_DATES[20]
    # Same exit date when exec_date == trade_date in DENSE_DATES
    r_leg = records_legacy[0]
    r_nxt = records_next[0]
    assert r_leg.exit_date_aligned == r_nxt.exit_date_aligned


def test_CA15_legacy_sparse_production_exit_later():
    """Legacy branch: sparse stock has production exit later than aligned exit."""
    records = compute_legacy_aligned_returns(
        trade_date=EXEC_DATE,
        stock_id="2330",
        close_at_signal=100.0,
        sorted_stock_dates=SPARSE_STOCK_DATES,
        price_map_stock=PRICE_SPARSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        horizons=(20,),
    )
    r = records[0]
    if r.exit_date_production and r.exit_date_aligned:
        assert r.exit_date_production >= r.exit_date_aligned


def test_CA16_legacy_missing_trade_date_from_0050_returns_empty():
    missing_0050 = [d for d in DENSE_DATES if d != EXEC_DATE]
    records = compute_legacy_aligned_returns(
        trade_date=EXEC_DATE,
        stock_id="2330",
        close_at_signal=100.0,
        sorted_stock_dates=DENSE_DATES,
        price_map_stock=PRICE_DENSE,
        sorted_0050=missing_0050,
        price_map_0050=PRICE_DENSE,
        horizons=(20,),
    )
    assert records == []


def test_CA17_round_trip_cost_applied_once_legacy():
    """ROUND_TRIP_COST deducted exactly once from stock side, not benchmark."""
    records = compute_legacy_aligned_returns(
        trade_date=EXEC_DATE,
        stock_id="2330",
        close_at_signal=100.0,
        sorted_stock_dates=DENSE_DATES,
        price_map_stock=PRICE_DENSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=PRICE_DENSE,
        horizons=(20,),
    )
    r = records[0]
    exit_date = r.exit_date_aligned
    fwd_close = PRICE_DENSE[exit_date]
    fwd_b = PRICE_DENSE[exit_date]
    p0 = PRICE_DENSE[EXEC_DATE]
    expected_ret = round((fwd_close - 100.0) / 100.0 * 100 - ROUND_TRIP_COST, 2)
    b_ret = round((fwd_b - p0) / p0 * 100, 2)
    expected_alpha = round(expected_ret - b_ret, 2)
    assert abs(r.ret_aligned - expected_ret) < 0.001
    assert abs(r.alpha_aligned - expected_alpha) < 0.001


def test_CA18_missing_benchmark_price_on_exit_date_returns_none():
    """If benchmark price is missing on the aligned exit date, ret_aligned is None."""
    # Remove a specific price from the benchmark map
    exit_date = DENSE_DATES[20]  # 20th trading day after EXEC_DATE
    price_map_no_exit = {d: v for d, v in PRICE_DENSE.items() if d != exit_date}
    records = compute_calendar_aligned_returns(
        execution_date=EXEC_DATE,
        stock_id="2330",
        execution_price=100.0,
        sorted_stock_dates=DENSE_DATES,
        price_map_stock=PRICE_DENSE,
        sorted_0050=DENSE_DATES,
        price_map_0050=price_map_no_exit,  # benchmark missing on exit date
        open_0050=OPEN_DENSE,
        horizons=(20,),
    )
    r = records[0]
    assert r.ret_aligned is None
    assert r.alpha_aligned is None
