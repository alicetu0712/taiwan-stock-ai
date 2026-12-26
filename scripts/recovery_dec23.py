#!/usr/bin/env python3
"""
recovery_dec23.py — Dec 23 Daily Price Recovery (AUTH-DEC23-RECOVERY-01)

Recovers 2026-12-23 daily price data from pre-preserved emergency artifacts into:
  1. SQLite  data/platform.db  — INSERT OR IGNORE
  2. Neon PostgreSQL           — INSERT ... ON CONFLICT DO NOTHING RETURNING (requires NEON_URL)

Stock universe: Neon daily_prices Dec 22 stock_ids (authoritative for dashboard).
Source: artifacts/dec23_emergency/ normalized CSVs (SHA256-verified).
Manifest: written to artifacts/dec23_recovery/manifest_YYYYMMDDTHHMMSSZ.csv.
          For --execute: written AFTER insertion from RETURNING results (actual rows only).
          For --dry-run: written from planned rows (prefix: dryrun_).

Usage
-----
  # Preview — no writes (requires NEON_URL for authoritative universe)
  python3 scripts/recovery_dec23.py --dry-run

  # Execute — writes to SQLite + Neon (requires NEON_URL)
  python3 scripts/recovery_dec23.py --execute

  # Undo by manifest (precise per-row DELETE, never deletes the full day)
  python3 scripts/recovery_dec23.py --rollback artifacts/dec23_recovery/manifest_XXX.csv

Safety constraints
------------------
- Both --dry-run and --execute require NEON_URL (fail-closed without it).
- Only touches date='2026-12-23'.  No other date, table, or column is modified.
- Does NOT use sync_to_neon.py (avoids Dec 18 contamination via --days window).
- Neon insert uses INSERT ... ON CONFLICT DO NOTHING RETURNING for exact tracking.
- Rollback is row-exact: only rows present in the manifest are removed.
- Single controlled transaction for Neon (engine.begin()).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TARGET_DATE = "2026-12-23"

REPO_ROOT = Path(__file__).parent.parent
ARTIFACTS_DIR = REPO_ROOT.parent / "artifacts" / "dec23_emergency"
RECOVERY_DIR = REPO_ROOT.parent / "artifacts" / "dec23_recovery"
SQLITE_DB = REPO_ROOT / "data" / "platform.db"

TWSE_NORMALIZED = ARTIFACTS_DIR / "twse_normalized_20261223T115636Z.csv"
TPEX_NORMALIZED = ARTIFACTS_DIR / "tpex_normalized_20261223T115650Z.csv"

EXPECTED_SHA256 = {
    "twse_normalized_20261223T115636Z.csv": "10c6a1bca6f7b80969e67b1ff6f40c2487e24c88afe179750a10c0145f98dfac",
    "tpex_normalized_20261223T115650Z.csv": "9d98349f6fa9763420b27da670a85959abbd6a5d8894a542c0b1f1fbc02f3fcc",
}

# ---------------------------------------------------------------------------
# SHA256 verification
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_artifacts() -> None:
    for name, expected in EXPECTED_SHA256.items():
        path = ARTIFACTS_DIR / name
        if not path.exists():
            raise FileNotFoundError(f"Artifact missing: {path}")
        actual = _sha256(path)
        if actual != expected:
            raise ValueError(
                f"SHA256 MISMATCH for {name}\n"
                f"  expected: {expected}\n"
                f"  actual:   {actual}"
            )
    print("[verify] Artifact SHA256 OK ✓")


# ---------------------------------------------------------------------------
# change_pct formula
# ---------------------------------------------------------------------------


def _compute_change_pct(close: float, change_amount: float) -> Optional[float]:
    """
    Formula: change_pct = change_amount / (close - change_amount) * 100

    Derivation: prev_close = close - change_amount
                change_pct = change_amount / prev_close * 100

    Source: TWSE raw CSV provides 漲跌價差 (change_amount) and 收盤價 (close).
    No percentage field exists in the raw TWSE website CSV.
    The normalized CSV's change_pct field was computed with this same formula
    during emergency preservation (2026-12-23 19:57 CST).
    """
    prev_close = close - change_amount
    if prev_close == 0:
        return None
    return round(change_amount / prev_close * 100, 4)


# ---------------------------------------------------------------------------
# Load artifacts → candidate rows
# ---------------------------------------------------------------------------


def _load_artifacts() -> list[dict]:
    """
    Load TWSE + TPEx normalized CSVs.  Returns all rows with valid OHLCV.
    Does not apply universe filtering (caller does that).
    """
    rows: list[dict] = []
    for path in [TWSE_NORMALIZED, TPEX_NORMALIZED]:
        with open(path, newline="", encoding="utf-8") as f:
            for rec in csv.DictReader(f):
                if not rec["open"] or rec["open"] in ("", "---", "None"):
                    continue
                try:
                    close = float(rec["close"])
                    change_amount = (
                        float(rec["change_amount"]) if rec["change_amount"] else 0.0
                    )
                    change_pct = _compute_change_pct(close, change_amount)
                except (ValueError, TypeError):
                    continue
                raw_vol = float(rec["volume"]) if rec["volume"] else None
                raw_amt = float(rec["amount"]) if rec["amount"] else None
                rows.append(
                    {
                        "stock_id": rec["stock_id"].strip(),
                        "date": TARGET_DATE,
                        "open": float(rec["open"]),
                        "high": float(rec["high"]),
                        "low": float(rec["low"]),
                        "close": close,
                        # Apply pipeline normalization: price_collector.py lines 109-110
                        "volume": raw_vol / 1_000 if raw_vol is not None else None,
                        "amount": raw_amt / 1_000_000 if raw_amt is not None else None,
                        "change_pct": change_pct,
                        "_source": rec["source"],
                        "_market": rec["market"],
                    }
                )
    return rows


# ---------------------------------------------------------------------------
# Universe: Neon Dec 22 stock_ids
# ---------------------------------------------------------------------------


def _get_neon_dec22_universe() -> set[str]:
    """
    Query Neon for stock_ids present on Dec 22 (the reference day).
    Returns empty set if NEON_URL is not configured or query fails.
    """
    neon_url = os.environ.get("NEON_URL", "")
    if not neon_url:
        return set()
    try:
        import sqlalchemy

        engine = sqlalchemy.create_engine(neon_url)
        with engine.connect() as conn:
            result = conn.execute(
                sqlalchemy.text(
                    "SELECT DISTINCT stock_id FROM daily_prices WHERE date = '2026-12-22'"
                )
            )
            sids = {row[0] for row in result}
        engine.dispose()
        return sids
    except Exception as exc:
        print(f"[neon] WARNING: could not query Dec 22 universe: {exc}")
        return set()


def _get_sqlite_dec22_universe(db_path: Path) -> set[str]:
    """Fallback: SQLite Dec 22 universe (used for dry-run when Neon returns empty)."""
    conn = sqlite3.connect(str(db_path))
    sids = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT stock_id FROM daily_prices WHERE date='2026-12-22'"
        ).fetchall()
    }
    conn.close()
    return sids


# ---------------------------------------------------------------------------
# Build insertion set
# ---------------------------------------------------------------------------


def build_insert_rows(
    universe: set[str],
) -> tuple[list[dict], list[dict]]:
    """
    Returns (insert_rows, skip_rows).
    insert_rows: in-universe + has OHLCV, _action=INSERT
    skip_rows:   in-universe but no OHLCV, or not in universe
    """
    all_rows = _load_artifacts()
    insert_rows, skip_rows = [], []
    seen: set[str] = set()

    for row in all_rows:
        sid = row["stock_id"]
        if sid not in universe:
            skip_rows.append({**row, "_action": "SKIP_NOT_IN_NEON_UNIVERSE"})
            continue
        if sid in seen:
            skip_rows.append({**row, "_action": "SKIP_DUPLICATE"})
            continue
        seen.add(sid)
        insert_rows.append({**row, "_action": "INSERT"})

    return insert_rows, skip_rows


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def write_manifest(
    insert_rows: list[dict], skip_rows: list[dict], dry_run: bool
) -> Path:
    RECOVERY_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = "dryrun_" if dry_run else ""
    manifest_path = RECOVERY_DIR / f"manifest_{prefix}{ts}.csv"
    fields = [
        "stock_id",
        "date",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "change_pct",
        "_source",
        "_market",
        "_action",
    ]
    with open(manifest_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in insert_rows + skip_rows:
            writer.writerow(row)
    return manifest_path


# ---------------------------------------------------------------------------
# SQLite insert
# ---------------------------------------------------------------------------


def insert_sqlite(insert_rows: list[dict], db_path: Path) -> tuple[list[dict], int]:
    """Returns (actually_inserted_rows, skipped_existing)."""
    conn = sqlite3.connect(str(db_path))
    actually_inserted: list[dict] = []
    skipped = 0
    for row in insert_rows:
        before = conn.total_changes
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO daily_prices
                  (stock_id, date, open, high, low, close, volume, amount, change_pct)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    row["stock_id"],
                    row["date"],
                    row["open"],
                    row["high"],
                    row["low"],
                    row["close"],
                    row["volume"],
                    row["amount"],
                    row["change_pct"],
                ),
            )
            if conn.total_changes > before:
                actually_inserted.append(row)
            else:
                skipped += 1
        except sqlite3.Error as exc:
            print(f"[sqlite] ERROR {row['stock_id']}: {exc}")
    conn.commit()
    conn.close()
    return actually_inserted, skipped


# ---------------------------------------------------------------------------
# Neon insert (direct, no sync_to_neon.py)
# ---------------------------------------------------------------------------


def insert_neon(insert_rows: list[dict]) -> tuple[list[dict], int]:
    """
    Returns (actually_inserted_rows, skipped_existing).
    Uses INSERT ... ON CONFLICT DO NOTHING RETURNING for exact tracking.
    Raises RuntimeError if NEON_URL is not set (fail-closed).
    Single controlled transaction via engine.begin().
    """
    neon_url = os.environ.get("NEON_URL", "")
    if not neon_url:
        raise RuntimeError("NEON_URL not set — Neon insert refused (fail-closed)")
    try:
        import sqlalchemy

        engine = sqlalchemy.create_engine(neon_url)
        actually_inserted: list[dict] = []
        skipped = 0
        with engine.begin() as conn:
            for row in insert_rows:
                result = conn.execute(
                    sqlalchemy.text("""
                        INSERT INTO daily_prices
                          (stock_id, date, open, high, low, close, volume, amount, change_pct)
                        VALUES
                          (:stock_id, :date, :open, :high, :low, :close, :volume, :amount, :change_pct)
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
    except Exception as exc:
        print(f"[neon] ERROR: {exc}")
        raise


# ---------------------------------------------------------------------------
# Rollback
# ---------------------------------------------------------------------------


def rollback(manifest_path: Path, db_path: Path) -> None:
    """
    Delete only rows listed in manifest with _action=INSERT.
    Uses (stock_id, date) pairs — never deletes the full day.
    """
    to_delete: list[tuple[str, str]] = []
    with open(manifest_path, newline="", encoding="utf-8") as f:
        for rec in csv.DictReader(f):
            if rec.get("_action") == "INSERT":
                to_delete.append((rec["stock_id"], rec["date"]))

    if not to_delete:
        print("[rollback] No INSERT rows in manifest — nothing to delete.")
        return

    # SQLite rollback
    conn = sqlite3.connect(str(db_path))
    sqlite_deleted = 0
    for sid, d in to_delete:
        cur = conn.execute(
            "DELETE FROM daily_prices WHERE stock_id=? AND date=?", (sid, d)
        )
        sqlite_deleted += cur.rowcount
    conn.commit()
    conn.close()
    print(f"[rollback] SQLite: deleted {sqlite_deleted} rows")

    # Neon rollback
    neon_url = os.environ.get("NEON_URL", "")
    if not neon_url:
        print("[rollback] NEON_URL not set — Neon rollback skipped")
        return
    try:
        import sqlalchemy

        engine = sqlalchemy.create_engine(neon_url)
        neon_deleted = 0
        with engine.begin() as conn_n:
            for sid, d in to_delete:
                result = conn_n.execute(
                    sqlalchemy.text(
                        "DELETE FROM daily_prices WHERE stock_id=:sid AND date=:d"
                    ),
                    {"sid": sid, "d": d},
                )
                neon_deleted += result.rowcount
        engine.dispose()
        print(f"[rollback] Neon: deleted {neon_deleted} rows")
    except Exception as exc:
        print(f"[rollback] Neon ERROR: {exc}")
        raise


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dec 23 daily price recovery")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--execute", action="store_true")
    group.add_argument("--rollback", metavar="MANIFEST_CSV")
    parser.add_argument(
        "--db-path",
        default=str(SQLITE_DB),
        help="SQLite DB path (default: data/platform.db; use :memory: or a test path for isolation)",
    )
    args = parser.parse_args(argv)

    # --- Rollback path (does not require NEON_URL for SQLite) ---
    if args.rollback:
        manifest_path = Path(args.rollback)
        if not manifest_path.exists():
            print(f"ERROR: manifest not found: {manifest_path}", file=sys.stderr)
            return 1
        rollback(manifest_path, Path(args.db_path))
        return 0

    # --- Dry-run / Execute: both require NEON_URL (fail-closed) ---
    neon_url = os.environ.get("NEON_URL", "")
    if not neon_url:
        print(
            "ERROR: NEON_URL is required for both --dry-run and --execute. "
            "Set NEON_URL and retry.",
            file=sys.stderr,
        )
        return 1

    verify_artifacts()

    db_path = Path(args.db_path)

    # Universe: authoritative from Neon Dec 22
    universe = _get_neon_dec22_universe()
    if not universe:
        if args.execute:
            print(
                "ERROR: Neon Dec 22 universe is empty. Cannot proceed with --execute.",
                file=sys.stderr,
            )
            return 1
        # dry-run only: SQLite fallback with warning (supports isolated testing)
        print("[universe] WARNING: Neon Dec 22 universe empty, falling back to SQLite.")
        universe = _get_sqlite_dec22_universe(db_path)
        universe_source = f"SQLite Dec 22 fallback ({len(universe)} stocks)"
    else:
        universe_source = f"Neon Dec 22 ({len(universe)} stocks)"
    print(f"[universe] {universe_source}")

    insert_rows, skip_rows = build_insert_rows(universe)
    print(f"[plan] INSERT: {len(insert_rows)}  SKIP: {len(skip_rows)}")

    if args.dry_run:
        manifest_path = write_manifest(insert_rows, skip_rows, dry_run=True)
        print(f"[manifest] Written: {manifest_path}")
        print("[dry-run] No writes performed. STOP.")
        return 0

    # Execute: insert first, then write manifest from RETURNING results
    sqlite_actual, sqlite_skip = insert_sqlite(insert_rows, db_path)
    print(f"[sqlite] inserted={len(sqlite_actual)} skipped_existing={sqlite_skip}")

    neon_actual, neon_skip = insert_neon(insert_rows)
    print(f"[neon]   inserted={len(neon_actual)} skipped_existing={neon_skip}")

    # Manifest from actual Neon RETURNING results (precise rollback target)
    neon_actual_sids = {r["stock_id"] for r in neon_actual}
    conflict_skipped = [
        {**r, "_action": "SKIP_CONFLICT"}
        for r in insert_rows
        if r["stock_id"] not in neon_actual_sids
    ]
    manifest_path = write_manifest(
        neon_actual, skip_rows + conflict_skipped, dry_run=False
    )
    print(f"[manifest] Written: {manifest_path}")

    print(
        f"\n[summary] date={TARGET_DATE} "
        f"sqlite_new={len(sqlite_actual)} neon_new={len(neon_actual)} "
        f"manifest={manifest_path.name}"
    )
    return 0 if len(sqlite_actual) > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
