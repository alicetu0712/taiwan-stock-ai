"""
calendar_aligned_returns.py — Research-only reference implementation.

Computes calendar-aligned return pairs for NEXT_OPEN and legacy (close) signals:
both stock and benchmark exit on the same authoritative calendar date.

PRODUCTION vs. ALIGNED difference
-----------------------------------
Production (`compute_signal_outcomes`) exit date determined independently per side:
  NEXT_OPEN:  stock exit = sorted_stock_dates[idx_stock_exec + n_days]
              bench exit = sorted_0050[idx_0050_exec + n_days]
  Legacy:     stock exit = sorted_stock_dates[idx_s + n_days - 1]
              bench exit = sorted_0050[idx_0050 + n_days - 1]
  When a stock's daily_prices are sparse, its nth row is a later date than
  sorted_0050's nth row — a calendar-inconsistent comparison.

Aligned (this module): both sides use the same authoritative calendar for exit.
  - exit_date = authoritative_calendar_dates[ref_idx + n_days]
  - stock:     price_map_stock.get(exit_date)   # exact date or None if missing
  - benchmark: price_map_0050.get(exit_date)

NOTE: `sorted_0050` is NOT assumed to be a complete trading calendar. The caller
should supply either an authoritative calendar sequence or verify completeness.

MA/RSI/volume features: signal generation uses in-sample historical dp (100-day
lookback); sparse OOS data does NOT degrade analysis quality. Only outcome
measurement (forward return horizon) is affected by sparse OOS dp.

This is a research diagnostic, NOT a production metric.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Tuple

ROUND_TRIP_COST = 0.585  # mirrors production constant


class EntryConvention:
    NEXT_OPEN = "NEXT_OPEN"
    LEGACY_CLOSE = "LEGACY_CLOSE"


@dataclass
class AlignedReturnRecord:
    stock_id: str
    execution_date: date
    n_days: int
    exit_date_production: Optional[date]
    exit_date_aligned: Optional[date]
    ret_production: Optional[float]
    alpha_production: Optional[float]
    ret_aligned: Optional[float]
    alpha_aligned: Optional[float]
    calendar_gap_days: Optional[int]  # (exit_date_production - exit_date_aligned).days
    entry_convention: str = EntryConvention.NEXT_OPEN


def compute_calendar_aligned_returns(
    execution_date: date,
    stock_id: str,
    execution_price: float,
    sorted_stock_dates: List[date],
    price_map_stock: Dict[date, float],
    sorted_0050: List[date],
    price_map_0050: Dict[date, float],
    open_0050: Dict[date, float],
    horizons: Tuple[int, ...] = (20, 60),
) -> List[AlignedReturnRecord]:
    """
    Return aligned vs. production return records for one NEXT_OPEN signal.

    Returns an empty list when execution_date is absent from either calendar.
    """
    idx_s = bisect.bisect_left(sorted_stock_dates, execution_date)
    if idx_s >= len(sorted_stock_dates) or sorted_stock_dates[idx_s] != execution_date:
        return []

    idx_b = bisect.bisect_left(sorted_0050, execution_date)
    if idx_b >= len(sorted_0050) or sorted_0050[idx_b] != execution_date:
        return []

    p0_entry = open_0050.get(execution_date)
    if p0_entry is None:
        return []

    records: List[AlignedReturnRecord] = []

    for n_days in horizons:
        # --- Production exit (stock uses own calendar) ---
        prod_stock_idx = idx_s + n_days
        prod_b_idx = idx_b + n_days
        exit_prod_stock: Optional[date] = (
            sorted_stock_dates[prod_stock_idx]
            if prod_stock_idx < len(sorted_stock_dates)
            else None
        )
        exit_prod_b: Optional[date] = (
            sorted_0050[prod_b_idx] if prod_b_idx < len(sorted_0050) else None
        )

        ret_prod: Optional[float] = None
        alpha_prod: Optional[float] = None
        if exit_prod_stock and exit_prod_b:
            fwd_close = price_map_stock.get(exit_prod_stock)
            fwd_0050 = price_map_0050.get(exit_prod_b)
            if fwd_close and fwd_0050:
                ret_prod = round(
                    (fwd_close - execution_price) / execution_price * 100
                    - ROUND_TRIP_COST,
                    2,
                )
                b_ret = round((fwd_0050 - p0_entry) / p0_entry * 100, 2)
                alpha_prod = round(ret_prod - b_ret, 2)

        # --- Aligned exit (both sides use 0050 calendar) ---
        aligned_b_idx = idx_b + n_days
        exit_aligned: Optional[date] = (
            sorted_0050[aligned_b_idx] if aligned_b_idx < len(sorted_0050) else None
        )

        ret_aligned: Optional[float] = None
        alpha_aligned: Optional[float] = None
        if exit_aligned:
            fwd_close_a = price_map_stock.get(exit_aligned)
            fwd_0050_a = price_map_0050.get(exit_aligned)
            if fwd_close_a and fwd_0050_a:
                ret_aligned = round(
                    (fwd_close_a - execution_price) / execution_price * 100
                    - ROUND_TRIP_COST,
                    2,
                )
                b_ret_a = round((fwd_0050_a - p0_entry) / p0_entry * 100, 2)
                alpha_aligned = round(ret_aligned - b_ret_a, 2)

        # Calendar gap: how many calendar days between the two stock exit dates
        calendar_gap: Optional[int] = None
        if exit_prod_stock and exit_aligned:
            calendar_gap = (exit_prod_stock - exit_aligned).days

        records.append(
            AlignedReturnRecord(
                stock_id=stock_id,
                execution_date=execution_date,
                n_days=n_days,
                exit_date_production=exit_prod_stock,
                exit_date_aligned=exit_aligned,
                ret_production=ret_prod,
                alpha_production=alpha_prod,
                ret_aligned=ret_aligned,
                alpha_aligned=alpha_aligned,
                calendar_gap_days=calendar_gap,
                entry_convention=EntryConvention.NEXT_OPEN,
            )
        )

    return records


def compute_legacy_aligned_returns(
    trade_date: date,
    stock_id: str,
    close_at_signal: float,
    sorted_stock_dates: List[date],
    price_map_stock: Dict[date, float],
    sorted_0050: List[date],
    price_map_0050: Dict[date, float],
    horizons: Tuple[int, ...] = (20, 60),
) -> List[AlignedReturnRecord]:
    """
    Aligned vs. production returns for legacy (close_at_signal) signals.

    Production uses `bisect_right(trade_date)` to find the entry index, then
    `idx_s + n_days - 1` for exit (stock calendar) vs `idx_0050 + n_days - 1`
    (0050 calendar). This module aligns both sides to 0050 calendar.

    Returns an empty list when trade_date is absent from either calendar.
    """
    # Production entry indices (bisect_right: first date AFTER trade_date)
    idx_s = bisect.bisect_right(sorted_stock_dates, trade_date)
    if idx_s == 0:
        return []
    # Verify stock has close on trade_date
    entry_stock_idx = idx_s - 1
    if sorted_stock_dates[entry_stock_idx] != trade_date:
        return []

    idx_b = bisect.bisect_right(sorted_0050, trade_date)
    if idx_b == 0:
        return []
    bench_entry_date = sorted_0050[idx_b - 1]
    if bench_entry_date != trade_date:
        return []

    p0_entry = price_map_0050.get(bench_entry_date)
    if p0_entry is None:
        return []

    records: List[AlignedReturnRecord] = []
    for n_days in horizons:
        # Production: stock uses own calendar index; legacy offset is n_days-1
        prod_stock_idx = idx_s + n_days - 1
        prod_b_idx = idx_b + n_days - 1

        exit_prod_stock: Optional[date] = (
            sorted_stock_dates[prod_stock_idx]
            if prod_stock_idx < len(sorted_stock_dates)
            else None
        )
        exit_prod_b: Optional[date] = (
            sorted_0050[prod_b_idx] if prod_b_idx < len(sorted_0050) else None
        )

        ret_prod: Optional[float] = None
        alpha_prod: Optional[float] = None
        if exit_prod_stock and exit_prod_b:
            fwd_close = price_map_stock.get(exit_prod_stock)
            fwd_0050 = price_map_0050.get(exit_prod_b)
            if fwd_close and fwd_0050:
                ret_prod = round(
                    (fwd_close - close_at_signal) / close_at_signal * 100
                    - ROUND_TRIP_COST,
                    2,
                )
                b_ret = round((fwd_0050 - p0_entry) / p0_entry * 100, 2)
                alpha_prod = round(ret_prod - b_ret, 2)

        # Aligned: both use 0050 calendar; same n_days-1 offset
        aligned_b_idx = idx_b + n_days - 1
        exit_aligned: Optional[date] = (
            sorted_0050[aligned_b_idx] if aligned_b_idx < len(sorted_0050) else None
        )

        ret_aligned: Optional[float] = None
        alpha_aligned: Optional[float] = None
        if exit_aligned:
            fwd_close_a = price_map_stock.get(exit_aligned)
            fwd_0050_a = price_map_0050.get(exit_aligned)
            if fwd_close_a and fwd_0050_a:
                ret_aligned = round(
                    (fwd_close_a - close_at_signal) / close_at_signal * 100
                    - ROUND_TRIP_COST,
                    2,
                )
                b_ret_a = round((fwd_0050_a - p0_entry) / p0_entry * 100, 2)
                alpha_aligned = round(ret_aligned - b_ret_a, 2)

        calendar_gap: Optional[int] = None
        if exit_prod_stock and exit_aligned:
            calendar_gap = (exit_prod_stock - exit_aligned).days

        records.append(
            AlignedReturnRecord(
                stock_id=stock_id,
                execution_date=trade_date,
                n_days=n_days,
                exit_date_production=exit_prod_stock,
                exit_date_aligned=exit_aligned,
                ret_production=ret_prod,
                alpha_production=alpha_prod,
                ret_aligned=ret_aligned,
                alpha_aligned=alpha_aligned,
                calendar_gap_days=calendar_gap,
                entry_convention=EntryConvention.LEGACY_CLOSE,
            )
        )

    return records
