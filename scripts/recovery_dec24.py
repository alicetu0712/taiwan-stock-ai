#!/usr/bin/env python3
"""
recovery_dec24.py — Dec 24 Neon Recovery (AUTH-DEC24-RECOVERY-01)

Recovers 2026-12-24 daily price data from local SQLite into Neon PostgreSQL.

Context
-------
The Dec 24 cron pipeline wrote 1,963 rows (official TWSE/TPEx data) to SQLite
via backfill_daily_prices_guarded.py at 08:30:49Z. The official pipeline (main.py)
then timed out, so only 651 Yahoo-sourced rows reached Neon. This script writes
the remaining universe ∩ SQLite ∩ ¬Neon rows to Neon.

Stock universe: Neon Dec 22 stock_ids (authoritative for dashboard).
Source:         local SQLite data/platform.db, date='2026-12-24'.
Target:         Neon PostgreSQL daily_prices — INSERT ... ON CONFLICT DO NOTHING.
Manifest:       artifacts/dec24_recovery/manifest_YYYYMMDDTHHMMSSZ.csv
                (prefix: dryrun_ for --dry-run mode)

Usage
-----
  # Preview — queries both DBs, no writes
  python3 scripts/recovery_dec24.py --dry-run

  # Execute — Neon-only write (SQLite already complete)
  python3 scripts/recovery_dec24.py --execute

  # Undo by manifest (precise per-row DELETE from Neon only)
  python3 scripts/recovery_dec24.py --rollback artifacts/dec24_recovery/manifest_XXX.csv

Safety constraints
------------------
- Both --dry-run and --execute require NEON_URL (fail-closed without it).
- Only touches date='2026-12-24'.  No other date, table, or column is modified.
- SQLite is NEVER written — it already contains 1,963 rows for Dec 24.
- Does NOT use sync_to_neon.py (avoids --days calendar-window contamination).
- Neon insert uses INSERT ... ON CONFLICT DO NOTHING RETURNING for exact tracking.
- Rollback is row-exact: only rows present in the manifest are deleted from Neon.
- Single controlled transaction for Neon (engine.begin()).
"""

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TARGET_DATE = "2026-12-24"

REPO_ROOT = Path(__file__).parent.parent
RECOVERY_DIR = REPO_ROOT.parent / "artifacts" / "dec24_recovery"
SQLITE_DB = REPO_ROOT / "data" / "platform.db"


# ---------------------------------------------------------------------------
# Source: load SQLite Dec 24 rows
# ---------------------------------------------------------------------------


def _load_sqlite_rows(db_path: Path) -> dict[str, dict]:
    """Return {stock_id: row_dict} for all Dec 24 rows in SQLite."""
    conn = sqlite3.connect(str(db_path))
    rows: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT stock_id, date, open, high, low, close, volume, amount, change_pct "
        "FROM daily_prices WHERE date=?",
        (TARGET_DATE,),
    ).fetchall():
        rows[r[0]] = {
            "stock_id": r[0],
            "date": r[1],
            "open": r[2],
            "high": r[3],
            "low": r[4],
            "close": r[5],
            "volume": r[6],
            "amount": r[7],
            "change_pct": r[8],
        }
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# Universe and existing Neon state
# ---------------------------------------------------------------------------


def _require_neon_url() -> str:
    url = os.environ.get("NEON_URL", "")
    if not url:
        print(
            "ERROR: NEON_URL is required for both --dry-run and --execute. "
            "Set NEON_URL and retry.",
            file=sys.stderr,
        )
        sys.exit(1)
    return url


def _query_neon(url: str, sql: str, params: dict | None = None) -> list:
    import sqlalchemy

    engine = sqlalchemy.create_engine(url)
    with engine.connect() as conn:
        result = conn.execute(sqlalchemy.text(sql), params or {})
        rows = result.fetchall()
    engine.dispose()
    return rows


def _get_neon_dec22_universe(url: str) -> set[str]:
    """Stock_ids present in Neon on Dec 22 — authoritative dashboard universe."""
    try:
        rows = _query_neon(
            url,
            "SELECT DISTINCT stock_id FROM daily_prices WHERE date = '2026-12-22'",
        )
        return {r[0] for r in rows}
    except Exception as exc:
        print(f"[neon] ERROR querying Dec 22 universe: {exc}", file=sys.stderr)
        raise


def _get_neon_dec24_existing(url: str) -> set[str]:
    """Stock_ids already present in Neon for Dec 24 (651 Yahoo rows)."""
    try:
        rows = _query_neon(
            url,
            "SELECT DISTINCT stock_id FROM daily_prices WHERE date = '2026-12-24'",
        )
        return {r[0] for r in rows}
    except Exception as exc:
        print(f"[neon] ERROR querying Dec 24 existing: {exc}", file=sys.stderr)
        raise


# ---------------------------------------------------------------------------
# Build insertion set
# ---------------------------------------------------------------------------


def build_insert_rows(
    universe: set[str],
    neon_existing: set[str],
    sqlite_rows: dict[str, dict],
) -> tuple[list[dict], list[dict]]:
    """
    Returns (insert_rows, skip_rows).

    INSERT:  in universe + in SQLite + NOT already in Neon Dec 24
    SKIP:    everything else (already in Neon, not in SQLite, not in universe)
    """
    insert_rows: list[dict] = []
    skip_rows: list[dict] = []

    # Walk universe: decide fate of each stock
    for sid in universe:
        if sid in neon_existing:
            action = "SKIP_ALREADY_IN_NEON"
            base = sqlite_rows.get(sid, {"stock_id": sid, "date": TARGET_DATE})
            skip_rows.append({**base, "_action": action})
        elif sid in sqlite_rows:
            insert_rows.append({**sqlite_rows[sid], "_action": "INSERT"})
        else:
            # In universe but no Dec 24 data in either DB
            skip_rows.append(
                {"stock_id": sid, "date": TARGET_DATE, "_action": "SKIP_NO_SOURCE"}
            )

    # SQLite stocks outside universe
    for sid, row in sqlite_rows.items():
        if sid not in universe:
            skip_rows.append({**row, "_action": "SKIP_NOT_IN_UNIVERSE"})

    return insert_rows, skip_rows


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

MANIFEST_FIELDS = [
    "stock_id",
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "change_pct",
    "_action",
]


def write_manifest(
    insert_rows: list[dict],
    skip_rows: list[dict],
    dry_run: bool,
) -> Path:
    RECOVERY_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = "dryrun_" if dry_run else ""
    path = RECOVERY_DIR / f"manifest_{prefix}{ts}.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in insert_rows + skip_rows:
            writer.writerow(row)
    return path


# ---------------------------------------------------------------------------
# Neon insert
# ---------------------------------------------------------------------------


def insert_neon(
    insert_rows: list[dict],
    url: str,
) -> tuple[list[dict], int]:
    """
    Single transaction INSERT ... ON CONFLICT DO NOTHING RETURNING.
    Returns (actually_inserted_rows, skipped_conflict).
    Raises on any error — caller should not catch (transaction rolls back).
    """
    import sqlalchemy

    engine = sqlalchemy.create_engine(url)
    actually_inserted: list[dict] = []
    skipped = 0
    with engine.begin() as conn:
        for row in insert_rows:
            result = conn.execute(
                sqlalchemy.text("""
                    INSERT INTO daily_prices
                      (stock_id, date, open, high, low, close, volume, amount, change_pct)
                    VALUES
                      (:stock_id, :date, :open, :high, :low, :close,
                       :volume, :amount, :change_pct)
                    ON CONFLICT (stock_id, date) DO NOTHING
                    RETURNING stock_id, date
                """),
                {
                    k: row[k]
                    for k in (
                        "stock_id",
                        "date",
                        "open",
                        "high",
                        "low",
                        "close",
                        "volume",
                        "amount",
                        "change_pct",
                    )
                },
            )
            if result.fetchone():
                actually_inserted.append(row)
            else:
                skipped += 1
    engine.dispose()
    return actually_inserted, skipped


# ---------------------------------------------------------------------------
# Rollback
# ---------------------------------------------------------------------------


def rollback(manifest_path: Path, url: str) -> None:
    """
    Delete only rows listed in manifest with _action=INSERT from Neon.
    SQLite is not modified (it was never written by this script).
    """
    to_delete: list[tuple[str, str]] = []
    with open(manifest_path, newline="", encoding="utf-8") as f:
        for rec in csv.DictReader(f):
            if rec.get("_action") == "INSERT":
                to_delete.append((rec["stock_id"], rec["date"]))

    if not to_delete:
        print("[rollback] No INSERT rows in manifest — nothing to delete.")
        return

    import sqlalchemy

    engine = sqlalchemy.create_engine(url)
    neon_deleted = 0
    with engine.begin() as conn:
        for sid, d in to_delete:
            result = conn.execute(
                sqlalchemy.text(
                    "DELETE FROM daily_prices WHERE stock_id=:sid AND date=:d"
                ),
                {"sid": sid, "d": d},
            )
            neon_deleted += result.rowcount
    engine.dispose()
    print(f"[rollback] Neon: deleted {neon_deleted} rows for {TARGET_DATE}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dec 24 Neon price recovery")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--execute", action="store_true")
    group.add_argument("--rollback", metavar="MANIFEST_CSV")
    parser.add_argument(
        "--db-path",
        default=str(SQLITE_DB),
        help="SQLite DB path (default: data/platform.db)",
    )
    args = parser.parse_args(argv)

    neon_url = _require_neon_url()

    # --- Rollback ---
    if args.rollback:
        manifest_path = Path(args.rollback)
        if not manifest_path.exists():
            print(f"ERROR: manifest not found: {manifest_path}", file=sys.stderr)
            return 1
        rollback(manifest_path, neon_url)
        return 0

    db_path = Path(args.db_path)

    # Universe and existing Neon state
    print("[neon] Querying Dec 22 universe …")
    universe = _get_neon_dec22_universe(neon_url)
    print(f"[universe] Neon Dec 22: {len(universe)} stocks")

    print("[neon] Querying Dec 24 existing …")
    neon_existing = _get_neon_dec24_existing(neon_url)
    print(f"[neon]   Dec 24 existing: {len(neon_existing)} stocks")

    # SQLite source
    print("[sqlite] Loading Dec 24 rows …")
    sqlite_rows = _load_sqlite_rows(db_path)
    print(f"[sqlite]   Dec 24 rows: {len(sqlite_rows)}")

    insert_rows, skip_rows = build_insert_rows(universe, neon_existing, sqlite_rows)

    skip_counts: dict[str, int] = {}
    for r in skip_rows:
        skip_counts[r["_action"]] = skip_counts.get(r["_action"], 0) + 1

    print(f"[plan] INSERT: {len(insert_rows)}  SKIP: {len(skip_rows)}")
    for action, count in sorted(skip_counts.items()):
        print(f"  {action}: {count}")

    if args.dry_run:
        manifest_path = write_manifest(insert_rows, skip_rows, dry_run=True)
        print(f"[manifest] Written: {manifest_path}")
        print("[dry-run] No writes performed. STOP.")
        return 0

    # Execute: Neon only
    print(f"[neon] Inserting {len(insert_rows)} rows …")
    neon_actual, neon_conflict = insert_neon(insert_rows, neon_url)
    print(f"[neon]   inserted={len(neon_actual)} skipped_conflict={neon_conflict}")

    # Manifest from RETURNING results
    neon_actual_sids = {r["stock_id"] for r in neon_actual}
    conflict_skipped = [
        {**r, "_action": "SKIP_CONFLICT_ON_INSERT"}
        for r in insert_rows
        if r["stock_id"] not in neon_actual_sids
    ]
    manifest_path = write_manifest(
        neon_actual, skip_rows + conflict_skipped, dry_run=False
    )
    print(f"[manifest] Written: {manifest_path}")

    print(
        f"\n[summary] date={TARGET_DATE} "
        f"neon_new={len(neon_actual)} "
        f"manifest={manifest_path.name}"
    )
    return 0 if len(neon_actual) > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
