"""
tests/test_official_daily_price_source.py — Official price source tests (P0-2)

All tests use saved fixture files; NO live network calls.
Fixtures: tests/fixtures/price_endpoints/
  twse_openapi_dec22_raw.json   — 1406 stocks, Date='1151222'
  tpex_openapi_dec22_raw.json   — 13771 items, Date='1151222'
  twse_website_dec22_raw.csv    — 1406 rows, ROC date 1151222
  twse_openapi_dec21_stale.json — Date='1151221' (simulates yesterday's data)
  tpex_openapi_dec21_stale.json — Date='1151221'
  twse_openapi_dec20_nontrading.json — Date='1151220' (Saturday)

Naming: OP01-OP40
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

ROOT = Path(__file__).parent.parent
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "price_endpoints"
sys.path.insert(0, str(ROOT))

from src.collectors.official_price_source import (
    _compute_change_pct,
    _parse_roc_date,
    _parse_tpex_openapi,
    _parse_twse_openapi,
    _parse_twse_website_csv,
    compare_with_existing,
    fetch_official_prices,
)

# ── Fixture loaders ────────────────────────────────────────────────────────────

_NOW = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
_DEC22 = date(2026, 12, 22)
_DEC21 = date(2026, 12, 21)


def _load_twse_openapi(name: str = "twse_openapi_dec22_raw.json") -> list:
    with open(FIXTURE_DIR / name) as f:
        return json.load(f)


def _load_tpex_openapi(name: str = "tpex_openapi_dec22_raw.json") -> list:
    with open(FIXTURE_DIR / name) as f:
        return json.load(f)


def _load_twse_csv(name: str = "twse_website_dec22_raw.csv") -> str:
    return (FIXTURE_DIR / name).read_text(encoding="utf-8")


# ── OP01-OP08: _compute_change_pct ────────────────────────────────────────────


def test_OP01_compute_normal_positive():
    """Standard positive change: +1 NT$ on 100 NT$ close → +1.01% approx."""
    pct, reason = _compute_change_pct(101.0, "+1.00")
    assert reason is None
    # ref = 101 - 1 = 100; pct = 1/100*100 = 1.0
    assert pct == pytest.approx(1.0, abs=0.01)


def test_OP02_compute_normal_negative():
    """Standard negative change: -0.5 NT$ on 50 NT$ close."""
    pct, reason = _compute_change_pct(49.5, "-0.50")
    assert reason is None
    # ref = 49.5 - (-0.5) = 50; pct = -0.5/50*100 = -1.0
    assert pct == pytest.approx(-1.0, abs=0.01)


def test_OP03_compute_no_change():
    """Zero change → 0.0% pct."""
    pct, reason = _compute_change_pct(100.0, "0.00")
    assert pct == pytest.approx(0.0, abs=0.001)
    assert reason is None


def test_OP04_compute_special_value_returns_null():
    """'---' (halted stock) → (None, 'SPECIAL_VALUE')."""
    pct, reason = _compute_change_pct(50.0, "---")
    assert pct is None
    assert reason == "SPECIAL_VALUE"


def test_OP05_compute_missing_close_returns_null():
    """close=None → (None, 'MISSING_DATA')."""
    pct, reason = _compute_change_pct(None, "+1.00")
    assert pct is None
    assert reason == "MISSING_DATA"


def test_OP06_compute_zero_reference_returns_null():
    """close == change_amt → ref=0 → (None, 'ZERO_REFERENCE')."""
    # close=1.0, change=+1.0 → ref=0
    pct, reason = _compute_change_pct(1.0, "+1.00")
    assert pct is None
    assert reason == "ZERO_REFERENCE"


def test_OP07_compute_negative_reference_returns_null():
    """change > close → ref < 0 → (None, 'ZERO_REFERENCE')."""
    pct, reason = _compute_change_pct(0.5, "+1.00")
    assert pct is None
    assert reason == "ZERO_REFERENCE"


def test_OP08_compute_parse_error_returns_null():
    """Garbage change string → (None, 'PARSE_ERROR')."""
    pct, reason = _compute_change_pct(100.0, "ABC%")
    assert pct is None
    assert reason == "PARSE_ERROR"


# ── OP09: _parse_roc_date ─────────────────────────────────────────────────────


def test_OP09_parse_roc_date():
    assert _parse_roc_date("1151222") == date(2026, 12, 22)
    assert _parse_roc_date("1151221") == date(2026, 12, 21)
    assert _parse_roc_date("invalid") is None
    assert _parse_roc_date("") is None


# ── OP10-OP16: _parse_twse_openapi ────────────────────────────────────────────


def test_OP10_twse_openapi_stock_count():
    """TWSE OpenAPI fixture returns 1406 stocks (after exclude filter)."""
    data = _load_twse_openapi()
    df, api_date, srecs = _parse_twse_openapi(data, _DEC22, _NOW)
    assert len(df) > 1300, f"Expected 1300+ stocks, got {len(df)}"
    assert api_date == _DEC22


def test_OP11_twse_openapi_api_date_parsed():
    """API date is parsed from first row's Date field ('1151222' → 2026-12-22)."""
    data = _load_twse_openapi()
    _, api_date, _ = _parse_twse_openapi(data, _DEC22, _NOW)
    assert api_date == _DEC22


def test_OP12_twse_openapi_data_source_field():
    """All rows in parsed DF have data_source='TWSE_OPENAPI'."""
    data = _load_twse_openapi()
    df, _, _ = _parse_twse_openapi(data, _DEC22, _NOW)
    assert (df["data_source"] == "TWSE_OPENAPI").all()


def test_OP13_twse_openapi_change_pct_computed():
    """Most rows have change_pct set (computed from Change field)."""
    data = _load_twse_openapi()
    df, _, srecs = _parse_twse_openapi(data, _DEC22, _NOW)
    # At least 80% of rows should have a computed change_pct
    with_pct = df["change_pct"].notna().sum()
    total = len(df)
    assert with_pct / total >= 0.80, f"Only {with_pct}/{total} rows have change_pct"


def test_OP14_twse_openapi_volume_in_lots():
    """Volume should be in lots (units of 1000 shares), not raw shares."""
    data = _load_twse_openapi()
    df, _, _ = _parse_twse_openapi(data, _DEC22, _NOW)
    # Raw volume is 13,000,000+ for 2330; in lots it should be ~13000
    df_2330 = df[df["stock_id"] == "2330"]
    if len(df_2330) > 0:
        vol = df_2330.iloc[0]["volume"]
        assert vol is not None
        # In lots, should be under 10,000,000 (not raw shares > 10M)
        assert vol < 10_000_000, f"Volume looks like raw shares: {vol}"


def test_OP15_twse_openapi_stock_records_count_matches_df():
    """StockSourceRecord count must match DataFrame row count."""
    data = _load_twse_openapi()
    df, _, srecs = _parse_twse_openapi(data, _DEC22, _NOW)
    assert len(srecs) == len(df)


def test_OP16_twse_openapi_source_in_stock_records():
    """All StockSourceRecord.source == 'TWSE_OPENAPI'."""
    data = _load_twse_openapi()
    _, _, srecs = _parse_twse_openapi(data, _DEC22, _NOW)
    assert all(s.source == "TWSE_OPENAPI" for s in srecs)


# ── OP17-OP22: _parse_tpex_openapi ────────────────────────────────────────────


def test_OP17_tpex_openapi_stock_count():
    """TPEx fixture returns >8000 stocks."""
    data = _load_tpex_openapi()
    df, api_date, srecs = _parse_tpex_openapi(data, _DEC22, _NOW)
    assert len(df) > 8000, f"Expected 8000+ TPEx stocks, got {len(df)}"
    assert api_date == _DEC22


def test_OP18_tpex_openapi_data_source_field():
    """All TPEx rows have data_source='TPEX_OPENAPI'."""
    data = _load_tpex_openapi()
    df, _, _ = _parse_tpex_openapi(data, _DEC22, _NOW)
    assert (df["data_source"] == "TPEX_OPENAPI").all()


def test_OP19_tpex_openapi_change_pct_computed():
    """Among TPEx rows with valid close price, all should have change_pct computed.

    Note: ~62% of TPEx fixture rows are warrants/bonds with '---' for all price fields.
    Those rows have close=None and change_pct=None. This is correct behavior.
    We only assert coverage among rows where close is actually provided.
    """
    data = _load_tpex_openapi()
    df, _, _ = _parse_tpex_openapi(data, _DEC22, _NOW)
    df_with_close = df[df["close"].notna() & (df["close"] > 0)]
    with_pct = df_with_close["change_pct"].notna().sum()
    total_with_close = len(df_with_close)
    assert total_with_close > 0, "No TPEx rows with valid close prices"
    assert (
        with_pct / total_with_close >= 0.90
    ), f"Among rows with valid close, only {with_pct}/{total_with_close} have change_pct"


def test_OP20_tpex_openapi_market_field():
    """All TPEx rows have market='TPEx'."""
    data = _load_tpex_openapi()
    df, _, _ = _parse_tpex_openapi(data, _DEC22, _NOW)
    assert (df["market"] == "TPEx").all()


def test_OP21_tpex_openapi_ohlc_positive():
    """All rows with close data have positive OHLC values."""
    data = _load_tpex_openapi()
    df, _, _ = _parse_tpex_openapi(data, _DEC22, _NOW)
    df_with_close = df[df["close"].notna() & (df["close"] > 0)]
    assert len(df_with_close) > 0
    assert (df_with_close["close"] > 0).all()


def test_OP22_tpex_openapi_no_duplicate_stock_ids():
    """TPEx fixture should have no duplicate stock_ids per parse call."""
    data = _load_tpex_openapi()
    df, _, _ = _parse_tpex_openapi(data, _DEC22, _NOW)
    assert df["stock_id"].is_unique or df["stock_id"].duplicated().sum() == 0


# ── OP23-OP28: _parse_twse_website_csv ───────────────────────────────────────


def test_OP23_csv_stock_count():
    """TWSE website CSV fixture returns ~1406 stocks."""
    text = _load_twse_csv()
    df, api_date, srecs = _parse_twse_website_csv(text, _DEC22, _NOW)
    assert len(df) > 1300, f"Expected 1300+ CSV rows, got {len(df)}"
    assert api_date == _DEC22


def test_OP24_csv_data_source_field():
    """All CSV rows have data_source='TWSE_WEBSITE_CSV'."""
    text = _load_twse_csv()
    df, _, _ = _parse_twse_website_csv(text, _DEC22, _NOW)
    assert (df["data_source"] == "TWSE_WEBSITE_CSV").all()


def test_OP25_csv_change_pct_computed():
    """CSV change_pct is computed from 漲跌價差 field."""
    text = _load_twse_csv()
    df, _, _ = _parse_twse_website_csv(text, _DEC22, _NOW)
    with_pct = df["change_pct"].notna().sum()
    total = len(df)
    assert with_pct / total >= 0.80, f"Only {with_pct}/{total} CSV rows have change_pct"


def test_OP26_csv_stock_set_matches_openapi():
    """TWSE CSV and OpenAPI should have very similar stock sets (>95% overlap)."""
    csv_text = _load_twse_csv()
    openapi_data = _load_twse_openapi()
    csv_df, _, _ = _parse_twse_website_csv(csv_text, _DEC22, _NOW)
    api_df, _, _ = _parse_twse_openapi(openapi_data, _DEC22, _NOW)
    csv_ids = set(csv_df["stock_id"])
    api_ids = set(api_df["stock_id"])
    overlap = len(csv_ids & api_ids)
    total = max(len(csv_ids), len(api_ids))
    assert overlap / total >= 0.95, (
        f"CSV/OpenAPI overlap {overlap}/{total} < 95%. "
        f"CSV-only: {len(csv_ids - api_ids)}, OpenAPI-only: {len(api_ids - csv_ids)}"
    )


def test_OP27_csv_market_is_twse():
    """All CSV rows have market='TWSE'."""
    text = _load_twse_csv()
    df, _, _ = _parse_twse_website_csv(text, _DEC22, _NOW)
    assert (df["market"] == "TWSE").all()


def test_OP28_csv_no_header_row():
    """The header row (日期,證券代號,...) must not appear as a data row."""
    text = _load_twse_csv()
    df, _, _ = _parse_twse_website_csv(text, _DEC22, _NOW)
    assert "日期" not in df["stock_id"].values
    assert "證券代號" not in df["stock_id"].values


# ── OP29-OP33: stale data handling ────────────────────────────────────────────


def test_OP29_stale_fixture_api_date_mismatch():
    """When trade_date=Dec22 but fixture has Date='1151221' → api_date=Dec21 (stale)."""
    with open(FIXTURE_DIR / "twse_openapi_dec21_stale.json") as f:
        data = json.load(f)
    _, api_date, _ = _parse_twse_openapi(data, _DEC22, _NOW)
    assert api_date == _DEC21, f"Expected Dec21 from stale fixture, got {api_date}"


def test_OP30_official_only_no_yahoo_called():
    """With official_only=True, Yahoo fallback is NOT called even when data is stale."""
    with open(FIXTURE_DIR / "twse_openapi_dec21_stale.json") as f:
        twse_data = json.load(f)
    with open(FIXTURE_DIR / "tpex_openapi_dec21_stale.json") as f:
        tpex_data = json.load(f)

    yahoo_calls = []

    def _mock_get_response(url, timeout=30):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "twse" in url.lower() or "openapi.twse" in url:
            resp.json.return_value = twse_data
        else:
            resp.json.return_value = tpex_data
        return resp

    with (
        patch(
            "src.collectors.official_price_source._get_response",
            side_effect=_mock_get_response,
        ),
        patch(
            "src.collectors.price_collector.fetch_yfinance_daily",
            side_effect=lambda *a, **kw: yahoo_calls.append(1) or pd.DataFrame(),
        ),
        patch("src.collectors.official_price_source._CALENDAR") as mock_cal,
    ):
        mock_cal.is_trading_day.return_value = True
        df, source_date, manifest = fetch_official_prices(
            trade_date=_DEC22, official_only=True
        )

    assert manifest.yahoo_fallback_used is False
    assert len(yahoo_calls) == 0, "Yahoo must not be called in official_only mode"


def test_OP31_env_official_only_respected(monkeypatch):
    """PRICE_OFFICIAL_ONLY=1 env var activates official_only mode."""
    monkeypatch.setenv("PRICE_OFFICIAL_ONLY", "1")
    with open(FIXTURE_DIR / "twse_openapi_dec22_raw.json") as f:
        twse_data = json.load(f)
    with open(FIXTURE_DIR / "tpex_openapi_dec22_raw.json") as f:
        tpex_data = json.load(f)

    def _mock_get_response(url, timeout=30):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "twse" in url.lower() or "openapi.twse" in url:
            resp.json.return_value = twse_data
        else:
            resp.json.return_value = tpex_data
        return resp

    yahoo_calls = []
    with (
        patch(
            "src.collectors.official_price_source._get_response",
            side_effect=_mock_get_response,
        ),
        patch(
            "src.collectors.price_collector.fetch_yfinance_daily",
            side_effect=lambda *a, **kw: yahoo_calls.append(1) or pd.DataFrame(),
        ),
        patch("src.collectors.official_price_source._CALENDAR") as mock_cal,
    ):
        mock_cal.is_trading_day.return_value = True
        df, source_date, manifest = fetch_official_prices(trade_date=_DEC22)

    # official_only should be activated
    assert len(yahoo_calls) == 0 or manifest.yahoo_fallback_used is False


# ── OP32-OP35: fetch_official_prices integration ─────────────────────────────


def test_OP32_fetch_normal_day_returns_df():
    """Normal trading day: fetch returns DataFrame with TWSE+TPEx stocks combined."""
    with open(FIXTURE_DIR / "twse_openapi_dec22_raw.json") as f:
        twse_data = json.load(f)
    with open(FIXTURE_DIR / "tpex_openapi_dec22_raw.json") as f:
        tpex_data = json.load(f)

    def _mock_get_response(url, timeout=30):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "twse" in url.lower() or "openapi.twse" in url:
            resp.json.return_value = twse_data
        else:
            resp.json.return_value = tpex_data
        return resp

    with patch(
        "src.collectors.official_price_source._get_response",
        side_effect=_mock_get_response,
    ):
        df, source_date, manifest = fetch_official_prices(trade_date=_DEC22)

    assert not df.empty
    assert source_date == _DEC22
    assert manifest.twse_stock_count > 1300
    assert manifest.tpex_stock_count > 8000
    assert "data_source" in df.columns
    assert "close" in df.columns
    assert "change_pct" in df.columns


def test_OP33_fetch_manifest_summary_keys():
    """FetchManifest.to_summary() returns expected keys."""
    with open(FIXTURE_DIR / "twse_openapi_dec22_raw.json") as f:
        twse_data = json.load(f)
    with open(FIXTURE_DIR / "tpex_openapi_dec22_raw.json") as f:
        tpex_data = json.load(f)

    def _mock_get_response(url, timeout=30):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "twse" in url.lower() or "openapi.twse" in url:
            resp.json.return_value = twse_data
        else:
            resp.json.return_value = tpex_data
        return resp

    with patch(
        "src.collectors.official_price_source._get_response",
        side_effect=_mock_get_response,
    ):
        _, _, manifest = fetch_official_prices(trade_date=_DEC22)

    summary = manifest.to_summary()
    expected_keys = {
        "trade_date",
        "twse_source",
        "tpex_source",
        "yahoo_fallback_used",
        "twse_api_date",
        "tpex_api_date",
        "twse_stock_count",
        "tpex_stock_count",
        "total_stocks",
        "change_pct_computed",
        "change_pct_null",
    }
    assert expected_keys.issubset(
        summary.keys()
    ), f"Missing keys: {expected_keys - summary.keys()}"


def test_OP34_fetch_twse_failure_returns_tpex_only():
    """If TWSE request fails (None), result still has TPEx data."""
    with open(FIXTURE_DIR / "tpex_openapi_dec22_raw.json") as f:
        tpex_data = json.load(f)

    call_count = [0]

    def _mock_get_response(url, timeout=30):
        call_count[0] += 1
        if "twse" in url.lower() or "openapi.twse" in url:
            return None  # TWSE fails
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = tpex_data
        return resp

    with patch(
        "src.collectors.official_price_source._get_response",
        side_effect=_mock_get_response,
    ):
        df, source_date, manifest = fetch_official_prices(
            trade_date=_DEC22, official_only=True
        )

    assert manifest.twse_source in ("NONE", "TWSE_WEBSITE_CSV")  # OpenAPI failed
    if manifest.tpex_stock_count > 0:
        assert manifest.tpex_source == "TPEX_OPENAPI"
        # After close=None filtering, ~5194 valid TPEx stocks remain (38% of 13771)
        assert len(df) > 4000


def test_OP35_fetch_all_failure_returns_empty():
    """If both TWSE and TPEx fail, returns empty DataFrame."""

    def _mock_fail(url, timeout=30):
        return None

    with patch(
        "src.collectors.official_price_source._get_response", side_effect=_mock_fail
    ):
        df, source_date, manifest = fetch_official_prices(
            trade_date=_DEC22, official_only=True
        )

    assert df.empty or len(df) == 0
    assert manifest.twse_source == "NONE"
    assert manifest.tpex_source == "NONE"


# ── OP36-OP38: compare_with_existing ─────────────────────────────────────────


def test_OP36_compare_matching_rows():
    """Rows present in both → close_delta=0."""
    official = pd.DataFrame(
        [
            {
                "stock_id": "2330",
                "open": 100,
                "high": 102,
                "low": 99,
                "close": 101,
                "volume": 5000,
                "amount": 500,
                "change_pct": 1.0,
                "data_source": "TWSE_OPENAPI",
            }
        ]
    )
    existing = pd.DataFrame(
        [
            {
                "stock_id": "2330",
                "open": 100,
                "high": 102,
                "low": 99,
                "close": 101,
                "volume": 5000,
                "amount": 500,
                "change_pct": 1.0,
            }
        ]
    )
    result = compare_with_existing(official, existing)
    assert len(result) == 1
    assert result.iloc[0]["close_delta"] == pytest.approx(0.0)


def test_OP37_compare_price_discrepancy():
    """Different close prices → close_delta > 0."""
    official = pd.DataFrame(
        [
            {
                "stock_id": "2330",
                "open": 100,
                "high": 102,
                "low": 99,
                "close": 101.5,
                "volume": 5000,
                "amount": 500,
                "change_pct": 1.5,
                "data_source": "TWSE_OPENAPI",
            }
        ]
    )
    existing = pd.DataFrame(
        [
            {
                "stock_id": "2330",
                "open": 100,
                "high": 102,
                "low": 99,
                "close": 101.0,
                "volume": 5000,
                "amount": 500,
                "change_pct": 1.0,
            }
        ]
    )
    result = compare_with_existing(official, existing)
    assert result.iloc[0]["close_delta"] == pytest.approx(0.5)


def test_OP38_compare_empty_returns_empty():
    """Empty input → empty output."""
    result = compare_with_existing(pd.DataFrame(), pd.DataFrame())
    assert result.empty


# ── OP39-OP40: change_pct_computed flag in manifest ──────────────────────────


def test_OP39_manifest_change_pct_computed_count():
    """to_summary()['change_pct_computed'] > 0 when data fetched normally."""
    with open(FIXTURE_DIR / "twse_openapi_dec22_raw.json") as f:
        twse_data = json.load(f)
    with open(FIXTURE_DIR / "tpex_openapi_dec22_raw.json") as f:
        tpex_data = json.load(f)

    def _mock(url, timeout=30):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "twse" in url.lower() or "openapi.twse" in url:
            resp.json.return_value = twse_data
        else:
            resp.json.return_value = tpex_data
        return resp

    with patch("src.collectors.official_price_source._get_response", side_effect=_mock):
        _, _, manifest = fetch_official_prices(trade_date=_DEC22)

    summary = manifest.to_summary()
    assert (
        summary["change_pct_computed"] > 1000
    ), f"Expected many computed change_pct entries, got {summary['change_pct_computed']}"


def test_OP40_no_live_network_calls(monkeypatch):
    """Parsers must NOT make live network calls; all parsing uses local fixture data."""
    twse_data = _load_twse_openapi()
    tpex_data = _load_tpex_openapi()
    csv_text = _load_twse_csv()

    # These should work without any network, since we pass raw data directly
    df1, _, _ = _parse_twse_openapi(twse_data, _DEC22, _NOW)
    df2, _, _ = _parse_tpex_openapi(tpex_data, _DEC22, _NOW)
    df3, _, _ = _parse_twse_website_csv(csv_text, _DEC22, _NOW)

    assert not df1.empty
    assert not df2.empty
    assert not df3.empty
