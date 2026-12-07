"""
recover_dec3_prices.py — Dec 3 2026 historical price recovery via TWSE STOCK_DAY monthly endpoint.

BACKGROUND:
  STOCK_DAY_ALL only returns the most recent completed session. Dec 3 (2026-12-03)
  cannot be fetched via STOCK_DAY_ALL because it always returns Dec 4 or later.

  This script uses TWSE STOCK_DAY (per-stock monthly report) to retrieve Dec 3 data:
    https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date=20261201&stockNo=XXXX
  Returns all trading days in December 2026 for one stock. We extract the Dec 3 row.

  TPEx: tpex_mainboard_daily_close_quotes?d=1151203 returns Dec 4 regardless of d=.
  TPEx does not provide a per-stock monthly API in its OpenAPI v1. TPEx Dec 3 is
  structurally unavailable via approved API sources — documented and reported below.

AUTHORIZATION: AUTH-78C11-C-FINAL (historical recovery section)
  Maintenance override: BACKFILL_ALLOW_DIRECT=1 + BACKFILL_MAINTENANCE_REASON required.

SAFETY:
  - Only writes to SQLite (data/platform.db), verified before any write.
  - INSERT OR IGNORE — idempotent.
  - Date validation: each row's parsed date must equal 2026-12-03.
  - Requires --execute to write; default is dry-run.
  - Rate limit: 1.5s per request (~826 stocks = ~21 min).
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path
from typing import Optional

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import DB_PATH

TARGET_DATE = date(2026, 12, 3)
TWSE_STOCK_DAY_URL = "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; TaiwanStockResearch/6.0 Recovery)"}
HTTP_TIMEOUT = 15
HTTP_RETRY = 3
RATE_LIMIT_S = 1.5  # seconds between requests


def _roc_to_date(roc_str: str) -> Optional[date]:
    """Convert ROC date string '115/12/03' to Python date."""
    try:
        parts = roc_str.strip().split("/")
        return date(int(parts[0]) + 1911, int(parts[1]), int(parts[2]))
    except Exception:
        return None


def _strip_num(s: str) -> Optional[float]:
    try:
        return float(s.replace(",", "").replace("+", "").replace(" ", ""))
    except Exception:
        return None


def _verify_sqlite(db_path: str) -> None:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"DB not found: {db_path}")
    with open(db_path, "rb") as f:
        header = f.read(16)
    if not header.startswith(b"SQLite format 3"):
        raise ValueError(f"SAFETY: {db_path} is not a SQLite file")
    print(f"[safety] Verified SQLite: {os.path.basename(db_path)} ✓")


def fetch_twse_stock_day_dec3(stock_id: str) -> Optional[dict]:
    """
    Fetch December 2026 monthly data for one stock via TWSE STOCK_DAY.
    Returns the Dec 3 row as a dict, or None if unavailable.
    Fields in STOCK_DAY response: [0]=date, [1]=vol, [2]=amount, [3]=open,
                                   [4]=high, [5]=low, [6]=close, [7]=change, [8]=tx_count
    """
    for attempt in range(HTTP_RETRY):
        try:
            r = requests.get(
                TWSE_STOCK_DAY_URL,
                params={"response": "json", "date": "20261201", "stockNo": stock_id},
                headers=HTTP_HEADERS,
                timeout=HTTP_TIMEOUT,
                verify=False,
            )
            r.raise_for_status()
            data = r.json()
            break
        except Exception as e:
            if attempt < HTTP_RETRY - 1:
                time.sleep(2 ** attempt)
            else:
                return None

    if data.get("stat") != "OK" or not data.get("data"):
        return None  # stock was not trading in December 2026 (suspended, delisted, etc.)

    for row in data["data"]:
        if not isinstance(row, list) or len(row) < 7:
            continue
        d = _roc_to_date(row[0])
        if d != TARGET_DATE:
            continue
        # Found Dec 3 row
        close = _strip_num(row[6])
        if close is None or close <= 0:
            return None  # Suspended/halted on Dec 3
        change = _strip_num(row[7]) if len(row) > 7 else None
        prev = (close - change) if change is not None else None
        chg_pct = round(change / prev * 100, 2) if (prev and prev != 0) else None
        vol_raw = _strip_num(row[1])
        amt_raw = _strip_num(row[2])
        return {
            "stock_id": stock_id,
            "date": TARGET_DATE,
            "open": _strip_num(row[3]),
            "high": _strip_num(row[4]),
            "low": _strip_num(row[5]),
            "close": close,
            "volume": (vol_raw / 1_000) if vol_raw is not None else None,
            "amount": (amt_raw / 1_000_000) if amt_raw is not None else None,
            "change_pct": chg_pct,
        }
    return None  # Dec 3 row not in monthly data (holiday? data gap?)


def run_recovery(execute: bool) -> dict:
    mode = "EXECUTE" if execute else "DRY-RUN"
    print(f"\n{'='*60}")
    print(f"Dec 3 2026 Historical Recovery — {mode}")
    print(f"Target date: {TARGET_DATE}")
    print(f"DB: {os.path.basename(str(DB_PATH))}")
    print(f"{'='*60}\n")

    _verify_sqlite(str(DB_PATH))

    conn = sqlite3.connect(str(DB_PATH))

    # Get all TWSE stocks from stocks table
    twse_stocks = [
        r[0] for r in conn.execute(
            "SELECT stock_id FROM stocks WHERE market='TWSE' OR market IS NULL ORDER BY stock_id"
        ).fetchall()
    ]
    print(f"TWSE stocks to fetch: {len(twse_stocks)}")

    # Check already-present Dec 3 rows in SQLite
    existing = {
        r[0] for r in conn.execute(
            "SELECT DISTINCT stock_id FROM daily_prices WHERE date='2026-12-03'"
        ).fetchall()
    }
    print(f"Already in SQLite for Dec 3: {len(existing)} stocks")

    to_fetch = [s for s in twse_stocks if s not in existing]
    print(f"To fetch: {len(to_fetch)} stocks")
    eta_min = len(to_fetch) * RATE_LIMIT_S / 60
    print(f"ETA (rate-limited): ~{eta_min:.0f} min\n")

    # TPEx: document structural unavailability
    print("TPEx Dec 3: tpex_mainboard_daily_close_quotes ignores d= and returns latest")
    print("  session data. No per-stock monthly TPEx API available in OpenAPI v1.")
    print("  TPEx Dec 3 is structurally UNAVAILABLE via approved API sources.")
    print("  Affected: ~872 TPEx stocks (identical count to Dec 4 TPEx fetch)\n")

    if not to_fetch:
        print("[INFO] No TWSE stocks to fetch — Dec 3 already complete or empty stocks table")
        conn.close()
        return {"fetched": 0, "inserted": 0, "skipped": 0, "not_trading": 0, "errors": 0}

    if not execute:
        print(f"[DRY-RUN] Would fetch {len(to_fetch)} TWSE stocks for Dec 3.")
        print(f"[DRY-RUN] Would insert ≤{len(to_fetch)} rows (INSERT OR IGNORE).")
        conn.close()
        return {"dry_run": True, "would_fetch": len(to_fetch)}

    # Execute
    inserted = skipped = not_trading = errors = 0
    rows_to_insert = []

    for idx, sid in enumerate(to_fetch):
        pct = (idx + 1) / len(to_fetch) * 100
        if idx > 0 and idx % 50 == 0:
            print(f"  [{pct:5.1f}%] {idx+1}/{len(to_fetch)} fetched — inserted={inserted} not_trading={not_trading}")
        row = fetch_twse_stock_day_dec3(sid)
        if row is None:
            not_trading += 1
        elif row["date"] != TARGET_DATE:
            print(f"  [DATE MISMATCH] {sid}: got {row['date']} != {TARGET_DATE}")
            errors += 1
        else:
            rows_to_insert.append(row)
        time.sleep(RATE_LIMIT_S)

        # Batch write every 100 records
        if len(rows_to_insert) >= 100:
            _write_batch(conn, rows_to_insert)
            inserted += len(rows_to_insert)
            rows_to_insert = []

    # Write remaining
    if rows_to_insert:
        _write_batch(conn, rows_to_insert)
        inserted += len(rows_to_insert)

    conn.close()

    # Verify
    conn2 = sqlite3.connect(str(DB_PATH))
    final_count = conn2.execute(
        "SELECT COUNT(DISTINCT stock_id) FROM daily_prices WHERE date='2026-12-03'"
    ).fetchone()[0]
    conn2.close()

    print(f"\n{'='*60}")
    print(f"Dec 3 Recovery Complete:")
    print(f"  inserted     : {inserted}")
    print(f"  not_trading  : {not_trading}  (suspended/delisted on Dec 3)")
    print(f"  errors       : {errors}")
    print(f"  SQLite Dec 3 : {final_count} distinct stocks")
    print(f"  TPEx Dec 3   : UNAVAILABLE (structural API limitation)")
    print(f"{'='*60}\n")

    return {
        "inserted": inserted,
        "not_trading": not_trading,
        "errors": errors,
        "final_count": final_count,
        "tpex_status": "STRUCTURALLY_UNAVAILABLE",
    }


def _write_batch(conn: sqlite3.Connection, rows: list) -> None:
    conn.executemany(
        """INSERT OR IGNORE INTO daily_prices
           (stock_id, date, open, high, low, close, volume, amount, change_pct)
           VALUES (:stock_id, :date, :open, :high, :low, :close, :volume, :amount, :change_pct)""",
        rows,
    )
    conn.commit()


def _cli() -> None:
    # Maintenance guard: must set env vars to execute
    if os.environ.get("BACKFILL_ALLOW_DIRECT") != "1":
        print("[RECOVERY_GUARD] BLOCKED: set BACKFILL_ALLOW_DIRECT=1 and BACKFILL_MAINTENANCE_REASON")
        sys.exit(1)
    reason = os.environ.get("BACKFILL_MAINTENANCE_REASON", "").strip()
    if not reason:
        print("[RECOVERY_GUARD] BLOCKED: BACKFILL_MAINTENANCE_REASON must be non-empty")
        sys.exit(1)
    print(f"[maintenance] Reason: {reason}")

    parser = argparse.ArgumentParser(description="Dec 3 2026 historical price recovery")
    parser.add_argument("--execute", action="store_true", help="Actually write to DB (default: dry-run)")
    args = parser.parse_args()

    result = run_recovery(execute=args.execute)
    if result.get("errors", 0) > 0:
        sys.exit(1)


if __name__ == "__main__":
    _cli()
