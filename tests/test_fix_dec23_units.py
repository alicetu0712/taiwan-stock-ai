"""
tests/test_fix_dec23_units.py — FU01–FU14

Offline unit tests for scripts/fix_dec23_units.py.
No live database, no network access.

FU01  _to_float: handles str, commas, None, "--"
FU02  normalization: volume=raw/1_000, amount=raw/1_000_000 (not integer division)
FU03  normalization: fractional result preserved (no truncation)
FU04  load_manifest: returns only INSERT rows
FU05  load_manifest: extracts raw_volume and raw_amount
FU06  load_artifact_correct_values: volume and amount divided by correct divisors
FU07  build_fix_plan: raw current → to_fix
FU08  build_fix_plan: already-correct current → already_correct
FU09  build_fix_plan: unexpected value → unexpected list
FU10  build_fix_plan: idempotent — running twice gives same result
FU11  apply_sqlite_fix: row count mismatch raises (ROLLBACK, no commit)
FU12  apply_sqlite_fix: correct UPDATE applied for valid rows
FU13  rollback_sqlite: restores exact snapshot values (not formula)
FU14  TPEx rows normalized identically to TWSE rows
"""

from __future__ import annotations

import csv
import sqlite3
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from fix_dec23_units import (  # noqa: E402
    _AMOUNT_DIVISOR,
    _VOLUME_DIVISOR,
    _to_float,
    apply_sqlite_fix,
    build_fix_plan,
    rollback_sqlite,
    write_snapshot,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TARGET_DATE = "2026-12-23"


def _make_db(rows: list[dict], tmp_path: Path) -> Path:
    """Create a temporary SQLite DB with daily_prices for testing."""
    db = tmp_path / "test.db"
    conn = sqlite3.connect(str(db))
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
            "INSERT INTO daily_prices "
            "(stock_id,date,open,high,low,close,volume,amount,change_pct) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                r["stock_id"],
                r["date"],
                r.get("open"),
                r.get("high"),
                r.get("low"),
                r.get("close"),
                r.get("volume"),
                r.get("amount"),
                r.get("change_pct"),
            ),
        )
    conn.commit()
    conn.close()
    return db


def _make_manifest_csv(rows: list[dict], tmp_path: Path) -> Path:
    """Write a minimal manifest CSV."""
    path = tmp_path / "manifest.csv"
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
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


def _make_artifact_csv(rows: list[dict], tmp_path: Path, name: str) -> Path:
    """Write a minimal artifact CSV (TWSE or TPEx format)."""
    path = tmp_path / name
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
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


def _snapshot_rows_from_db(db: Path, sids: list[str]) -> list[dict]:
    """Read current DB values as snapshot rows (matches _SNAPSHOT_COLS)."""
    conn = sqlite3.connect(str(db))
    rows = []
    for sid in sids:
        cur = conn.execute(
            "SELECT id, stock_id, date, open, high, low, close, volume, amount, change_pct "
            "FROM daily_prices WHERE stock_id=? AND date=?",
            (sid, _TARGET_DATE),
        )
        row = cur.fetchone()
        if row:
            cols = [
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
            rows.append(dict(zip(cols, row)))
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# FU01: _to_float handles various inputs
# ---------------------------------------------------------------------------


def test_fu01_to_float_string_with_commas():
    assert _to_float("181,737,995") == 181737995.0


def test_fu01_to_float_none():
    assert _to_float(None) is None


def test_fu01_to_float_dash():
    assert _to_float("--") is None


def test_fu01_to_float_float_string():
    assert _to_float("181737995.0") == pytest.approx(181737995.0)


# ---------------------------------------------------------------------------
# FU02: normalization uses correct divisors
# ---------------------------------------------------------------------------


def test_fu02_volume_divisor():
    assert _VOLUME_DIVISOR == 1_000


def test_fu02_amount_divisor():
    assert _AMOUNT_DIVISOR == 1_000_000


def test_fu02_volume_normalization():
    raw = 181737995.0
    expected = raw / 1_000
    assert _to_float(str(raw)) / _VOLUME_DIVISOR == pytest.approx(expected)


def test_fu02_amount_normalization():
    raw = 15998685254.0
    expected = raw / 1_000_000
    assert _to_float(str(raw)) / _AMOUNT_DIVISOR == pytest.approx(expected)


# ---------------------------------------------------------------------------
# FU03: no integer truncation
# ---------------------------------------------------------------------------


def test_fu03_fractional_volume_preserved():
    raw = 181737995.0
    result = raw / _VOLUME_DIVISOR
    assert result == pytest.approx(181737.995)
    assert isinstance(result, float)


def test_fu03_fractional_amount_preserved():
    raw = 15998685254.0
    result = raw / _AMOUNT_DIVISOR
    assert result == pytest.approx(15998.685254)
    assert isinstance(result, float)


# ---------------------------------------------------------------------------
# FU04: load_manifest returns only INSERT rows
# ---------------------------------------------------------------------------


def test_fu04_manifest_only_insert(tmp_path, monkeypatch):
    rows = [
        {
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "volume": "181737995.0",
            "amount": "15998685254.0",
            "change_pct": "-3.759",
            "_action": "INSERT",
        },
        {
            "stock_id": "2330",
            "date": _TARGET_DATE,
            "volume": "26016548.0",
            "amount": "54299620135.0",
            "change_pct": "-4.2",
            "_action": "SKIP_NOT_IN_UNIVERSE",
        },
    ]
    mpath = _make_manifest_csv(rows, tmp_path)
    import fix_dec23_units as fdu

    monkeypatch.setattr(fdu, "MANIFEST_PATH", mpath)
    result = fdu.load_manifest(mpath)
    assert len(result) == 1
    assert result[0]["stock_id"] == "0050"


# ---------------------------------------------------------------------------
# FU05: load_manifest extracts raw_volume and raw_amount
# ---------------------------------------------------------------------------


def test_fu05_manifest_raw_values(tmp_path, monkeypatch):
    rows = [
        {
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "volume": "181737995.0",
            "amount": "15998685254.0",
            "change_pct": "-3.759",
            "_action": "INSERT",
        },
    ]
    mpath = _make_manifest_csv(rows, tmp_path)
    import fix_dec23_units as fdu

    result = fdu.load_manifest(mpath)
    assert result[0]["raw_volume"] == pytest.approx(181737995.0)
    assert result[0]["raw_amount"] == pytest.approx(15998685254.0)


# ---------------------------------------------------------------------------
# FU06: load_artifact_correct_values applies normalization
# ---------------------------------------------------------------------------


def test_fu06_artifact_normalization(tmp_path, monkeypatch):
    artifact_rows = [
        {
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "name": "元大台灣50",
            "open": "89.95",
            "high": "90.2",
            "low": "87.05",
            "close": "87.05",
            "volume": "181737995.0",
            "amount": "15998685254.0",
            "change_amount": "-3.4",
            "change_pct": "-3.759",
            "change_pct_null_reason": "",
            "market": "TWSE",
            "source": "TWSE_WEBSITE_CSV",
        },
    ]
    twse_path = _make_artifact_csv(artifact_rows, tmp_path, "twse.csv")
    tpex_path = _make_artifact_csv([], tmp_path, "tpex.csv")
    import fix_dec23_units as fdu

    monkeypatch.setattr(fdu, "TWSE_CSV", twse_path)
    monkeypatch.setattr(fdu, "TPEX_CSV", tpex_path)
    result = fdu.load_artifact_correct_values()
    assert "0050" in result
    assert result["0050"]["volume_correct"] == pytest.approx(181737.995)
    assert result["0050"]["amount_correct"] == pytest.approx(15998.685254)


# ---------------------------------------------------------------------------
# FU07: build_fix_plan — raw current → to_fix
# ---------------------------------------------------------------------------


def test_fu07_raw_current_goes_to_fix():
    snapshot = [
        {
            "id": 1,
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "open": 89.95,
            "high": 90.2,
            "low": 87.05,
            "close": 87.05,
            "volume": 181737995.0,
            "amount": 15998685254.0,
            "change_pct": -3.759,
        },
    ]
    correct = {"0050": {"volume_correct": 181737.995, "amount_correct": 15998.685254}}
    idx = {("0050", _TARGET_DATE)}
    to_fix, already_ok, unexpected = build_fix_plan(snapshot, correct, idx)
    assert len(to_fix) == 1
    assert len(already_ok) == 0
    assert len(unexpected) == 0
    assert to_fix[0]["_vol_correct"] == pytest.approx(181737.995)


# ---------------------------------------------------------------------------
# FU08: build_fix_plan — already-correct current → already_correct
# ---------------------------------------------------------------------------


def test_fu08_already_correct_skipped():
    snapshot = [
        {
            "id": 1,
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "open": 89.95,
            "high": 90.2,
            "low": 87.05,
            "close": 87.05,
            "volume": 181737.995,
            "amount": 15998.685254,
            "change_pct": -3.759,
        },
    ]
    correct = {"0050": {"volume_correct": 181737.995, "amount_correct": 15998.685254}}
    idx = {("0050", _TARGET_DATE)}
    to_fix, already_ok, unexpected = build_fix_plan(snapshot, correct, idx)
    assert len(to_fix) == 0
    assert len(already_ok) == 1
    assert len(unexpected) == 0


# ---------------------------------------------------------------------------
# FU09: build_fix_plan — unexpected value → unexpected list
# ---------------------------------------------------------------------------


def test_fu09_unexpected_value():
    snapshot = [
        {
            "id": 1,
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "open": 89.95,
            "high": 90.2,
            "low": 87.05,
            "close": 87.05,
            "volume": 99999.0,  # neither raw nor correct
            "amount": 15998.685254,
            "change_pct": -3.759,
        },
    ]
    correct = {"0050": {"volume_correct": 181737.995, "amount_correct": 15998.685254}}
    idx = {("0050", _TARGET_DATE)}
    to_fix, already_ok, unexpected = build_fix_plan(snapshot, correct, idx)
    assert len(unexpected) == 1
    assert len(to_fix) == 0


# ---------------------------------------------------------------------------
# FU10: idempotency — build_fix_plan on already-fixed DB returns empty to_fix
# ---------------------------------------------------------------------------


def test_fu10_idempotency(tmp_path):
    rows = [
        {
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "volume": 181737.995,
            "amount": 15998.685254,
            "open": 89.95,
            "high": 90.2,
            "low": 87.05,
            "close": 87.05,
        }
    ]
    db = _make_db(rows, tmp_path)
    snap = _snapshot_rows_from_db(db, ["0050"])
    correct = {"0050": {"volume_correct": 181737.995, "amount_correct": 15998.685254}}
    idx = {("0050", _TARGET_DATE)}
    to_fix, already_ok, unexpected = build_fix_plan(snap, correct, idx)
    assert len(to_fix) == 0
    assert len(already_ok) == 1


# ---------------------------------------------------------------------------
# FU11: apply_sqlite_fix — row count mismatch raises RuntimeError
# ---------------------------------------------------------------------------


def test_fu11_sqlite_row_count_mismatch(tmp_path):
    rows = [
        {
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "volume": 181737995.0,
            "amount": 15998685254.0,
            "open": 89.95,
            "high": 90.2,
            "low": 87.05,
            "close": 87.05,
        }
    ]
    db = _make_db(rows, tmp_path)
    snap = _snapshot_rows_from_db(db, ["0050"])
    # Build a to_fix list with a WRONG id to force 0 rows updated
    to_fix = [
        {
            **snap[0],
            "id": 99999,
            "_vol_correct": 181737.995,
            "_amt_correct": 15998.685254,
        }
    ]
    with pytest.raises(RuntimeError, match="row count mismatch"):
        apply_sqlite_fix(db, to_fix)
    # Verify DB was NOT modified (transaction rolled back)
    conn = sqlite3.connect(str(db))
    cur = conn.execute("SELECT volume FROM daily_prices WHERE stock_id='0050'")
    vol = cur.fetchone()[0]
    conn.close()
    assert vol == pytest.approx(181737995.0)  # unchanged


# ---------------------------------------------------------------------------
# FU12: apply_sqlite_fix — correct UPDATE applied
# ---------------------------------------------------------------------------


def test_fu12_sqlite_fix_applied(tmp_path):
    rows = [
        {
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "volume": 181737995.0,
            "amount": 15998685254.0,
            "open": 89.95,
            "high": 90.2,
            "low": 87.05,
            "close": 87.05,
        }
    ]
    db = _make_db(rows, tmp_path)
    snap = _snapshot_rows_from_db(db, ["0050"])
    to_fix = [{**snap[0], "_vol_correct": 181737.995, "_amt_correct": 15998.685254}]
    n = apply_sqlite_fix(db, to_fix)
    assert n == 1
    conn = sqlite3.connect(str(db))
    cur = conn.execute("SELECT volume, amount FROM daily_prices WHERE stock_id='0050'")
    vol, amt = cur.fetchone()
    conn.close()
    assert vol == pytest.approx(181737.995)
    assert amt == pytest.approx(15998.685254)


# ---------------------------------------------------------------------------
# FU13: rollback_sqlite restores exact snapshot values (not formula)
# ---------------------------------------------------------------------------


def test_fu13_rollback_restores_exact(tmp_path):
    # DB starts with correct values, snapshot has raw (original) values
    rows = [
        {
            "stock_id": "0050",
            "date": _TARGET_DATE,
            "volume": 181737.995,
            "amount": 15998.685254,
            "open": 89.95,
            "high": 90.2,
            "low": 87.05,
            "close": 87.05,
        }
    ]
    db = _make_db(rows, tmp_path)
    snap_rows = _snapshot_rows_from_db(db, ["0050"])
    # Override snapshot to have the raw (original) value we want to restore to
    snap_rows[0]["volume"] = 181737995.0
    snap_rows[0]["amount"] = 15998685254.0

    # Write snapshot CSV
    snap_path = write_snapshot(snap_rows, "test")

    # Rollback should write 181737995.0 back
    n = rollback_sqlite(db, snap_path)
    assert n == 1
    conn = sqlite3.connect(str(db))
    vol, amt = conn.execute(
        "SELECT volume, amount FROM daily_prices WHERE stock_id='0050'"
    ).fetchone()
    conn.close()
    assert vol == pytest.approx(181737995.0)
    assert amt == pytest.approx(15998685254.0)  # restored to raw value from snapshot


# ---------------------------------------------------------------------------
# FU14: TPEx rows normalized identically to TWSE rows
# ---------------------------------------------------------------------------


def test_fu14_tpex_normalization(tmp_path, monkeypatch):
    tpex_rows = [
        {
            "stock_id": "6505",
            "date": _TARGET_DATE,
            "name": "台塑化",
            "open": "50.0",
            "high": "51.0",
            "low": "49.5",
            "close": "50.5",
            "volume": "45426049.0",
            "amount": "2298600000.0",
            "change_amount": "-0.5",
            "change_pct": "-0.98",
            "change_pct_null_reason": "",
            "market": "TPEx",
            "source": "TPEX_OPENAPI",
        },
    ]
    twse_path = _make_artifact_csv([], tmp_path, "twse.csv")
    tpex_path = _make_artifact_csv(tpex_rows, tmp_path, "tpex.csv")
    import fix_dec23_units as fdu

    monkeypatch.setattr(fdu, "TWSE_CSV", twse_path)
    monkeypatch.setattr(fdu, "TPEX_CSV", tpex_path)
    result = fdu.load_artifact_correct_values()
    assert "6505" in result
    assert result["6505"]["volume_correct"] == pytest.approx(45426049.0 / 1_000)
    assert result["6505"]["amount_correct"] == pytest.approx(2298600000.0 / 1_000_000)
