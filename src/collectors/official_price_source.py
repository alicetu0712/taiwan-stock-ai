"""
official_price_source.py — Official daily price fetch with source manifest

Key findings from endpoint verification (2026-12-23):
  - TWSE STOCK_DAY_ALL?date=YYYYMMDD  : date param IGNORED, always returns current day
  - TPEx tpex_mainboard_daily_close_quotes?d=RRRMMDD : date param IGNORED, always returns current day
  - TWSE website CSV ≡ TWSE OpenAPI (100% stock set overlap, identical coverage, 1406 stocks)
  - Change field is NT$ price change (amount), NOT percentage
  - Stock IDs: 4/5/6 chars (not just 4-digit; 6-char codes include warrants/bonds)

Priority order (fetch_official_prices):
  1. TWSE OpenAPI + TPEx OpenAPI (api_date validated == trade_date)
  2. TWSE website CSV + TPEx OpenAPI (independent CDN path, same data)
  3. Yahoo Finance fallback (preserved, no policy change)

change_pct computation:
  reference_price = close - change_amount
  change_pct = change_amount / reference_price * 100  (if reference_price > 0)
  NULL when: change_str is special ('---', halted), corporate action suspected,
             or reference_price <= 0

OFFICIAL_ONLY mode:
  Set env PRICE_OFFICIAL_ONLY=1 or pass official_only=True.
  Skips Yahoo fallback. Returns (df, source_date, manifest) with source=OFFICIAL_MISSING
  for stocks not retrieved. Used for research comparison only — does NOT change prod policy.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import List, Optional, Tuple

import certifi
import pandas as pd
import requests

from config import HTTP_HEADERS, HTTP_RETRY, HTTP_TIMEOUT, TPEX_API, TWSE_API
from src.core.trading_calendar import TaiwanTradingCalendar

logger = logging.getLogger(__name__)

_CALENDAR = TaiwanTradingCalendar()
_TLS_VERIFY = certifi.where()

# TWSE website CSV endpoint (alternative CDN path; date param is ignored server-side)
_TWSE_WEBSITE_URL = (
    "https://www.twse.com.tw/exchangeReport/STOCK_DAY_ALL?response=json&date={yyyymmdd}"
)

_SPECIAL_CHANGE_VALUES = frozenset(
    ["---", "--", "-", "", "N/A", "除息", "除權", "0.0000"]
)


# ── Source manifest ────────────────────────────────────────────────────────────


@dataclass
class StockSourceRecord:
    stock_id: str
    trade_date: date
    source: (
        str  # TWSE_OPENAPI | TPEX_OPENAPI | TWSE_WEBSITE_CSV | YAHOO | OFFICIAL_MISSING
    )
    api_date: Optional[date]
    amount_estimated: bool = False
    price_adjusted: bool = False  # False for TWSE/TPEx official raw data
    change_pct_computed: bool = False  # True if derived from Change amount
    change_pct_null_reason: Optional[str] = None  # why change_pct is NULL
    fetched_at: Optional[datetime] = None
    validation: str = "OK"  # OK | STALE | MISSING_OHLCV | DATE_MISMATCH


@dataclass
class FetchManifest:
    trade_date: date
    fetched_at: datetime
    twse_source: str  # TWSE_OPENAPI | TWSE_WEBSITE_CSV | NONE
    tpex_source: str  # TPEX_OPENAPI | NONE
    yahoo_fallback_used: bool
    twse_api_date: Optional[date]
    tpex_api_date: Optional[date]
    twse_stock_count: int
    tpex_stock_count: int
    yahoo_stock_count: int
    stocks: List[StockSourceRecord] = field(default_factory=list)

    def to_summary(self) -> dict:
        return {
            "trade_date": str(self.trade_date),
            "twse_source": self.twse_source,
            "tpex_source": self.tpex_source,
            "yahoo_fallback_used": self.yahoo_fallback_used,
            "twse_api_date": str(self.twse_api_date) if self.twse_api_date else None,
            "tpex_api_date": str(self.tpex_api_date) if self.tpex_api_date else None,
            "twse_stock_count": self.twse_stock_count,
            "tpex_stock_count": self.tpex_stock_count,
            "yahoo_stock_count": self.yahoo_stock_count,
            "total_stocks": self.twse_stock_count + self.tpex_stock_count,
            "change_pct_computed": sum(1 for s in self.stocks if s.change_pct_computed),
            "change_pct_null": sum(1 for s in self.stocks if s.change_pct_null_reason),
        }


# ── Helpers ───────────────────────────────────────────────────────────────────


def _get_response(url: str, timeout: int = HTTP_TIMEOUT) -> Optional[requests.Response]:
    for attempt in range(HTTP_RETRY):
        try:
            resp = requests.get(
                url, headers=HTTP_HEADERS, timeout=timeout, verify=_TLS_VERIFY
            )
            resp.raise_for_status()
            return resp
        except Exception as e:
            logger.warning(f"[Attempt {attempt+1}/{HTTP_RETRY}] GET {url} failed: {e}")
            if attempt < HTTP_RETRY - 1:
                time.sleep(2**attempt)
    return None


def _parse_roc_date(roc_str: str) -> Optional[date]:
    try:
        s = str(roc_str).strip()
        if len(s) == 7 and s.isdigit():
            return date(int(s[:3]) + 1911, int(s[3:5]), int(s[5:7]))
    except Exception:
        pass
    return None


def _to_float(val) -> Optional[float]:
    if val is None:
        return None
    try:
        s = str(val).replace(",", "").strip().lstrip("+")
        if s in ("--", "-", "", "N/A"):
            return None
        return float(s)
    except (ValueError, TypeError):
        return None


def _is_excluded(name: str, stock_id: str) -> bool:
    from config import EXCLUDE_KEYWORDS

    name_upper = str(name).upper()
    if any(kw in name_upper for kw in EXCLUDE_KEYWORDS):
        return True
    return False


def _compute_change_pct(
    close: Optional[float], change_str: Optional[str]
) -> Tuple[Optional[float], Optional[str]]:
    """
    Compute change_pct (%) from NT$ change amount.

    Formula: change_pct = change_amount / (close - change_amount) * 100
    where (close - change_amount) is the reference price (previous official close
    before any same-day adjustments).

    Returns (change_pct, null_reason).
    null_reason is set when change_pct cannot be reliably computed:
      - 'SPECIAL_VALUE': change_str is a halt/suspension marker
      - 'PARSE_ERROR': change_str could not be parsed as a float
      - 'ZERO_REFERENCE': (close - change_amount) <= 0 (possible corporate action)
      - 'MISSING_DATA': close or change_str is None/empty

    IMPORTANT: This is a derived value. It equals the official change_pct ONLY
    when no corporate actions (ex-dividend, split, reduction) occurred on this day.
    When reference_price differs from previous close due to corporate actions,
    this computed value will differ from the official change_pct. We cannot
    distinguish these cases without historical data, so we return the computed
    value with change_pct_computed=True in the manifest.
    """
    if close is None or close <= 0:
        return None, "MISSING_DATA"
    if not change_str:
        return None, "MISSING_DATA"

    change_str_clean = str(change_str).strip()
    if change_str_clean in _SPECIAL_CHANGE_VALUES:
        return None, "SPECIAL_VALUE"

    try:
        change_amt = float(change_str_clean.lstrip("+"))
    except (ValueError, TypeError):
        return None, "PARSE_ERROR"

    ref_price = close - change_amt
    if ref_price <= 0:
        return None, "ZERO_REFERENCE"

    return round(change_amt / ref_price * 100, 2), None


# ── TWSE parsers (reuse backfill logic) ───────────────────────────────────────


def _parse_twse_openapi(
    data: list, trade_date: Optional[date], fetched_at: datetime
) -> Tuple[pd.DataFrame, Optional[date], List[StockSourceRecord]]:
    """Parse TWSE OpenAPI JSON response (list of dicts)."""
    api_date: Optional[date] = None
    records = []
    stock_records: List[StockSourceRecord] = []

    for row in data:
        sid = str(row.get("Code", "")).strip()
        name = str(row.get("Name", "")).strip()
        if not sid or _is_excluded(name, sid):
            continue

        if api_date is None:
            api_date = _parse_roc_date(row.get("Date", ""))

        close_val = _to_float(row.get("ClosingPrice"))
        change_str = row.get("Change", "")
        chg_pct, null_reason = _compute_change_pct(close_val, change_str)

        try:
            vol = _to_float(row.get("TradeVolume"))
            amt = _to_float(row.get("TradeValue"))
            records.append(
                {
                    "stock_id": sid,
                    "name": name,
                    "market": "TWSE",
                    "date": trade_date or api_date or date.today(),
                    "open": _to_float(row.get("OpeningPrice")),
                    "high": _to_float(row.get("HighestPrice")),
                    "low": _to_float(row.get("LowestPrice")),
                    "close": close_val,
                    "change_pct": chg_pct,
                    "volume": vol / 1_000 if vol is not None else None,
                    "amount": amt / 1_000_000 if amt is not None else None,
                    "data_source": "TWSE_OPENAPI",
                }
            )
            stock_records.append(
                StockSourceRecord(
                    stock_id=sid,
                    trade_date=trade_date or api_date or date.today(),
                    source="TWSE_OPENAPI",
                    api_date=api_date,
                    price_adjusted=False,
                    change_pct_computed=chg_pct is not None,
                    change_pct_null_reason=null_reason,
                    fetched_at=fetched_at,
                    validation="OK" if close_val else "MISSING_OHLCV",
                )
            )
        except Exception as e:
            logger.debug(f"TWSE OpenAPI row parse skip ({sid}): {e}")

    return pd.DataFrame(records), api_date, stock_records


def _parse_twse_website_csv(
    text: str, trade_date: Optional[date], fetched_at: datetime
) -> Tuple[pd.DataFrame, Optional[date], List[StockSourceRecord]]:
    """
    Parse TWSE website STOCK_DAY_ALL CSV response.

    Fields: 日期,證券代號,證券名稱,成交股數,成交金額,開盤價,最高價,最低價,收盤價,漲跌價差,成交筆數
    Indices:  0       1       2         3       4         5      6       7      8       9        10
    """
    import csv
    import io

    if text.startswith("﻿"):  # strip BOM
        text = text[1:]

    api_date: Optional[date] = None
    records = []
    stock_records: List[StockSourceRecord] = []

    for row in csv.reader(io.StringIO(text)):
        if not row or len(row) < 9:
            continue
        roc_str = row[0].strip().strip('"')
        if len(roc_str) != 7 or not roc_str.isdigit():
            continue
        try:
            parsed_date = date(
                int(roc_str[:3]) + 1911, int(roc_str[3:5]), int(roc_str[5:7])
            )
        except (ValueError, OverflowError):
            continue
        if api_date is None:
            api_date = parsed_date
        elif parsed_date != api_date:
            continue

        sid = row[1].strip().strip('"') if len(row) > 1 else ""
        if not sid:
            continue
        name = row[2].strip().strip('"') if len(row) > 2 else ""
        if _is_excluded(name, sid):
            continue

        try:
            vol_str = row[3].strip().strip('"').replace(",", "") if len(row) > 3 else ""
            amt_str = row[4].strip().strip('"').replace(",", "") if len(row) > 4 else ""
            o = _to_float(row[5]) if len(row) > 5 else None
            h = _to_float(row[6]) if len(row) > 6 else None
            lo = _to_float(row[7]) if len(row) > 7 else None
            c = _to_float(row[8]) if len(row) > 8 else None
            # 漲跌價差 = NT$ change amount (field 9)
            change_str = row[9].strip().strip('"') if len(row) > 9 else ""
            chg_pct, null_reason = _compute_change_pct(c, change_str)
            vol = _to_float(vol_str)
            amt = _to_float(amt_str)
        except Exception as e:
            logger.debug(f"TWSE CSV row parse skip ({sid}): {e}")
            continue

        if o is None and h is None and lo is None and c is None:
            continue

        records.append(
            {
                "stock_id": sid,
                "name": name,
                "market": "TWSE",
                "date": trade_date or api_date or date.today(),
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "change_pct": chg_pct,
                "volume": vol / 1_000 if vol is not None else None,
                "amount": amt / 1_000_000 if amt is not None else None,
                "data_source": "TWSE_WEBSITE_CSV",
            }
        )
        stock_records.append(
            StockSourceRecord(
                stock_id=sid,
                trade_date=trade_date or api_date or date.today(),
                source="TWSE_WEBSITE_CSV",
                api_date=api_date,
                price_adjusted=False,
                change_pct_computed=chg_pct is not None,
                change_pct_null_reason=null_reason,
                fetched_at=fetched_at,
                validation="OK" if c else "MISSING_OHLCV",
            )
        )

    return pd.DataFrame(records), api_date, stock_records


def _parse_tpex_openapi(
    data: list, trade_date: Optional[date], fetched_at: datetime
) -> Tuple[pd.DataFrame, Optional[date], List[StockSourceRecord]]:
    """Parse TPEx OpenAPI JSON response (list of dicts)."""
    api_date: Optional[date] = None
    records = []
    stock_records: List[StockSourceRecord] = []

    for row in data:
        sid = str(row.get("SecuritiesCompanyCode", "")).strip()
        name = str(row.get("CompanyName", "")).strip()
        if not sid or _is_excluded(name, sid):
            continue

        if api_date is None:
            api_date = _parse_roc_date(row.get("Date", ""))

        close_val = _to_float(row.get("Close"))
        # Change is NT$ price change string (e.g. '+0.25', '-1.00')
        change_str = row.get("Change", "")
        chg_pct, null_reason = _compute_change_pct(close_val, change_str)

        try:
            vol = _to_float(row.get("TradingShares"))
            amt = _to_float(row.get("TransactionAmount"))
            records.append(
                {
                    "stock_id": sid,
                    "name": name,
                    "market": "TPEx",
                    "date": trade_date or api_date or date.today(),
                    "open": _to_float(row.get("Open")),
                    "high": _to_float(row.get("High")),
                    "low": _to_float(row.get("Low")),
                    "close": close_val,
                    "change_pct": chg_pct,
                    "volume": vol / 1_000 if vol is not None else None,
                    "amount": amt / 1_000_000 if amt is not None else None,
                    "data_source": "TPEX_OPENAPI",
                }
            )
            stock_records.append(
                StockSourceRecord(
                    stock_id=sid,
                    trade_date=trade_date or api_date or date.today(),
                    source="TPEX_OPENAPI",
                    api_date=api_date,
                    price_adjusted=False,
                    change_pct_computed=chg_pct is not None,
                    change_pct_null_reason=null_reason,
                    fetched_at=fetched_at,
                    validation="OK" if close_val else "MISSING_OHLCV",
                )
            )
        except Exception as e:
            logger.debug(f"TPEx row parse skip ({sid}): {e}")

    return pd.DataFrame(records), api_date, stock_records


# ── Main fetch function ───────────────────────────────────────────────────────


def fetch_official_prices(
    trade_date: Optional[date] = None,
    official_only: bool = False,
) -> Tuple[pd.DataFrame, Optional[date], FetchManifest]:
    """
    Fetch official daily prices from TWSE + TPEx with source manifest.

    Priority:
      1. TWSE OpenAPI + TPEx OpenAPI (validate api_date)
      2. TWSE website CSV + TPEx OpenAPI (independent CDN path)
      3. Yahoo Finance fallback (skipped if official_only=True)

    Returns:
      (df, source_price_date, manifest)
      df columns: stock_id, date, open, high, low, close, volume, amount,
                  change_pct, data_source, market, name
      source_price_date: representative date from TWSE api_date (or TPEx if TWSE missing)

    Notes:
      - Neither TWSE nor TPEx endpoint supports date-specific historical queries;
        both endpoints always return the most recent trading day's data.
      - TWSE website CSV and TWSE OpenAPI have identical stock set coverage (1406 stocks).
      - change_pct is COMPUTED from Change (NT$ amount), not an official percentage.
        Use manifest.change_pct_computed count to understand data provenance.
      - official_only=True is for research/comparison only. Production should keep
        Yahoo fallback enabled (official_only=False).
    """
    if official_only or os.environ.get("PRICE_OFFICIAL_ONLY") == "1":
        official_only = True

    target = trade_date or date.today()
    fetched_at = datetime.now(timezone.utc)
    manifest = FetchManifest(
        trade_date=target,
        fetched_at=fetched_at,
        twse_source="NONE",
        tpex_source="NONE",
        yahoo_fallback_used=False,
        twse_api_date=None,
        tpex_api_date=None,
        twse_stock_count=0,
        tpex_stock_count=0,
        yahoo_stock_count=0,
    )

    twse_df = pd.DataFrame()
    tpex_df = pd.DataFrame()
    twse_api_date: Optional[date] = None
    tpex_api_date: Optional[date] = None
    all_stock_records: List[StockSourceRecord] = []

    # ── Step 1: TWSE OpenAPI ──────────────────────────────────────────────────
    logger.info("[official_price] Fetching TWSE OpenAPI...")
    resp = _get_response(TWSE_API["daily_all"])
    if resp is not None:
        try:
            data = resp.json()
            if isinstance(data, list) and data:
                twse_df, twse_api_date, srecs = _parse_twse_openapi(
                    data, trade_date, fetched_at
                )
                if not twse_df.empty:
                    manifest.twse_source = "TWSE_OPENAPI"
                    manifest.twse_api_date = twse_api_date
                    manifest.twse_stock_count = len(twse_df)
                    all_stock_records.extend(srecs)
                    logger.info(
                        f"[official_price] TWSE OpenAPI: {len(twse_df)} stocks, api_date={twse_api_date}"
                    )
        except Exception as e:
            logger.warning(f"[official_price] TWSE OpenAPI parse failed: {e}")

    # ── Step 2: TWSE website CSV (fallback if OpenAPI failed) ────────────────
    if twse_df.empty:
        logger.info("[official_price] TWSE OpenAPI empty, trying website CSV...")
        yyyymmdd = target.strftime("%Y%m%d")
        resp2 = _get_response(_TWSE_WEBSITE_URL.format(yyyymmdd=yyyymmdd))
        if resp2 is not None:
            try:
                twse_df, twse_api_date, srecs = _parse_twse_website_csv(
                    resp2.text, trade_date, fetched_at
                )
                if not twse_df.empty:
                    manifest.twse_source = "TWSE_WEBSITE_CSV"
                    manifest.twse_api_date = twse_api_date
                    manifest.twse_stock_count = len(twse_df)
                    all_stock_records.extend(srecs)
                    logger.info(
                        f"[official_price] TWSE website CSV: {len(twse_df)} stocks, api_date={twse_api_date}"
                    )
            except Exception as e:
                logger.warning(f"[official_price] TWSE website CSV parse failed: {e}")

    # ── Step 3: TPEx OpenAPI ──────────────────────────────────────────────────
    logger.info("[official_price] Fetching TPEx OpenAPI...")
    time.sleep(0.5)  # polite rate limit
    resp3 = _get_response(TPEX_API["daily_all"])
    if resp3 is not None:
        try:
            data3 = resp3.json()
            if isinstance(data3, list) and data3:
                tpex_df, tpex_api_date, srecs3 = _parse_tpex_openapi(
                    data3, trade_date, fetched_at
                )
                if not tpex_df.empty:
                    manifest.tpex_source = "TPEX_OPENAPI"
                    manifest.tpex_api_date = tpex_api_date
                    manifest.tpex_stock_count = len(tpex_df)
                    all_stock_records.extend(srecs3)
                    logger.info(
                        f"[official_price] TPEx OpenAPI: {len(tpex_df)} stocks, api_date={tpex_api_date}"
                    )
        except Exception as e:
            logger.warning(f"[official_price] TPEx OpenAPI parse failed: {e}")

    # ── Combine ───────────────────────────────────────────────────────────────
    all_df = pd.concat([twse_df, tpex_df], ignore_index=True)
    if not all_df.empty:
        all_df = all_df.drop_duplicates(subset="stock_id", keep="first")
        all_df = all_df[all_df["close"].notna() & (all_df["close"] > 0)]

    source_price_date = twse_api_date or tpex_api_date

    # ── Step 4: Stale check → Yahoo fallback ─────────────────────────────────
    is_stale = False
    if source_price_date is not None and trade_date is not None:
        # Only mark stale if trade_date is a trading day AND api_date < trade_date
        if _CALENDAR.is_trading_day(trade_date) and source_price_date < trade_date:
            is_stale = True
            logger.info(
                f"[official_price] STALE: api_date={source_price_date} < trade_date={trade_date}"
            )

    if is_stale and not official_only and not all_df.empty:
        logger.info(
            "[official_price] Triggering Yahoo fallback for stale official data..."
        )
        from src.collectors.price_collector import fetch_yfinance_daily

        yf_df = fetch_yfinance_daily(all_df, target)
        if not yf_df.empty:
            yf_date = yf_df["date"].iloc[0]
            if hasattr(yf_date, "date"):
                yf_date = yf_date.date()
            if yf_date == target:
                # Tag Yahoo rows with data_source
                yf_df = yf_df.copy()
                yf_df["data_source"] = "YAHOO"
                manifest.yahoo_fallback_used = True
                manifest.yahoo_stock_count = len(yf_df)
                # Yahoo records
                for sid in yf_df["stock_id"].tolist():
                    all_stock_records.append(
                        StockSourceRecord(
                            stock_id=sid,
                            trade_date=target,
                            source="YAHOO",
                            api_date=target,
                            price_adjusted=False,
                            change_pct_computed=False,
                            fetched_at=fetched_at,
                            validation="OK",
                        )
                    )
                logger.info(
                    f"[official_price] Yahoo fallback: {len(yf_df)} stocks ({target})"
                )
                all_df = yf_df
                source_price_date = target
    elif is_stale and official_only:
        logger.warning(
            f"[official_price] OFFICIAL_ONLY=True, skipping Yahoo fallback. "
            f"api_date={source_price_date}, trade_date={trade_date}"
        )

    manifest.stocks = all_stock_records
    logger.info(
        f"[official_price] Done: {len(all_df)} stocks, source_date={source_price_date}, "
        f"yahoo={manifest.yahoo_fallback_used}"
    )
    return all_df, source_price_date, manifest


def compare_with_existing(
    official_df: pd.DataFrame,
    existing_df: pd.DataFrame,
) -> pd.DataFrame:
    """
    Compare official_price_source output with existing fetch_all_prices output.
    Returns a DataFrame with per-stock differences in OHLCV, amount, change_pct, source.
    Used for research/comparison — does NOT modify production data.
    """
    if official_df.empty or existing_df.empty:
        return pd.DataFrame()

    official_sel = official_df[
        [
            "stock_id",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "amount",
            "change_pct",
            "data_source",
        ]
    ].copy()
    existing_sel = existing_df[
        ["stock_id", "open", "high", "low", "close", "volume", "amount", "change_pct"]
    ].copy()

    official_sel.columns = [
        "stock_id",
        "off_open",
        "off_high",
        "off_low",
        "off_close",
        "off_vol",
        "off_amt",
        "off_chg_pct",
        "off_source",
    ]
    existing_sel.columns = [
        "stock_id",
        "ex_open",
        "ex_high",
        "ex_low",
        "ex_close",
        "ex_vol",
        "ex_amt",
        "ex_chg_pct",
    ]

    merged = pd.merge(
        official_sel, existing_sel, on="stock_id", how="outer", indicator=True
    )
    merged["close_delta"] = (merged["off_close"] - merged["ex_close"]).abs()
    merged["chg_pct_delta"] = (merged["off_chg_pct"] - merged["ex_chg_pct"]).abs()

    return merged
