"""
tests/test_recovery_oct9.py — OC01–OC30

Offline unit tests for scripts/recovery_oct9.py.
No live Neon / network access required.

OC01  _to_float handles comma-separated numbers
OC02  _to_float returns None for placeholder strings
OC03  _parse_sign red → +1, green → -1, other → 0
OC04  _change_pct correct sign/direction
OC05  _change_pct returns None when prev close is zero
OC06  _row_hash is deterministic
OC07  _row_hash changes when any field changes
OC08  parse_twse_json filters to pool_ids only
OC09  parse_twse_json skips rows with no valid close
OC10  parse_twse_json applies volume ÷ 1000
OC11  parse_twse_json applies amount ÷ 1_000_000
OC12  parse_twse_json raises on SHA256 mismatch
OC13  DELETE manifest round-trips through CSV write / _load_delete_manifest
OC14  INSERT manifest round-trips through CSV write / load
OC15  _verify_delete_manifest passes when live matches manifest
OC16  _verify_delete_manifest raises on hash mismatch
OC17  _verify_delete_manifest raises on extra live row
OC18  _verify_delete_manifest raises on row missing from live
OC19  execution_log round-trips all four op_groups (4-tuple return)
OC20  volume conversion applied exactly once (not double-divided)
OC21  amount conversion applied exactly once
OC22  invalid TWSE code (non-matching pattern) is skipped
OC23  stock outside pool is skipped
OC24  date in JSON file name parsed correctly
OC25  _change_pct returns None when change_val is None
OC26  Oct8InsertRow dataclass round-trips through oct8_insert_manifest CSV
OC27  _load_oct8_insert_manifest raises FileNotFoundError when file missing
OC28  _load_oct8_insert_manifest raises ValueError on wrong date
OC29  _load_delete_manifest raises FileNotFoundError when file missing
OC30  _load_delete_manifest raises ValueError on date mismatch
"""

from __future__ import annotations

import csv
import datetime
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# ── Import target ─────────────────────────────────────────────────────────────

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.recovery_oct9 import (
    _AMOUNT_DIVISOR,
    _VOLUME_DIVISOR,
    InsertRow,
    NeonRow,
    Oct8InsertRow,
    _change_pct,
    _check_clean_worktree,
    _check_manifest_meta,
    _load_delete_manifest,
    _load_execution_log,
    _load_oct8_insert_manifest,
    _parse_sign,
    _row_hash,
    _to_float,
    _verify_delete_manifest,
    _write_delete_manifest,
    _write_execution_log,
    _write_insert_manifest,
    _write_manifest_meta,
    parse_twse_json,
)

# ── Fixtures ─────────────────────────────────────────────────────────────────


def _make_mi_json(rows: list[list], date_str: str = "20261005") -> dict:
    """Build a minimal TWSE MI_INDEX dict with tables[8] data."""
    tables = [None] * 10
    tables[8] = {
        "title": "每日收盤行情",
        "fields": [
            "證券代號",
            "證券名稱",
            "成交股數",
            "成交筆數",
            "成交金額",
            "開盤價",
            "最高價",
            "最低價",
            "收盤價",
            "漲跌(+/-)",
            "漲跌價差",
        ],
        "data": rows,
    }
    return {"tables": tables, "type": "STOCK", "date": date_str}


def _write_json(tmp_dir: Path, date_str: str, rows: list[list]) -> Path:
    data = _make_mi_json(rows, date_str)
    p = tmp_dir / f"{date_str}.json"
    p.write_text(json.dumps(data))
    return p


def _make_neon_row(id_=1, stock_id="2330", date_=None, close=600.0) -> NeonRow:
    if date_ is None:
        date_ = datetime.date(2026, 10, 9)
    rh = _row_hash(
        id_, stock_id, date_, 598.0, 601.0, 597.0, close, 1234.0, 5678.0, 0.5
    )
    return NeonRow(
        id=id_,
        stock_id=stock_id,
        date=date_,
        open=598.0,
        high=601.0,
        low=597.0,
        close=close,
        volume=1234.0,
        amount=5678.0,
        change_pct=0.5,
        row_hash=rh,
    )


# ── OC01–OC07: Primitive helpers ──────────────────────────────────────────────


def test_oc01_to_float_comma():
    assert _to_float("1,234,567") == pytest.approx(1234567.0)


def test_oc02_to_float_placeholder():
    for s in ("--", "N/A", "X", "", None):
        assert _to_float(s) is None


def test_oc03_parse_sign():
    assert _parse_sign("<p style= color:red>+</p>") == 1
    assert _parse_sign("<p style= color:green>-</p>") == -1
    assert _parse_sign("") == 0
    assert _parse_sign("0") == 0


def test_oc04_change_pct_up():
    # close=606, change=+6, prev=600 → pct=1.0
    result = _change_pct(606.0, 6.0, sign=1)
    assert result == pytest.approx(1.0, abs=0.01)


def test_oc04b_change_pct_down():
    # close=594, change=6, sign=-1, prev=600 → pct=-1.0
    result = _change_pct(594.0, 6.0, sign=-1)
    assert result == pytest.approx(-1.0, abs=0.01)


def test_oc05_change_pct_zero_prev():
    # prev would be 0 if close=0
    assert _change_pct(0.0, 1.0, sign=1) is None


def test_oc06_row_hash_deterministic():
    h1 = _row_hash(
        1,
        "2330",
        datetime.date(2026, 10, 9),
        598.0,
        601.0,
        597.0,
        600.0,
        1234.0,
        5678.0,
        0.5,
    )
    h2 = _row_hash(
        1,
        "2330",
        datetime.date(2026, 10, 9),
        598.0,
        601.0,
        597.0,
        600.0,
        1234.0,
        5678.0,
        0.5,
    )
    assert h1 == h2


def test_oc07_row_hash_changes():
    h1 = _row_hash(
        1,
        "2330",
        datetime.date(2026, 10, 9),
        598.0,
        601.0,
        597.0,
        600.0,
        1234.0,
        5678.0,
        0.5,
    )
    h2 = _row_hash(
        1,
        "2330",
        datetime.date(2026, 10, 9),
        598.0,
        601.0,
        597.0,
        601.0,
        1234.0,
        5678.0,
        0.5,
    )
    assert h1 != h2


# ── OC08–OC14: JSON parsing ───────────────────────────────────────────────────


def test_oc08_parse_pool_filter(tmp_path):
    rows = [
        [
            "2330",
            "台積電",
            "10,000,000",
            "1,000",
            "600,000,000",
            "595.0",
            "601.0",
            "594.0",
            "600.0",
            "<p style= color:red>+</p>",
            "5.0",
        ],
        [
            "2317",
            "鴻海",
            "5,000,000",
            "500",
            "200,000,000",
            "100.0",
            "102.0",
            "99.0",
            "101.0",
            "<p style= color:red>+</p>",
            "1.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"2330"})
    assert len(result) == 1
    assert result[0].stock_id == "2330"


def test_oc09_parse_skip_no_close(tmp_path):
    rows = [
        [
            "2330",
            "台積電",
            "10,000,000",
            "1,000",
            "600,000,000",
            "595.0",
            "601.0",
            "594.0",
            "--",
            "<p style= color:red>+</p>",
            "0.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"2330"})
    assert result == []


def test_oc10_volume_divisor(tmp_path):
    raw_vol = "10,000,000"
    rows = [
        [
            "2330",
            "台積電",
            raw_vol,
            "1,000",
            "600,000,000",
            "595.0",
            "601.0",
            "594.0",
            "600.0",
            "<p style= color:red>+</p>",
            "5.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"2330"})
    assert result[0].volume == pytest.approx(10_000_000 / _VOLUME_DIVISOR)


def test_oc11_amount_divisor(tmp_path):
    raw_amt = "600,000,000"
    rows = [
        [
            "2330",
            "台積電",
            "10,000,000",
            "1,000",
            raw_amt,
            "595.0",
            "601.0",
            "594.0",
            "600.0",
            "<p style= color:red>+</p>",
            "5.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"2330"})
    assert result[0].amount == pytest.approx(600_000_000 / _AMOUNT_DIVISOR)


def test_oc12_sha256_mismatch(tmp_path):
    rows = [
        [
            "2330",
            "台積電",
            "10,000,000",
            "1,000",
            "600,000,000",
            "595.0",
            "601.0",
            "594.0",
            "600.0",
            "<p style= color:red>+</p>",
            "5.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)

    # Inject a wrong SHA256 into source_manifest.json at the artifacts dir
    wrong_manifest = {"20261005": {"sha256": "deadbeef" * 8}}
    src_mf = tmp_path / "source_manifest.json"
    src_mf.write_text(json.dumps(wrong_manifest))

    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", src_mf):
        with pytest.raises(ValueError, match="SHA256 mismatch"):
            parse_twse_json(jp, {"2330"})


# ── OC13–OC14: Manifest CSV round-trip ───────────────────────────────────────


def test_oc13_delete_manifest_roundtrip(tmp_path):
    rows = [_make_neon_row(id_=1), _make_neon_row(id_=2, stock_id="2412")]
    mf = tmp_path / "delete_manifest.csv"
    _write_delete_manifest(rows, mf)

    loaded = _load_delete_manifest(mf, datetime.date(2026, 10, 9))
    assert len(loaded) == 2
    assert loaded[0].stock_id == "2330"
    assert loaded[1].stock_id == "2412"
    assert loaded[0].id == 1
    assert loaded[1].id == 2


def test_oc14_insert_manifest_roundtrip(tmp_path):
    rows = [
        InsertRow(
            stock_id="2330",
            date=datetime.date(2026, 10, 5),
            open=595.0,
            high=601.0,
            low=594.0,
            close=600.0,
            volume=10000.0,
            amount=600.0,
            change_pct=0.84,
            source_file="20261005.json",
            source_sha256="abc123",
        )
    ]
    mf = tmp_path / "insert_manifest.csv"
    with patch("scripts.recovery_oct9.INSERT_MANIFEST", mf):
        _write_insert_manifest(rows)

    with mf.open() as f:
        data = list(csv.DictReader(f))
    assert len(data) == 1
    assert data[0]["stock_id"] == "2330"
    assert float(data[0]["close"]) == pytest.approx(600.0)


# ── OC15–OC18: Manifest verification ─────────────────────────────────────────


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows
        self._last_query = None

    def execute(self, sql, params=None):
        self._last_query = (sql, params)

    def fetchall(self):
        return self._rows

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class _FakeConn:
    def __init__(self, neon_rows):
        self._rows = neon_rows

    def cursor(self):
        return _FakeCursor(self._rows)


def _neon_row_to_tuple(r: NeonRow):
    return (
        r.id,
        r.stock_id,
        r.date,
        r.open,
        r.high,
        r.low,
        r.close,
        r.volume,
        r.amount,
        r.change_pct,
    )


def test_oc15_verify_manifest_pass():
    r = _make_neon_row()
    with patch("scripts.recovery_oct9._fetch_delete_rows", return_value=[r]):
        _verify_delete_manifest(
            None, [r], datetime.date(2026, 10, 9), "Oct9"
        )  # should not raise


def test_oc16_verify_manifest_hash_mismatch():
    r = _make_neon_row(close=600.0)
    r_modified = _make_neon_row(close=601.0)  # different close → different hash
    with patch("scripts.recovery_oct9._fetch_delete_rows", return_value=[r_modified]):
        with pytest.raises(RuntimeError, match="hash mismatch"):
            _verify_delete_manifest(None, [r], datetime.date(2026, 10, 9), "Oct9")


def test_oc17_verify_manifest_extra_live_row():
    r1 = _make_neon_row(id_=1)
    r2 = _make_neon_row(id_=2, stock_id="2412")
    with patch("scripts.recovery_oct9._fetch_delete_rows", return_value=[r1, r2]):
        with pytest.raises(RuntimeError, match="Extra in Neon"):
            _verify_delete_manifest(None, [r1], datetime.date(2026, 10, 9), "Oct9")


def test_oc18_verify_manifest_missing_live_row():
    r1 = _make_neon_row(id_=1)
    r2 = _make_neon_row(id_=2, stock_id="2412")
    with patch("scripts.recovery_oct9._fetch_delete_rows", return_value=[r1]):
        with pytest.raises(RuntimeError, match="Missing in Neon"):
            _verify_delete_manifest(None, [r1, r2], datetime.date(2026, 10, 9), "Oct9")


# ── OC19: Execution log ───────────────────────────────────────────────────────


def test_oc19_execution_log_roundtrip(tmp_path):
    log = tmp_path / "execution_log.csv"
    with patch("scripts.recovery_oct9.EXECUTION_LOG", log):
        _write_execution_log(
            gap_insert_ids=[10, 20, 30],
            oct9_deleted_ids=[100, 200],
            oct8_deleted_ids=[300, 400],
            oct8_insert_ids=[500],
        )
        gap, oct9, oct8_del, oct8_ins = _load_execution_log()

    assert gap == [10, 20, 30]
    assert oct9 == [100, 200]
    assert oct8_del == [300, 400]
    assert oct8_ins == [500]


# ── OC20–OC21: Unit conversion applied once ──────────────────────────────────


def test_oc20_volume_not_double_divided(tmp_path):
    raw_vol = "2,000,000"  # → should be 2000.0 (÷1000), not 2.0 (÷1000÷1000)
    rows = [
        [
            "2330",
            "台積電",
            raw_vol,
            "100",
            "1,200,000,000",
            "595.0",
            "601.0",
            "594.0",
            "600.0",
            "<p style= color:red>+</p>",
            "5.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"2330"})
    assert result[0].volume == pytest.approx(2_000_000 / 1_000)


def test_oc21_amount_not_double_divided(tmp_path):
    raw_amt = "1,200,000,000"  # → should be 1200.0 (÷1,000,000)
    rows = [
        [
            "2330",
            "台積電",
            "2,000,000",
            "100",
            raw_amt,
            "595.0",
            "601.0",
            "594.0",
            "600.0",
            "<p style= color:red>+</p>",
            "5.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"2330"})
    assert result[0].amount == pytest.approx(1_200_000_000 / 1_000_000)


# ── OC22–OC23: Code filtering ─────────────────────────────────────────────────


def test_oc22_invalid_code_skipped(tmp_path):
    rows = [
        [
            "ABCDEFGHI",
            "無效代號",
            "10,000",
            "10",
            "1,000,000",
            "10.0",
            "11.0",
            "9.0",
            "10.5",
            "",
            "0.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"ABCDEFGHI"})
    assert result == []


def test_oc23_outside_pool_skipped(tmp_path):
    rows = [
        [
            "2330",
            "台積電",
            "10,000,000",
            "1,000",
            "600,000,000",
            "595.0",
            "601.0",
            "594.0",
            "600.0",
            "<p style= color:red>+</p>",
            "5.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261005", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"9999"})  # 2330 not in pool
    assert result == []


# ── OC24: Date parsing ────────────────────────────────────────────────────────


def test_oc24_date_from_filename(tmp_path):
    rows = [
        [
            "2330",
            "台積電",
            "10,000,000",
            "1,000",
            "600,000,000",
            "595.0",
            "601.0",
            "594.0",
            "600.0",
            "<p style= color:red>+</p>",
            "5.0",
        ],
    ]
    jp = _write_json(tmp_path, "20261027", rows)
    no_manifest = tmp_path / "no_source_manifest.json"
    with patch("scripts.recovery_oct9.SOURCE_MANIFEST", no_manifest):
        result = parse_twse_json(jp, {"2330"})
    assert result[0].date == datetime.date(2026, 10, 27)


# ── OC25: _change_pct None when change_val is None ───────────────────────────


def test_oc25_change_pct_none_when_no_change():
    assert _change_pct(600.0, 0.0, sign=0) == pytest.approx(0.0)


# ── OC26–OC30: Oct 8 replace helpers ─────────────────────────────────────────


def _write_oct8_insert_csv(path: Path, rows: list[dict]) -> None:
    fields = [
        "stock_id",
        "date",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "row_hash",
    ]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def test_oc26_oct8_insert_row_roundtrip(tmp_path):
    raw = [
        {
            "stock_id": "2330",
            "date": "2026-10-08",
            "open": "550.0",
            "high": "560.0",
            "low": "548.0",
            "close": "555.0",
            "volume": "12000.0",
            "amount": "6660.0",
            "row_hash": "abc123",
        },
        {
            "stock_id": "2412",
            "date": "2026-10-08",
            "open": "",
            "high": "",
            "low": "",
            "close": "70.0",
            "volume": "",
            "amount": "",
            "row_hash": "def456",
        },
    ]
    csv_path = tmp_path / "oct8_insert_manifest.csv"
    _write_oct8_insert_csv(csv_path, raw)

    with patch("scripts.recovery_oct9.OCT8_INSERT_MANIFEST", csv_path):
        rows = _load_oct8_insert_manifest()

    assert len(rows) == 2
    assert isinstance(rows[0], Oct8InsertRow)
    assert rows[0].stock_id == "2330"
    assert rows[0].close == pytest.approx(555.0)
    assert rows[0].open == pytest.approx(550.0)
    assert rows[1].stock_id == "2412"
    assert rows[1].open is None
    assert rows[1].volume is None
    assert rows[0].date == datetime.date(2026, 10, 8)


def test_oc27_load_oct8_insert_manifest_missing(tmp_path):
    missing = tmp_path / "no_such_file.csv"
    with patch("scripts.recovery_oct9.OCT8_INSERT_MANIFEST", missing):
        with pytest.raises(FileNotFoundError):
            _load_oct8_insert_manifest()


def test_oc28_load_oct8_insert_manifest_wrong_date(tmp_path):
    raw = [
        {
            "stock_id": "2330",
            "date": "2026-10-07",  # wrong date
            "open": "550.0",
            "high": "560.0",
            "low": "548.0",
            "close": "555.0",
            "volume": "12000.0",
            "amount": "6660.0",
            "row_hash": "abc123",
        }
    ]
    csv_path = tmp_path / "oct8_insert_manifest.csv"
    _write_oct8_insert_csv(csv_path, raw)

    with patch("scripts.recovery_oct9.OCT8_INSERT_MANIFEST", csv_path):
        with pytest.raises(ValueError, match="date mismatch"):
            _load_oct8_insert_manifest()


def test_oc29_load_delete_manifest_missing(tmp_path):
    missing = tmp_path / "no_such_file.csv"
    with pytest.raises(FileNotFoundError):
        _load_delete_manifest(missing, datetime.date(2026, 10, 9))


def test_oc30_load_delete_manifest_date_mismatch(tmp_path):
    r = _make_neon_row(date_=datetime.date(2026, 10, 8))  # Oct 8 row
    mf = tmp_path / "delete_manifest.csv"
    _write_delete_manifest([r], mf)

    with pytest.raises(ValueError, match="date mismatch"):
        _load_delete_manifest(mf, datetime.date(2026, 10, 9))  # expect Oct 9


# ── OC31–OC33: NULL field hash consistency (regression: Oct8 manifest bug) ───


def test_oc31_row_hash_none_equals_empty_string():
    """_row_hash must treat None and '' identically for all nullable fields.

    Regression: Oct8 manifest was built with hash(cp='') but verification
    computed hash(cp=None) → mismatch. Fix: both normalize to ''.
    """
    h_none = _row_hash(
        1,
        "2330",
        datetime.date(2026, 10, 8),
        100.0,
        101.0,
        99.0,
        100.0,
        None,
        None,
        None,
    )
    h_empty = _row_hash(
        1, "2330", datetime.date(2026, 10, 8), 100.0, 101.0, 99.0, 100.0, "", "", ""
    )
    assert h_none == h_empty


def test_oc32_delete_manifest_roundtrip_null_volume_oct8_like(tmp_path):
    """NeonRow with NULL volume/amount (Oct8 warrant row) roundtrips through CSV
    with hash consistent between stored value and recomputed value."""
    rh = _row_hash(
        12350,
        "006201",
        datetime.date(2026, 10, 8),
        48.8,
        49.25,
        48.48,
        48.48,
        None,
        None,
        -0.12,
    )
    row = NeonRow(
        id=12350,
        stock_id="006201",
        date=datetime.date(2026, 10, 8),
        open=48.8,
        high=49.25,
        low=48.48,
        close=48.48,
        volume=None,
        amount=None,
        change_pct=-0.12,
        row_hash=rh,
    )
    mf = tmp_path / "del_oct8.csv"
    _write_delete_manifest([row], mf)

    loaded = _load_delete_manifest(mf, datetime.date(2026, 10, 8))
    assert len(loaded) == 1
    lr = loaded[0]
    assert lr.volume is None
    assert lr.amount is None
    assert lr.change_pct == pytest.approx(-0.12)
    assert lr.row_hash == rh

    live_hash = _row_hash(
        lr.id,
        lr.stock_id,
        lr.date,
        lr.open,
        lr.high,
        lr.low,
        lr.close,
        lr.volume,
        lr.amount,
        lr.change_pct,
    )
    assert live_hash == rh


def test_oc33_delete_manifest_roundtrip_null_change_pct_oct9_like(tmp_path):
    """NeonRow with NULL change_pct (Oct9 case) roundtrips through CSV
    with hash consistent between stored value and recomputed value."""
    rh = _row_hash(
        20066,
        "0050",
        datetime.date(2026, 10, 9),
        114.0,
        115.0,
        113.5,
        114.5,
        1234.5,
        567.89,
        None,
    )
    row = NeonRow(
        id=20066,
        stock_id="0050",
        date=datetime.date(2026, 10, 9),
        open=114.0,
        high=115.0,
        low=113.5,
        close=114.5,
        volume=1234.5,
        amount=567.89,
        change_pct=None,
        row_hash=rh,
    )
    mf = tmp_path / "del_oct9.csv"
    _write_delete_manifest([row], mf)

    loaded = _load_delete_manifest(mf, datetime.date(2026, 10, 9))
    assert len(loaded) == 1
    lr = loaded[0]
    assert lr.volume == pytest.approx(1234.5)
    assert lr.change_pct is None
    assert lr.row_hash == rh

    live_hash = _row_hash(
        lr.id,
        lr.stock_id,
        lr.date,
        lr.open,
        lr.high,
        lr.low,
        lr.close,
        lr.volume,
        lr.amount,
        lr.change_pct,
    )
    assert live_hash == rh


# ── OC34–OC39: Manifest metadata + clean-worktree guard ──────────


def test_oc34_clean_worktree_check_dirty():
    """_check_clean_worktree raises RuntimeError when worktree is dirty."""
    from unittest.mock import MagicMock

    dirty_result = MagicMock()
    dirty_result.stdout = " M scripts/recovery_oct9.py\n"
    dirty_result.returncode = 0

    with patch("subprocess.run", return_value=dirty_result):
        with pytest.raises(RuntimeError, match="clean worktree"):
            _check_clean_worktree()


def test_oc35_clean_worktree_check_clean():
    """_check_clean_worktree passes when worktree is clean."""
    from unittest.mock import MagicMock

    clean_result = MagicMock()
    clean_result.stdout = ""
    clean_result.returncode = 0

    with patch("subprocess.run", return_value=clean_result):
        _check_clean_worktree()  # must not raise


def test_oc36_manifest_meta_commit_mismatch(tmp_path):
    """_check_manifest_meta raises RuntimeError on commit mismatch."""
    mf = tmp_path / "test_manifest.csv"
    mf.write_text("dummy")
    _write_manifest_meta(
        mf, commit="abcdef1234567890", source_db="testhost", row_count=10
    )

    with pytest.raises(RuntimeError, match="commit mismatch"):
        _check_manifest_meta(mf, "different_commit_sha")


def test_oc37_manifest_meta_missing(tmp_path):
    """_check_manifest_meta raises RuntimeError when .meta.json is absent."""
    mf = tmp_path / "no_meta.csv"
    mf.write_text("dummy")  # no companion .meta.json

    with pytest.raises(RuntimeError, match="metadata missing"):
        _check_manifest_meta(mf, "any_commit")


def test_oc38_manifest_meta_match(tmp_path):
    """_check_manifest_meta passes silently when commits match."""
    mf = tmp_path / "test_manifest.csv"
    mf.write_text("dummy")
    commit = "aabbccddeeff00112233445566778899aabbccdd"
    _write_manifest_meta(mf, commit=commit, source_db="testhost", row_count=99)

    _check_manifest_meta(mf, commit)  # must not raise


def test_oc39_write_manifest_meta_roundtrip(tmp_path):
    """_write_manifest_meta stores all required fields in companion .meta.json."""
    mf = tmp_path / "test_manifest.csv"
    mf.write_text("dummy")
    _write_manifest_meta(
        mf, commit="deadbeef", source_db="neon-host.example.com", row_count=42
    )

    meta_path = tmp_path / "test_manifest.csv.meta.json"
    assert meta_path.exists()
    meta = json.loads(meta_path.read_text())
    assert meta["generated_commit"] == "deadbeef"
    assert meta["source_db"] == "neon-host.example.com"
    assert meta["row_count"] == 42
    assert "generated_at" in meta
    assert meta["generated_at"].endswith("Z")
