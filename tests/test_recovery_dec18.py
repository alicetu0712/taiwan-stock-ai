"""Tests for scripts/recovery_dec18.py"""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.recovery_dec18 import (  # noqa: E402
    TARGET_DATE,
    PriceRow,
    _classify_excluded_stock,
    _parse_change_pct,
    _parse_sign,
    _parse_tpex,
    _parse_twse,
    _to_float,
    _validate_magnitudes,
)

# ── _to_float ─────────────────────────────────────────────────────────────────


class TestToFloat:
    def test_comma_number(self):
        assert _to_float("153,891,949") == 153891949.0

    def test_plain_number(self):
        assert _to_float("24.60") == pytest.approx(24.60)

    def test_dash(self):
        assert _to_float("--") is None

    def test_empty(self):
        assert _to_float("") is None

    def test_none(self):
        assert _to_float(None) is None

    def test_zero(self):
        assert _to_float("0") == 0.0


# ── _parse_sign ───────────────────────────────────────────────────────────────


class TestParseSign:
    def test_red_up(self):
        assert _parse_sign("<p style= color:red>+</p>") == 1

    def test_green_down(self):
        assert _parse_sign("<p style= color:green>-</p>") == -1

    def test_no_color(self):
        assert _parse_sign("") == 0


# ── _parse_change_pct ─────────────────────────────────────────────────────────


class TestParseChangePct:
    def test_positive(self):
        # close=90.0, change=+0.05, prev=89.95; function rounds to 4dp
        result = _parse_change_pct(90.0, 0.05, 1)
        assert result == pytest.approx(round(0.05 / 89.95 * 100, 4), abs=1e-9)

    def test_negative(self):
        # close=24.60, change=-0.05, prev=24.65; function rounds to 4dp
        result = _parse_change_pct(24.60, 0.05, -1)
        assert result == pytest.approx(round(-0.05 / 24.65 * 100, 4), abs=1e-9)

    def test_no_change(self):
        result = _parse_change_pct(50.0, 0.0, 0)
        assert result == pytest.approx(0.0)

    def test_none_close(self):
        assert _parse_change_pct(None, 0.05, 1) is None

    def test_zero_prev_close(self):
        # close == change → prev_close == 0 → None
        assert _parse_change_pct(0.05, 0.05, 1) is None


# ── TWSE parser ───────────────────────────────────────────────────────────────

TWSE_FIXTURE = {
    "stat": "OK",
    "date": "20261218",
    "tables": [
        {},
        {},
        {},
        {},
        {},
        {},
        {},
        {},
        {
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
                "最後揭示買價",
                "最後揭示買量",
                "最後揭示賣價",
                "最後揭示賣量",
                "本益比",
            ],
            "data": [
                # 0050: vol=153,891,949, amt=13,979,224,444, O/H/L/C, sign red +0.05
                [
                    "0050",
                    "元大台灣50",
                    "153,891,949",
                    "114,973",
                    "13,979,224,444",
                    "92.65",
                    "92.70",
                    "89.50",
                    "90.00",
                    "<p style= color:red>+</p>",
                    "0.05",
                    "89.95",
                    "1",
                    "90.00",
                    "2",
                    "0.00",
                ],
                # 4106: down stock, sign green, change 0.05
                [
                    "4106",
                    "雃博",
                    "96,823",
                    "150",
                    "2,381,322",
                    "24.60",
                    "24.70",
                    "24.45",
                    "24.60",
                    "<p style= color:green>-</p>",
                    "0.05",
                    "24.60",
                    "1",
                    "24.65",
                    "1",
                    "0.00",
                ],
                # Suspended (-- values): should be skipped if close is None
                [
                    "9999",
                    "測試",
                    "--",
                    "0",
                    "--",
                    "--",
                    "--",
                    "--",
                    "--",
                    "",
                    "0",
                    "",
                    "0",
                    "",
                    "0",
                    "0",
                ],
            ],
        },
        {"fields": [], "data": []},
    ],
}


class TestParseTwse:
    def test_parses_rows(self, tmp_path):
        p = tmp_path / "twse.json"
        p.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        rows = _parse_twse(p)
        # 9999 has close='--' so None → skipped
        assert len(rows) == 2

    def test_0050_volume_divisor(self, tmp_path):
        p = tmp_path / "twse.json"
        p.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        rows = _parse_twse(p)
        r0050 = next(r for r in rows if r.stock_id == "0050")
        # 153,891,949 / 1000 = 153,891.949
        assert r0050.volume == pytest.approx(153891.949, rel=1e-6)

    def test_0050_amount_divisor(self, tmp_path):
        p = tmp_path / "twse.json"
        p.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        rows = _parse_twse(p)
        r0050 = next(r for r in rows if r.stock_id == "0050")
        # 13,979,224,444 / 1,000,000 = 13,979.224444
        assert r0050.amount == pytest.approx(13979.224444, rel=1e-5)

    def test_0050_ohlc(self, tmp_path):
        p = tmp_path / "twse.json"
        p.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        rows = _parse_twse(p)
        r0050 = next(r for r in rows if r.stock_id == "0050")
        assert r0050.open == pytest.approx(92.65)
        assert r0050.high == pytest.approx(92.70)
        assert r0050.low == pytest.approx(89.50)
        assert r0050.close == pytest.approx(90.00)

    def test_0050_change_pct_positive(self, tmp_path):
        p = tmp_path / "twse.json"
        p.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        rows = _parse_twse(p)
        r0050 = next(r for r in rows if r.stock_id == "0050")
        # +0.05 / 89.95 * 100
        assert r0050.change_pct == pytest.approx(round(0.05 / 89.95 * 100, 4), abs=1e-9)

    def test_4106_change_pct_negative(self, tmp_path):
        p = tmp_path / "twse.json"
        p.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        rows = _parse_twse(p)
        r4106 = next(r for r in rows if r.stock_id == "4106")
        # -0.05 / 24.65 * 100
        assert r4106.change_pct == pytest.approx(
            round(-0.05 / 24.65 * 100, 4), abs=1e-9
        )

    def test_source_label(self, tmp_path):
        p = tmp_path / "twse.json"
        p.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        rows = _parse_twse(p)
        assert all(r.source == "TWSE" for r in rows)

    def test_date(self, tmp_path):
        p = tmp_path / "twse.json"
        p.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        rows = _parse_twse(p)
        assert all(r.date == TARGET_DATE for r in rows)


# ── TPEx parser ───────────────────────────────────────────────────────────────

TPEX_FIXTURE = {
    "date": "115/12/18",
    "stat": "OK",
    "tables": [
        {
            "title": "上櫃股票行情",
            "fields": [
                "代號",
                "名稱",
                "收盤",
                "漲跌",
                "開盤",
                "最高",
                "最低",
                "均價",
                "成交股數",
                "成交金額(元)",
                "成交筆數",
                "最後買價",
                "最後買量(張數)",
                "最後賣價",
                "最後賣量(張數)",
                "發行股數",
                "次日 參考價",
                "次日 漲停價",
                "次日 跌停價",
            ],
            "data": [
                # 2330: 4-digit common stock
                [
                    "2330",
                    "台積電",
                    "950.00",
                    "+5.00",
                    "948.00",
                    "952.00",
                    "947.00",
                    "949.50",
                    "5,000,000",
                    "4,750,000,000",
                    "50000",
                    "949.00",
                    "10",
                    "950.00",
                    "5",
                    "25,930,380,458",
                    "950.00",
                    "1,045.00",
                    "855.00",
                ],
                # 00679B: ETF code — should be filtered OUT
                [
                    "00679B",
                    "元大美債20年",
                    "26.08",
                    "-0.17 ",
                    "26.21",
                    "26.24",
                    "26.07",
                    "26.14",
                    "337,054",
                    "10,101,935",
                    "334",
                    "26.07",
                    "2",
                    "26.08",
                    "1",
                    "32,946,000",
                    "26.08",
                    "28.68",
                    "23.47",
                ],
                # 020001: bond code — filtered OUT
                [
                    "020001",
                    "測試債券",
                    "100.00",
                    "0.00",
                    "100.00",
                    "100.00",
                    "100.00",
                    "100.00",
                    "1000",
                    "100000",
                    "1",
                    "100.00",
                    "1",
                    "100.00",
                    "1",
                    "10000000",
                    "100.00",
                    "110.00",
                    "90.00",
                ],
            ],
        },
    ],
}


class TestParseTpex:
    def test_filters_common_stocks_only(self, tmp_path):
        p = tmp_path / "tpex.json"
        p.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        rows = _parse_tpex(p)
        # Only 2330 passes the 4-digit 1-9xxx filter
        assert len(rows) == 1
        assert rows[0].stock_id == "2330"

    def test_volume_divisor(self, tmp_path):
        p = tmp_path / "tpex.json"
        p.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        rows = _parse_tpex(p)
        # 5,000,000 / 1000 = 5000.0
        assert rows[0].volume == pytest.approx(5000.0)

    def test_amount_divisor(self, tmp_path):
        p = tmp_path / "tpex.json"
        p.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        rows = _parse_tpex(p)
        # 4,750,000,000 / 1,000,000 = 4750.0
        assert rows[0].amount == pytest.approx(4750.0)

    def test_change_pct_positive(self, tmp_path):
        p = tmp_path / "tpex.json"
        p.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        rows = _parse_tpex(p)
        r = rows[0]
        # +5.00 / (950 - 5) * 100 = 5/945 * 100
        assert r.change_pct == pytest.approx(5.0 / 945.0 * 100, rel=1e-4)

    def test_source_label(self, tmp_path):
        p = tmp_path / "tpex.json"
        p.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        rows = _parse_tpex(p)
        assert all(r.source == "TPEx" for r in rows)

    def test_date(self, tmp_path):
        p = tmp_path / "tpex.json"
        p.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        rows = _parse_tpex(p)
        assert all(r.date == TARGET_DATE for r in rows)


# ── Magnitude validation ──────────────────────────────────────────────────────


class TestValidateMagnitudes:
    def _make_row(self, sid, vol, close):
        return PriceRow(
            stock_id=sid,
            date=TARGET_DATE,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=vol,
            amount=None,
            change_pct=None,
            source="TWSE",
        )

    def test_no_warnings_normal(self):
        rows = [self._make_row("0050", 153000.0, 90.0)]
        adj = {"0050": {"vol_17": 160000.0, "close_17": 89.95}}
        warnings = _validate_magnitudes(rows, adj)
        assert warnings == []

    def test_warns_volume_too_high(self):
        rows = [
            self._make_row("0050", 1_700_000.0, 90.0)
        ]  # 10.625x higher than adj (> 10)
        adj = {"0050": {"vol_17": 160000.0}}
        warnings = _validate_magnitudes(rows, adj)
        assert len(warnings) == 1
        assert "MAGNITUDE_WARN" in warnings[0]
        assert "0050" in warnings[0]

    def test_warns_volume_too_low(self):
        rows = [self._make_row("0050", 1000.0, 90.0)]  # 0.006x of adj
        adj = {"0050": {"vol_17": 160000.0}}
        warnings = _validate_magnitudes(rows, adj)
        assert len(warnings) == 1

    def test_no_adj_data_no_warning(self):
        rows = [self._make_row("9999", 100.0, 50.0)]
        warnings = _validate_magnitudes(rows, {})
        assert warnings == []

    def test_ratio_exactly_at_boundary(self):
        # ratio = 10.0 → NOT flagged (> 10, not >= 10, boundary exclusive)
        rows = [self._make_row("0050", 10.0, 90.0)]
        adj = {"0050": {"vol_17": 1.0}}
        warnings = _validate_magnitudes(rows, adj)
        assert len(warnings) == 0  # ratio=10.0, condition is ratio > 10

    def test_ratio_just_over_boundary(self):
        rows = [self._make_row("0050", 11.0, 90.0)]
        adj = {"0050": {"vol_17": 1.0}}
        warnings = _validate_magnitudes(rows, adj)
        assert len(warnings) == 1


# ── Dry-run mode (integration with mock DB) ──────────────────────────────────


class TestDryRun:
    def test_dry_run_no_db_write(self, tmp_path, monkeypatch):
        """Dry-run must not call engine.begin() or any INSERT."""
        # Patch TWSE_JSON / TPEX_JSON to temp fixtures
        import scripts.recovery_dec18 as module

        twse_path = tmp_path / "twse.json"
        twse_path.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        tpex_path = tmp_path / "tpex.json"
        tpex_path.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")

        monkeypatch.setattr(module, "TWSE_JSON", twse_path)
        monkeypatch.setattr(module, "TPEX_JSON", tpex_path)
        monkeypatch.setattr(module, "MANIFEST_OUT", tmp_path / "manifest.csv")

        # Mock engine: existing Dec 18 = 0050 (already there)
        mock_engine = MagicMock()
        mock_conn = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_engine.connect.return_value = mock_conn

        # _load_existing_dec18 returns {0050}
        mock_conn.execute.side_effect = [
            # _load_existing_dec18 query
            MagicMock(fetchall=lambda: [("0050",)]),
            # _load_dec17_universe query — 4106 and 2330 both in Dec 17
            MagicMock(fetchall=lambda: [("4106",), ("2330",)]),
            # _load_adjacent_prices query
            MagicMock(fetchall=lambda: []),
            # _get_max_id query
            MagicMock(scalar=lambda: 999999),
        ]

        with patch("sqlalchemy.create_engine", return_value=mock_engine):
            result = module.run(
                execute=False,
                neon_url="postgresql://mock:mock@localhost/mock",
            )

        assert result["mode"] == "dry_run"
        # 0050 is in existing; 4106 (TWSE) and 2330 (TPEx) are in Dec17 universe → to_insert=2
        assert result["to_insert"] == 2
        # Verify engine.begin() never called (no INSERT)
        mock_engine.begin.assert_not_called()

    def test_dry_run_manifest_written(self, tmp_path, monkeypatch):
        """Dry-run must write manifest CSV."""
        import scripts.recovery_dec18 as module

        twse_path = tmp_path / "twse.json"
        twse_path.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        tpex_path = tmp_path / "tpex.json"
        tpex_path.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        manifest_path = tmp_path / "manifest.csv"

        monkeypatch.setattr(module, "TWSE_JSON", twse_path)
        monkeypatch.setattr(module, "TPEX_JSON", tpex_path)
        monkeypatch.setattr(module, "MANIFEST_OUT", manifest_path)

        mock_engine = MagicMock()
        mock_conn = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_engine.connect.return_value = mock_conn

        mock_conn.execute.side_effect = [
            MagicMock(fetchall=lambda: []),  # existing: empty
            MagicMock(
                fetchall=lambda: [("0050",), ("4106",), ("2330",)]
            ),  # dec17 universe
            MagicMock(fetchall=lambda: []),  # adj prices: empty
            MagicMock(scalar=lambda: 100000),  # max_id
        ]

        with patch("sqlalchemy.create_engine", return_value=mock_engine):
            module.run(
                execute=False,
                neon_url="postgresql://mock:mock@localhost/mock",
            )

        assert manifest_path.exists()
        content = manifest_path.read_text()
        assert "0050" in content
        assert "2330" in content
        assert "max_id_before_insert" in content


# ── ON CONFLICT behaviour ─────────────────────────────────────────────────────


class TestOnConflict:
    def test_existing_stock_not_counted_as_insert(self, tmp_path, monkeypatch):
        """Stock already in Dec 18 must NOT appear in to_insert."""
        import scripts.recovery_dec18 as module

        twse_path = tmp_path / "twse.json"
        twse_path.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        tpex_path = tmp_path / "tpex.json"
        tpex_path.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        monkeypatch.setattr(module, "TWSE_JSON", twse_path)
        monkeypatch.setattr(module, "TPEX_JSON", tpex_path)
        monkeypatch.setattr(module, "MANIFEST_OUT", tmp_path / "manifest.csv")

        mock_engine = MagicMock()
        mock_conn = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_engine.connect.return_value = mock_conn

        # Both 0050 and 2330 already in Dec 18; 4106 is in Dec 17 universe
        mock_conn.execute.side_effect = [
            MagicMock(fetchall=lambda: [("0050",), ("2330",)]),  # existing dec18
            MagicMock(fetchall=lambda: [("4106",)]),  # dec17 universe
            MagicMock(fetchall=lambda: []),  # adj prices
            MagicMock(scalar=lambda: 999999),  # max_id
        ]

        with patch("sqlalchemy.create_engine", return_value=mock_engine):
            result = module.run(
                execute=False,
                neon_url="postgresql://mock:mock@localhost/mock",
            )

        # 4106 is TWSE stock not in existing, in Dec 17 universe → 1 to insert
        assert result["to_insert"] == 1


# ── Rollback (manifest-based) ─────────────────────────────────────────────────


class TestRollback:
    def _write_manifest(self, manifest_path, stock_ids):
        import csv

        with manifest_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(
                [
                    "stock_id",
                    "date",
                    "source",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume_k",
                    "amount_m",
                    "change_pct",
                    "max_id_before_insert",
                ]
            )
            for sid in stock_ids:
                w.writerow(
                    [
                        sid,
                        "2026-12-18",
                        "TWSE",
                        90.0,
                        91.0,
                        89.0,
                        90.0,
                        100.0,
                        9.0,
                        0.5,
                        999,
                    ]
                )

    def test_rollback_uses_manifest_ids_not_id_range(self, tmp_path, monkeypatch):
        """Rollback must DELETE by (stock_id, date), not by id range."""
        import scripts.recovery_dec18 as module

        manifest_path = tmp_path / "manifest.csv"
        self._write_manifest(manifest_path, ["0050", "4106"])
        monkeypatch.setattr(module, "MANIFEST_OUT", manifest_path)

        mock_engine = MagicMock()
        mock_conn = MagicMock()
        mock_conn_begin = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_conn_begin.__enter__ = MagicMock(return_value=mock_conn_begin)
        mock_conn_begin.__exit__ = MagicMock(return_value=False)
        mock_engine.connect.return_value = mock_conn
        mock_engine.begin.return_value = mock_conn_begin

        # _get_max_id (before), pre_count query, _get_max_id (after)
        mock_conn.execute.side_effect = [
            MagicMock(scalar=lambda: 999999),  # _get_max_id before
            MagicMock(scalar=lambda: 2),  # pre_count
            MagicMock(scalar=lambda: 999997),  # _get_max_id after
        ]
        mock_conn_begin.execute.return_value = MagicMock(rowcount=2)

        with patch("sqlalchemy.create_engine", return_value=mock_engine):
            result = module.rollback(neon_url="postgresql://mock:mock@localhost/mock")

        assert result["mode"] == "rollback"
        assert result["deleted"] == 2
        assert result["manifest_stock_ids"] == 2

        # Verify DELETE SQL used stock_id filter, not id range
        delete_call = mock_conn_begin.execute.call_args
        delete_sql = str(delete_call[0][0])
        assert "stock_id" in delete_sql.lower()
        assert "id >" not in delete_sql.lower()

    def test_rollback_missing_manifest_raises(self, tmp_path, monkeypatch):
        """Missing manifest must raise FileNotFoundError, not silently proceed."""
        import scripts.recovery_dec18 as module

        monkeypatch.setattr(module, "MANIFEST_OUT", tmp_path / "nonexistent.csv")
        with pytest.raises(FileNotFoundError):
            module.rollback(neon_url="postgresql://mock:mock@localhost/mock")

    def test_rollback_empty_manifest_raises(self, tmp_path, monkeypatch):
        """Empty manifest (no rows) must raise ValueError."""
        import scripts.recovery_dec18 as module

        manifest_path = tmp_path / "manifest.csv"
        # Write header only
        import csv

        with manifest_path.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(["stock_id", "date", "source"])
        monkeypatch.setattr(module, "MANIFEST_OUT", manifest_path)
        with pytest.raises(ValueError):
            module.rollback(neon_url="postgresql://mock:mock@localhost/mock")

    def test_rollback_manifest_path_override(self, tmp_path, monkeypatch):
        """--manifest absolute path overrides MANIFEST_OUT default."""
        import scripts.recovery_dec18 as module

        alt_manifest = tmp_path / "alt_manifest.csv"
        self._write_manifest(alt_manifest, ["2330"])

        # MANIFEST_OUT points elsewhere — override must succeed using alt_manifest
        monkeypatch.setattr(module, "MANIFEST_OUT", tmp_path / "nonexistent.csv")

        mock_engine = MagicMock()
        mock_conn = MagicMock()
        mock_conn_begin = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_conn_begin.__enter__ = MagicMock(return_value=mock_conn_begin)
        mock_conn_begin.__exit__ = MagicMock(return_value=False)
        mock_engine.connect.return_value = mock_conn
        mock_engine.begin.return_value = mock_conn_begin

        mock_conn.execute.side_effect = [
            MagicMock(scalar=lambda: 999999),
            MagicMock(scalar=lambda: 1),
            MagicMock(scalar=lambda: 999998),
        ]
        mock_conn_begin.execute.return_value = MagicMock(rowcount=1)

        with patch("sqlalchemy.create_engine", return_value=mock_engine):
            result = module.rollback(
                neon_url="postgresql://mock:mock@localhost/mock",
                manifest_path=alt_manifest,
            )

        assert result["manifest_stock_ids"] == 1
        assert result["deleted"] == 1

    def test_rollback_manifest_path_missing_raises(self, tmp_path, monkeypatch):
        """--manifest pointing to nonexistent file must raise FileNotFoundError."""
        import scripts.recovery_dec18 as module

        monkeypatch.setattr(module, "MANIFEST_OUT", tmp_path / "default.csv")
        with pytest.raises(FileNotFoundError):
            module.rollback(
                neon_url="postgresql://mock:mock@localhost/mock",
                manifest_path=tmp_path / "does_not_exist.csv",
            )


# ── Universe filter ───────────────────────────────────────────────────────────


class TestUniverseFilter:
    """Tests for Dec 17 universe filter: only insert stocks present in Neon Dec 17."""

    def _make_run_result(self, tmp_path, monkeypatch, existing_dec18, dec17_universe):
        """Helper: run dry-run with given existing and dec17 universe sets."""
        import scripts.recovery_dec18 as module

        twse_path = tmp_path / "twse.json"
        twse_path.write_text(json.dumps(TWSE_FIXTURE), encoding="utf-8")
        tpex_path = tmp_path / "tpex.json"
        tpex_path.write_text(json.dumps(TPEX_FIXTURE), encoding="utf-8")
        monkeypatch.setattr(module, "TWSE_JSON", twse_path)
        monkeypatch.setattr(module, "TPEX_JSON", tpex_path)
        monkeypatch.setattr(module, "MANIFEST_OUT", tmp_path / "manifest.csv")

        mock_engine = MagicMock()
        mock_conn = MagicMock()
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_engine.connect.return_value = mock_conn

        mock_conn.execute.side_effect = [
            MagicMock(fetchall=lambda: [(s,) for s in existing_dec18]),
            MagicMock(fetchall=lambda: [(s,) for s in dec17_universe]),
            MagicMock(fetchall=lambda: []),
            MagicMock(scalar=lambda: 999999),
        ]

        with patch("sqlalchemy.create_engine", return_value=mock_engine):
            return module.run(
                execute=False, neon_url="postgresql://mock:mock@localhost/mock"
            )

    def test_stock_not_in_dec17_excluded(self, tmp_path, monkeypatch):
        """Stock in official data but absent from Dec 17 Neon must be excluded."""
        # Dec 17 universe has 0050 and 4106; 2330 (TPEx) not in Dec 17 → excluded
        result = self._make_run_result(tmp_path, monkeypatch, set(), {"0050", "4106"})
        assert result["excluded_not_in_dec17"] == 1  # only 2330 excluded
        assert result["to_insert"] == 2
        assert result["to_insert_twse"] == 2
        assert result["to_insert_tpex"] == 0

    def test_all_in_dec17_universe_all_inserted(self, tmp_path, monkeypatch):
        """When all stocks are in Dec 17 universe, none excluded."""
        result = self._make_run_result(
            tmp_path, monkeypatch, set(), {"0050", "4106", "2330"}
        )
        assert result["excluded_not_in_dec17"] == 0
        assert result["to_insert"] == 3

    def test_empty_dec17_universe_inserts_nothing(self, tmp_path, monkeypatch):
        """Empty Dec 17 universe → all candidates excluded → to_insert = 0."""
        result = self._make_run_result(tmp_path, monkeypatch, set(), set())
        assert result["to_insert"] == 0
        assert result["candidates_pre_filter"] == 3  # 0050 + 4106 + 2330
        assert result["excluded_not_in_dec17"] == 3

    def test_return_dict_has_universe_fields(self, tmp_path, monkeypatch):
        """Return dict must include universe filter fields."""
        result = self._make_run_result(
            tmp_path, monkeypatch, set(), {"0050", "4106", "2330"}
        )
        assert "dec17_universe" in result
        assert "excluded_not_in_dec17" in result
        assert "excluded_by_type" in result
        assert "candidates_pre_filter" in result
        assert "to_insert_twse" in result
        assert "to_insert_tpex" in result

    def test_twse_tpex_split_reported(self, tmp_path, monkeypatch):
        """to_insert_twse + to_insert_tpex must sum to to_insert."""
        result = self._make_run_result(
            tmp_path, monkeypatch, {"0050"}, {"4106", "2330"}
        )
        assert (
            result["to_insert_twse"] + result["to_insert_tpex"] == result["to_insert"]
        )


# ── _classify_excluded_stock ──────────────────────────────────────────────────


class TestClassifyExcludedStock:
    def test_etf_starts_with_00(self):
        assert _classify_excluded_stock("00646") == "ETF"

    def test_etf_with_letter_suffix(self):
        assert _classify_excluded_stock("00631L") == "ETF"

    def test_etf_bond_suffix(self):
        assert _classify_excluded_stock("00679B") == "ETF"

    def test_preferred_stock(self):
        assert _classify_excluded_stock("2609A") == "preferred/special"

    def test_warrant_six_digit_zero_prefix(self):
        assert _classify_excluded_stock("020001") == "warrant"

    def test_regular_stock_not_in_pool(self):
        assert _classify_excluded_stock("2330") == "other"
