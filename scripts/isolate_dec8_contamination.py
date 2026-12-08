"""
Dec 8 Contamination Isolation Script
=====================================
Purpose: Mark Dec 8 forward_signals and recommendations as is_valid=False
         due to intraday data capture (11:08 CST, before 15:30 CST DATA_READY threshold).

ROOT CAUSE:
  - main.py called directly at 11:08 CST (bypassing DATA_READY guard)
  - daily_prices Dec 8 written with INSERT OR IGNORE (first-write-wins)
  - Captured OHLCV: close wrong for 10/11 tested stocks, volume ~41-67% of final

OFFICIAL CLOSE MISMATCHES (TWSE-verified, Dec 8):
  2548: DB=100.0, official=99.10 (Δ=+0.90)
  3443: DB=6460,  official=6390  (Δ=+70)
  1476: DB=395,   official=401.5 (Δ=-6.5, HIGH also wrong)
  1519: DB=516,   official=509   (Δ=+7, HIGH+LOW wrong)
  2395: DB=658,   official=654   (Δ=+4)
  ... and 5 more

ISOLATION APPROACH:
  - Set is_valid=False, invalid_reason="INTRADAY_CONTAMINATION_DEC8"
  - Do NOT delete records (audit trail preserved)
  - Apply to ALL Dec 8 forward_signals (close integrity cannot be assumed
    for the remaining 626 unverified stocks)
  - Apply to ALL Dec 8 recommendations (derived from same contaminated data)

USAGE:
  # Dry run (default) — shows what would be changed
  python scripts/isolate_dec8_contamination.py

  # Apply to Neon (requires explicit authorization)
  python scripts/isolate_dec8_contamination.py --apply-neon

  # Apply to SQLite local DB
  python scripts/isolate_dec8_contamination.py --apply-sqlite

AUTHORIZATION: Requires explicit user authorization before --apply-* flags.
"""

import argparse
import sys
from datetime import date
from pathlib import Path

CONTAMINATION_DATE = date(2026, 12, 8)
# locked_at range: 03:14-06:47 UTC (11:14-14:47 CST) — ALL before 15:30 CST DATA_READY threshold.
# Official close differs for TWSE-verified stocks (2548: used=100.0, official=99.10;
# 3443: used=6460, official=6390; 1476: used=395, official=401.5; etc.).
# SQLite Dec8 1950 rows = official 16:30 TWSE data; Neon 2007 rows = all intraday.
INVALID_REASON = "DATA_NOT_READY_DEC8: locked 11:14-14:47CST < 15:30 cutoff"
# Full basis: locked_at 03:14-06:47 UTC (11:14-14:47 CST), all before 15:30 CST
# DATA_READY threshold. SQLite official 16:30 data differs for 569/1950 stocks.


def _load_neon_url() -> str | None:
    env_file = Path(".env")
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("NEON_URL="):
                return line.partition("=")[2].strip().strip('"').strip("'")
    return None


def audit_neon(dry_run: bool = True) -> dict:
    """Audit and optionally mark Dec 8 Neon records as invalid."""
    import psycopg2

    neon_url = _load_neon_url()
    if not neon_url:
        return {"error": "NEON_URL not found"}

    conn = psycopg2.connect(neon_url)
    cur = conn.cursor()

    # Count affected records
    cur.execute(
        "SELECT COUNT(*) FROM forward_signals WHERE trade_date=%s AND is_valid=true",
        (CONTAMINATION_DATE,),
    )
    fs_count = cur.fetchone()[0]

    cur.execute(
        "SELECT COUNT(*) FROM recommendations WHERE date=%s AND is_valid=true",
        (CONTAMINATION_DATE,),
    )
    rec_count = cur.fetchone()[0]

    # Count duplicates
    cur.execute("""
        SELECT date, stock_id, COUNT(*) as cnt
        FROM recommendations WHERE date=%s
        GROUP BY date, stock_id HAVING COUNT(*) > 1
    """, (CONTAMINATION_DATE,))
    dups = cur.fetchall()

    result = {
        "mode": "DRY_RUN" if dry_run else "APPLY",
        "target_date": str(CONTAMINATION_DATE),
        "forward_signals_to_invalidate": fs_count,
        "recommendations_to_invalidate": rec_count,
        "duplicate_recommendation_groups": len(dups),
        "duplicate_detail": [(str(r[0]), r[1], r[2]) for r in dups],
    }

    if not dry_run:
        cur.execute(
            """UPDATE forward_signals
               SET is_valid=false, invalid_reason=%s
               WHERE trade_date=%s AND is_valid=true""",
            (INVALID_REASON, CONTAMINATION_DATE),
        )
        fs_updated = cur.rowcount

        cur.execute(
            """UPDATE recommendations
               SET is_valid=false, invalid_reason=%s
               WHERE date=%s AND is_valid=true""",
            (INVALID_REASON, CONTAMINATION_DATE),
        )
        rec_updated = cur.rowcount

        conn.commit()
        result["fs_updated"] = fs_updated
        result["rec_updated"] = rec_updated
        result["status"] = "APPLIED"
    else:
        result["status"] = "DRY_RUN_ONLY"

    conn.close()
    return result


def audit_sqlite(dry_run: bool = True) -> dict:
    """Audit and optionally mark Dec 8 SQLite records as invalid."""
    import sqlite3

    db_path = Path("data/platform.db")
    if not db_path.exists():
        return {"error": f"SQLite DB not found at {db_path}"}

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()

    cur.execute(
        "SELECT COUNT(*) FROM forward_signals WHERE trade_date=? AND is_valid=1",
        (str(CONTAMINATION_DATE),),
    )
    fs_count = cur.fetchone()[0]

    cur.execute(
        "SELECT COUNT(*) FROM recommendations WHERE date=? AND is_valid=1",
        (str(CONTAMINATION_DATE),),
    )
    rec_count = cur.fetchone()[0]

    result = {
        "mode": "DRY_RUN" if dry_run else "APPLY",
        "target_date": str(CONTAMINATION_DATE),
        "forward_signals_to_invalidate": fs_count,
        "recommendations_to_invalidate": rec_count,
    }

    if not dry_run:
        cur.execute(
            """UPDATE forward_signals
               SET is_valid=0, invalid_reason=?
               WHERE trade_date=? AND is_valid=1""",
            (INVALID_REASON, str(CONTAMINATION_DATE)),
        )
        fs_updated = cur.rowcount

        cur.execute(
            """UPDATE recommendations
               SET is_valid=0, invalid_reason=?
               WHERE date=? AND is_valid=1""",
            (INVALID_REASON, str(CONTAMINATION_DATE)),
        )
        rec_updated = cur.rowcount

        conn.commit()
        result["fs_updated"] = fs_updated
        result["rec_updated"] = rec_updated
        result["status"] = "APPLIED"
    else:
        result["status"] = "DRY_RUN_ONLY"

    conn.close()
    return result


def main():
    parser = argparse.ArgumentParser(description="Isolate Dec 8 contaminated signals")
    parser.add_argument("--apply-neon", action="store_true",
                        help="Apply to Neon (AUTHORIZATION REQUIRED)")
    parser.add_argument("--apply-sqlite", action="store_true",
                        help="Apply to local SQLite DB (AUTHORIZATION REQUIRED)")
    args = parser.parse_args()

    print("=" * 60)
    print("Dec 8 Contamination Isolation")
    print("=" * 60)
    print(f"Target date: {CONTAMINATION_DATE}")
    print(f"Reason: {INVALID_REASON[:80]}...")
    print()

    # Always run dry-run first
    print("--- Neon audit ---")
    neon_result = audit_neon(dry_run=not args.apply_neon)
    for k, v in neon_result.items():
        print(f"  {k}: {v}")

    print()
    print("--- SQLite audit ---")
    sqlite_result = audit_sqlite(dry_run=not args.apply_sqlite)
    for k, v in sqlite_result.items():
        print(f"  {k}: {v}")

    if not args.apply_neon and not args.apply_sqlite:
        print()
        print("DRY RUN COMPLETE. No changes made.")
        print("To apply: --apply-neon and/or --apply-sqlite (requires authorization)")
    else:
        print()
        print("ISOLATION APPLIED. Records marked is_valid=False.")
        print("Original OHLCV values preserved. Run dry-run to verify.")


if __name__ == "__main__":
    main()
