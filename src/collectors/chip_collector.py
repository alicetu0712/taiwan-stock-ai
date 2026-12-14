"""
chip_collector.py — 籌碼資料蒐集

蒐集：三大法人買賣超（外資、投信、自營商）、融資融券
資料來源：TWSE OpenAPI + TPEx OpenAPI
"""

import logging
import time
from datetime import date
from typing import Optional, Tuple

import pandas as pd
import requests

from config import (
    FINMIND_TOKEN,
    HTTP_HEADERS,
    HTTP_RETRY,
    HTTP_TIMEOUT,
    TPEX_API,
    TWSE_API,
)
from src.collectors.base import BaseCollector

logger = logging.getLogger(__name__)


def _get(url: str) -> Optional[list]:
    for attempt in range(HTTP_RETRY):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=HTTP_TIMEOUT)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.warning(f"[Attempt {attempt+1}] GET {url} failed: {e}")
            if attempt < HTTP_RETRY - 1:
                time.sleep(2**attempt)
    return None


def _parse_roc_date(roc_str: str) -> Optional[date]:
    """民國日期字串（如 '1130706'）→ 西元 date，失敗回傳 None。"""
    try:
        s = str(roc_str).strip()
        if len(s) < 7:
            return None
        return date(int(s[:3]) + 1911, int(s[3:5]), int(s[5:7]))
    except Exception:
        return None


def _parse_t86_date(date_str: str) -> Optional[date]:
    """Parse T86 Gregorian date string '20261211' → date."""
    try:
        s = str(date_str).strip()
        if len(s) != 8:
            return None
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except Exception:
        return None


def _parse_tpex_result_date(date_str: str) -> Optional[date]:
    """Parse TPEx result date string '115/12/11' → date."""
    try:
        parts = str(date_str).strip().split("/")
        if len(parts) != 3:
            return None
        return date(int(parts[0]) + 1911, int(parts[1]), int(parts[2]))
    except Exception:
        return None


def fetch_twse_institutional(
    for_date: Optional[date] = None,
) -> Tuple[pd.DataFrame, Optional[date]]:
    """
    TWSE 三大法人每日買賣超（上市）。回傳 (DataFrame, api_date)。

    Uses T86 endpoint which returns all three investors in a single call.
    for_date: fetch data for a specific date (default: latest available).
    """
    base_url = TWSE_API["institutional_t86"]
    params = "?response=json&selectType=ALL"
    if for_date is not None:
        params += f"&date={for_date.strftime('%Y%m%d')}"
    url = base_url + params

    for attempt in range(HTTP_RETRY):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=HTTP_TIMEOUT)
            resp.raise_for_status()
            payload = resp.json()
            break
        except Exception as e:
            logger.warning(f"[Attempt {attempt+1}] TWSE T86 GET failed: {e}")
            if attempt < HTTP_RETRY - 1:
                time.sleep(2**attempt)
            payload = None

    if not payload or payload.get("stat") != "OK":
        logger.warning(
            f"TWSE T86 returned no data (stat={payload.get('stat') if payload else 'None'})"
        )
        return pd.DataFrame(), None

    api_date = _parse_t86_date(payload.get("date", ""))
    rows = payload.get("data", [])

    # T86 field indices (0-indexed):
    # 0=code, 1=name, 4=外陸資買賣超, 10=投信買賣超, 11=自營商買賣超, 18=三大法人買賣超
    records = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 19:
            continue
        sid = str(row[0]).strip()
        if not sid:
            continue
        records.append(
            {
                "stock_id": sid,
                "market": "TWSE",
                "date": api_date or date.today(),
                "foreign_net": _to_float(row[4]),
                "trust_net": _to_float(row[10]),
                "dealer_net": _to_float(row[11]),
                "total_net": _to_float(row[18]),
            }
        )

    df = pd.DataFrame(records)
    if df.empty:
        return df, api_date
    for col in ["foreign_net", "trust_net", "dealer_net", "total_net"]:
        df[col] = df[col].fillna(0)
    logger.info(f"TWSE institutional: {len(df)} stocks (api_date={api_date})")
    return df, api_date


def fetch_tpex_institutional(
    for_date: Optional[date] = None,
) -> Tuple[pd.DataFrame, Optional[date]]:
    """
    TPEx 三大法人每日買賣超（上櫃）。回傳 (DataFrame, api_date)。

    Uses 3itrade_hedge_result.php which returns JSON with ROC date param.
    for_date: fetch data for a specific date (default: today).
    """
    target = for_date or date.today()
    roc_year = target.year - 1911
    roc_date_str = f"{roc_year}/{target.month:02d}/{target.day:02d}"

    base_url = TPEX_API["institutional_result"]
    url = f"{base_url}?l=zh-tw&o=json&d={roc_date_str}"

    for attempt in range(HTTP_RETRY):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=HTTP_TIMEOUT)
            resp.raise_for_status()
            # Guard against HTML error response
            if resp.content[:1] not in (b"{", b"["):
                logger.warning(f"TPEx result returned non-JSON (attempt {attempt+1})")
                if attempt < HTTP_RETRY - 1:
                    time.sleep(2**attempt)
                payload = None
                continue
            payload = resp.json()
            break
        except Exception as e:
            logger.warning(f"[Attempt {attempt+1}] TPEx result GET failed: {e}")
            if attempt < HTTP_RETRY - 1:
                time.sleep(2**attempt)
            payload = None

    if not payload or payload.get("stat") != "OK":
        logger.warning(f"TPEx result returned no data for {roc_date_str}")
        return pd.DataFrame(), None

    tables = payload.get("tables", [])
    if not tables:
        return pd.DataFrame(), None

    table = tables[0]
    api_date = _parse_tpex_result_date(table.get("date", ""))
    rows = table.get("data", [])

    # TPEx result field indices (0-indexed, 24 columns):
    # [0]=code, [1]=name
    # [2-4]  外資: buy, sell, net
    # [5-7]  投信: buy, sell, net
    # [8-10] 外資+投信合計: buy, sell, net  (subtotal — NOT dealer)
    # [11-13] 自營商(自行): buy, sell, net
    # [14-16] 自營商(避險): buy, sell, net
    # [17-19] 自營商合計: buy, sell, net
    # [20-22] unknown subtotal
    # [23]  三大法人買賣超合計 (true total = foreign + trust + all_dealer)
    # NOTE: dealer_net is derived as total[23] - foreign[4] - trust[7]
    records = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 24:
            continue
        sid = str(row[0]).strip()
        if not sid:
            continue
        f_net = _to_float(row[4]) or 0.0
        t_net = _to_float(row[7]) or 0.0
        total = _to_float(row[23]) or 0.0
        records.append(
            {
                "stock_id": sid,
                "market": "TPEx",
                "date": api_date or target,
                "foreign_net": f_net,
                "trust_net": t_net,
                "dealer_net": total - f_net - t_net,
                "total_net": total,
            }
        )

    df = pd.DataFrame(records)
    if df.empty:
        return df, api_date
    for col in ["foreign_net", "trust_net", "dealer_net", "total_net"]:
        df[col] = df[col].fillna(0)
    logger.info(f"TPEx institutional: {len(df)} stocks (api_date={api_date})")
    return df, api_date


def fetch_all_institutional(
    trade_date: Optional[date] = None,
) -> Tuple[pd.DataFrame, Optional[date]]:
    """合併上市 + 上櫃三大法人。回傳 (DataFrame, actual_source_date)。

    actual_source_date = API 實際回傳的資料日期（可能 != trade_date）。
    若 trade_date 與 actual_source_date 不符 → 拒絕入庫並回傳空 DataFrame，
    呼叫方應 fallback 至 DB 最近一日資料，勿強制覆蓋日期。
    """
    twse_df, twse_api_date = fetch_twse_institutional(for_date=trade_date)
    tpex_df, tpex_api_date = fetch_tpex_institutional(for_date=trade_date)
    df = pd.concat([twse_df, tpex_df], ignore_index=True)

    # TWSE 資料量更大，以其日期為主；TPEx 為備選
    actual_source_date = twse_api_date or tpex_api_date

    if trade_date and actual_source_date and trade_date != actual_source_date:
        logger.error(
            f"[DQ Gate] CHIP_DATE_MISMATCH: 要求 {trade_date} 的法人資料，"
            f"但 API 回傳 {actual_source_date}。"
            f"拒絕入庫，請等待 API 更新後重試。"
        )
        return pd.DataFrame(), actual_source_date

    if trade_date and not df.empty:
        df["date"] = trade_date

    logger.info(f"Total institutional data: {len(df)} stocks")
    return df, actual_source_date


def fetch_institutional_history_finmind(
    stock_id: str,
    start_date: str,
    end_date: Optional[str] = None,
) -> pd.DataFrame:
    """用 FinMind 取得個股法人歷史資料（用於趨勢分析）。"""
    if not FINMIND_TOKEN:
        return pd.DataFrame()
    try:
        from FinMind.data import DataLoader

        dl = DataLoader()
        dl.login_by_token(api_token=FINMIND_TOKEN)
        df = dl.taiwan_stock_institutional_investors(
            stock_id=stock_id,
            start_date=start_date,
            end_date=end_date or date.today().isoformat(),
        )
        if df.empty:
            return pd.DataFrame()

        df["date"] = pd.to_datetime(df["date"]).dt.date
        pivot = df.pivot_table(
            index="date",
            columns="name",
            values=["buy", "sell"],
            aggfunc="sum",
        ).reset_index()
        pivot.columns = [
            "_".join(str(c) for c in col).strip("_") if isinstance(col, tuple) else col
            for col in pivot.columns
        ]

        # 計算法人買賣超（使用標準化欄位名稱）
        result = pd.DataFrame()
        result["date"] = pivot["date"]
        result["stock_id"] = stock_id

        # 外資
        result["foreign_net"] = pivot.get(
            "buy_外陸資買賣超股數(不含外資自營商)", pd.Series(0, index=pivot.index)
        ) - pivot.get("sell_外陸資買賣超股數(不含外資自營商)", pd.Series(0, index=pivot.index))

        # 投信
        result["trust_net"] = pivot.get(
            "buy_投信買賣超股數", pd.Series(0, index=pivot.index)
        ) - pivot.get("sell_投信買賣超股數", pd.Series(0, index=pivot.index))

        result["total_net"] = result["foreign_net"] + result["trust_net"]
        return result

    except Exception as e:
        logger.warning(f"FinMind institutional history failed ({stock_id}): {e}")
        return pd.DataFrame()


def fetch_margin_trading(trade_date: Optional[date] = None) -> pd.DataFrame:
    """抓取融資融券資料（TWSE）。"""
    data = _get(TWSE_API["margin"])
    if not data:
        return pd.DataFrame()

    records = []
    for row in data:
        sid = str(row.get("Code", "")).strip()
        if not sid:
            continue
        try:
            records.append(
                {
                    "stock_id": sid,
                    "date": trade_date or date.today(),
                    "margin_buy": _to_float(row.get("Finance_Buy")),
                    "margin_sell": _to_float(row.get("Finance_Sell")),
                    "margin_balance": _to_float(row.get("Finance_Remain")),
                    "short_sell": _to_float(row.get("Short_Sell")),
                    "short_buy": _to_float(row.get("Short_Sell_Back")),
                    "short_balance": _to_float(row.get("Short_Remain")),
                }
            )
        except Exception as e:
            logger.debug(f"chip row parse skip: {e}")
            continue

    df = pd.DataFrame(records)
    for col in [
        "margin_buy",
        "margin_sell",
        "margin_balance",
        "short_sell",
        "short_buy",
        "short_balance",
    ]:
        if col in df.columns:
            df[col] = df[col].fillna(0)
    logger.info(f"Margin trading: {len(df)} stocks")
    return df


def _to_float(val) -> Optional[float]:
    if val is None:
        return None
    try:
        s = str(val).replace(",", "").strip()
        if s in ("--", "-", "", "N/A"):
            return None
        return float(s)
    except (ValueError, TypeError):
        return None


# ── 統一介面 ──────────────────────────────────────────────────


class ChipCollector(BaseCollector):
    """統一 Collector 介面。run() 回傳 CollectResult。"""

    name = "chip"

    def collect(self, trade_date: Optional[date] = None, **kwargs) -> pd.DataFrame:
        df, _ = fetch_all_institutional(trade_date)
        return df

    def validate(self, data: pd.DataFrame) -> tuple:
        if data is None or data.empty:
            return False, "institutional data is empty"
        required = {"stock_id", "foreign_net"}
        missing = required - set(data.columns)
        if missing:
            return False, f"missing columns: {missing}"
        return True, "ok"

    def parse(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        df["stock_id"] = df["stock_id"].astype(str).str.strip()
        for col in ("foreign_net", "trust_net", "dealer_net", "total_net"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        return df

    def save(self, df: pd.DataFrame, session) -> int:
        from src.database import InstitutionalData

        trade_date = df["date"].iloc[0] if "date" in df.columns else date.today()
        n = 0
        for _, row in df.iterrows():
            exists = (
                session.query(InstitutionalData)
                .filter_by(stock_id=row["stock_id"], date=trade_date)
                .first()
            )
            if not exists:
                session.add(
                    InstitutionalData(
                        stock_id=row["stock_id"],
                        date=trade_date,
                        foreign_net=row.get("foreign_net"),
                        trust_net=row.get("trust_net"),
                        dealer_net=row.get("dealer_net"),
                        total_net=row.get("total_net"),
                    )
                )
                n += 1
        session.commit()
        return n

    # run() 繼承自 BaseCollector — 回傳 CollectResult
