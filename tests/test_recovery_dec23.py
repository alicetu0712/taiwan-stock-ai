"""
tests/test_recovery_dec23.py — AUTH-DEC23-RECOVERY-01 offline tests (R01–R15)

All tests use isolated SQLite (tmp_path / "test.db") and mocked Neon.
No production platform.db, no network, no Neon writes.

Coverage:
  R01  SHA256 verification passes for real artifact files
  R02  SHA256 mismatch raises ValueError
  R03  change_pct formula: change_amount / (close - change_amount) * 100
  R04  change_pct formula: zero change_amount → 0.0
  R05  change_pct formula: prev_close == 0 → None (no division by zero)
  R06  load_artifacts returns only rows with valid OHLCV
  R07  universe filtering: only stock_ids in Dec 22 set pass
  R08  duplicate stock_id in artifacts → only first row kept
  R09  dry-run writes manifest but no DB rows (requires NEON_URL)
  R10  execute inserts expected rows into isolated SQLite
  R11  execute is idempotent (INSERT OR IGNORE on second run)
  R12  Dec 18 is NOT touched during execute
  R13  Dec 23 only: no rows inserted for any other date
  R14  rollback by manifest removes exactly the inserted rows
  R15  rollback on empty manifest is a no-op
  R16  main() aborts with rc=1 when NEON_URL is not set (fail-closed)
  R17  execute aborts with rc=1 when Neon universe is empty
  R18  insert_neon raises RuntimeError when NEON_URL is not set
"""

from __future__ import annotations

import csv
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Allow importing from scripts/
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.recovery_dec23 import (
    TARGET_DATE,
    _compute_change_pct,
    _load_artifacts,
    build_insert_rows,
    insert_neon,
    insert_sqlite,
    main,
    rollback,
    verify_artifacts,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

REAL_ARTIFACTS_AVAILABLE = (
    Path(__file__).parent.parent.parent
    / "artifacts"
    / "dec23_emergency"
    / "twse_normalized_20261223T115636Z.csv"
).exists()

_FAKE_NEON_URL = "postgresql://fake-neon.example.invalid/testdb"


def _make_isolated_db(tmp_path: Path) -> Path:
    """Create a minimal isolated SQLite with daily_prices table + Dec 22 data."""
    db = tmp_path / "test.db"
    conn = sqlite3.connect(str(db))
    conn.execute("""
        CREATE TABLE daily_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id VARCHAR(10) NOT NULL,
            date DATE NOT NULL,
            open FLOAT, high FLOAT, low FLOAT, close FLOAT,
            volume FLOAT, amount FLOAT, change_pct FLOAT,
            UNIQUE(stock_id, date)
        )
        """)
    # Seed Dec 22 universe: 3 stocks that exist in real artifacts
    dec22_stocks = [
        ("2330", "2026-12-22", 1000.0, 1010.0, 995.0, 1005.0, 10000.0, 1e10, 0.5),
        ("2412", "2026-12-22", 170.0, 172.0, 169.0, 171.0, 5000.0, 8.6e8, -0.3),
        ("2454", "2026-12-22", 900.0, 910.0, 895.0, 905.0, 8000.0, 7.2e9, 0.2),
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO daily_prices (stock_id,date,open,high,low,close,volume,amount,change_pct) VALUES (?,?,?,?,?,?,?,?,?)",
        dec22_stocks,
    )
    conn.commit()
    conn.close()
    return db


def _stub_artifacts(tmp_path: Path, rows: list[dict]) -> tuple[Path, Path]:
    """Create stub TWSE+TPEx normalized CSVs with given rows."""
    fields = [
        "date",
        "stock_id",
        "name",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "change_amount",
        "change_pct",
        "change_pct_null_reason",
        "market",
        "source",
    ]
    twse = tmp_path / "twse_norm.csv"
    tpex = tmp_path / "tpex_norm.csv"
    for path, market_rows in [
        (twse, [r for r in rows if r.get("market") == "TWSE"]),
        (tpex, [r for r in rows if r.get("market") == "TPEx"]),
    ]:
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for r in market_rows:
                writer.writerow(r)
    return twse, tpex


def _make_row(stock_id, close, change_amount, market="TWSE"):
    return {
        "date": TARGET_DATE,
        "stock_id": stock_id,
        "name": "Test",
        "open": str(close),
        "high": str(close),
        "low": str(close),
        "close": str(close),
        "volume": "1000.0",
        "amount": "1000000.0",
        "change_amount": str(change_amount),
        "change_pct": str(round(change_amount / (close - change_amount) * 100, 4)),
        "change_pct_null_reason": "",
        "market": market,
        "source": f"{market}_TEST",
    }


# ---------------------------------------------------------------------------
# R01 / R02 — SHA256 verification
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not REAL_ARTIFACTS_AVAILABLE, reason="Artifacts not present")
def test_R01_sha256_verify_passes_for_real_artifacts():
    """R01: Real artifact files pass SHA256 check."""
    verify_artifacts()  # should not raise


def test_R02_sha256_mismatch_raises(tmp_path):
    """R02: Corrupted file raises ValueError."""
    bad_file = tmp_path / "twse_normalized_20261223T115636Z.csv"
    bad_file.write_text("corrupted")
    with patch("scripts.recovery_dec23.ARTIFACTS_DIR", tmp_path):
        with pytest.raises((ValueError, FileNotFoundError)):
            verify_artifacts()


# ---------------------------------------------------------------------------
# R03 / R04 / R05 — change_pct formula
# ---------------------------------------------------------------------------


def test_R03_change_pct_formula_negative():
    """R03: change_pct = change_amount / (close - change_amount) * 100."""
    result = _compute_change_pct(close=10.64, change_amount=-0.39)
    assert abs(result - (-3.5358)) < 0.001


def test_R04_change_pct_formula_zero_change():
    """R04: Zero change_amount → 0.0."""
    result = _compute_change_pct(close=100.0, change_amount=0.0)
    assert result == 0.0


def test_R05_change_pct_formula_zero_prev_close():
    """R05: prev_close == 0 (close == change_amount) → None."""
    result = _compute_change_pct(close=5.0, change_amount=5.0)
    assert result is None


# ---------------------------------------------------------------------------
# R06 — load_artifacts filters null OHLCV
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not REAL_ARTIFACTS_AVAILABLE, reason="Artifacts not present")
def test_R06_load_artifacts_returns_ohlcv_only():
    """R06: Rows with empty open are excluded."""
    rows = _load_artifacts()
    assert len(rows) > 1000
    for r in rows:
        assert r["open"] is not None and r["open"] != ""


# ---------------------------------------------------------------------------
# R07 — universe filtering
# ---------------------------------------------------------------------------


def test_R07_universe_filtering(tmp_path):
    """R07: Only stock_ids in universe set are inserted."""
    stub_rows = [
        _make_row("2330", 1005.0, 5.0, "TWSE"),  # in universe
        _make_row("9999", 100.0, 1.0, "TWSE"),  # NOT in universe
    ]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    universe = {"2330"}  # only 2330 passes
    with (
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
    ):
        insert_rows, skip_rows = build_insert_rows(universe)
    assert len(insert_rows) == 1
    assert insert_rows[0]["stock_id"] == "2330"
    assert any(r["stock_id"] == "9999" for r in skip_rows)


# ---------------------------------------------------------------------------
# R08 — duplicate handling
# ---------------------------------------------------------------------------


def test_R08_duplicate_stock_id_keeps_first(tmp_path):
    """R08: Duplicate stock_id in artifacts → first row kept, second skipped."""
    stub_rows = [
        _make_row("2330", 1005.0, 5.0, "TWSE"),
        _make_row("2330", 1010.0, 10.0, "TWSE"),  # duplicate
    ]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    universe = {"2330"}
    with (
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
    ):
        insert_rows, skip_rows = build_insert_rows(universe)
    assert len(insert_rows) == 1
    assert insert_rows[0]["close"] == 1005.0  # first kept


# ---------------------------------------------------------------------------
# R09 — dry-run does not write
# ---------------------------------------------------------------------------


def test_R09_dry_run_no_db_writes(tmp_path):
    """R09: --dry-run writes manifest but inserts no rows into DB (requires NEON_URL)."""
    db = _make_isolated_db(tmp_path)
    stub_rows = [_make_row("2330", 1005.0, 5.0, "TWSE")]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    with (
        patch.dict(os.environ, {"NEON_URL": _FAKE_NEON_URL}),
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
        patch("scripts.recovery_dec23.ARTIFACTS_DIR", tmp_path),
        patch("scripts.recovery_dec23.RECOVERY_DIR", tmp_path / "recovery"),
        patch("scripts.recovery_dec23.verify_artifacts"),
        patch(
            "scripts.recovery_dec23._get_neon_dec22_universe",
            return_value={"2330"},
        ),
    ):
        rc = main(["--dry-run", "--db-path", str(db)])
    assert rc == 0
    conn = sqlite3.connect(str(db))
    count = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date=?", (TARGET_DATE,)
    ).fetchone()[0]
    conn.close()
    assert count == 0, "dry-run must not write any rows"


# ---------------------------------------------------------------------------
# R10 — execute inserts rows
# ---------------------------------------------------------------------------


def test_R10_execute_inserts_expected_rows(tmp_path):
    """R10: --execute inserts correct rows into isolated SQLite."""
    db = _make_isolated_db(tmp_path)
    stub_rows = [
        _make_row("2330", 1005.0, 5.0, "TWSE"),
        _make_row("2412", 170.0, -1.0, "TWSE"),
        _make_row("2454", 905.0, 5.0, "TWSE"),
    ]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    with (
        patch.dict(os.environ, {"NEON_URL": _FAKE_NEON_URL}),
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
        patch("scripts.recovery_dec23.ARTIFACTS_DIR", tmp_path),
        patch("scripts.recovery_dec23.RECOVERY_DIR", tmp_path / "recovery"),
        patch("scripts.recovery_dec23.verify_artifacts"),
        patch(
            "scripts.recovery_dec23._get_neon_dec22_universe",
            return_value={"2330", "2412", "2454"},
        ),
        patch(
            "scripts.recovery_dec23.insert_neon",
            side_effect=lambda rows: (rows, 0),
        ),
    ):
        rc = main(["--execute", "--db-path", str(db)])
    assert rc == 0
    conn = sqlite3.connect(str(db))
    count = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date=?", (TARGET_DATE,)
    ).fetchone()[0]
    conn.close()
    assert count == 3


# ---------------------------------------------------------------------------
# R11 — idempotency
# ---------------------------------------------------------------------------


def test_R11_idempotent_second_run_no_new_rows(tmp_path):
    """R11: Running --execute twice inserts 0 on the second run (INSERT OR IGNORE)."""
    db = _make_isolated_db(tmp_path)
    stub_rows = [_make_row("2330", 1005.0, 5.0, "TWSE")]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    common_patches = [
        patch.dict(os.environ, {"NEON_URL": _FAKE_NEON_URL}),
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
        patch("scripts.recovery_dec23.ARTIFACTS_DIR", tmp_path),
        patch("scripts.recovery_dec23.RECOVERY_DIR", tmp_path / "recovery"),
        patch("scripts.recovery_dec23.verify_artifacts"),
        patch(
            "scripts.recovery_dec23._get_neon_dec22_universe",
            return_value={"2330", "2412", "2454"},
        ),
    ]
    with (
        common_patches[0],
        common_patches[1],
        common_patches[2],
        common_patches[3],
        common_patches[4],
        common_patches[5],
        common_patches[6],
        patch("scripts.recovery_dec23.insert_neon", side_effect=lambda rows: (rows, 0)),
    ):
        main(["--execute", "--db-path", str(db)])

    # second direct call to insert_sqlite — row already exists, should be skipped
    actually_inserted, skip = insert_sqlite(
        [
            {
                "stock_id": "2330",
                "date": TARGET_DATE,
                "open": 1005.0,
                "high": 1005.0,
                "low": 1005.0,
                "close": 1005.0,
                "volume": 1000.0,
                "amount": 1e6,
                "change_pct": 0.5,
                "_action": "INSERT",
            }
        ],
        db,
    )
    assert len(actually_inserted) == 0, "Second run must insert 0 (idempotent)"
    assert skip == 1


# ---------------------------------------------------------------------------
# R12 — Dec 18 untouched
# ---------------------------------------------------------------------------


def test_R12_dec18_untouched(tmp_path):
    """R12: execute does not touch Dec 18 rows."""
    db = _make_isolated_db(tmp_path)
    # Seed a Dec 18 row
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO daily_prices (stock_id,date,close) VALUES ('2330','2026-12-18',1000.0)"
    )
    conn.commit()
    conn.close()

    stub_rows = [_make_row("2330", 1005.0, 5.0, "TWSE")]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    with (
        patch.dict(os.environ, {"NEON_URL": _FAKE_NEON_URL}),
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
        patch("scripts.recovery_dec23.ARTIFACTS_DIR", tmp_path),
        patch("scripts.recovery_dec23.RECOVERY_DIR", tmp_path / "recovery"),
        patch("scripts.recovery_dec23.verify_artifacts"),
        patch(
            "scripts.recovery_dec23._get_neon_dec22_universe",
            return_value={"2330", "2412", "2454"},
        ),
        patch(
            "scripts.recovery_dec23.insert_neon",
            side_effect=lambda rows: (rows, 0),
        ),
    ):
        main(["--execute", "--db-path", str(db)])

    conn = sqlite3.connect(str(db))
    dec18 = conn.execute(
        "SELECT close FROM daily_prices WHERE stock_id='2330' AND date='2026-12-18'"
    ).fetchone()
    conn.close()
    assert dec18 is not None and dec18[0] == 1000.0, "Dec 18 row must be unchanged"


# ---------------------------------------------------------------------------
# R13 — only TARGET_DATE is inserted
# ---------------------------------------------------------------------------


def test_R13_only_target_date_inserted(tmp_path):
    """R13: No rows for any date other than 2026-12-23 are inserted."""
    db = _make_isolated_db(tmp_path)
    stub_rows = [_make_row("2330", 1005.0, 5.0, "TWSE")]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    with (
        patch.dict(os.environ, {"NEON_URL": _FAKE_NEON_URL}),
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
        patch("scripts.recovery_dec23.ARTIFACTS_DIR", tmp_path),
        patch("scripts.recovery_dec23.RECOVERY_DIR", tmp_path / "recovery"),
        patch("scripts.recovery_dec23.verify_artifacts"),
        patch(
            "scripts.recovery_dec23._get_neon_dec22_universe",
            return_value={"2330", "2412", "2454"},
        ),
        patch(
            "scripts.recovery_dec23.insert_neon",
            side_effect=lambda rows: (rows, 0),
        ),
    ):
        main(["--execute", "--db-path", str(db)])

    conn = sqlite3.connect(str(db))
    dates = {
        r[0] for r in conn.execute("SELECT DISTINCT date FROM daily_prices").fetchall()
    }
    conn.close()
    assert "2026-12-23" in dates
    # Dec 22 (seeded), Dec 23 (inserted) only — no other date added
    assert dates == {"2026-12-22", "2026-12-23"}


# ---------------------------------------------------------------------------
# R14 — rollback removes exactly inserted rows
# ---------------------------------------------------------------------------


def test_R14_rollback_removes_inserted_rows(tmp_path):
    """R14: Rollback deletes exactly the inserted rows; Dec 22 untouched."""
    db = _make_isolated_db(tmp_path)
    stub_rows = [
        _make_row("2330", 1005.0, 5.0, "TWSE"),
        _make_row("2412", 170.0, -1.0, "TWSE"),
    ]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    recovery_dir = tmp_path / "recovery"
    with (
        patch.dict(os.environ, {"NEON_URL": _FAKE_NEON_URL}),
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
        patch("scripts.recovery_dec23.ARTIFACTS_DIR", tmp_path),
        patch("scripts.recovery_dec23.RECOVERY_DIR", recovery_dir),
        patch("scripts.recovery_dec23.verify_artifacts"),
        patch(
            "scripts.recovery_dec23._get_neon_dec22_universe",
            return_value={"2330", "2412", "2454"},
        ),
        patch(
            "scripts.recovery_dec23.insert_neon",
            side_effect=lambda rows: (rows, 0),
        ),
    ):
        main(["--execute", "--db-path", str(db)])

    # Find manifest (non-dryrun, written from RETURNING results)
    manifests = list(recovery_dir.glob("manifest_*.csv"))
    assert len(manifests) == 1

    with patch("scripts.recovery_dec23.os.environ.get", return_value=""):
        rollback(manifests[0], db)

    conn = sqlite3.connect(str(db))
    dec23_count = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date='2026-12-23'"
    ).fetchone()[0]
    dec22_count = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date='2026-12-22'"
    ).fetchone()[0]
    conn.close()
    assert dec23_count == 0, "All Dec 23 rows must be rolled back"
    assert dec22_count == 3, "Dec 22 rows must be untouched"


# ---------------------------------------------------------------------------
# R15 — rollback on empty manifest is no-op
# ---------------------------------------------------------------------------


def test_R15_rollback_empty_manifest_noop(tmp_path):
    """R15: Manifest with no INSERT rows does nothing."""
    db = _make_isolated_db(tmp_path)
    manifest = tmp_path / "manifest_empty.csv"
    manifest.write_text(
        "stock_id,date,_action\n2330,2026-12-23,SKIP_NOT_IN_NEON_UNIVERSE\n"
    )

    with patch("scripts.recovery_dec23.os.environ.get", return_value=""):
        rollback(manifest, db)

    conn = sqlite3.connect(str(db))
    count = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date='2026-12-23'"
    ).fetchone()[0]
    conn.close()
    assert count == 0, "No-op: nothing was inserted, nothing deleted"


# ---------------------------------------------------------------------------
# R16 — fail-closed without NEON_URL
# ---------------------------------------------------------------------------


def test_R16_main_aborts_without_neon_url(tmp_path):
    """R16: main() returns rc=1 when NEON_URL is not set (both --dry-run and --execute)."""
    db = _make_isolated_db(tmp_path)
    env_without_neon = {k: v for k, v in os.environ.items() if k != "NEON_URL"}
    with patch.dict(os.environ, env_without_neon, clear=True):
        rc_dryrun = main(["--dry-run", "--db-path", str(db)])
        rc_execute = main(["--execute", "--db-path", str(db)])
    assert rc_dryrun == 1, "--dry-run without NEON_URL must return 1"
    assert rc_execute == 1, "--execute without NEON_URL must return 1"


# ---------------------------------------------------------------------------
# R17 — execute aborts when Neon universe is empty
# ---------------------------------------------------------------------------


def test_R17_execute_aborts_on_empty_neon_universe(tmp_path):
    """R17: --execute returns rc=1 when Neon Dec 22 universe is empty."""
    db = _make_isolated_db(tmp_path)
    stub_rows = [_make_row("2330", 1005.0, 5.0, "TWSE")]
    twse, tpex = _stub_artifacts(tmp_path, stub_rows)
    with (
        patch.dict(os.environ, {"NEON_URL": _FAKE_NEON_URL}),
        patch("scripts.recovery_dec23.TWSE_NORMALIZED", twse),
        patch("scripts.recovery_dec23.TPEX_NORMALIZED", tpex),
        patch("scripts.recovery_dec23.ARTIFACTS_DIR", tmp_path),
        patch("scripts.recovery_dec23.RECOVERY_DIR", tmp_path / "recovery"),
        patch("scripts.recovery_dec23.verify_artifacts"),
        patch(
            "scripts.recovery_dec23._get_neon_dec22_universe",
            return_value=set(),  # empty → abort for --execute
        ),
    ):
        rc = main(["--execute", "--db-path", str(db)])
    assert rc == 1, "--execute with empty Neon universe must return 1"


# ---------------------------------------------------------------------------
# R18 — insert_neon raises when NEON_URL not set
# ---------------------------------------------------------------------------


def test_R18_insert_neon_raises_without_neon_url(tmp_path):
    """R18: insert_neon() raises RuntimeError when NEON_URL is not set (fail-closed)."""
    env_without_neon = {k: v for k, v in os.environ.items() if k != "NEON_URL"}
    with patch.dict(os.environ, env_without_neon, clear=True):
        with pytest.raises(RuntimeError, match="NEON_URL not set"):
            insert_neon([{"stock_id": "2330", "date": TARGET_DATE}])
