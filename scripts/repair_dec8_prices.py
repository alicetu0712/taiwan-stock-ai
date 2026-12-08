"""
Dec 8 Neon Price Repair Script
================================
Purpose: Push official 16:30 TWSE close data from SQLite to Neon for Dec 8.

ROOT CAUSE:
  - main.py at 11:08 CST wrote intraday OHLCV to Neon via INSERT OR IGNORE (first-write-wins)
  - 16:30 launchd run wrote official TWSE data to SQLite (1950 rows, all inserted fresh)
  - neon_sync wrapper used INSERT OR IGNORE → skipped existing Dec 8 rows → Neon stuck with wrong values
  - Controlled UPSERT condition (change_pct IS NOT NULL) too strict: TWSE sometimes returns
    official close WITHOUT change_pct (e.g., 2548 SQLite has correct close=99.10 but change_pct=None)

REPAIR STRATEGY:
  - Source: SQLite daily_prices Dec 8 (1950 rows = official 16:30 TWSE)
  - Target: Neon daily_prices Dec 8 (2007 rows = intraday wrong values)
  - Method: UPDATE Neon WHERE (stock_id, date) match SQLite rows
  - Scope: 1950 overlapping stocks only (not the 57 Neon-only ETF stocks)
  - Safety: pre-flight comparison, rehearsal DB, explicit --apply flag
  - No DELETE, no fabricated values, no unconditional overwrite

VERIFICATION MANIFEST (SQLite vs TWSE official for key stocks):
  2548: SQLite close=99.10, TWSE=99.10 ✓
  3443: SQLite close=6390.00, TWSE=6390 ✓
  1476: SQLite close=401.50, TWSE=401.5 ✓
  1519: SQLite close=509.00, TWSE=509.0 ✓
  2395: SQLite close=654.00, TWSE=654.0 ✓
  0050: SQLite close=91.30, TWSE monthly=91.3 ✓

USAGE:
  python3 scripts/repair_dec8_prices.py              # dry-run: show diff manifest
  python3 scripts/repair_dec8_prices.py --rehearsal  # apply to in-memory test DB
  python3 scripts/repair_dec8_prices.py --apply-neon # apply to Neon (AUTHORIZATION REQUIRED)
"""

import argparse
import sqlite3
import sys
from datetime import date
from pathlib import Path

REPAIR_DATE = date(2026, 12, 8)
SQLITE_DB = Path("data/platform.db")


def _load_neon_url() -> str | None:
    env_file = Path(".env")
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("NEON_URL="):
                return line.partition("=")[2].strip().strip('"').strip("'")
    return None


def load_sqlite_rows() -> list[dict]:
    """Load all Dec 8 rows from SQLite (official 16:30 TWSE data)."""
    conn = sqlite3.connect(str(SQLITE_DB))
    cur = conn.cursor()
    cur.execute("""
        SELECT stock_id, open, high, low, close, volume, amount, change_pct
        FROM daily_prices
        WHERE date = ?
        ORDER BY stock_id
    """, (str(REPAIR_DATE),))
    rows = []
    for r in cur.fetchall():
        rows.append({
            "stock_id": r[0],
            "open": r[1], "high": r[2], "low": r[3], "close": r[4],
            "volume": r[5], "amount": r[6], "change_pct": r[7],
        })
    conn.close()
    return rows


def compare_sqlite_neon(sqlite_rows: list[dict], cur) -> dict:
    """Compare SQLite rows against Neon; return manifest of differences."""
    sqlite_map = {r["stock_id"]: r for r in sqlite_rows}

    cur.execute("""
        SELECT stock_id, open, high, low, close, volume, amount, change_pct
        FROM daily_prices WHERE date = %s
        ORDER BY stock_id
    """, (str(REPAIR_DATE),))
    neon_rows = {r[0]: {"open": r[1], "high": r[2], "low": r[3], "close": r[4],
                         "volume": r[5], "amount": r[6], "change_pct": r[7]}
                 for r in cur.fetchall()}

    diffs = []
    skipped_sqlite_only = []
    skipped_neon_only = []

    for stock_id, s_row in sqlite_map.items():
        if stock_id not in neon_rows:
            skipped_sqlite_only.append(stock_id)
            continue
        n_row = neon_rows[stock_id]
        close_diff = abs(float(s_row["close"]) - float(n_row["close"])) if s_row["close"] and n_row["close"] else 0
        if close_diff > 0.001 or s_row["high"] != n_row["high"] or s_row["low"] != n_row["low"]:
            diffs.append({
                "stock_id": stock_id,
                "sqlite_close": s_row["close"], "neon_close": n_row["close"],
                "sqlite_high": s_row["high"], "neon_high": n_row["high"],
                "sqlite_low": s_row["low"], "neon_low": n_row["low"],
                "sqlite_volume": s_row["volume"], "neon_volume": n_row["volume"],
                "close_diff": close_diff,
            })

    for stock_id in neon_rows:
        if stock_id not in sqlite_map:
            skipped_neon_only.append(stock_id)

    return {
        "diffs_count": len(diffs),
        "diffs": diffs,
        "sqlite_only": skipped_sqlite_only,
        "neon_only": skipped_neon_only,
        "neon_only_count": len(skipped_neon_only),
    }


def apply_repair_neon(sqlite_rows: list[dict], cur, conn) -> dict:
    """UPDATE Neon rows where SQLite has different values. No DELETE."""
    sqlite_map = {r["stock_id"]: r for r in sqlite_rows}

    # Get existing Neon stock_ids for Dec 8
    cur.execute("SELECT stock_id FROM daily_prices WHERE date = %s", (str(REPAIR_DATE),))
    neon_stock_ids = {r[0] for r in cur.fetchall()}

    updated = 0
    skipped_match = 0
    skipped_no_neon = 0

    for stock_id, s_row in sqlite_map.items():
        if stock_id not in neon_stock_ids:
            skipped_no_neon += 1
            continue

        cur.execute("""
            UPDATE daily_prices
            SET open = %s, high = %s, low = %s, close = %s,
                volume = %s, amount = %s, change_pct = %s
            WHERE date = %s AND stock_id = %s
              AND (ABS(close - %s) > 0.001 OR ABS(high - %s) > 0.001 OR ABS(low - %s) > 0.001)
        """, (
            s_row["open"], s_row["high"], s_row["low"], s_row["close"],
            s_row["volume"], s_row["amount"], s_row["change_pct"],
            str(REPAIR_DATE), stock_id,
            s_row["close"], s_row["high"], s_row["low"],
        ))
        if cur.rowcount > 0:
            updated += 1
        else:
            skipped_match += 1

    conn.commit()
    return {
        "updated": updated,
        "skipped_already_correct": skipped_match,
        "skipped_not_in_neon": skipped_no_neon,
    }


def rehearsal_repair(sqlite_rows: list[dict]) -> dict:
    """Apply repair to in-memory SQLite DB as rehearsal."""
    # Create disposable in-memory DB with same schema
    conn = sqlite3.connect(":memory:")
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE daily_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
            close REAL, volume REAL, amount REAL, change_pct REAL
        )
    """)
    # Seed with "wrong" intraday values (simulating Neon state)
    for row in sqlite_rows[:10]:  # test with first 10 stocks
        # Simulate wrong intraday close (add 0.5 to close)
        cur.execute("""
            INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume, amount, change_pct)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (row["stock_id"], str(REPAIR_DATE),
              row["open"], row["high"], row["low"],
              row["close"] + 0.5,  # wrong intraday close
              row["volume"] * 0.5,  # partial volume
              row["amount"], None))
    conn.commit()

    # Apply repair using SQLite UPDATE (simulating psycopg2 UPDATE)
    updated = 0
    for row in sqlite_rows[:10]:
        cur.execute("""
            UPDATE daily_prices
            SET open=?, high=?, low=?, close=?, volume=?, amount=?, change_pct=?
            WHERE date=? AND stock_id=? AND ABS(close - ?) > 0.001
        """, (row["open"], row["high"], row["low"], row["close"],
              row["volume"], row["amount"], row["change_pct"],
              str(REPAIR_DATE), row["stock_id"], row["close"]))
        updated += cur.rowcount
    conn.commit()

    # Verify
    cur.execute("SELECT stock_id, close FROM daily_prices WHERE date=? ORDER BY stock_id", (str(REPAIR_DATE),))
    final = {r[0]: r[1] for r in cur.fetchall()}
    all_correct = all(
        abs(final[row["stock_id"]] - row["close"]) < 0.001
        for row in sqlite_rows[:10]
    )
    conn.close()
    return {"updated": updated, "all_correct": all_correct, "sample": list(final.items())[:5]}


def main():
    parser = argparse.ArgumentParser(description="Repair Dec 8 Neon daily_prices from SQLite official data")
    parser.add_argument("--apply-neon", action="store_true",
                        help="Apply repair to Neon (AUTHORIZATION REQUIRED)")
    parser.add_argument("--rehearsal", action="store_true",
                        help="Run rehearsal repair on in-memory test DB")
    args = parser.parse_args()

    print("=" * 60)
    print("Dec 8 Neon Price Repair")
    print("=" * 60)
    print(f"Date: {REPAIR_DATE}")
    print(f"Source: SQLite {SQLITE_DB}")
    print()

    # Load SQLite source data
    sqlite_rows = load_sqlite_rows()
    print(f"SQLite rows loaded: {len(sqlite_rows)}")

    if args.rehearsal:
        print("\n--- REHEARSAL (in-memory) ---")
        result = rehearsal_repair(sqlite_rows)
        print(f"  updated: {result['updated']}")
        print(f"  all_correct: {result['all_correct']}")
        print(f"  sample results: {result['sample']}")
        return

    # Connect to Neon for comparison
    neon_url = _load_neon_url()
    if not neon_url:
        print("ERROR: NEON_URL not found")
        sys.exit(1)

    import psycopg2
    conn = psycopg2.connect(neon_url)
    cur = conn.cursor()

    # Always compare first
    print("--- Comparison manifest ---")
    manifest = compare_sqlite_neon(sqlite_rows, cur)
    print(f"  Stocks with OHLCV differences: {manifest['diffs_count']}")
    print(f"  Stocks in Neon only (ETFs etc): {manifest['neon_only_count']}")
    print(f"  Stocks in SQLite only: {len(manifest['sqlite_only'])}")

    # Show top differences
    if manifest["diffs"]:
        print(f"\n  Top 15 differences by close_diff:")
        sorted_diffs = sorted(manifest["diffs"], key=lambda x: x["close_diff"], reverse=True)
        for d in sorted_diffs[:15]:
            print(f"    {d['stock_id']:8}: SQLite_C={d['sqlite_close']:.2f} Neon_C={d['neon_close']:.2f} "
                  f"Δ={d['close_diff']:.2f} SQLite_V={d['sqlite_volume']:.0f} Neon_V={d['neon_volume']:.0f}")

    if manifest["neon_only"][:5]:
        print(f"\n  Neon-only sample (not repaired): {manifest['neon_only'][:10]}")

    if not args.apply_neon:
        print("\nDRY RUN COMPLETE. No changes made.")
        print("Run with --rehearsal to test, then --apply-neon to apply (requires authorization).")
        conn.close()
        return

    # Apply repair
    print("\n--- APPLYING REPAIR TO NEON ---")
    result = apply_repair_neon(sqlite_rows, cur, conn)
    print(f"  updated: {result['updated']}")
    print(f"  skipped_already_correct: {result['skipped_already_correct']}")
    print(f"  skipped_not_in_neon: {result['skipped_not_in_neon']}")
    print("  REPAIR APPLIED.")

    # Post-repair verification for key stocks
    print("\n--- Post-repair verification ---")
    key_stocks = ['2548', '3443', '1476', '1519', '2395', '0050']
    cur.execute("""
        SELECT stock_id, close, change_pct FROM daily_prices
        WHERE date = %s AND stock_id = ANY(%s)
        ORDER BY stock_id
    """, (str(REPAIR_DATE), key_stocks))
    expected = {'2548': 99.10, '3443': 6390.0, '1476': 401.5, '1519': 509.0, '2395': 654.0, '0050': 91.30}
    for r in cur.fetchall():
        ok = "✓" if abs(float(r[1]) - expected.get(r[0], 0)) < 0.1 else "✗"
        print(f"  {r[0]:8}: close={r[1]:.2f} chg%={r[2]} {ok}")

    conn.close()


if __name__ == "__main__":
    main()
