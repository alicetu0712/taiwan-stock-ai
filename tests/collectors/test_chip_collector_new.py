"""Tests for chip_collector.py — new T86 / TPEx result endpoints."""

from datetime import date
from unittest.mock import MagicMock, patch

from src.collectors.chip_collector import (
    _parse_t86_date,
    _parse_tpex_result_date,
    fetch_tpex_institutional,
    fetch_twse_institutional,
)

# ── Date parsers ──────────────────────────────────────────────────────────────


class TestParseT86Date:
    def test_valid_8digit(self):
        assert _parse_t86_date("20261211") == date(2026, 12, 11)

    def test_valid_today_format(self):
        assert _parse_t86_date("20261214") == date(2026, 12, 14)

    def test_invalid_short(self):
        assert _parse_t86_date("202612") is None

    def test_invalid_empty(self):
        assert _parse_t86_date("") is None

    def test_invalid_letters(self):
        assert _parse_t86_date("ABCDEFGH") is None

    def test_whitespace_stripped(self):
        assert _parse_t86_date("  20261211  ") == date(2026, 12, 11)


class TestParseTpexResultDate:
    def test_valid_roc_date(self):
        assert _parse_tpex_result_date("115/12/11") == date(2026, 12, 11)

    def test_valid_roc_date_2(self):
        assert _parse_tpex_result_date("115/01/01") == date(2026, 1, 1)

    def test_invalid_format(self):
        assert _parse_tpex_result_date("20261211") is None

    def test_too_many_parts(self):
        assert _parse_tpex_result_date("115/12/11/00") is None

    def test_empty(self):
        assert _parse_tpex_result_date("") is None


# ── TWSE T86 endpoint ─────────────────────────────────────────────────────────


def _make_t86_row(
    code="2330",
    foreign_net="1,000",
    trust_net="500",
    dealer_net="-200",
    total_net="1,300",
):
    """Build a minimal T86 data row (19 fields)."""
    row = [""] * 19
    row[0] = code
    row[4] = foreign_net
    row[10] = trust_net
    row[11] = dealer_net
    row[18] = total_net
    return row


class TestFetchTwseInstitutional:
    def _mock_payload(self, rows=None, stat="OK", date_str="20261211"):
        return {
            "stat": stat,
            "date": date_str,
            "data": rows or [_make_t86_row()],
        }

    @patch("src.collectors.chip_collector.requests.get")
    def test_ok_response_returns_dataframe(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: self._mock_payload(),
            raise_for_status=lambda: None,
        )
        df, api_date = fetch_twse_institutional()
        assert len(df) == 1
        assert df.iloc[0]["stock_id"] == "2330"
        assert api_date == date(2026, 12, 11)

    @patch("src.collectors.chip_collector.requests.get")
    def test_foreign_net_parsed_correctly(self, mock_get):
        row = _make_t86_row(code="2330", foreign_net="1,000")
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: self._mock_payload(rows=[row]),
            raise_for_status=lambda: None,
        )
        df, _ = fetch_twse_institutional()
        assert df.iloc[0]["foreign_net"] == 1000.0

    @patch("src.collectors.chip_collector.requests.get")
    def test_stat_not_ok_returns_empty(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"stat": "FAIL"},
            raise_for_status=lambda: None,
        )
        df, api_date = fetch_twse_institutional()
        assert df.empty
        assert api_date is None

    @patch("src.collectors.chip_collector.requests.get")
    def test_for_date_param_in_url(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: self._mock_payload(),
            raise_for_status=lambda: None,
        )
        fetch_twse_institutional(for_date=date(2026, 12, 11))
        called_url = mock_get.call_args[0][0]
        assert "20261211" in called_url

    @patch("src.collectors.chip_collector.requests.get")
    def test_short_rows_skipped(self, mock_get):
        # Row with fewer than 19 elements should be skipped
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"stat": "OK", "date": "20261211", "data": [["2330", "短行"]]},
            raise_for_status=lambda: None,
        )
        df, _ = fetch_twse_institutional()
        assert df.empty

    @patch("src.collectors.chip_collector.requests.get")
    def test_empty_stock_id_skipped(self, mock_get):
        row = _make_t86_row(code="  ")
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: self._mock_payload(rows=[row]),
            raise_for_status=lambda: None,
        )
        df, _ = fetch_twse_institutional()
        assert df.empty

    @patch("src.collectors.chip_collector.requests.get")
    def test_multiple_stocks(self, mock_get):
        rows = [_make_t86_row(code=str(i)) for i in range(10)]
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: self._mock_payload(rows=rows),
            raise_for_status=lambda: None,
        )
        df, _ = fetch_twse_institutional()
        assert len(df) == 10

    @patch("src.collectors.chip_collector.requests.get")
    def test_market_column_is_twse(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: self._mock_payload(),
            raise_for_status=lambda: None,
        )
        df, _ = fetch_twse_institutional()
        assert df.iloc[0]["market"] == "TWSE"


# ── TPEx result endpoint ──────────────────────────────────────────────────────


def _make_tpex_row(code="6505", f_net="500", t_net="100", d_net="-50", total="550"):
    """Build a minimal TPEx data row (24 fields).

    Field mapping (verified against actual API Dec11):
      [4] = foreign_net, [7] = trust_net, [23] = three-investor total
      dealer_net is derived as total[23] - foreign[4] - trust[7].
    """
    row = ["0"] * 24
    row[0] = code
    row[4] = f_net
    row[7] = t_net

    # [23] = total (外資+投信+自營合計)
    # For test: set total such that dealer = d_net (i.e. total = f+t+d)
    def _int(s):
        try:
            return int(str(s).replace(",", "").strip())
        except Exception:
            return 0

    total_val = _int(f_net) + _int(t_net) + _int(d_net)
    row[23] = str(total_val)
    return row


class TestFetchTpexInstitutional:
    def _mock_payload(self, rows=None, stat="OK", date_str="115/12/11"):
        return {
            "stat": stat,
            "tables": [
                {
                    "date": date_str,
                    "data": rows or [_make_tpex_row()],
                }
            ],
        }

    @patch("src.collectors.chip_collector.requests.get")
    def test_ok_response_returns_dataframe(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            content=b'{"stat":"OK"}',
            json=lambda: self._mock_payload(),
            raise_for_status=lambda: None,
        )
        df, api_date = fetch_tpex_institutional(for_date=date(2026, 12, 11))
        assert len(df) == 1
        assert df.iloc[0]["stock_id"] == "6505"
        assert api_date == date(2026, 12, 11)

    @patch("src.collectors.chip_collector.requests.get")
    def test_foreign_net_parsed_from_index_4(self, mock_get):
        row = _make_tpex_row(f_net="2,500")
        mock_get.return_value = MagicMock(
            status_code=200,
            content=b"{",
            json=lambda: self._mock_payload(rows=[row]),
            raise_for_status=lambda: None,
        )
        df, _ = fetch_tpex_institutional(for_date=date(2026, 12, 11))
        assert df.iloc[0]["foreign_net"] == 2500.0

    @patch("src.collectors.chip_collector.requests.get")
    def test_non_json_response_returns_empty(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            content=b"<html>error</html>",
            raise_for_status=lambda: None,
        )
        df, api_date = fetch_tpex_institutional(for_date=date(2026, 12, 11))
        assert df.empty
        assert api_date is None

    @patch("src.collectors.chip_collector.requests.get")
    def test_stat_not_ok_returns_empty(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            content=b"{",
            json=lambda: {"stat": "FAIL"},
            raise_for_status=lambda: None,
        )
        df, api_date = fetch_tpex_institutional(for_date=date(2026, 12, 11))
        assert df.empty
        assert api_date is None

    @patch("src.collectors.chip_collector.requests.get")
    def test_market_column_is_tpex(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            content=b"{",
            json=lambda: self._mock_payload(),
            raise_for_status=lambda: None,
        )
        df, _ = fetch_tpex_institutional(for_date=date(2026, 12, 11))
        assert df.iloc[0]["market"] == "TPEx"

    @patch("src.collectors.chip_collector.requests.get")
    def test_short_rows_skipped(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            content=b"{",
            json=lambda: {
                "stat": "OK",
                "tables": [{"date": "115/12/11", "data": [["6505", "短行"]]}],
            },
            raise_for_status=lambda: None,
        )
        df, _ = fetch_tpex_institutional(for_date=date(2026, 12, 11))
        assert df.empty

    @patch("src.collectors.chip_collector.requests.get")
    def test_roc_date_in_request_url(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            content=b"{",
            json=lambda: self._mock_payload(),
            raise_for_status=lambda: None,
        )
        fetch_tpex_institutional(for_date=date(2026, 12, 11))
        called_url = mock_get.call_args[0][0]
        assert "115/12/11" in called_url
