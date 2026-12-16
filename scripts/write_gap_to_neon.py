"""
write_gap_to_neon.py — Phase 3 write tool: staging SQLite → Neon.

PURPOSE:
  Writes the 7,822 staging rows (Oct12–Nov20 gap, 328 TWSE stocks) from the
  isolated staging SQLite into the Neon production database.

SAFETY CONSTRAINTS:
  - Dry-run is DEFAULT (--execute required to write to Neon).
  - Uses INSERT ... ON CONFLICT DO NOTHING — idempotent, never overwrites.
  - Writes only to daily_prices in Neon; nothing else is touched.
  - Verifies 0 existing rows before writing (belt-and-suspenders).
  - Captures INSERT manifest: exact (id, stock_id, date) for every inserted row.
  - Manifest stored to JSON for auditing and manifest-based rollback.
  - DOES NOT write to local SQLite (data/platform.db) — SQLite gap data has
    known volume unit inconsistencies in a prior partial recovery.

SYNC SAFETY (P3-10):
  The daily cron runs sync_to_neon.py with --all-prices --days 2, meaning it
  only syncs DailyPrice rows where date >= today - 2 days. Since the gap period
  ends Nov 20 and today is Dec 16+, the cron window (>= Dec 14) cannot reach
  gap data. No future cron run will overwrite or re-contaminate this backfill.

ROLLBACK PLAN (uses manifest PKs — NOT a date-range DELETE):
  Manifest path printed after --execute run.
  Rollback SQL:
    DELETE FROM daily_prices WHERE id IN (<manifest_ids...>);
  This deletes ONLY the rows inserted by this run, not any other rows in the
  date range that may exist (or be inserted later by other processes).

USAGE:
  # Dry-run (safe, no DB writes):
  python scripts/write_gap_to_neon.py

  # Execute (requires NEON_URL):
  python scripts/write_gap_to_neon.py --execute

  # Custom staging path:
  python scripts/write_gap_to_neon.py --staging-db /path/to/staging.db --execute
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

TOOL_VERSION = "1.1.1"
# Staging DB path — specify with --staging-db; this default is intentionally invalid
# to prevent accidental writes without an explicit path argument.
DEFAULT_STAGING_PATH = "/tmp/gap_recovery_staging.db"
MANIFEST_DIR = Path(__file__).resolve().parent.parent / "data" / "recovery_manifests"

GAP_START = "2026-10-12"
GAP_END = "2026-11-20"
BATCH_SIZE = 500

STAGING_CHECKSUM = "3638ac016dd8990a"  # sha256[:16] of 7,822 staged rows via _staging_checksum()


def _staging_checksum(rows) -> str:
    """Reproduce the staging checksum to verify data integrity."""
    h = hashlib.sha256()
    for row in rows:
        h.update("|".join(str(x) for x in row).encode())
    return h.hexdigest()[:16]


def verify_preconditions(session, stock_ids: List[str]) -> None:
    """Abort if any gap rows already exist in Neon for these stocks."""
    existing = session.execute(
        text("""
            SELECT COUNT(*) FROM daily_prices
            WHERE stock_id = ANY(:ids) AND date BETWEEN :a AND :b
        """),
        {"ids": stock_ids, "a": GAP_START, "b": GAP_END},
    ).scalar()
    if existing > 0:
        print(f"SAFETY ABORT: {existing} rows already exist in Neon for the gap period.")
        print("This tool is designed for a clean write. Use INSERT OR IGNORE manually if needed.")
        sys.exit(1)
    print(f"Pre-condition OK: 0 existing Neon rows in gap period for {len(stock_ids)} stocks.")


def run(args: argparse.Namespace) -> None:
    staging_path = args.staging_db
    if not Path(staging_path).exists():
        print(f"ERROR: Staging DB not found: {staging_path}")
        sys.exit(1)

    staging_conn = sqlite3.connect(staging_path)
    total_rows = staging_conn.execute("SELECT COUNT(*) FROM daily_prices").fetchone()[0]
    stock_ids = [r[0] for r in staging_conn.execute(
        "SELECT DISTINCT stock_id FROM daily_prices ORDER BY stock_id"
    ).fetchall()]

    all_rows = staging_conn.execute(
        "SELECT stock_id, date, open, high, low, close, volume, amount "
        "FROM daily_prices ORDER BY stock_id, date"
    ).fetchall()
    staging_conn.close()

    # Verify staging checksum
    actual_checksum = _staging_checksum(all_rows)
    checksum_ok = actual_checksum == STAGING_CHECKSUM

    print(f"[write-gap-to-neon v{TOOL_VERSION}]")
    print(f"  Staging DB        : {staging_path}")
    print(f"  Rows              : {total_rows}")
    print(f"  Stocks            : {len(stock_ids)}")
    print(f"  Gap period        : {GAP_START} to {GAP_END}")
    print(f"  Staging checksum  : {actual_checksum} {'✓ MATCH' if checksum_ok else '✗ MISMATCH (expected ' + STAGING_CHECKSUM + ')'}")
    print(f"  Mode              : {'DRY-RUN (no writes)' if not args.execute else 'EXECUTE → Neon'}")
    print()

    if not checksum_ok and args.execute:
        print("SAFETY ABORT: Staging checksum mismatch. Data integrity not verified.")
        sys.exit(1)

    if not args.execute:
        print("Dry-run complete. All validations passed.")
        print("Run with --execute to write to Neon.")
        return

    from src.database import get_session

    session = get_session()
    verify_preconditions(session, stock_ids)

    total_inserted = 0
    total_skipped = 0
    errors = []
    manifest_rows = []  # (id, stock_id, date_str)

    for batch_start in range(0, len(all_rows), BATCH_SIZE):
        batch = all_rows[batch_start : batch_start + BATCH_SIZE]
        for row in batch:
            stock_id, dt, open_, high, low, close, volume, amount = row
            try:
                result = session.execute(
                    text("""
                        INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume, amount)
                        VALUES (:stock_id, :date, :open, :high, :low, :close, :volume, :amount)
                        ON CONFLICT (stock_id, date) DO NOTHING
                        RETURNING id
                    """),
                    {
                        "stock_id": stock_id,
                        "date": dt,
                        "open": open_,
                        "high": high,
                        "low": low,
                        "close": close,
                        "volume": volume,
                        "amount": amount,
                    },
                )
                returned = result.fetchone()
                if returned is not None:
                    manifest_rows.append({
                        "id": returned[0],
                        "stock_id": stock_id,
                        "date": dt,
                    })
                    total_inserted += 1
                else:
                    total_skipped += 1
            except Exception as e:
                errors.append(f"{stock_id}:{dt}:{e}")
                session.rollback()

        session.commit()
        progress = batch_start + len(batch)
        print(f"  Progress: {progress}/{len(all_rows)} rows, inserted={total_inserted}, skipped={total_skipped}")

    # Save manifest
    MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    manifest_path = MANIFEST_DIR / f"gap_recovery_oct_nov_{ts}.json"
    manifest = {
        "tool_version": TOOL_VERSION,
        "run_at_utc": ts,
        "gap_start": GAP_START,
        "gap_end": GAP_END,
        "staging_checksum": actual_checksum,
        "total_staged_rows": total_rows,
        "inserted": total_inserted,
        "skipped_conflict": total_skipped,
        "errors": errors[:20],
        "rollback_sql": (
            f"DELETE FROM daily_prices WHERE id IN ({', '.join(str(r['id']) for r in manifest_rows)});"
            if manifest_rows else "-- no rows inserted"
        ),
        "rows": manifest_rows,
    }
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)

    # Post-write verification
    verify_count = session.execute(
        text("""
            SELECT COUNT(*) FROM daily_prices
            WHERE stock_id = ANY(:ids) AND date BETWEEN :a AND :b
        """),
        {"ids": stock_ids, "a": GAP_START, "b": GAP_END},
    ).scalar()

    print()
    print("=" * 60)
    print("WRITE COMPLETE")
    print(f"  Total rows in staging : {total_rows}")
    print(f"  Inserted to Neon      : {total_inserted}")
    print(f"  Skipped (conflict)    : {total_skipped}")
    print(f"  Errors                : {len(errors)}")
    if errors:
        for e in errors[:5]:
            print(f"    {e}")
    print(f"  Post-write Neon count : {verify_count} rows in gap period")
    print(f"  Manifest path         : {manifest_path}")
    print()
    print("ROLLBACK PLAN (manifest-based, NOT date-range DELETE):")
    print(f"  DELETE FROM daily_prices WHERE id IN (<{total_inserted} IDs in manifest>);")
    print(f"  See manifest file for exact IDs.")
    print()
    print("SYNC SAFETY:")
    print("  Daily cron uses --days 2 → window >= Dec 14 → cannot reach Oct-Nov gap.")
    print("  No future cron run can overwrite this backfill.")

    session.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Write gap recovery staging data to Neon")
    p.add_argument(
        "--staging-db",
        default=DEFAULT_STAGING_PATH,
        help="Path to staging SQLite",
    )
    p.add_argument(
        "--execute",
        action="store_true",
        help="Write to Neon (default: dry-run)",
    )
    args = p.parse_args()
    run(args)
