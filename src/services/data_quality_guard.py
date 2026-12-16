"""
data_quality_guard.py — Individual stock technical indicator validity gate.

DQ_GUARD_VERSION: dq_v1.0
EFFECTIVE_DATE  : 2026-12-16

PURPOSE:
  The production pipeline (main.py) qualifies stocks by row count (≥60 rows in 180D window)
  but does NOT check for trading-day continuity gaps. A stock with a 25-TD historical gap
  will silently produce contaminated MA20/MA60 values.

  This module provides a read-only, independent validity gate that can be used by:
  - The settings page (data_health.py) to show 6-level funnel stats
  - Research code that needs gap-aware indicator validity classification
  - Future pipeline integration (requires separate authorization)

RULES:
  dq-R01: Stock must have formal pool membership (is_excluded = False).
  dq-R02: Latest DailyPrice date must equal the most recent trading day.
  dq-R03: MA20 window must be gap-free: the 20 most recent price rows must correspond
           exactly to the 20 most recent trading days per the authoritative calendar.
  dq-R04: MA60 window must be gap-free: the 60 most recent price rows must correspond
           exactly to the 60 most recent trading days per the authoritative calendar.
  dq-R05: No close price ≤ 0 or NULL within the relevant window.
  dq-R06: No duplicate dates within the DailyPrice history (applied to window rows).

INDICATOR TIERS:
  FULL_INDICATORS : dq-R01 to dq-R06 all pass. MA20, MA60, all derivatives valid.
  MA20_ONLY      : dq-R01, R02, R03, R05, R06 pass; R04 fails. MA20 valid, MA60 contaminated.
  NO_VALID_MA    : Only R01 + R02 pass. Neither MA20 nor MA60 is gap-free.
  STALE          : R02 fails (no current-day close). All indicators stale.
  INELIGIBLE     : R01 fails (not in pool) or insufficient history (< 20 rows).

OUTPUTS:
  get_pool_funnel(session, trade_date, trading_calendar) → PipelineFunnel
  check_stock(session, stock_id, trade_date, trading_calendar) → StockDQResult

VERSIONING:
  Signals generated while DQ_GUARD_VERSION is active can be tagged with this version.
  Bump DQ_GUARD_VERSION when rule thresholds or logic changes materially.

CONSTRAINTS:
  - Read-only: never writes to any DB.
  - Does not modify, replace, or disable any existing pipeline component.
  - Compatible with RC2 codebase; no imports from main.py or scheduler.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import List, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

DQ_GUARD_VERSION = "dq_v1.0"
EFFECTIVE_DATE = date(2026, 12, 16)

WINDOW_DAYS = 180  # days used for price history (matches TA_CONFIG)
MA20_WINDOW = 20
MA60_WINDOW = 60
MIN_ROWS_FULL = 60  # pipeline's existing minimum
MIN_ROWS_MA20 = 20


# ── Result types ──────────────────────────────────────────────────────────────

TIER_FULL = "FULL_INDICATORS"
TIER_MA20_ONLY = "MA20_ONLY"
TIER_NO_MA = "NO_VALID_MA"
TIER_STALE = "STALE"
TIER_INELIGIBLE = "INELIGIBLE"


@dataclass
class StockDQResult:
    stock_id: str
    tier: str  # one of TIER_* constants
    latest_date: Optional[date]
    row_count: int
    ma20_valid: bool
    ma60_valid: bool
    has_duplicate_dates: bool
    has_invalid_close: bool
    fail_reasons: List[str] = field(default_factory=list)


@dataclass
class PipelineFunnel:
    """6-level funnel for the settings page."""

    trade_date: date
    dq_guard_version: str
    # Level 1: formal pool
    formal_pool: int
    # Level 2: has today's close
    has_today_close: int
    has_today_close_pct: float
    # Level 3: MA20 gap-free (within formal pool + today close)
    ma20_valid: int
    ma20_contaminated: int
    # Level 4: MA60 gap-free (within formal pool + today close)
    ma60_valid: int
    ma60_contaminated: int
    # Level 5: full indicator qualification (MA60 valid + ≥60 rows)
    full_indicator_qualified: int
    # Level 6: actual signals / recommendations generated today
    signals_generated: int
    recommendations_generated: int


# ── Core logic ────────────────────────────────────────────────────────────────


def _load_last_n_dates(
    session: Session,
    stock_id: str,
    trade_date: date,
    n: int,
    window_start: date,
) -> List[date]:
    """Return the last N closing dates for a stock within the window, ordered desc."""
    rows = session.execute(
        text(
            "SELECT date FROM daily_prices "
            "WHERE stock_id = :sid AND date BETWEEN :ws AND :td "
            "ORDER BY date DESC LIMIT :n"
        ),
        {"sid": stock_id, "ws": str(window_start), "td": str(trade_date), "n": n},
    ).fetchall()
    return [
        r.date if isinstance(r.date, date) else date.fromisoformat(str(r.date))
        for r in rows
    ]


def check_stock(
    session: Session,
    stock_id: str,
    trade_date: date,
    trading_calendar: Sequence[date],
) -> StockDQResult:
    """
    Run all dq-R0x rules for one stock.

    trading_calendar: authoritative sorted list of trading days (up to and including trade_date).
    """
    fail_reasons: List[str] = []

    # Build calendar sets for fast lookup
    cal_last20: set = (
        set(trading_calendar[-MA20_WINDOW:])
        if len(trading_calendar) >= MA20_WINDOW
        else set()
    )
    cal_last60: set = (
        set(trading_calendar[-MA60_WINDOW:])
        if len(trading_calendar) >= MA60_WINDOW
        else set()
    )
    most_recent_td = trading_calendar[-1] if trading_calendar else None

    # dq-R01: pool membership (caller responsibility — we just record)
    from datetime import timedelta

    window_start = trade_date - timedelta(days=WINDOW_DAYS)

    # Fetch last 60 dates + count + max date + duplicate check
    rows_in_window = session.execute(
        text(
            "SELECT date, close FROM daily_prices "
            "WHERE stock_id = :sid AND date BETWEEN :ws AND :td "
            "ORDER BY date DESC LIMIT 65"
        ),
        {"sid": stock_id, "ws": str(window_start), "td": str(trade_date)},
    ).fetchall()

    if not rows_in_window:
        return StockDQResult(
            stock_id=stock_id,
            tier=TIER_INELIGIBLE,
            latest_date=None,
            row_count=0,
            ma20_valid=False,
            ma60_valid=False,
            has_duplicate_dates=False,
            has_invalid_close=False,
            fail_reasons=["dq-R01: no price history in window"],
        )

    latest_date = (
        rows_in_window[0].date
        if isinstance(rows_in_window[0].date, date)
        else date.fromisoformat(str(rows_in_window[0].date))
    )
    row_count = len(rows_in_window)

    # dq-R05: invalid close
    has_invalid_close = any(
        r.close is None or r.close <= 0 for r in rows_in_window[:MA60_WINDOW]
    )
    if has_invalid_close:
        fail_reasons.append("dq-R05: invalid close in window")

    # dq-R06: duplicate dates (within last 60)
    dates_seen = [
        (r.date if isinstance(r.date, date) else date.fromisoformat(str(r.date)))
        for r in rows_in_window[:MA60_WINDOW]
    ]
    has_duplicate_dates = len(dates_seen) != len(set(dates_seen))
    if has_duplicate_dates:
        fail_reasons.append("dq-R06: duplicate dates in window")

    # dq-R02: latest date = most recent trading day
    stale = most_recent_td is not None and latest_date != most_recent_td
    if stale:
        fail_reasons.append(
            f"dq-R02: latest={latest_date} != most_recent_td={most_recent_td}"
        )

    if stale:
        return StockDQResult(
            stock_id=stock_id,
            tier=TIER_STALE,
            latest_date=latest_date,
            row_count=row_count,
            ma20_valid=False,
            ma60_valid=False,
            has_duplicate_dates=has_duplicate_dates,
            has_invalid_close=has_invalid_close,
            fail_reasons=fail_reasons,
        )

    if row_count < MIN_ROWS_MA20:
        fail_reasons.append(f"dq-R01: row_count={row_count} < {MIN_ROWS_MA20}")
        return StockDQResult(
            stock_id=stock_id,
            tier=TIER_INELIGIBLE,
            latest_date=latest_date,
            row_count=row_count,
            ma20_valid=False,
            ma60_valid=False,
            has_duplicate_dates=has_duplicate_dates,
            has_invalid_close=has_invalid_close,
            fail_reasons=fail_reasons,
        )

    # dq-R03: MA20 gap-free
    last20_dates = set(dates_seen[:MA20_WINDOW])
    ma20_valid = (
        not has_invalid_close
        and not has_duplicate_dates
        and (last20_dates == cal_last20)
    )
    if not ma20_valid and cal_last20:
        missing_in_last20 = cal_last20 - last20_dates
        extra_in_last20 = last20_dates - cal_last20
        fail_reasons.append(
            f"dq-R03: MA20 gap — missing={len(missing_in_last20)}, extra={len(extra_in_last20)}"
        )

    # dq-R04: MA60 gap-free
    ma60_valid = False
    if row_count >= MA60_WINDOW and cal_last60:
        last60_dates = set(dates_seen[:MA60_WINDOW])
        ma60_valid = (
            not has_invalid_close
            and not has_duplicate_dates
            and (last60_dates == cal_last60)
        )
        if not ma60_valid:
            missing_in_last60 = cal_last60 - last60_dates
            extra_in_last60 = last60_dates - cal_last60
            fail_reasons.append(
                f"dq-R04: MA60 gap — missing={len(missing_in_last60)}, extra={len(extra_in_last60)}"
            )

    # Determine tier
    if ma20_valid and ma60_valid and row_count >= MIN_ROWS_FULL:
        tier = TIER_FULL
    elif ma20_valid:
        tier = TIER_MA20_ONLY
    else:
        tier = TIER_NO_MA

    return StockDQResult(
        stock_id=stock_id,
        tier=tier,
        latest_date=latest_date,
        row_count=row_count,
        ma20_valid=ma20_valid,
        ma60_valid=ma60_valid,
        has_duplicate_dates=has_duplicate_dates,
        has_invalid_close=has_invalid_close,
        fail_reasons=fail_reasons,
    )


def get_pool_funnel(
    session: Session,
    trade_date: date,
    trading_calendar: Sequence[date],
) -> PipelineFunnel:
    """
    Compute the 6-level funnel for the given trade_date.
    Uses efficient batch SQL where possible, per-stock check only for MA validity.
    """
    from datetime import timedelta

    window_start = trade_date - timedelta(days=WINDOW_DAYS)

    # Level 1: formal pool
    formal_pool = session.execute(
        text("SELECT COUNT(*) FROM stocks WHERE is_excluded = FALSE")
    ).scalar()

    # Level 2: has today's close (within pool)
    has_today_close = session.execute(
        text("""
            SELECT COUNT(DISTINCT dp.stock_id) FROM daily_prices dp
            JOIN stocks st ON st.stock_id = dp.stock_id
            WHERE dp.date = :td AND st.is_excluded = FALSE
        """),
        {"td": str(trade_date)},
    ).scalar()

    # Level 3+4: per-stock MA validity (batch)
    # Get stocks with today's close + ≥20 rows in window
    eligible_stocks = session.execute(
        text("""
            SELECT dp.stock_id FROM daily_prices dp
            JOIN stocks st ON st.stock_id = dp.stock_id
            WHERE dp.date = :td AND st.is_excluded = FALSE
        """),
        {"td": str(trade_date)},
    ).fetchall()
    stock_ids = [r.stock_id for r in eligible_stocks]

    cal_last20 = (
        set(trading_calendar[-MA20_WINDOW:])
        if len(trading_calendar) >= MA20_WINDOW
        else set()
    )
    cal_last60 = (
        set(trading_calendar[-MA60_WINDOW:])
        if len(trading_calendar) >= MA60_WINDOW
        else set()
    )

    ma20_valid_count = 0
    ma60_valid_count = 0
    full_indicator_count = 0

    for sid in stock_ids:
        rows = session.execute(
            text(
                "SELECT date FROM daily_prices "
                "WHERE stock_id = :sid AND date BETWEEN :ws AND :td "
                "ORDER BY date DESC LIMIT 65"
            ),
            {"sid": sid, "ws": str(window_start), "td": str(trade_date)},
        ).fetchall()

        if not rows:
            continue

        dates = [
            (r.date if isinstance(r.date, date) else date.fromisoformat(str(r.date)))
            for r in rows
        ]
        n = len(dates)
        last20 = set(dates[:MA20_WINDOW]) if n >= MA20_WINDOW else set()
        last60 = set(dates[:MA60_WINDOW]) if n >= MA60_WINDOW else set()

        ma20_ok = bool(cal_last20 and last20 == cal_last20)
        ma60_ok = bool(cal_last60 and last60 == cal_last60)

        if ma20_ok:
            ma20_valid_count += 1
        if ma60_ok:
            ma60_valid_count += 1
        if ma20_ok and ma60_ok and n >= MIN_ROWS_FULL:
            full_indicator_count += 1

    # Level 6: actual signals / recs generated today
    signals_today = session.execute(
        text(
            "SELECT COUNT(*) FROM forward_signals WHERE trade_date = :td AND is_valid IS NOT FALSE"
        ),
        {"td": str(trade_date)},
    ).scalar()
    recs_today = session.execute(
        text("SELECT COUNT(*) FROM recommendations WHERE date = :td"),
        {"td": str(trade_date)},
    ).scalar()

    return PipelineFunnel(
        trade_date=trade_date,
        dq_guard_version=DQ_GUARD_VERSION,
        formal_pool=formal_pool,
        has_today_close=has_today_close,
        has_today_close_pct=(
            round(has_today_close / formal_pool * 100, 1) if formal_pool else 0.0
        ),
        ma20_valid=ma20_valid_count,
        ma20_contaminated=has_today_close - ma20_valid_count,
        ma60_valid=ma60_valid_count,
        ma60_contaminated=has_today_close - ma60_valid_count,
        full_indicator_qualified=full_indicator_count,
        signals_generated=signals_today,
        recommendations_generated=recs_today,
    )


def get_trading_calendar_from_db(session: Session, up_to: date) -> List[date]:
    """
    Load the authoritative trading calendar from 0050 DailyPrice (most reliable for 2026).
    Returns sorted list of trading dates up to (and including) up_to.
    """
    rows = session.execute(
        text(
            "SELECT date FROM daily_prices WHERE stock_id = '0050' AND date <= :td ORDER BY date"
        ),
        {"td": str(up_to)},
    ).fetchall()
    return [
        (r.date if isinstance(r.date, date) else date.fromisoformat(str(r.date)))
        for r in rows
    ]
