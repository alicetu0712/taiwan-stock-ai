#!/usr/bin/env python3
"""
fix_dec23_units.py — Dec 23 Volume/Amount Unit Normalization Fix

Root cause: recovery_dec23.py wrote raw TWSE/TPEx values to daily_prices for
2026-12-23 without applying the pipeline normalization:
  volume: raw_shares / 1_000  → 千股 (lots)      [price_collector.py:110]
  amount: raw_NT$  / 1_000_000 → 百萬元 (NT$M)   [price_collector.py:109]

All other columns (open/high/low/close/change_pct) were already correct.

This script:
1. Reads artifacts/dec23_emergency/ CSVs + applies the SAME normalization as
   price_collector.py (imports _to_float, uses identical divisors).
2. Scopes the fix to exactly the 1,980 (stock_id, date) pairs in
   artifacts/dec23_recovery/manifest_20261226T140138Z.csv.
3. Snapshots all current values before writing (SHA256-signed).
4. Only updates rows whose current DB value == raw (inflated) value —
   already-correct rows are skipped (idempotency guard).
5. Runs each DB in a single transaction; aborts with ROLLBACK if the
   row count written != rows_expected.
6. Rollback: re-reads snapshot CSV and restores exact original values.

Usage
-----
  # Dry-run: compute plan, show before/after, no DB writes
  python3 scripts/fix_dec23_units.py --dry-run

  # Execute: snapshot → fix SQLite → fix Neon
  python3 scripts/fix_dec23_units.py --execute \\
    --db-path /path/to/data/platform.db

  # Rollback from snapshot
  python3 scripts/fix_dec23_units.py --rollback \\
    artifacts/dec23_recovery/pre_fix_snapshot_YYYYMMDDTHHMMSSZ.csv \\
    --db-path /path/to/data/platform.db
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
# Repo paths
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).parent.parent
ARTIFACTS_EMERGENCY = REPO_ROOT.parent / "artifacts" / "dec23_emergency"
ARTIFACTS_RECOVERY = REPO_ROOT.parent / "artifacts" / "dec23_recovery"
SQLITE_DB = REPO_ROOT / "data" / "platform.db"
MANIFEST_PATH = ARTIFACTS_RECOVERY / "manifest_20261226T140138Z.csv"

TWSE_CSV = ARTIFACTS_EMERGENCY / "twse_normalized_20261223T115636Z.csv"
TPEX_CSV = ARTIFACTS_EMERGENCY / "tpex_normalized_20261223T115650Z.csv"

TARGET_DATE = "2026-12-23"

# ---------------------------------------------------------------------------
# Pipeline normalization constants — identical to price_collector.py:109-110
# ---------------------------------------------------------------------------

_VOLUME_DIVISOR = 1_000  # price_collector.py line 110
_AMOUNT_DIVISOR = 1_000_000  # price_collector.py line 109

# Float equality tolerance for idempotency check (relative)
_FLOAT_REL_TOL = 1e-6

# Columns to snapshot (all data columns, no id/date/stock_id yet)
_SNAPSHOT_COLS = [
    "id",
    "stock_id",
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "change_pct",
]

# ---------------------------------------------------------------------------
# Import _to_float from price_collector — same function as pipeline
# ---------------------------------------------------------------------------

sys.path.insert(0, str(REPO_ROOT / "src"))
try:
    from collectors.price_collector import _to_float as _pipeline_to_float  # noqa: E402

    _USING_PIPELINE_TO_FLOAT = True
except (ImportError, Exception):
    _pipeline_to_float = None
    _USING_PIPELINE_TO_FLOAT = False


def _to_float(val) -> Optional[float]:
    """
    Use price_collector._to_float when available; fall back to an
    identical inline copy so tests work without the full src tree.
    """
    if _pipeline_to_float is not None:
        return _pipeline_to_float(val)
    # Identical to price_collector.py:424-433
    if val is None:
        return None
    try:
        s = str(val).replace(",", "").strip()
        if s in ("--", "-", "", "N/A"):
            return None
        return float(s)
    except (ValueError, TypeError):
        return None


def _float_eq(a: Optional[float], b: Optional[float]) -> bool:
    """Relative-tolerance float comparison for idempotency checks."""
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if b == 0:
        return abs(a) < 1e-15
    return abs(a - b) / abs(b) < _FLOAT_REL_TOL


# ---------------------------------------------------------------------------
# SHA256 helper
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Step 1: Load manifest → 1,980 scoped (stock_id, date) pairs
# ---------------------------------------------------------------------------


def load_manifest(path: Path) -> list[dict]:
    """
    Returns INSERT rows from manifest (1,980 rows).
    Each row: {stock_id, date, raw_volume, raw_amount} from the manifest.
    """
    rows = []
    if not path.exists():
        raise FileNotFoundError(f"Manifest not found: {path}")
    with open(path, newline="", encoding="utf-8") as f:
        for rec in csv.DictReader(f):
            if rec.get("_action") != "INSERT":
                continue
            rows.append(
                {
                    "stock_id": rec["stock_id"],
                    "date": rec["date"],
                    "raw_volume": _to_float(rec["volume"]),
                    "raw_amount": _to_float(rec["amount"]),
                }
            )
    return rows


# ---------------------------------------------------------------------------
# Step 2: Recompute correct values from artifact CSVs using pipeline logic
# ---------------------------------------------------------------------------


def load_artifact_correct_values() -> dict[str, dict]:
    """
    Re-read TWSE + TPEx artifact CSVs, apply pipeline normalization
    (identical to price_collector.py lines 108-110).
    Returns {stock_id: {volume_correct, amount_correct}}.
    """
    correct: dict[str, dict] = {}
    for path in [TWSE_CSV, TPEX_CSV]:
        if not path.exists():
            raise FileNotFoundError(f"Artifact CSV missing: {path}")
        with open(path, newline="", encoding="utf-8") as f:
            for rec in csv.DictReader(f):
                sid = rec.get("stock_id", "").strip()
                if not sid:
                    continue
                raw_vol = _to_float(rec.get("volume"))
                raw_amt = _to_float(rec.get("amount"))
                if raw_vol is None and raw_amt is None:
                    continue
                vol_correct = (
                    (raw_vol / _VOLUME_DIVISOR) if raw_vol is not None else None
                )
                amt_correct = (
                    (raw_amt / _AMOUNT_DIVISOR) if raw_amt is not None else None
                )
                if sid not in correct:
                    correct[sid] = {
                        "volume_correct": vol_correct,
                        "amount_correct": amt_correct,
                    }
    return correct


# ---------------------------------------------------------------------------
# Step 3: Snapshot current DB values for 1,980 rows
# ---------------------------------------------------------------------------


def snapshot_sqlite(db_path: Path, manifest_rows: list[dict]) -> list[dict]:
    """Read current values for all 1,980 rows from SQLite."""
    sids = [(r["stock_id"], r["date"]) for r in manifest_rows]
    conn = sqlite3.connect(str(db_path))
    rows = []
    for sid, dt in sids:
        cur = conn.execute(
            "SELECT id, stock_id, date, open, high, low, close, volume, amount, change_pct "
            "FROM daily_prices WHERE stock_id=? AND date=?",
            (sid, dt),
        )
        row = cur.fetchone()
        if row:
            rows.append(dict(zip(_SNAPSHOT_COLS, row)))
    conn.close()
    return rows


def snapshot_neon(neon_url: str, manifest_rows: list[dict]) -> list[dict]:
    """Read current values for all 1,980 rows from Neon."""
    import sqlalchemy

    sids = [r["stock_id"] for r in manifest_rows]
    dates = [r["date"] for r in manifest_rows]
    engine = sqlalchemy.create_engine(neon_url)
    rows = []
    with engine.connect() as conn:
        result = conn.execute(
            sqlalchemy.text(
                "SELECT id, stock_id, date::text, open, high, low, close, volume, amount, change_pct "
                "FROM daily_prices "
                "WHERE stock_id = ANY(:sids) AND date::text = ANY(:dates)"
            ),
            {"sids": sids, "dates": dates},
        )
        for row in result:
            rows.append(dict(zip(_SNAPSHOT_COLS, row)))
    engine.dispose()
    return rows


def write_snapshot(rows: list[dict], label: str) -> Path:
    """Write snapshot CSV, return path."""
    ARTIFACTS_RECOVERY.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = ARTIFACTS_RECOVERY / f"pre_fix_snapshot_{label}_{ts}.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_SNAPSHOT_COLS)
        writer.writeheader()
        writer.writerows(rows)
    sha = _sha256_file(path)
    sha_path = path.with_suffix(".csv.sha256")
    sha_path.write_text(f"{sha}  {path.name}\n", encoding="utf-8")
    print(f"[snapshot/{label}] {path.name}  SHA256={sha[:16]}...")
    return path


# ---------------------------------------------------------------------------
# Step 4: Build fix plan — idempotency guard
# ---------------------------------------------------------------------------


def build_fix_plan(
    snapshot_rows: list[dict],
    correct_values: dict[str, dict],
    manifest_index: set[tuple],
) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Returns (to_fix, already_correct, unexpected).

    to_fix:         current value == raw (inflated) → needs UPDATE
    already_correct: current value == correct → skip
    unexpected:     current matches neither → abort
    """
    to_fix = []
    already_correct = []
    unexpected = []

    for row in snapshot_rows:
        sid = row["stock_id"]
        dt = str(row["date"])
        if (sid, dt) not in manifest_index:
            continue

        cv = correct_values.get(sid)
        if cv is None:
            unexpected.append({**row, "_reason": "NO_ARTIFACT_ROW"})
            continue

        vol_correct = cv["volume_correct"]
        amt_correct = cv["amount_correct"]
        cur_vol = row.get("volume")
        cur_amt = row.get("amount")

        vol_already_ok = _float_eq(cur_vol, vol_correct)
        amt_already_ok = _float_eq(cur_amt, amt_correct)

        if vol_already_ok and amt_already_ok:
            already_correct.append(row)
        else:
            # Verify current values look like raw (expected idempotency pattern)
            raw_vol = vol_correct * _VOLUME_DIVISOR if vol_correct is not None else None
            raw_amt = amt_correct * _AMOUNT_DIVISOR if amt_correct is not None else None
            vol_is_raw = _float_eq(cur_vol, raw_vol)
            amt_is_raw = _float_eq(cur_amt, raw_amt)
            if vol_is_raw and amt_is_raw:
                to_fix.append(
                    {
                        **row,
                        "_vol_correct": vol_correct,
                        "_amt_correct": amt_correct,
                    }
                )
            else:
                unexpected.append(
                    {
                        **row,
                        "_reason": f"UNEXPECTED: cur_vol={cur_vol} raw_vol={raw_vol} vol_ok={vol_is_raw}",
                    }
                )

    return to_fix, already_correct, unexpected


# ---------------------------------------------------------------------------
# Step 5a: Apply fix to SQLite — single transaction
# ---------------------------------------------------------------------------


def apply_sqlite_fix(db_path: Path, to_fix: list[dict]) -> int:
    """
    Single SQLite transaction. Raises on row-count mismatch (ROLLBACK).
    Returns rows_updated.
    """
    conn = sqlite3.connect(str(db_path))
    conn.execute("BEGIN IMMEDIATE")
    updated = 0
    try:
        for row in to_fix:
            cur = conn.execute(
                "UPDATE daily_prices SET volume=?, amount=? "
                "WHERE stock_id=? AND date=? AND id=?",
                (
                    row["_vol_correct"],
                    row["_amt_correct"],
                    row["stock_id"],
                    str(row["date"]),
                    row["id"],
                ),
            )
            updated += cur.rowcount
        if updated != len(to_fix):
            conn.execute("ROLLBACK")
            conn.close()
            raise RuntimeError(
                f"SQLite row count mismatch: expected={len(to_fix)} actual={updated}"
            )
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        conn.close()
        raise
    conn.close()
    return updated


# ---------------------------------------------------------------------------
# Step 5b: Apply fix to Neon — single transaction
# ---------------------------------------------------------------------------


def apply_neon_fix(neon_url: str, to_fix: list[dict]) -> int:
    """
    Single Neon transaction (engine.begin()). Raises on row-count mismatch.
    Returns rows_updated.
    """
    import sqlalchemy

    engine = sqlalchemy.create_engine(neon_url)
    updated = 0
    with engine.begin() as conn:
        for row in to_fix:
            result = conn.execute(
                sqlalchemy.text(
                    "UPDATE daily_prices SET volume=:vol, amount=:amt "
                    "WHERE stock_id=:sid AND date=:dt AND id=:rid"
                ),
                {
                    "vol": row["_vol_correct"],
                    "amt": row["_amt_correct"],
                    "sid": row["stock_id"],
                    "dt": row["date"],
                    "rid": row["id"],
                },
            )
            updated += result.rowcount
        if updated != len(to_fix):
            raise RuntimeError(
                f"Neon row count mismatch: expected={len(to_fix)} actual={updated} — ROLLBACK"
            )
    engine.dispose()
    return updated


# ---------------------------------------------------------------------------
# Rollback: restore from snapshot CSV
# ---------------------------------------------------------------------------


def rollback_sqlite(db_path: Path, snapshot_path: Path) -> int:
    """Restore SQLite daily_prices from snapshot CSV (precise, no formula)."""
    rows = _read_snapshot(snapshot_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("BEGIN IMMEDIATE")
    updated = 0
    try:
        for row in rows:
            cur = conn.execute(
                "UPDATE daily_prices SET open=?, high=?, low=?, close=?, "
                "volume=?, amount=?, change_pct=? "
                "WHERE id=? AND stock_id=? AND date=?",
                (
                    _to_float(row["open"]),
                    _to_float(row["high"]),
                    _to_float(row["low"]),
                    _to_float(row["close"]),
                    _to_float(row["volume"]),
                    _to_float(row["amount"]),
                    _to_float(row["change_pct"]),
                    int(row["id"]),
                    row["stock_id"],
                    row["date"],
                ),
            )
            updated += cur.rowcount
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        conn.close()
        raise
    conn.close()
    return updated


def rollback_neon(neon_url: str, snapshot_path: Path) -> int:
    """Restore Neon daily_prices from snapshot CSV (precise, no formula)."""
    import sqlalchemy

    rows = _read_snapshot(snapshot_path)
    engine = sqlalchemy.create_engine(neon_url)
    updated = 0
    with engine.begin() as conn:
        for row in rows:
            result = conn.execute(
                sqlalchemy.text(
                    "UPDATE daily_prices SET open=:open, high=:high, low=:low, "
                    "close=:close, volume=:vol, amount=:amt, change_pct=:chg "
                    "WHERE id=:rid AND stock_id=:sid AND date=:dt"
                ),
                {
                    "open": _to_float(row["open"]),
                    "high": _to_float(row["high"]),
                    "low": _to_float(row["low"]),
                    "close": _to_float(row["close"]),
                    "vol": _to_float(row["volume"]),
                    "amt": _to_float(row["amount"]),
                    "chg": _to_float(row["change_pct"]),
                    "rid": int(row["id"]),
                    "sid": row["stock_id"],
                    "dt": row["date"],
                },
            )
            updated += result.rowcount
    engine.dispose()
    return updated


def _read_snapshot(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"Snapshot not found: {path}")
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------------------
# Dry-run report
# ---------------------------------------------------------------------------

_SAMPLE_SIDS = [
    "0050",
    "2330",
    "2412",
    "1101",
    "2317",
    "2882",
    "3008",
    "2454",
    "6505",
    "3034",
    "4938",
    "8046",
    "6669",
]


def print_dry_run_report(
    to_fix: list[dict],
    already_correct: list[dict],
    correct_values: dict[str, dict],
    sqlite_snapshot: list[dict],
    neon_snapshot: list[dict],
    db_path: Path = SQLITE_DB,
) -> None:
    """Print before/after for 13 sample stocks, with Dec 22/24 comparison."""
    import sqlite3 as _sq

    sq = _sq.connect(str(db_path))

    def get_adjacent(sid: str, dt: str):
        cur = sq.execute(
            "SELECT date, volume, amount FROM daily_prices "
            "WHERE stock_id=? AND date IN ('2026-12-22','2026-12-24') ORDER BY date",
            (sid,),
        )
        return {str(r[0]): (r[1], r[2]) for r in cur.fetchall()}

    sq_snap = {r["stock_id"]: r for r in sqlite_snapshot}
    neon_snap = {r["stock_id"]: r for r in neon_snapshot}
    cv = correct_values

    print("\n" + "=" * 110)
    print("DRY-RUN REPORT — Dec 23 Unit Fix")
    print(
        f"  Pipeline: _to_float from {'price_collector.py' if _USING_PIPELINE_TO_FLOAT else 'inline copy'}"
    )
    print(f"  VOLUME_DIVISOR={_VOLUME_DIVISOR:,}  AMOUNT_DIVISOR={_AMOUNT_DIVISOR:,}")
    print(f"  to_fix={len(to_fix)}  already_correct={len(already_correct)}")
    print("=" * 110)

    hdr = f"{'sid':>6} {'date':>12} {'field':>8} {'current (raw)':>22} {'correct (normalized)':>22} {'Dec22':>14} {'Dec24':>14}"
    print(hdr)
    print("-" * 110)

    for sid in _SAMPLE_SIDS:
        adj = get_adjacent(sid, TARGET_DATE)
        sq_row = sq_snap.get(sid, {})
        neon_row = neon_snap.get(sid, {})
        correct = cv.get(sid, {})

        cur_vol = sq_row.get("volume") or neon_row.get("volume")
        cur_amt = sq_row.get("amount") or neon_row.get("amount")
        ok_vol = correct.get("volume_correct")
        ok_amt = correct.get("amount_correct")

        d22 = adj.get("2026-12-22", (None, None))
        d24 = adj.get("2026-12-24", (None, None))

        print(
            f"{sid:>6} {TARGET_DATE:>12} {'volume':>8} "
            f"{str(cur_vol):>22} {str(ok_vol):>22} "
            f"{str(d22[0]):>14} {str(d24[0]):>14}"
        )
        print(
            f"{sid:>6} {TARGET_DATE:>12} {'amount':>8} "
            f"{str(cur_amt):>22} {str(ok_amt):>22} "
            f"{str(d22[1]):>14} {str(d24[1]):>14}"
        )

    sq.close()
    print("=" * 110)
    print("[dry-run] No writes. Run with --execute to apply.\n")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _require_neon_url() -> str:
    url = os.environ.get("NEON_URL", "")
    if not url:
        print("ERROR: NEON_URL required. Set in .env and retry.", file=sys.stderr)
        sys.exit(1)
    return url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fix Dec 23 volume/amount units")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--execute", action="store_true")
    group.add_argument("--rollback", metavar="SNAPSHOT_CSV")
    parser.add_argument("--db-path", default=str(SQLITE_DB), help="SQLite DB path")
    args = parser.parse_args(argv)

    neon_url = _require_neon_url()
    db_path = Path(args.db_path)

    # --- Rollback ---
    if args.rollback:
        snapshot_path = Path(args.rollback)
        print(f"[rollback] Restoring from {snapshot_path.name} ...")
        n_sq = rollback_sqlite(db_path, snapshot_path)
        n_neo = rollback_neon(neon_url, snapshot_path)
        print(f"[rollback] SQLite restored {n_sq} rows, Neon restored {n_neo} rows")
        return 0

    # --- Shared setup ---
    print(
        f"[init] _to_float source: {'price_collector.py' if _USING_PIPELINE_TO_FLOAT else 'inline-copy'}"
    )
    print(
        f"[init] VOLUME_DIVISOR={_VOLUME_DIVISOR:,}  AMOUNT_DIVISOR={_AMOUNT_DIVISOR:,}"
    )

    manifest_rows = load_manifest(MANIFEST_PATH)
    print(
        f"[manifest] {len(manifest_rows)} INSERT rows loaded from {MANIFEST_PATH.name}"
    )
    if len(manifest_rows) != 1980:
        print(
            f"ERROR: manifest has {len(manifest_rows)} rows, expected 1980",
            file=sys.stderr,
        )
        return 1

    correct_values = load_artifact_correct_values()
    print(f"[artifacts] {len(correct_values)} stocks with normalized values")

    manifest_index = {(r["stock_id"], r["date"]) for r in manifest_rows}

    print("[sqlite] Taking pre-snapshot...")
    sq_snap = snapshot_sqlite(db_path, manifest_rows)
    print(f"[sqlite] Snapshot: {len(sq_snap)} rows")

    print("[neon] Taking pre-snapshot...")
    neon_snap = snapshot_neon(neon_url, manifest_rows)
    print(f"[neon] Snapshot: {len(neon_snap)} rows")

    sq_to_fix, sq_ok, sq_bad = build_fix_plan(sq_snap, correct_values, manifest_index)
    neon_to_fix, neon_ok, neon_bad = build_fix_plan(
        neon_snap, correct_values, manifest_index
    )

    print(
        f"[plan/sqlite] to_fix={len(sq_to_fix)}  already_correct={len(sq_ok)}  unexpected={len(sq_bad)}"
    )
    print(
        f"[plan/neon]   to_fix={len(neon_to_fix)}  already_correct={len(neon_ok)}  unexpected={len(neon_bad)}"
    )

    if sq_bad or neon_bad:
        for b in sq_bad[:5]:
            print(f"  UNEXPECTED SQLite: {b['stock_id']} {b.get('_reason', '')}")
        for b in neon_bad[:5]:
            print(f"  UNEXPECTED Neon: {b['stock_id']} {b.get('_reason', '')}")
        print("ERROR: unexpected values found — STOP", file=sys.stderr)
        return 1

    if args.dry_run:
        print_dry_run_report(
            sq_to_fix, sq_ok, correct_values, sq_snap, neon_snap, db_path
        )
        return 0

    # --- Execute ---
    sq_snap_path = write_snapshot(sq_snap, "sqlite")
    neon_snap_path = write_snapshot(neon_snap, "neon")

    print(f"[sqlite] Applying {len(sq_to_fix)} updates (single transaction)...")
    n_sq = apply_sqlite_fix(db_path, sq_to_fix)
    print(f"[sqlite] Updated {n_sq} rows ✓")

    print(f"[neon] Applying {len(neon_to_fix)} updates (single transaction)...")
    n_neo = apply_neon_fix(neon_url, neon_to_fix)
    print(f"[neon] Updated {n_neo} rows ✓")

    print("\n[summary]")
    print(f"  SQLite: {n_sq} updated  ({len(sq_ok)} already correct)")
    print(f"  Neon:   {n_neo} updated  ({len(neon_ok)} already correct)")
    print(f"  SQLite snapshot: {sq_snap_path.name}")
    print(f"  Neon   snapshot: {neon_snap_path.name}")
    print(
        f"  Rollback: python3 scripts/fix_dec23_units.py --rollback {neon_snap_path} --db-path <DB>"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
