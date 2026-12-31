"""
test_price_collector.py — 股價蒐集器單元測試

測試策略：mock 外部 HTTP，只測試解析邏輯與資料轉換。
"""

import sys
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.collectors.price_collector import (
    _fetch_yahoo_one,
    _parse_roc_date,
)

# ── _parse_roc_date ───────────────────────────────────────────


class TestParseRocDate:
    def test_standard_format(self):
        # 民國日期格式為 7 位數字 "YYYMMDD"，民國 114 年 = 西元 2025 年
        assert _parse_roc_date("1140701") == date(2025, 7, 1)

    def test_year_adds_1911(self):
        d = _parse_roc_date("1100115")
        assert d == date(2021, 1, 15)

    def test_invalid_returns_none(self):
        assert _parse_roc_date("invalid") is None
        assert _parse_roc_date("") is None
        assert _parse_roc_date(None) is None

    def test_slash_format_returns_none(self):
        # "114/07/01" 不是預期格式，應回傳 None
        assert _parse_roc_date("114/07/01") is None

    def test_two_digit_month_day(self):
        d = _parse_roc_date("1131231")
        assert d == date(2024, 12, 31)


# ── _fetch_yahoo_one ──────────────────────────────────────────


class TestFetchYahooOne:
    def _make_yahoo_response(self, close=100.0, volume=10000):
        return {
            "chart": {
                "result": [
                    {
                        "meta": {"regularMarketPrice": close},
                        "timestamp": [1700000000],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [close * 0.99],
                                    "high": [close * 1.01],
                                    "low": [close * 0.98],
                                    "close": [close],
                                    "volume": [volume],
                                }
                            ],
                            "adjclose": [{"adjclose": [close]}],
                        },
                    }
                ],
                "error": None,
            }
        }

    @patch("src.collectors.price_collector.requests.get")
    def test_returns_dict_with_close(self, mock_get):
        # _fetch_yahoo_one 判斷 status_code != 200，需設定 status_code
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: self._make_yahoo_response(close=500.0),
        )
        result = _fetch_yahoo_one("2330.TW", date(2025, 7, 1))
        assert result is not None
        assert "close" in result
        assert result["close"] == pytest.approx(500.0)

    @patch("src.collectors.price_collector.requests.get")
    def test_returns_none_on_http_error(self, mock_get):
        mock_get.return_value = MagicMock(status_code=503)
        result = _fetch_yahoo_one("9999.TW", date(2025, 7, 1))
        assert result is None

    @patch("src.collectors.price_collector.requests.get")
    def test_returns_none_on_empty_result(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"chart": {"result": None, "error": "Not found"}},
        )
        result = _fetch_yahoo_one("0000.TW", date(2025, 7, 1))
        assert result is None

    @patch("src.collectors.price_collector.requests.get")
    def test_network_exception_returns_none(self, mock_get):
        mock_get.side_effect = Exception("connection refused")
        result = _fetch_yahoo_one("2330.TW", date(2025, 7, 1))
        assert result is None


# ── fetch_twse_daily 基本合約 ─────────────────────────────────


class TestFetchTwseDaily:
    """測試 TWSE 解析邏輯（mock HTTP response）"""

    def _make_twse_row(
        self, code="2330", name="台積電", close="800.00", volume="50000"
    ):
        return {
            "Code": code,
            "Name": name,
            "ClosingPrice": close,
            "TradeVolume": volume,
            "OpeningPrice": "795.00",
            "HighestPrice": "805.00",
            "LowestPrice": "790.00",
        }

    @patch("src.collectors.price_collector.requests.get")
    def test_returns_dataframe(self, mock_get):
        from src.collectors.price_collector import fetch_twse_daily

        mock_get.return_value = MagicMock(
            ok=True,
            json=lambda: [self._make_twse_row()],
        )
        df, api_date = fetch_twse_daily(date(2025, 7, 1))
        assert isinstance(df, pd.DataFrame)

    @patch("src.collectors.price_collector.requests.get")
    def test_empty_on_api_fail(self, mock_get):
        from src.collectors.price_collector import fetch_twse_daily

        mock_get.return_value = MagicMock(ok=False)
        df, api_date = fetch_twse_daily(date(2025, 7, 1))
        assert df.empty

    @patch("src.collectors.price_collector.requests.get")
    def test_skips_non_numeric_close(self, mock_get):
        from src.collectors.price_collector import fetch_twse_daily

        rows = [
            self._make_twse_row(code="2330", close="800.00"),
            self._make_twse_row(code="9999", close="---"),  # 停牌
        ]
        mock_get.return_value = MagicMock(ok=True, json=lambda: rows)
        df, api_date = fetch_twse_daily(date(2025, 7, 1))
        if not df.empty:
            assert (
                "9999" not in df["stock_id"].values
                or df[df["stock_id"] == "9999"]["close"].isna().all()
            )


# ── fetch_tpex_daily 欄位名稱合約 ────────────────────────────


class TestFetchTpexDaily:
    """TPEx 解析邏輯（mock _get，驗證欄位名稱合約）"""

    def _make_tpex_row(
        self,
        code="6505",
        name="台塑化",
        close="85.00",
        trading_shares="12345",
        transaction_amount="1050000",
    ):
        # Current API field names (TradingShares / TransactionAmount)
        return {
            "SecuritiesCompanyCode": code,
            "CompanyName": name,
            "Date": "1150101",  # 民國 115/01/01 = 2026-01-01
            "Open": "84.50",
            "High": "85.50",
            "Low": "84.00",
            "Close": close,
            "Change": "0.50",
            "TradingShares": trading_shares,
            "TransactionAmount": transaction_amount,
        }

    @patch("src.collectors.price_collector._get")
    def test_reads_new_field_names(self, mock_get):
        """TradingShares / TransactionAmount → volume/amount 非 NULL"""
        from src.collectors.price_collector import fetch_tpex_daily

        mock_get.return_value = [self._make_tpex_row()]
        df, _ = fetch_tpex_daily(date(2026, 1, 1))
        assert not df.empty
        assert df.iloc[0]["volume"] is not None
        assert not pd.isna(df.iloc[0]["volume"])
        assert df.iloc[0]["amount"] is not None
        assert not pd.isna(df.iloc[0]["amount"])

    @patch("src.collectors.price_collector._get")
    def test_old_field_names_produce_null(self, mock_get):
        """舊欄位名稱 TradeVolume / TradeValue 不再存在 → volume/amount=NULL（記錄 API 改版行為）"""
        from src.collectors.price_collector import fetch_tpex_daily

        old_row = {
            "SecuritiesCompanyCode": "6505",
            "CompanyName": "台塑化",
            "Date": "1150101",
            "Open": "84.50",
            "High": "85.50",
            "Low": "84.00",
            "Close": "85.00",
            "Change": "0.50",
            "TradeVolume": "12345",  # old name — no longer mapped
            "TradeValue": "1050000",  # old name — no longer mapped
        }
        mock_get.return_value = [old_row]
        df, _ = fetch_tpex_daily(date(2026, 1, 1))
        # Row is parsed but volume/amount come from missing keys → NULL after /1000
        # The DataFrame may be empty or have NA values for volume/amount
        if not df.empty:
            assert pd.isna(df.iloc[0]["volume"]) or df.iloc[0]["volume"] == 0.0

    @patch("src.collectors.price_collector._get")
    def test_volume_converted_to_thousand_shares(self, mock_get):
        """volume 除以 1000（千股）"""
        from src.collectors.price_collector import fetch_tpex_daily

        mock_get.return_value = [self._make_tpex_row(trading_shares="1000000")]
        df, _ = fetch_tpex_daily(date(2026, 1, 1))
        assert not df.empty
        assert df.iloc[0]["volume"] == pytest.approx(1000.0)  # 1,000,000 / 1000

    @patch("src.collectors.price_collector._get")
    def test_amount_converted_to_million_twd(self, mock_get):
        """amount 除以 1,000,000（百萬元）"""
        from src.collectors.price_collector import fetch_tpex_daily

        mock_get.return_value = [self._make_tpex_row(transaction_amount="5000000")]
        df, _ = fetch_tpex_daily(date(2026, 1, 1))
        assert not df.empty
        assert df.iloc[0]["amount"] == pytest.approx(5.0)  # 5,000,000 / 1,000,000

    @patch("src.collectors.price_collector._get")
    def test_empty_on_api_failure(self, mock_get):
        """API 回傳 None → 空 DataFrame"""
        from src.collectors.price_collector import fetch_tpex_daily

        mock_get.return_value = None
        df, api_date = fetch_tpex_daily(date(2026, 1, 1))
        assert df.empty
        assert api_date is None
