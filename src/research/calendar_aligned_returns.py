"""
calendar_aligned_returns.py — Research-only reference implementation.

Computes calendar-aligned return pairs for NEXT_OPEN signals: both stock and
benchmark exit on the same 0050 calendar date (n_days after execution_date).

PRODUCTION vs. ALIGNED difference
-----------------------------------
Production (`compute_signal_outcomes`): exit date determined independently per side.
  - stock:     sorted_stock_dates[idx_stock_exec + n_days]
  - benchmark: sorted_0050[idx_0050_exec + n_days]
  When a stock's daily_prices are sparse (missing trading days), its 20th row is a
  later date than 0050's 20th row, creating a calendar-inconsistent comparison.

Aligned (this module): both sides use 0050 calendar for exit.
  - stock:     price_map_stock.get(exit_date_from_0050)   # exact date or None
  - benchmark: price_map_0050.get(exit_date_from_0050)

This is a research diagnostic, NOT a production metric.  Do not use results from
this module as evidence of strategy performance.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Tuple

ROUND_TRIP_COST = 0.585  # mirrors production constant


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
            )
        )

    return records
