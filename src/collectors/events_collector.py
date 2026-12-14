"""
events_collector.py — 公司事件蒐集（TWSE 重訊公告）

資料來源：TWSE OpenAPI t187ap04_L（免費、無須金鑰）
寫入目標：company_events 資料表
"""

import logging
import time
from datetime import datetime, timezone
from typing import List, Optional

import requests

from config import HTTP_HEADERS, HTTP_RETRY, HTTP_TIMEOUT, TWSE_API

logger = logging.getLogger(__name__)

# TWSE 公告 event_type 對應（title 關鍵字 → 標準化類型）
_EVENT_TYPE_MAP = [
    ("配息", "dividend"),
    ("股利", "dividend"),
    ("現金增資", "capital_increase"),
    ("庫藏股", "buyback"),
    ("合併", "merger"),
    ("分割", "split"),
    ("下市", "delisting"),
    ("停止交易", "trading_halt"),
    ("重大訊息", "material_info"),
    ("財務報告", "financial_report"),
    ("股東會", "shareholder_meeting"),
    ("董事會", "board_meeting"),
]


def _classify_event_type(title: str) -> str:
    for keyword, etype in _EVENT_TYPE_MAP:
        if keyword in title:
            return etype
    return "announcement"


def fetch_twse_announcements() -> List[dict]:
    """
    從 TWSE t187ap04_L 抓取當日公告列表。

    回傳 list of dict，每筆包含：
    stock_id, title, event_type, event_id, published_at, source, source_quality
    """
    url = TWSE_API["announcements"]
    for attempt in range(HTTP_RETRY):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=HTTP_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
            break
        except Exception as e:
            logger.warning(f"[Attempt {attempt+1}] TWSE announcements GET failed: {e}")
            if attempt < HTTP_RETRY - 1:
                time.sleep(2**attempt)
            data = None

    if not data or not isinstance(data, list):
        logger.warning("TWSE announcements: empty or invalid response")
        return []

    results = []
    for row in data:
        stock_id = str(row.get("公司代號", row.get("Code", ""))).strip()
        if not stock_id:
            continue
        # API field has a trailing space: "主旨 " — strip all keys first
        title = str(row.get("主旨 ", row.get("主旨", row.get("Subject", "")))).strip()
        if not title:
            continue
        # Unique key from TWSE: use 序號 or fallback to hash of stock+title
        event_id = str(row.get("序號", row.get("SerialNumber", ""))).strip()
        if not event_id:
            import hashlib

            event_id = hashlib.md5(f"{stock_id}:{title}".encode()).hexdigest()[:16]

        # Date: TWSE returns ROC date like '115/12/14' or plain string
        pub_str = str(row.get("發言日期", row.get("Date", ""))).strip()
        pub_time_str = str(row.get("發言時間", row.get("Time", ""))).strip()
        published_at = _parse_twse_datetime(pub_str, pub_time_str)

        # Summary: TWSE 說明 field (plain text body), may be absent
        summary_raw = str(row.get("說明", row.get("Description", ""))).strip()
        summary = summary_raw[:2000] if summary_raw else None

        # Source URL: TWSE announcement deep-link by serial number
        seq = str(row.get("序號", row.get("SerialNumber", ""))).strip()
        source_url = (
            f"https://mops.twse.com.tw/mops/web/t05sr01_1?inpuType=stype&CO_ID={stock_id}"
            f"&YEAR={published_at.year if published_at else ''}"
            f"&SEQ_NO={seq}"
            if seq
            else None
        )

        results.append(
            {
                "stock_id": stock_id,
                "event_id": event_id,
                "event_type": _classify_event_type(title),
                "title": title,
                "summary": summary,
                "source": "TWSE",
                "source_url": source_url,
                "source_quality": "official",
                "published_at": published_at,
                "effective_date": published_at.date() if published_at else None,
                "fetched_at": datetime.now(timezone.utc),
            }
        )

    logger.info(f"TWSE announcements: {len(results)} records fetched")
    return results


def _parse_twse_datetime(date_str: str, time_str: str = "") -> Optional[datetime]:
    """Parse TWSE date '115/12/14' and optional time '09:30:00' → datetime."""
    try:
        parts = date_str.strip().split("/")
        if len(parts) == 3:
            year = int(parts[0]) + 1911
            month = int(parts[1])
            day = int(parts[2])
        elif len(date_str) == 8 and date_str.isdigit():
            # Gregorian: '20261213'
            year, month, day = int(date_str[:4]), int(date_str[4:6]), int(date_str[6:8])
        elif len(date_str) == 7 and date_str.isdigit():
            # ROC compact: '1151213' → ROC 115, month 12, day 13
            year = int(date_str[:3]) + 1911
            month = int(date_str[3:5])
            day = int(date_str[5:7])
        else:
            return None

        if time_str:
            ts = time_str.strip()
            if ":" in ts:
                t_parts = ts.split(":")
                hour = int(t_parts[0]) if len(t_parts) > 0 else 0
                minute = int(t_parts[1]) if len(t_parts) > 1 else 0
                second = int(t_parts[2]) if len(t_parts) > 2 else 0
            elif len(ts) == 6 and ts.isdigit():
                # HHMMSS compact: '214018'
                hour, minute, second = int(ts[:2]), int(ts[2:4]), int(ts[4:6])
            else:
                hour = minute = second = 0
        else:
            hour = minute = second = 0

        return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    except Exception:
        return None


def save_events(events: List[dict], session) -> int:
    """
    Upsert events into company_events table.
    Skips stocks not in our universe (FK guard).
    Uses raw SQL to avoid autoflush conflicts.
    Returns count of inserted rows.
    """
    from sqlalchemy import text

    inserted = 0
    skipped_fk = 0
    for ev in events:
        try:
            result = session.execute(
                text("""
                INSERT INTO company_events
                    (stock_id, event_id, event_type, title, summary,
                     source, source_url, source_quality,
                     published_at, effective_date, fetched_at)
                SELECT :sid, :eid, :etype, :title, :summary,
                       :source, :source_url, :source_quality,
                       :published_at, :effective_date, :fetched_at
                WHERE EXISTS (SELECT 1 FROM stocks WHERE stock_id = :sid)
                ON CONFLICT (stock_id, event_id, source) DO NOTHING
            """),
                {
                    "sid": ev["stock_id"],
                    "eid": ev["event_id"],
                    "etype": ev["event_type"],
                    "title": ev["title"],
                    "summary": ev.get("summary"),
                    "source": ev["source"],
                    "source_url": ev.get("source_url"),
                    "source_quality": ev["source_quality"],
                    "published_at": ev.get("published_at"),
                    "effective_date": ev.get("effective_date"),
                    "fetched_at": ev.get("fetched_at", datetime.now(timezone.utc)),
                },
            )
            if result.rowcount and result.rowcount > 0:
                inserted += 1
            else:
                skipped_fk += 1
        except Exception as e:
            logger.warning(f"[events] skip {ev.get('stock_id')}: {e}")
            session.rollback()
            continue

    session.commit()
    logger.info(
        f"company_events: {inserted} inserted, {skipped_fk} skipped (not in universe / duplicate)"
    )
    return inserted


def collect_and_save(session) -> dict:
    """Top-level entry point: fetch + save. Returns summary dict."""
    events = fetch_twse_announcements()
    inserted = save_events(events, session) if events else 0
    return {"fetched": len(events), "inserted": inserted}
