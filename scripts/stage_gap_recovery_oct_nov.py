"""
stage_gap_recovery_oct_nov.py — Phase 2 staging tool for Oct12–Nov20 DailyPrice gap recovery.

PURPOSE:
  329 TWSE stocks have no DailyPrice data between 2026-10-12 and 2026-11-20 (24 trading days).
  This tool fetches the missing data from TWSE STOCK_DAY (per-stock monthly report) and stores
  it in an isolated staging SQLite for validation before any production DB write.

SOURCE:
  TWSE STOCK_DAY: https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date=YYYYMM01&stockNo=XXXX
  Returns all trading days in the given month for one stock. We extract gap-period rows only.

STAGING ONLY:
  This script NEVER writes to production (data/platform.db) or Neon.
  Output is a standalone staging SQLite: <STAGING_DB_PATH> (default: /tmp/gap_recovery_staging.db).

SAFETY:
  - Dry-run is DEFAULT (--execute required to write to staging DB).
  - INSERT OR IGNORE — idempotent on (stock_id, date).
  - Validation: price > 0, date within gap range, no duplicate inserts.
  - Suspended stocks (TWSE returns stat != 'OK' or no rows) are automatically skipped and logged.
  - Rate limit: 2.0s per request to avoid TWSE throttling.

USAGE:
  # Dry-run: shows what would be inserted
  python scripts/stage_gap_recovery_oct_nov.py

  # Subset dry-run (first N stocks only)
  python scripts/stage_gap_recovery_oct_nov.py --limit 20

  # Actually write to staging DB
  python scripts/stage_gap_recovery_oct_nov.py --execute

  # Custom staging path
  python scripts/stage_gap_recovery_oct_nov.py --staging-db /path/to/staging.db --execute

DO NOT modify this script's behaviour. For production write, see Phase 3 authorization gate.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.database import get_session
from sqlalchemy import text

# ── Constants ─────────────────────────────────────────────────────────────────

TOOL_VERSION = "1.0.0"
GAP_START = date(2026, 10, 12)
GAP_END = date(2026, 11, 20)

# Official gap trading days from 0050 DailyPrice proxy (verified against production DB)
GAP_TRADING_DAYS: List[date] = [
    date(2026, 10, 12), date(2026, 10, 13), date(2026, 10, 14), date(2026, 10, 16),
    date(2026, 10, 21), date(2026, 10, 22), date(2026, 10, 28), date(2026, 10, 29),
    date(2026, 10, 30),
    date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4), date(2026, 11, 5),
    date(2026, 11, 6), date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 11),
    date(2026, 11, 12), date(2026, 11, 13), date(2026, 11, 16), date(2026, 11, 17),
    date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20),
]
GAP_DATE_SET = set(GAP_TRADING_DAYS)

# TWSE months to fetch (covers all gap dates)
MONTHS_TO_FETCH = [(2026, 10), (2026, 11)]

TWSE_URL = "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; TaiwanStockResearch/6.0 GapRecovery)"}
HTTP_TIMEOUT = 20
HTTP_RETRY = 3
RATE_LIMIT_S = 2.0

DEFAULT_STAGING_PATH = "/private/tmp/claude-501/-Users-alicetu-Desktop-Antigravity/0ed6b121-c38d-423d-aede-7d6ae302e9fc/scratchpad/gap_recovery_staging.db"

STAGING_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS daily_prices (
    stock_id TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL NOT NULL,
    volume REAL,
    amount REAL,
    source TEXT DEFAULT 'twse_stock_day_monthly',
    staged_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (stock_id, date)
);
CREATE TABLE IF NOT EXISTS staging_log (
    stock_id TEXT,
    month TEXT,
    status TEXT,
    rows_fetched INTEGER,
    rows_inserted INTEGER,
    note TEXT,
    logged_at TEXT DEFAULT (datetime('now'))
);
"""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _roc_to_date(roc_str: str) -> Optional[date]:
    try:
        parts = roc_str.strip().split("/")
        return date(int(parts[0]) + 1911, int(parts[1]), int(parts[2]))
    except Exception:
        return None


def _strip_num(s: str) -> Optional[float]:
    if not s or s.strip() in ("--", "-", "N/A", ""):
        return None
    try:
        return float(s.replace(",", "").replace("+", "").strip())
    except Exception:
        return None


def fetch_monthly(stock_id: str, year: int, month: int) -> Tuple[List[dict], str]:
    """
    Fetch one stock's monthly data from TWSE STOCK_DAY.
    Returns (rows_in_gap, status_string).
    rows_in_gap: list of dicts with keys: stock_id, date, open, high, low, close, volume, amount
    """
    date_param = f"{year}{month:02d}01"
    for attempt in range(HTTP_RETRY):
        try:
            r = requests.get(
                TWSE_URL,
                params={"response": "json", "date": date_param, "stockNo": stock_id},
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
                return [], f"FETCH_ERROR:{e}"

    if data.get("stat") != "OK":
        return [], f"STAT_NOT_OK:{data.get('stat','')}"
    rows_raw = data.get("data") or []
    if not rows_raw:
        return [], "NO_DATA"

    # Fields: [0]=date, [1]=vol, [2]=amount, [3]=open, [4]=high, [5]=low, [6]=close, [7]=change, [8]=tx_count
    gap_rows = []
    for row in rows_raw:
        if not isinstance(row, list) or len(row) < 7:
            continue
        d = _roc_to_date(row[0])
        if d is None or d not in GAP_DATE_SET:
            continue
        close = _strip_num(row[6])
        if close is None or close <= 0:
            continue  # suspended/halted this day
        open_ = _strip_num(row[3])
        high = _strip_num(row[4])
        low = _strip_num(row[5])
        vol_raw = _strip_num(row[1])
        amt_raw = _strip_num(row[2])
        gap_rows.append({
            "stock_id": stock_id,
            "date": d.isoformat(),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": round(vol_raw / 1_000, 3) if vol_raw is not None else None,
            "amount": round(amt_raw / 1_000_000, 6) if amt_raw is not None else None,
        })
    return gap_rows, f"OK:{len(gap_rows)}_gap_rows"


def get_missing_stocks() -> List[str]:
    """Return the 329 stock_ids missing from Oct12–Nov20 (confirmed from Neon)."""
    s = get_session()
    try:
        rows = s.execute(text("""
            SELECT s.stock_id FROM stocks s
            WHERE s.stock_id NOT IN (
                SELECT DISTINCT stock_id FROM daily_prices WHERE date BETWEEN '2026-10-12' AND '2026-11-20'
            )
            AND s.stock_id IN (SELECT DISTINCT stock_id FROM daily_prices WHERE date < '2026-10-12')
            AND s.stock_id IN (SELECT DISTINCT stock_id FROM daily_prices WHERE date > '2026-11-20')
            AND s.is_excluded = FALSE
            ORDER BY s.stock_id
        """)).fetchall()
        return [r.stock_id for r in rows]
    finally:
        s.close()


def init_staging_db(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(STAGING_CREATE_SQL)
    conn.commit()
    return conn


def run(args: argparse.Namespace) -> None:
    import warnings
    warnings.filterwarnings("ignore")

    print(f"[gap-recovery-staging v{TOOL_VERSION}]")
    print(f"  Gap period  : {GAP_START} to {GAP_END} ({len(GAP_TRADING_DAYS)} trading days)")
    print(f"  Staging DB  : {args.staging_db}")
    print(f"  Mode        : {'DRY-RUN' if not args.execute else 'EXECUTE → staging DB only'}")
    print(f"  Rate limit  : {RATE_LIMIT_S}s per API call")

    missing = get_missing_stocks()
    if args.limit:
        missing = missing[:args.limit]
        print(f"  Limit       : first {args.limit} stocks")
    print(f"  Stocks      : {len(missing)}")
    print()

    # Phase 2 safety check: confirm production DB is NOT the target
    prod_path = str(Path(__file__).resolve().parent.parent / "data" / "platform.db")
    if args.staging_db == prod_path:
        print("SAFETY ABORT: staging_db path matches production DB. Use a different path.")
        sys.exit(1)

    conn = init_staging_db(args.staging_db) if args.execute else None

    # Pre-check: existing rows in staging (for idempotency reporting)
    existing_count = 0
    if conn:
        existing_count = conn.execute("SELECT COUNT(*) FROM daily_prices").fetchone()[0]
        print(f"[staging] Existing rows in staging DB: {existing_count}")

    total_fetched = 0
    total_staged = 0
    skipped_stocks = []
    partial_stocks = []
    errors = []

    for i, sid in enumerate(missing):
        stock_rows: Dict[str, dict] = {}
        stock_status = []

        for year, month in MONTHS_TO_FETCH:
            rows, status = fetch_monthly(sid, year, month)
            stock_status.append(f"{year}-{month:02d}:{status}")
            for r in rows:
                key = r["date"]
                if key not in stock_rows:
                    stock_rows[key] = r

            if i < len(missing) - 1 or (year, month) != MONTHS_TO_FETCH[-1]:
                time.sleep(RATE_LIMIT_S)

        gap_rows = list(stock_rows.values())
        total_fetched += len(gap_rows)

        if len(gap_rows) == 0:
            skipped_stocks.append(sid)
        elif len(gap_rows) < len(GAP_TRADING_DAYS):
            partial_stocks.append((sid, len(gap_rows)))

        inserted_this_stock = 0
        if args.execute and conn and gap_rows:
            for r in gap_rows:
                try:
                    conn.execute("""
                        INSERT OR IGNORE INTO daily_prices
                            (stock_id, date, open, high, low, close, volume, amount, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'twse_stock_day_monthly')
                    """, (r["stock_id"], r["date"], r["open"], r["high"],
                          r["low"], r["close"], r["volume"], r["amount"]))
                    if conn.execute("SELECT changes()").fetchone()[0] > 0:
                        inserted_this_stock += 1
                except Exception as e:
                    errors.append(f"{sid}:{r['date']}:{e}")
            conn.execute("""
                INSERT INTO staging_log (stock_id, month, status, rows_fetched, rows_inserted)
                VALUES (?, ?, ?, ?, ?)
            """, (sid, str(MONTHS_TO_FETCH), " | ".join(stock_status), len(gap_rows), inserted_this_stock))
            conn.commit()
            total_staged += inserted_this_stock

        progress = f"[{i+1:3d}/{len(missing)}] {sid:>6} → fetched={len(gap_rows):2d} " \
                   f"{'staged='+str(inserted_this_stock) if args.execute else '(dry-run)'} | {' | '.join(stock_status)}"
        print(progress)

    if conn:
        conn.close()

    print()
    print("=" * 70)
    print("SUMMARY")
    print(f"  Stocks processed  : {len(missing)}")
    print(f"  Total rows fetched: {total_fetched}")
    print(f"  Total rows staged : {total_staged}")
    print(f"  Skipped (no data) : {len(skipped_stocks)} — {skipped_stocks[:10]}{'...' if len(skipped_stocks)>10 else ''}")
    print(f"  Partial (<24 days): {len(partial_stocks)}")
    for sid, n in partial_stocks[:10]:
        print(f"    {sid}: {n}/{len(GAP_TRADING_DAYS)} days")
    if errors:
        print(f"  Errors            : {len(errors)}")
        for e in errors[:5]:
            print(f"    {e}")

    max_rows = len(missing) * len(GAP_TRADING_DAYS)
    print(f"  Max possible rows : {max_rows:,} ({len(missing)} × {len(GAP_TRADING_DAYS)})")
    print(f"  API calls made    : ~{len(missing) * len(MONTHS_TO_FETCH)} (2 months × {len(missing)} stocks)")
    print()
    if args.execute:
        print(f"Staging DB : {args.staging_db}")
        print("Phase 3 checklist:")
        print("  [ ] Review skipped_stocks (may be legitimately suspended)")
        print("  [ ] Review partial_stocks (some dates may be halted)")
        print("  [ ] Compare staging vs production schemas")
        print("  [ ] Backup production SQLite + checksum")
        print("  [ ] Authorize Phase 3 write")
    else:
        print("Dry-run complete. No data written. Run with --execute to populate staging DB.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Stage Oct12–Nov20 gap recovery data")
    p.add_argument("--staging-db", default=DEFAULT_STAGING_PATH,
                   help="Path to staging SQLite (default: scratchpad)")
    p.add_argument("--execute", action="store_true",
                   help="Write to staging DB (default: dry-run)")
    p.add_argument("--limit", type=int, default=None,
                   help="Process only first N stocks (for testing)")
    args = p.parse_args()
    run(args)
