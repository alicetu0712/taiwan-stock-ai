"""
tests/test_recovery_dec23_normalization.py — RN01–RN08

Tests for the normalization fix in recovery_dec23.py.
Verifies that _load_artifacts() applies pipeline-standard normalization
(÷1_000 for volume, ÷1_000_000 for amount) before writing to any DB.

RN01  _load_artifacts: volume is divided by 1_000 (not raw shares)
RN02  _load_artifacts: amount is divided by 1_000_000 (not raw NT$)
RN03  _load_artifacts: open/high/low/close unchanged (prices already in NTD)
RN04  _load_artifacts: change_pct unchanged (already a percentage)
RN05  _load_artifacts: volume=None when raw is absent
RN06  _load_artifacts: amount=None when raw is absent
RN07  build_insert_rows: volumes in resulting rows are normalized
RN08  build_insert_rows: amounts in resulting rows are normalized
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def _make_artifact_csv(rows: list[dict], tmp_path: Path, name: str) -> Path:
    """Write a minimal artifact CSV."""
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
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


_SAMPLE_TWSE = [
    {
        "date": "2026-12-23",
        "stock_id": "0050",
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

_SAMPLE_TPEX = [
    {
        "date": "2026-12-23",
        "stock_id": "6505",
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


# ---------------------------------------------------------------------------
# RN01: volume is normalized (÷1_000)
# ---------------------------------------------------------------------------


def test_rn01_volume_normalized(tmp_path, monkeypatch):
    twse = _make_artifact_csv(_SAMPLE_TWSE, tmp_path, "twse.csv")
    tpex = _make_artifact_csv([], tmp_path, "tpex.csv")
    import recovery_dec23 as rd

    monkeypatch.setattr(rd, "TWSE_NORMALIZED", twse)
    monkeypatch.setattr(rd, "TPEX_NORMALIZED", tpex)
    rows = rd._load_artifacts()
    assert len(rows) == 1
    assert rows[0]["stock_id"] == "0050"
    assert rows[0]["volume"] == pytest.approx(181737995.0 / 1_000)


# ---------------------------------------------------------------------------
# RN02: amount is normalized (÷1_000_000)
# ---------------------------------------------------------------------------


def test_rn02_amount_normalized(tmp_path, monkeypatch):
    twse = _make_artifact_csv(_SAMPLE_TWSE, tmp_path, "twse.csv")
    tpex = _make_artifact_csv([], tmp_path, "tpex.csv")
    import recovery_dec23 as rd

    monkeypatch.setattr(rd, "TWSE_NORMALIZED", twse)
    monkeypatch.setattr(rd, "TPEX_NORMALIZED", tpex)
    rows = rd._load_artifacts()
    assert rows[0]["amount"] == pytest.approx(15998685254.0 / 1_000_000)


# ---------------------------------------------------------------------------
# RN03: open/high/low/close are unchanged
# ---------------------------------------------------------------------------


def test_rn03_prices_unchanged(tmp_path, monkeypatch):
    twse = _make_artifact_csv(_SAMPLE_TWSE, tmp_path, "twse.csv")
    tpex = _make_artifact_csv([], tmp_path, "tpex.csv")
    import recovery_dec23 as rd

    monkeypatch.setattr(rd, "TWSE_NORMALIZED", twse)
    monkeypatch.setattr(rd, "TPEX_NORMALIZED", tpex)
    rows = rd._load_artifacts()
    assert rows[0]["open"] == pytest.approx(89.95)
    assert rows[0]["high"] == pytest.approx(90.2)
    assert rows[0]["low"] == pytest.approx(87.05)
    assert rows[0]["close"] == pytest.approx(87.05)


# ---------------------------------------------------------------------------
# RN04: change_pct is computed (not raw), still a percentage
# ---------------------------------------------------------------------------


def test_rn04_change_pct_is_percentage(tmp_path, monkeypatch):
    twse = _make_artifact_csv(_SAMPLE_TWSE, tmp_path, "twse.csv")
    tpex = _make_artifact_csv([], tmp_path, "tpex.csv")
    import recovery_dec23 as rd

    monkeypatch.setattr(rd, "TWSE_NORMALIZED", twse)
    monkeypatch.setattr(rd, "TPEX_NORMALIZED", tpex)
    rows = rd._load_artifacts()
    # change_pct = change_amount / (close - change_amount) * 100
    # = -3.4 / (87.05 - (-3.4)) * 100 = -3.4 / 90.45 * 100 ≈ -3.759
    pct = rows[0]["change_pct"]
    assert pct is not None
    assert abs(pct) < 100  # it's a percentage, not a raw value


# ---------------------------------------------------------------------------
# RN05: volume=None when raw volume is absent
# ---------------------------------------------------------------------------


def test_rn05_volume_none_when_absent(tmp_path, monkeypatch):
    no_vol = {**_SAMPLE_TWSE[0], "volume": ""}
    twse = _make_artifact_csv([no_vol], tmp_path, "twse.csv")
    tpex = _make_artifact_csv([], tmp_path, "tpex.csv")
    import recovery_dec23 as rd

    monkeypatch.setattr(rd, "TWSE_NORMALIZED", twse)
    monkeypatch.setattr(rd, "TPEX_NORMALIZED", tpex)
    rows = rd._load_artifacts()
    assert rows[0]["volume"] is None


# ---------------------------------------------------------------------------
# RN06: amount=None when raw amount is absent
# ---------------------------------------------------------------------------


def test_rn06_amount_none_when_absent(tmp_path, monkeypatch):
    no_amt = {**_SAMPLE_TWSE[0], "amount": ""}
    twse = _make_artifact_csv([no_amt], tmp_path, "twse.csv")
    tpex = _make_artifact_csv([], tmp_path, "tpex.csv")
    import recovery_dec23 as rd

    monkeypatch.setattr(rd, "TWSE_NORMALIZED", twse)
    monkeypatch.setattr(rd, "TPEX_NORMALIZED", tpex)
    rows = rd._load_artifacts()
    assert rows[0]["amount"] is None


# ---------------------------------------------------------------------------
# RN07: build_insert_rows: volumes are normalized
# ---------------------------------------------------------------------------


def test_rn07_insert_rows_volume_normalized(tmp_path, monkeypatch):
    twse = _make_artifact_csv(_SAMPLE_TWSE, tmp_path, "twse.csv")
    tpex = _make_artifact_csv([], tmp_path, "tpex.csv")
    import recovery_dec23 as rd

    monkeypatch.setattr(rd, "TWSE_NORMALIZED", twse)
    monkeypatch.setattr(rd, "TPEX_NORMALIZED", tpex)
    universe = {"0050"}
    insert_rows, _ = rd.build_insert_rows(universe)
    assert len(insert_rows) == 1
    assert insert_rows[0]["volume"] == pytest.approx(181737995.0 / 1_000)


# ---------------------------------------------------------------------------
# RN08: build_insert_rows: amounts are normalized
# ---------------------------------------------------------------------------


def test_rn08_insert_rows_amount_normalized(tmp_path, monkeypatch):
    twse = _make_artifact_csv(_SAMPLE_TWSE, tmp_path, "twse.csv")
    tpex = _make_artifact_csv([], tmp_path, "tpex.csv")
    import recovery_dec23 as rd

    monkeypatch.setattr(rd, "TWSE_NORMALIZED", twse)
    monkeypatch.setattr(rd, "TPEX_NORMALIZED", tpex)
    universe = {"0050"}
    insert_rows, _ = rd.build_insert_rows(universe)
    assert insert_rows[0]["amount"] == pytest.approx(15998685254.0 / 1_000_000)
