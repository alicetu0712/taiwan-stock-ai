"""
tests/test_data_quality_guard.py — DQ guard unit tests (GQ01–GQ14)

GQ01   FULL_INDICATORS: 60 gap-free days
GQ02   MA20_ONLY: gap in MA60 window but not MA20
GQ03   NO_VALID_MA: gap in MA20 window
GQ04   STALE: latest_date != most_recent_td
GQ05   INELIGIBLE: no price history
GQ06   INELIGIBLE: < 20 rows
GQ07   has_duplicate_dates flag
GQ08   has_invalid_close flag
GQ09   MA20 valid but invalid close → degrades tier
GQ10   get_pool_funnel: basic funnel counts
GQ11   get_pool_funnel: stale stock excluded from MA counts
GQ12   get_trading_calendar_from_db: returns sorted dates up to cutoff
GQ13   DQ_GUARD_VERSION and EFFECTIVE_DATE constants
GQ14   FULL_INDICATORS requires ≥ 60 rows (not just gap-free MA20+MA60)
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import List

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from src.database import DailyPrice, Stock
from src.services.data_quality_guard import (
    DQ_GUARD_VERSION,
    EFFECTIVE_DATE,
    TIER_FULL,
    TIER_INELIGIBLE,
    TIER_MA20_ONLY,
    TIER_NO_MA,
    TIER_STALE,
    PipelineFunnel,
    check_stock,
    get_pool_funnel,
    get_trading_calendar_from_db,
)

# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_engine():
    from src.database import init_db

    engine = create_engine("sqlite:///:memory:")
    init_db(engine)
    return engine


def _session(engine) -> Session:
    from src.database import get_session

    return get_session(engine)


def _td_range(start: date, n: int) -> List[date]:
    """Generate n consecutive Mon-Fri dates starting from start."""
    result = []
    d = start
    while len(result) < n:
        if d.weekday() < 5:
            result.append(d)
        d += timedelta(days=1)
    return result


def _seed_stock(session: Session, stock_id: str, is_excluded: bool = False) -> None:
    session.add(
        Stock(stock_id=stock_id, name=f"Stock {stock_id}", is_excluded=is_excluded)
    )


def _seed_prices(
    session: Session, stock_id: str, dates: List[date], close: float = 100.0
) -> None:
    for d in dates:
        session.add(
            DailyPrice(
                stock_id=stock_id,
                date=d,
                open=close * 0.99,
                high=close * 1.01,
                low=close * 0.98,
                close=close,
                volume=1000.0,
            )
        )


# ── GQ01: FULL_INDICATORS ─────────────────────────────────────────────────────


def test_GQ01_full_indicators():
    engine = _make_engine()
    s = _session(engine)
    start = date(2026, 9, 1)
    cal = _td_range(start, 70)
    trade_date = cal[-1]

    _seed_stock(s, "2330")
    _seed_prices(s, "2330", cal)
    s.commit()

    result = check_stock(s, "2330", trade_date, cal)
    assert result.tier == TIER_FULL
    assert result.ma20_valid is True
    assert result.ma60_valid is True
    assert result.has_duplicate_dates is False
    assert result.has_invalid_close is False
    s.close()
    engine.dispose()


# ── GQ02: MA20_ONLY ───────────────────────────────────────────────────────────


def test_GQ02_ma20_only():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "1234")
    # Only last 30 days of prices → MA20 OK, MA60 not OK (< 60 rows)
    _seed_prices(s, "1234", cal[-30:])
    s.commit()

    result = check_stock(s, "1234", trade_date, cal)
    assert result.tier == TIER_MA20_ONLY
    assert result.ma20_valid is True
    assert result.ma60_valid is False
    s.close()
    engine.dispose()


# ── GQ03: NO_VALID_MA ─────────────────────────────────────────────────────────


def test_GQ03_no_valid_ma():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "5678")
    # Has 60 rows but skip one of the last-20 trading days → MA20 gap
    prices_with_gap = cal[-60:-11] + cal[-10:]  # skip cal[-11] (11th from end)
    _seed_prices(s, "5678", prices_with_gap)
    s.commit()

    result = check_stock(s, "5678", trade_date, cal)
    assert result.tier == TIER_NO_MA
    assert result.ma20_valid is False
    assert result.ma60_valid is False
    s.close()
    engine.dispose()


# ── GQ04: STALE ───────────────────────────────────────────────────────────────


def test_GQ04_stale():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "9999")
    # Only 65 days through cal[-2] — missing trade_date close
    _seed_prices(s, "9999", cal[:-1])
    s.commit()

    result = check_stock(s, "9999", trade_date, cal)
    assert result.tier == TIER_STALE
    assert result.ma20_valid is False
    assert result.ma60_valid is False
    s.close()
    engine.dispose()


# ── GQ05: INELIGIBLE (no history) ────────────────────────────────────────────


def test_GQ05_ineligible_no_history():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "0000")
    # No prices seeded
    s.commit()

    result = check_stock(s, "0000", trade_date, cal)
    assert result.tier == TIER_INELIGIBLE
    assert result.row_count == 0
    s.close()
    engine.dispose()


# ── GQ06: INELIGIBLE (too few rows) ──────────────────────────────────────────


def test_GQ06_ineligible_too_few():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "1111")
    # Only 15 rows — below MA20 minimum
    _seed_prices(s, "1111", cal[-15:])
    s.commit()

    result = check_stock(s, "1111", trade_date, cal)
    assert result.tier == TIER_INELIGIBLE
    assert result.row_count < 20
    s.close()
    engine.dispose()


# ── GQ07: no duplicate dates flag for clean stock ────────────────────────────
# Note: DailyPrice has a UniqueConstraint(stock_id, date) so duplicates cannot
# be inserted at the DB level. The has_duplicate_dates=False path is verified
# here; the True path is unreachable in production.


def test_GQ07_no_duplicate_dates_for_clean_stock():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "2222")
    _seed_prices(s, "2222", cal)
    s.commit()

    result = check_stock(s, "2222", trade_date, cal)
    assert result.has_duplicate_dates is False
    assert result.tier == TIER_FULL  # 70 gap-free days
    s.close()
    engine.dispose()


# ── GQ08: invalid close ───────────────────────────────────────────────────────


def test_GQ08_invalid_close():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "3333")
    # Seed all 70 days with valid close except the last one — set close=0
    _seed_prices(s, "3333", cal[:-1])
    s.add(
        DailyPrice(
            stock_id="3333",
            date=trade_date,
            open=100.0,
            high=100.0,
            low=100.0,
            close=0.0,
            volume=1000.0,
        )
    )
    s.commit()

    result = check_stock(s, "3333", trade_date, cal)
    assert result.has_invalid_close is True
    assert result.ma20_valid is False  # dq-R05 fail cascades to MA validity
    s.close()
    engine.dispose()


# ── GQ09: invalid close degrades tier even with correct dates ─────────────────


def test_GQ09_invalid_close_degrades_tier():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "4444")
    # Seed all 70 days except the 5th-from-last (which gets close=0)
    good_dates = [d for d in cal if d != cal[-5]]
    _seed_prices(s, "4444", good_dates)
    # Insert the bad-close row separately — close=0 is invalid
    s.add(
        DailyPrice(
            stock_id="4444",
            date=cal[-5],
            open=100.0,
            high=100.0,
            low=100.0,
            close=0.0,
            volume=1000.0,
        )
    )
    s.commit()

    result = check_stock(s, "4444", trade_date, cal)
    assert result.has_invalid_close is True
    assert result.tier in (TIER_MA20_ONLY, TIER_NO_MA)
    assert result.ma20_valid is False
    s.close()
    engine.dispose()


# ── GQ10: get_pool_funnel basic counts ────────────────────────────────────────


def test_GQ10_pool_funnel_basic():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    # 3 stocks in pool, 1 excluded
    _seed_stock(s, "A001")
    _seed_stock(s, "A002")
    _seed_stock(s, "A003")
    _seed_stock(s, "A004", is_excluded=True)

    # A001: full indicators (60 gap-free)
    _seed_prices(s, "A001", cal)
    # A002: MA20_ONLY (30 recent)
    _seed_prices(s, "A002", cal[-30:])
    # A003: stale (no trade_date price)
    _seed_prices(s, "A003", cal[:-1])
    # A004 (excluded): has price but excluded
    _seed_prices(s, "A004", cal)
    s.commit()

    funnel = get_pool_funnel(s, trade_date, cal)
    assert isinstance(funnel, PipelineFunnel)
    assert funnel.formal_pool == 3  # A001, A002, A003 (not A004)
    assert funnel.has_today_close == 2  # A001 and A002 have trade_date price
    assert funnel.ma20_valid >= 1  # At least A001 (gap-free last 20)
    assert funnel.full_indicator_qualified >= 1  # A001 qualifies
    assert funnel.dq_guard_version == DQ_GUARD_VERSION
    s.close()
    engine.dispose()


# ── GQ11: get_pool_funnel stale stock excluded from MA counts ─────────────────


def test_GQ11_stale_not_counted_in_ma():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "B001")
    # Only stale stock (no trade_date price, but has 69 days)
    _seed_prices(s, "B001", cal[:-1])
    s.commit()

    funnel = get_pool_funnel(s, trade_date, cal)
    assert funnel.formal_pool == 1
    assert funnel.has_today_close == 0
    assert funnel.ma20_valid == 0
    assert funnel.ma60_valid == 0
    s.close()
    engine.dispose()


# ── GQ12: get_trading_calendar_from_db ────────────────────────────────────────


def test_GQ12_trading_calendar_from_db():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 20)

    # Seed 0050 prices only
    _seed_prices(s, "0050", cal)
    s.commit()

    # Load calendar up to cal[-1]
    result = get_trading_calendar_from_db(s, cal[-1])
    assert len(result) == 20
    assert result == cal
    assert all(isinstance(d, date) for d in result)

    # Cutoff midway
    result_half = get_trading_calendar_from_db(s, cal[9])
    assert len(result_half) == 10
    assert result_half[-1] == cal[9]
    s.close()
    engine.dispose()


# ── GQ13: constants ───────────────────────────────────────────────────────────


def test_GQ13_constants():
    assert DQ_GUARD_VERSION == "dq_v1.0"
    assert EFFECTIVE_DATE == date(2026, 12, 16)


# ── GQ14: FULL requires ≥ 60 rows ─────────────────────────────────────────────


def test_GQ14_full_requires_60_rows():
    engine = _make_engine()
    s = _session(engine)
    cal = _td_range(date(2026, 9, 1), 70)
    trade_date = cal[-1]

    _seed_stock(s, "C001")
    # 55 gap-free rows (last 55 of cal — MA20 OK, MA60 not satisfied row count)
    _seed_prices(s, "C001", cal[-55:])
    s.commit()

    result = check_stock(s, "C001", trade_date, cal)
    # 55 rows → MA20 gap-free, MA60 gap needs 60 rows → MA60 not valid → MA20_ONLY
    assert result.tier == TIER_MA20_ONLY
    assert result.ma20_valid is True
    assert result.ma60_valid is False
    s.close()
    engine.dispose()
