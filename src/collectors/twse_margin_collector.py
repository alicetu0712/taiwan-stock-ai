"""
twse_margin_collector.py — TWSE 融資融券大量下載（上市）

來源：TWSE rwd MI_MARGN（免費、單次取得全市場）
資料期間：前一交易日（即時性 T+0 下午才有）
覆蓋率：~1,320 上市股票（有融資信用資格者）
"""

import logging
import time
from datetime import date as _date_cls
from typing import Optional

import requests

from config import HTTP_HEADERS, HTTP_RETRY, HTTP_TIMEOUT

logger = logging.getLogger(__name__)

_TWSE_MARGIN_URL = (
    "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
    "?response=json&selectType=ALL"
)


def _safe_int(val) -> Optional[float]:
    try:
        return float(str(val).replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def _parse_twse_date(date_str: str) -> Optional[_date_cls]:
    """'20261211' → date, None on failure."""
    try:
        s = str(date_str).strip()
        return _date_cls(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except Exception:
        return None


def fetch_twse_margin() -> tuple:
    """
    取得當日全市場融資融券餘額。
    回傳 (list of dict, api_date)。

    Fields from table[1] (per-stock):
      [0]=code, [1]=name
      Margin (融資): [2]=buy, [3]=sell, [4]=cash_redemption, [5]=prev_balance, [6]=balance
      Short (融券):  [8]=buy, [9]=sell, [10]=stock_redemption, [11]=prev_balance, [12]=balance
    """
    for attempt in range(HTTP_RETRY):
        try:
            resp = requests.get(
                _TWSE_MARGIN_URL, headers=HTTP_HEADERS, timeout=HTTP_TIMEOUT
            )
            resp.raise_for_status()
            payload = resp.json()
            break
        except Exception as e:
            logger.warning(f"[Attempt {attempt + 1}] TWSE margin GET failed: {e}")
            if attempt < HTTP_RETRY - 1:
                time.sleep(2**attempt)
            payload = None

    if not payload or payload.get("stat") != "OK":
        logger.warning(
            f"TWSE margin: stat={payload.get('stat') if payload else 'None'}"
        )
        return [], None

    api_date = _parse_twse_date(payload.get("date", ""))
    tables = payload.get("tables", [])
    if len(tables) < 2:
        logger.warning("TWSE margin: expected 2 tables, got fewer")
        return [], api_date

    per_stock_table = tables[1]
    rows = per_stock_table.get("data", [])
    results = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 13:
            continue
        sid = str(row[0]).strip()
        if not sid:
            continue
        results.append(
            {
                "stock_id": sid,
                "date": api_date,
                "margin_buy": _safe_int(row[2]),
                "margin_sell": _safe_int(row[3]),
                "margin_balance": _safe_int(row[6]),
                "short_buy": _safe_int(row[8]),
                "short_sell": _safe_int(row[9]),
                "short_balance": _safe_int(row[12]),
            }
        )

    logger.info(f"TWSE margin: {len(results)} stocks (api_date={api_date})")
    return results, api_date


def save_margin(records: list, session) -> dict:
    """
    Upsert into margin_trading. Skip if same (stock_id, date) already exists with valid data.
    Does NOT overwrite valid values with None.
    Returns {"upserted": N, "skipped": M}.
    Uses raw SQL to avoid autoflush conflicts with PostgreSQL.
    """
    from sqlalchemy import text

    upserted = 0
    skipped = 0
    for rec in records:
        if rec.get("date") is None:
            skipped += 1
            continue
        try:
            result = session.execute(
                text("""
                INSERT INTO margin_trading
                    (stock_id, date, margin_buy, margin_sell, margin_balance,
                     short_buy, short_sell, short_balance)
                VALUES
                    (:sid, :dt, :mb, :ms, :mbal, :sb, :ss, :sbal)
                ON CONFLICT (stock_id, date) DO UPDATE
                  SET margin_buy     = EXCLUDED.margin_buy,
                      margin_sell    = EXCLUDED.margin_sell,
                      margin_balance = EXCLUDED.margin_balance,
                      short_buy      = EXCLUDED.short_buy,
                      short_sell     = EXCLUDED.short_sell,
                      short_balance  = EXCLUDED.short_balance
                  WHERE margin_trading.margin_balance IS NULL
            """),
                {
                    "sid": rec["stock_id"],
                    "dt": rec["date"],
                    "mb": rec.get("margin_buy"),
                    "ms": rec.get("margin_sell"),
                    "mbal": rec.get("margin_balance"),
                    "sb": rec.get("short_buy"),
                    "ss": rec.get("short_sell"),
                    "sbal": rec.get("short_balance"),
                },
            )
            if result.rowcount and result.rowcount > 0:
                upserted += 1
            else:
                skipped += 1
        except Exception as e:
            logger.warning(f"[margin] skip {rec.get('stock_id')}: {e}")
            session.rollback()
            skipped += 1
            continue

    try:
        session.commit()
    except Exception as e:
        logger.error(f"[margin] commit failed: {e}")
        session.rollback()

    logger.info(f"margin save: upserted={upserted}, skipped={skipped}")
    return {"upserted": upserted, "skipped": skipped}


def collect_and_save(session) -> dict:
    """Top-level entry point."""
    records, api_date = fetch_twse_margin()
    if not records:
        return {"fetched": 0, "upserted": 0, "skipped": 0, "api_date": None}
    result = save_margin(records, session)
    return {"fetched": len(records), "api_date": api_date, **result}
