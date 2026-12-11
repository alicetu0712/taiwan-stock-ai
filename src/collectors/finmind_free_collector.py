"""
finmind_free_collector.py — FinMind free-tier data collector (no token required)

Collects via direct HTTP (no FinMind Python library).
Datasets: TaiwanStockMonthRevenue, TaiwanStockFinancialStatements,
          TaiwanStockMarginPurchaseShortSale

Rate limit: ~300ms between requests (conservative, well within free limits).
Idempotent: ON CONFLICT DO NOTHING on UniqueConstraint.
Incremental: only fetches data newer than what's already in DB.
Failure-safe: exceptions are logged; callers decide whether to continue.
"""

import logging
import time
from datetime import date, timedelta
from typing import Optional

import requests

logger = logging.getLogger(__name__)

_BASE = "https://api.finmindtrade.com/api/v4/data"
_TIMEOUT = 20
_SLEEP_BETWEEN = 0.35  # seconds between requests

# XBRL type → DB column mapping for quarterly financials
_XBRL_MAP = {
    "EPS": "eps",
    "Revenue": "_revenue",  # used to compute margins
    "GrossProfit": "_gross_profit",  # used to compute gross_margin
    "OperatingIncome": "_op_income",  # used to compute op_margin
    "IncomeAfterTaxes": "_net_income",  # used to compute net_margin
    "PreTaxIncome": None,  # not stored
}
_WANTED_TYPES = set(_XBRL_MAP.keys()) | {
    "CostOfGoodsSold",  # fallback if GrossProfit absent
}


def _get(dataset: str, stock_id: str, start_date: str) -> list:
    """Fetch one dataset from FinMind free API. Returns list of dicts or []."""
    try:
        resp = requests.get(
            _BASE,
            params={
                "dataset": dataset,
                "data_id": stock_id,
                "start_date": start_date,
                "token": "",
            },
            timeout=_TIMEOUT,
        )
        if resp.status_code == 429:
            logger.warning(f"[finmind] rate-limited ({stock_id}), sleeping 5s")
            time.sleep(5)
            resp = requests.get(
                _BASE,
                params={
                    "dataset": dataset,
                    "data_id": stock_id,
                    "start_date": start_date,
                    "token": "",
                },
                timeout=_TIMEOUT,
            )
        resp.raise_for_status()
        d = resp.json()
        if d.get("status") not in (200, None) and d.get("status") is not None:
            if str(d.get("status")) != "200":
                logger.debug(
                    f"[finmind] {stock_id} {dataset}: status={d.get('status')} msg={d.get('msg', '')}"
                )
                return []
        return d.get("data", [])
    except Exception as e:
        logger.warning(f"[finmind] {stock_id} {dataset} fetch failed: {e}")
        return []


def _incremental_start(
    session, model, stock_id: str, year_col: str, month_col: Optional[str] = None
) -> str:
    """Find latest stored period for stock_id and return a safe start_date."""
    from sqlalchemy import func

    if month_col:
        result = (
            session.query(
                func.max(getattr(model, year_col)), func.max(getattr(model, month_col))
            )
            .filter(model.stock_id == stock_id)
            .one_or_none()
        )
        if result and result[0] is not None:
            y, m = result[0], result[1]
            # start 2 months before latest to catch any re-submissions
            m2 = m - 2 if m > 2 else 1
            return f"{y}-{m2:02d}-01"
    else:
        result = (
            session.query(func.max(getattr(model, year_col)))
            .filter(model.stock_id == stock_id)
            .one_or_none()
        )
        if result and result[0] is not None:
            return f"{result[0]-1}-01-01"
    # Default: 2 years of history
    return f"{date.today().year - 2}-01-01"


# ── Monthly Revenue ────────────────────────────────────────────────────────


def upsert_monthly_revenue(
    session, stock_id: str, start_date: Optional[str] = None
) -> int:
    """
    Fetch and store monthly revenue from FinMind.
    Returns number of rows inserted (0 if already up-to-date or error).
    """
    from src.database import MonthlyRevenue

    if start_date is None:
        start_date = _incremental_start(
            session, MonthlyRevenue, stock_id, "year", "month"
        )

    rows = _get("TaiwanStockMonthRevenue", stock_id, start_date)
    if not rows:
        return 0

    # Build lookup of same-month previous year for YoY
    all_rows = _get(
        "TaiwanStockMonthRevenue", stock_id, f"{date.today().year - 3}-01-01"
    )
    rev_lookup: dict = {}
    for r in all_rows:
        rev_lookup[(r["revenue_year"], r["revenue_month"])] = r["revenue"]

    inserted = 0
    for row in rows:
        y, m = row["revenue_year"], row["revenue_month"]
        rev_raw = row.get("revenue")
        if rev_raw is None:
            continue
        rev_mn = round(rev_raw / 1_000_000, 4)  # NT$ → millions

        # YoY: same month previous year
        prev_rev = rev_lookup.get((y - 1, m))
        yoy = None
        if prev_rev and prev_rev > 0:
            yoy = round((rev_raw - prev_rev) / prev_rev * 100, 2)

        existing = (
            session.query(MonthlyRevenue)
            .filter_by(stock_id=stock_id, year=y, month=m)
            .first()
        )
        if existing is None:
            session.add(
                MonthlyRevenue(
                    stock_id=stock_id, year=y, month=m, revenue=rev_mn, yoy_growth=yoy
                )
            )
            inserted += 1
        else:
            # Update with fresh data (re-submissions)
            existing.revenue = rev_mn
            if yoy is not None:
                existing.yoy_growth = yoy

    if inserted > 0:
        session.commit()
    return inserted


# ── Quarterly Financials ───────────────────────────────────────────────────


def _date_to_quarter(date_str: str) -> tuple:
    """'2026-09-30' → (2026, 3)"""
    month_to_q = {3: 1, 6: 2, 9: 3, 12: 4}
    d = date.fromisoformat(date_str[:10])
    return d.year, month_to_q.get(d.month, 0)


def upsert_quarterly_financials(
    session, stock_id: str, start_date: Optional[str] = None
) -> int:
    """
    Fetch and store quarterly financial data from FinMind.
    Does NOT touch quarter=0 (annual) rows.
    Returns number of quarter-rows updated or inserted.
    """
    from src.database import FinancialQuarter

    if start_date is None:
        start_date = _incremental_start(session, FinancialQuarter, stock_id, "year")

    rows = _get("TaiwanStockFinancialStatements", stock_id, start_date)
    if not rows:
        return 0

    # Group by date, pick wanted types
    by_date: dict = {}
    for row in rows:
        dt = row.get("date", "")[:10]
        typ = row.get("type", "")
        val = row.get("value")
        if typ in _WANTED_TYPES:
            by_date.setdefault(dt, {})[typ] = val

    upserted = 0
    for dt, fields in by_date.items():
        year, q = _date_to_quarter(dt)
        if q == 0:
            continue  # skip unrecognized dates

        # Derive metrics
        eps = fields.get("EPS")
        revenue = fields.get("Revenue")
        gross_profit = fields.get("GrossProfit")
        if gross_profit is None and revenue and fields.get("CostOfGoodsSold"):
            gross_profit = revenue - fields["CostOfGoodsSold"]
        op_income = fields.get("OperatingIncome")
        net_income = fields.get("IncomeAfterTaxes")

        gross_margin = (
            round(gross_profit / revenue * 100, 2) if gross_profit and revenue else None
        )
        op_margin = (
            round(op_income / revenue * 100, 2) if op_income and revenue else None
        )
        net_margin = (
            round(net_income / revenue * 100, 2) if net_income and revenue else None
        )

        existing = (
            session.query(FinancialQuarter)
            .filter_by(stock_id=stock_id, year=year, quarter=q)
            .first()
        )

        if existing is None:
            session.add(
                FinancialQuarter(
                    stock_id=stock_id,
                    year=year,
                    quarter=q,
                    eps=eps,
                    gross_margin=gross_margin,
                    op_margin=op_margin,
                    net_margin=net_margin,
                )
            )
        else:
            if existing.eps is None:
                existing.eps = eps
            if existing.gross_margin is None:
                existing.gross_margin = gross_margin
            if existing.op_margin is None:
                existing.op_margin = op_margin
            if existing.net_margin is None:
                existing.net_margin = net_margin
        upserted += 1

    if upserted > 0:
        session.commit()
    return upserted


# ── Margin Trading ────────────────────────────────────────────────────────


def upsert_margin_trading(
    session, stock_id: str, start_date: Optional[str] = None
) -> int:
    """
    Fetch and store margin trading data from FinMind.
    Returns number of rows inserted.
    """
    from src.database import MarginTrading

    if start_date is None:
        # margin trading: keep last 90 days
        start_date = (date.today() - timedelta(days=90)).isoformat()

    rows = _get("TaiwanStockMarginPurchaseShortSale", stock_id, start_date)
    if not rows:
        return 0

    inserted = 0
    for row in rows:
        dt = date.fromisoformat(row["date"][:10])
        existing = (
            session.query(MarginTrading).filter_by(stock_id=stock_id, date=dt).first()
        )
        if existing is not None:
            continue

        session.add(
            MarginTrading(
                stock_id=stock_id,
                date=dt,
                margin_balance=row.get("MarginPurchaseTodayBalance"),
                margin_buy=row.get("MarginPurchaseBuy"),
                margin_sell=row.get("MarginPurchaseSell"),
                short_balance=row.get("ShortSaleTodayBalance"),
                short_sell=row.get("ShortSaleSell"),
                short_buy=row.get("ShortSaleBuy"),
            )
        )
        inserted += 1

    if inserted > 0:
        session.commit()
    return inserted


# ── Batch helpers ─────────────────────────────────────────────────────────


def batch_upsert_monthly_revenue(
    session,
    stock_ids: list,
    start_date: Optional[str] = None,
    sleep: float = _SLEEP_BETWEEN,
) -> dict:
    """Fetch monthly revenue for a list of stocks. Returns {stock_id: rows_inserted}."""
    results = {}
    for i, sid in enumerate(stock_ids):
        try:
            n = upsert_monthly_revenue(session, sid, start_date)
            results[sid] = n
        except Exception as e:
            logger.warning(f"[finmind_batch] {sid} monthly_revenue: {e}")
            results[sid] = 0
        if i < len(stock_ids) - 1:
            time.sleep(sleep)
    return results


def batch_upsert_quarterly(
    session,
    stock_ids: list,
    start_date: Optional[str] = None,
    sleep: float = _SLEEP_BETWEEN,
) -> dict:
    """Fetch quarterly financials for a list of stocks."""
    results = {}
    for i, sid in enumerate(stock_ids):
        try:
            n = upsert_quarterly_financials(session, sid, start_date)
            results[sid] = n
        except Exception as e:
            logger.warning(f"[finmind_batch] {sid} quarterly: {e}")
            results[sid] = 0
        if i < len(stock_ids) - 1:
            time.sleep(sleep)
    return results


def batch_upsert_margin(
    session,
    stock_ids: list,
    start_date: Optional[str] = None,
    sleep: float = _SLEEP_BETWEEN,
) -> dict:
    """Fetch margin trading for a list of stocks."""
    results = {}
    for i, sid in enumerate(stock_ids):
        try:
            n = upsert_margin_trading(session, sid, start_date)
            results[sid] = n
        except Exception as e:
            logger.warning(f"[finmind_batch] {sid} margin: {e}")
            results[sid] = 0
        if i < len(stock_ids) - 1:
            time.sleep(sleep)
    return results
