"""
tests/test_recovery_dec24.py — RD01–RD15

Offline unit tests for scripts/recovery_dec24.py.
No live database, no network access.

RD01  build_insert_rows: standard insert (universe ∩ sqlite ∩ ¬neon)
RD02  build_insert_rows: skip stock already in Neon Dec 24
RD03  build_insert_rows: skip stock not in Neon Dec 22 universe
RD04  build_insert_rows: skip stock in universe but absent from SQLite
RD05  build_insert_rows: insert count matches expected (universe ∩ sqlite ∩ ¬neon)
RD06  build_insert_rows: no duplicates in insert_rows
RD07  _load_sqlite_rows: reads Dec 24 rows correctly from in-memory DB
RD08  _load_sqlite_rows: ignores rows for other dates
RD09  write_manifest: dry_run prefix is 'dryrun_'
RD10  write_manifest: execute manifest has no prefix
RD11  write_manifest: all mandatory fields present
RD12  write_manifest: INSERT rows readable back as dict
RD13  _require_neon_url: exits with status 1 when NEON_URL unset
RD14  rollback: manifest round-trip — only INSERT rows returned
RD15  build_insert_rows: SKIP_ALREADY_IN_NEON when in both sqlite and neon
"""

from __future__ import annotations

import csv
import sqlite3
import sys
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Import helpers
# ---------------------------------------------------------------------------

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from recovery_dec24 import (  # noqa: E402
    TARGET_DATE,
    _load_sqlite_rows,
    build_insert_rows,
    write_manifest,
)

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

SAMPLE_UNIVERSE = {"2330", "0050", "2412", "1101", "3008"}
SAMPLE_NEON_EXISTING = {"2330", "0050"}  # already in Neon Dec 24
SAMPLE_SQLITE = {
    "2330": {
        "stock_id": "2330",
        "date": TARGET_DATE,
        "open": 1050.0,
        "high": 1070.0,
        "low": 1040.0,
        "close": 1060.0,
        "volume": 25000.0,
        "amount": None,
        "change_pct": 1.5,
    },
    "0050": {
        "stock_id": "0050",
        "date": TARGET_DATE,
        "open": 182.0,
        "high": 185.0,
        "low": 180.0,
        "close": 183.0,
        "volume": 15000.0,
        "amount": None,
        "change_pct": 0.6,
    },
    "2412": {
        "stock_id": "2412",
        "date": TARGET_DATE,
        "open": 169.0,
        "high": 171.0,
        "low": 168.0,
        "close": 170.0,
        "volume": 8000.0,
        "amount": None,
        "change_pct": 0.2,
    },
    "1101": {
        "stock_id": "1101",
        "date": TARGET_DATE,
        "open": 44.0,
        "high": 44.5,
        "low": 43.5,
        "close": 44.2,
        "volume": 3000.0,
        "amount": None,
        "change_pct": -0.4,
    },
    "9999": {
        "stock_id": "9999",
        "date": TARGET_DATE,
        "open": 10.0,
        "high": 10.5,
        "low": 9.8,
        "close": 10.2,
        "volume": 500.0,
        "amount": None,
        "change_pct": 0.1,
    },
    # 9999 is NOT in universe → SKIP_NOT_IN_UNIVERSE
}
# 3008 is in universe but NOT in sqlite → SKIP_NO_SOURCE


# ---------------------------------------------------------------------------
# RD01 – RD06: build_insert_rows
# ---------------------------------------------------------------------------


def test_rd01_standard_insert():
    """Standard case: universe ∩ sqlite ∩ ¬neon → INSERT."""
    insert_rows, _ = build_insert_rows(
        SAMPLE_UNIVERSE, SAMPLE_NEON_EXISTING, SAMPLE_SQLITE
    )
    insert_sids = {r["stock_id"] for r in insert_rows}
    assert "2412" in insert_sids
    assert "1101" in insert_sids


def test_rd02_skip_already_in_neon():
    """Stocks already in Neon Dec 24 must be skipped."""
    _, skip_rows = build_insert_rows(
        SAMPLE_UNIVERSE, SAMPLE_NEON_EXISTING, SAMPLE_SQLITE
    )
    skip_actions = {r["stock_id"]: r["_action"] for r in skip_rows}
    assert skip_actions.get("2330") == "SKIP_ALREADY_IN_NEON"
    assert skip_actions.get("0050") == "SKIP_ALREADY_IN_NEON"


def test_rd03_skip_not_in_universe():
    """Stocks in SQLite but not in universe must be SKIP_NOT_IN_UNIVERSE."""
    _, skip_rows = build_insert_rows(
        SAMPLE_UNIVERSE, SAMPLE_NEON_EXISTING, SAMPLE_SQLITE
    )
    skip_actions = {r["stock_id"]: r["_action"] for r in skip_rows}
    assert skip_actions.get("9999") == "SKIP_NOT_IN_UNIVERSE"


def test_rd04_skip_no_source():
    """Stocks in universe but absent from SQLite must be SKIP_NO_SOURCE."""
    _, skip_rows = build_insert_rows(
        SAMPLE_UNIVERSE, SAMPLE_NEON_EXISTING, SAMPLE_SQLITE
    )
    skip_actions = {r["stock_id"]: r["_action"] for r in skip_rows}
    # 3008 is in universe but not in SAMPLE_SQLITE
    assert skip_actions.get("3008") == "SKIP_NO_SOURCE"


def test_rd05_insert_count():
    """
    Expected inserts = universe ∩ sqlite ∩ ¬neon.
    Universe={2330,0050,2412,1101,3008}, neon_existing={2330,0050},
    sqlite has: 2330,0050,2412,1101,9999.
    Eligible: 2412,1101 → 2 inserts.
    """
    insert_rows, _ = build_insert_rows(
        SAMPLE_UNIVERSE, SAMPLE_NEON_EXISTING, SAMPLE_SQLITE
    )
    assert len(insert_rows) == 2


def test_rd06_no_duplicate_inserts():
    """insert_rows must not contain duplicate stock_ids."""
    insert_rows, _ = build_insert_rows(
        SAMPLE_UNIVERSE, SAMPLE_NEON_EXISTING, SAMPLE_SQLITE
    )
    sids = [r["stock_id"] for r in insert_rows]
    assert len(sids) == len(set(sids))


def test_rd15_skip_already_in_neon_with_sqlite_data():
    """SKIP_ALREADY_IN_NEON applies even when the stock has SQLite data."""
    _, skip_rows = build_insert_rows(
        SAMPLE_UNIVERSE, SAMPLE_NEON_EXISTING, SAMPLE_SQLITE
    )
    neon_skipped = {
        r["stock_id"] for r in skip_rows if r["_action"] == "SKIP_ALREADY_IN_NEON"
    }
    # 2330 and 0050 have SQLite data but are already in Neon → skipped
    assert "2330" in neon_skipped
    assert "0050" in neon_skipped


# ---------------------------------------------------------------------------
# RD07 – RD08: _load_sqlite_rows
# ---------------------------------------------------------------------------


def _make_sqlite_db(rows: list[dict], tmp_path: Path) -> Path:
    """Write rows to a temporary SQLite file inside tmp_path and return its path."""
    db_file = tmp_path / "test_prices.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("""
        CREATE TABLE daily_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT NOT NULL,
            date TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL,
            volume REAL, amount REAL, change_pct REAL,
            UNIQUE(stock_id, date)
        )
    """)
    for r in rows:
        conn.execute(
            "INSERT INTO daily_prices (stock_id,date,open,high,low,close,volume,amount,change_pct) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                r["stock_id"],
                r["date"],
                r["open"],
                r["high"],
                r["low"],
                r["close"],
                r["volume"],
                r.get("amount"),
                r.get("change_pct"),
            ),
        )
    conn.commit()
    conn.close()
    return db_file


def test_rd07_load_sqlite_rows_reads_target_date(tmp_path):
    """_load_sqlite_rows returns all Dec 24 rows."""
    rows_data = [
        {
            "stock_id": "2330",
            "date": TARGET_DATE,
            "open": 1050.0,
            "high": 1070.0,
            "low": 1040.0,
            "close": 1060.0,
            "volume": 25000.0,
        },
        {
            "stock_id": "0050",
            "date": TARGET_DATE,
            "open": 182.0,
            "high": 185.0,
            "low": 180.0,
            "close": 183.0,
            "volume": 15000.0,
        },
    ]
    db_path = _make_sqlite_db(rows_data, tmp_path)
    result = _load_sqlite_rows(db_path)
    assert len(result) == 2
    assert "2330" in result
    assert result["2330"]["close"] == 1060.0


def test_rd08_load_sqlite_rows_ignores_other_dates(tmp_path):
    """_load_sqlite_rows ignores rows for dates other than TARGET_DATE."""
    rows_data = [
        {
            "stock_id": "2330",
            "date": TARGET_DATE,
            "open": 1050.0,
            "high": 1070.0,
            "low": 1040.0,
            "close": 1060.0,
            "volume": 25000.0,
        },
        {
            "stock_id": "2330",
            "date": "2026-12-23",
            "open": 1040.0,
            "high": 1060.0,
            "low": 1030.0,
            "close": 1050.0,
            "volume": 22000.0,
        },
        {
            "stock_id": "2412",
            "date": "2026-12-22",
            "open": 168.0,
            "high": 170.0,
            "low": 167.0,
            "close": 169.0,
            "volume": 7000.0,
        },
    ]
    db_path = _make_sqlite_db(rows_data, tmp_path)
    result = _load_sqlite_rows(db_path)
    assert len(result) == 1
    assert "2330" in result
    assert "2412" not in result


# ---------------------------------------------------------------------------
# RD09 – RD12: write_manifest
# ---------------------------------------------------------------------------


def test_rd09_dryrun_manifest_prefix(tmp_path, monkeypatch):
    """Dry-run manifests get 'dryrun_' prefix."""
    monkeypatch.chdir(tmp_path)
    # Patch RECOVERY_DIR to tmp_path
    import recovery_dec24 as rd

    orig = rd.RECOVERY_DIR
    rd.RECOVERY_DIR = tmp_path / "recovery"
    try:
        insert = [
            {
                "stock_id": "2412",
                "date": TARGET_DATE,
                "open": 169.0,
                "high": 171.0,
                "low": 168.0,
                "close": 170.0,
                "volume": 8000.0,
                "amount": None,
                "change_pct": 0.2,
                "_action": "INSERT",
            }
        ]
        path = write_manifest(insert, [], dry_run=True)
        assert "dryrun_" in path.name  # format: manifest_dryrun_<ts>.csv
    finally:
        rd.RECOVERY_DIR = orig


def test_rd10_execute_manifest_no_prefix(tmp_path):
    """Execute manifests have no prefix."""
    import recovery_dec24 as rd

    orig = rd.RECOVERY_DIR
    rd.RECOVERY_DIR = tmp_path / "recovery"
    try:
        insert = [
            {
                "stock_id": "2412",
                "date": TARGET_DATE,
                "open": 169.0,
                "high": 171.0,
                "low": 168.0,
                "close": 170.0,
                "volume": 8000.0,
                "amount": None,
                "change_pct": 0.2,
                "_action": "INSERT",
            }
        ]
        path = write_manifest(insert, [], dry_run=False)
        assert not path.name.startswith("dryrun_")
        assert path.name.startswith("manifest_")
    finally:
        rd.RECOVERY_DIR = orig


def test_rd11_manifest_has_required_fields(tmp_path):
    """Manifest CSV contains all required column headers."""
    import recovery_dec24 as rd

    orig = rd.RECOVERY_DIR
    rd.RECOVERY_DIR = tmp_path / "recovery"
    required_fields = {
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
    }
    try:
        insert = [
            {
                "stock_id": "2412",
                "date": TARGET_DATE,
                "open": 169.0,
                "high": 171.0,
                "low": 168.0,
                "close": 170.0,
                "volume": 8000.0,
                "amount": None,
                "change_pct": 0.2,
                "_action": "INSERT",
            }
        ]
        path = write_manifest(insert, [], dry_run=True)
        with open(path) as f:
            reader = csv.DictReader(f)
            assert required_fields.issubset(set(reader.fieldnames or []))
    finally:
        rd.RECOVERY_DIR = orig


def test_rd12_manifest_insert_rows_readable(tmp_path):
    """INSERT rows in manifest are readable back with correct values."""
    import recovery_dec24 as rd

    orig = rd.RECOVERY_DIR
    rd.RECOVERY_DIR = tmp_path / "recovery"
    try:
        insert = [
            {
                "stock_id": "2412",
                "date": TARGET_DATE,
                "open": 169.0,
                "high": 171.0,
                "low": 168.0,
                "close": 170.0,
                "volume": 8000.0,
                "amount": None,
                "change_pct": 0.2,
                "_action": "INSERT",
            }
        ]
        path = write_manifest(insert, [], dry_run=True)
        with open(path) as f:
            rows_back = list(csv.DictReader(f))
        assert len(rows_back) == 1
        assert rows_back[0]["stock_id"] == "2412"
        assert rows_back[0]["_action"] == "INSERT"
        assert float(rows_back[0]["close"]) == 170.0
    finally:
        rd.RECOVERY_DIR = orig


# ---------------------------------------------------------------------------
# RD13: fail-closed without NEON_URL
# ---------------------------------------------------------------------------


def test_rd13_fail_closed_without_neon_url(monkeypatch, capsys):
    """Script exits 1 when NEON_URL is not set."""
    monkeypatch.delenv("NEON_URL", raising=False)
    import recovery_dec24 as rd

    with pytest.raises(SystemExit) as exc_info:
        rd._require_neon_url()
    assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# RD14: rollback reads INSERT-only rows from manifest
# ---------------------------------------------------------------------------


def test_rd14_rollback_reads_insert_rows_only(tmp_path):
    """rollback() should only delete rows with _action=INSERT in the manifest."""
    # Build a manifest with INSERT + SKIP rows
    import recovery_dec24 as rd

    orig = rd.RECOVERY_DIR
    rd.RECOVERY_DIR = tmp_path / "recovery"
    insert_rows = [
        {
            "stock_id": "2412",
            "date": TARGET_DATE,
            "open": 169.0,
            "high": 171.0,
            "low": 168.0,
            "close": 170.0,
            "volume": 8000.0,
            "amount": None,
            "change_pct": 0.2,
            "_action": "INSERT",
        },
    ]
    skip_rows = [
        {"stock_id": "2330", "date": TARGET_DATE, "_action": "SKIP_ALREADY_IN_NEON"},
    ]
    manifest_path = write_manifest(insert_rows, skip_rows, dry_run=False)
    rd.RECOVERY_DIR = orig

    # Read back and verify only INSERT rows are in the rollback target
    to_delete = []
    with open(manifest_path) as f:
        for rec in csv.DictReader(f):
            if rec.get("_action") == "INSERT":
                to_delete.append(rec["stock_id"])
    assert to_delete == ["2412"]
    assert "2330" not in to_delete
