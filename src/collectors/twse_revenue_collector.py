"""
twse_revenue_collector.py — TWSE 月營收大量下載（上市）

來源：TWSE OpenAPI t187ap05_L（免費、單次取得全市場）
發布時間：次月 10 日前，官方公告
資料期間：僅當月（次月 10 日後才有資料）
覆蓋率：~1,077 上市股票
"""

import logging
import time
from typing import Optional

import requests

from config import HTTP_HEADERS, HTTP_RETRY, HTTP_TIMEOUT

logger = logging.getLogger(__name__)

_TWSE_REVENUE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"


def _parse_roc_yearmonth(roc_str: str) -> Optional[tuple]:
    """
    'YYYMMM' format (e.g., '11511' = ROC 115, month 11 = 2026-11)
    Returns (year_ad, month) or None.
    """
    s = str(roc_str).strip()
    if len(s) == 5:
        roc_year = int(s[:3])
        month = int(s[3:5])
        return roc_year + 1911, month
    if len(s) == 6:
        roc_year = int(s[:3])
        month = int(s[3:6])
        return roc_year + 1911, month
    return None


def _safe_float(val, divisor: float = 1.0) -> Optional[float]:
    try:
        return float(str(val).replace(",", "").strip()) / divisor
    except (ValueError, TypeError):
        return None


def fetch_twse_revenue() -> list:
    """
    一次性取得當月全市場上市月營收。
    回傳 list of dict，每筆包含：stock_id, year, month, revenue(百萬), yoy_growth(%)
    """
    for attempt in range(HTTP_RETRY):
        try:
            resp = requests.get(
                _TWSE_REVENUE_URL, headers=HTTP_HEADERS, timeout=HTTP_TIMEOUT
            )
            resp.raise_for_status()
            data = resp.json()
            break
        except Exception as e:
            logger.warning(f"[Attempt {attempt + 1}] TWSE revenue GET failed: {e}")
            if attempt < HTTP_RETRY - 1:
                time.sleep(2**attempt)
            data = None

    if not data or not isinstance(data, list):
        logger.warning("TWSE revenue: empty or invalid response")
        return []

    results = []
    for row in data:
        stock_id = str(row.get("公司代號", "")).strip()
        if not stock_id:
            continue

        ym = _parse_roc_yearmonth(str(row.get("資料年月", "")))
        if not ym:
            continue
        year, month = ym

        # Revenue is in 千元 (thousands NTD); convert to 百萬 (millions)
        rev_raw = row.get("營業收入-當月營收", "")
        revenue = _safe_float(rev_raw, divisor=1000.0)

        # YoY % (already in %)
        yoy_raw = row.get("營業收入-去年同月增減(%)", "")
        yoy_growth = _safe_float(yoy_raw)

        results.append(
            {
                "stock_id": stock_id,
                "year": year,
                "month": month,
                "revenue": revenue,
                "yoy_growth": yoy_growth,
            }
        )

    n = len(results)
    if n > 0:
        logger.info(
            f"TWSE revenue: {n} records (year={results[0]['year']}, month={results[0]['month']})"
        )
    else:
        logger.info("TWSE revenue: 0 records (possibly before publication date)")
    return results


def save_revenue(records: list, session) -> dict:
    """
    Upsert records into monthly_revenue table.
    Returns {"upserted": N, "skipped": M}.
    Does NOT overwrite existing valid revenue with None.
    Uses batch raw SQL to avoid autoflush conflicts with PostgreSQL.
    """
    from sqlalchemy import text

    upserted = 0
    skipped = 0
    for rec in records:
        if rec.get("revenue") is None:
            skipped += 1
            continue
        try:
            # Use INSERT ... ON CONFLICT DO NOTHING for new rows,
            # then UPDATE only if existing revenue is NULL
            result = session.execute(
                text("""
                INSERT INTO monthly_revenue (stock_id, year, month, revenue, yoy_growth)
                VALUES (:sid, :yr, :mo, :rev, :yoy)
                ON CONFLICT (stock_id, year, month) DO UPDATE
                  SET revenue   = EXCLUDED.revenue,
                      yoy_growth = EXCLUDED.yoy_growth
                  WHERE monthly_revenue.revenue IS NULL
            """),
                {
                    "sid": rec["stock_id"],
                    "yr": rec["year"],
                    "mo": rec["month"],
                    "rev": rec["revenue"],
                    "yoy": rec.get("yoy_growth"),
                },
            )
            # rowcount > 0 means INSERT or UPDATE happened
            if result.rowcount and result.rowcount > 0:
                upserted += 1
            else:
                skipped += 1
        except Exception as e:
            logger.warning(f"[revenue] skip {rec.get('stock_id')}: {e}")
            session.rollback()
            skipped += 1
            continue

    try:
        session.commit()
    except Exception as e:
        logger.error(f"[revenue] commit failed: {e}")
        session.rollback()

    logger.info(f"revenue save: upserted={upserted}, skipped={skipped}")
    return {"upserted": upserted, "skipped": skipped}


def collect_and_save(session) -> dict:
    """Top-level entry point: fetch + save."""
    records = fetch_twse_revenue()
    if not records:
        return {"fetched": 0, "upserted": 0, "skipped": 0}
    result = save_revenue(records, session)
    return {"fetched": len(records), **result}
