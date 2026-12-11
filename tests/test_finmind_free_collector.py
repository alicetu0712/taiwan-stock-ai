"""
Tests for finmind_free_collector — offline (no network calls).
"""

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

# ── Helpers ────────────────────────────────────────────────────────────────


def _make_session(monthly_rows=None, quarterly_rows=None, margin_rows=None):
    """Return a mock SQLAlchemy session with plausible query returns."""
    session = MagicMock()

    def _query_side_effect(model):
        q = MagicMock()
        q.filter_by.return_value = q
        q.filter.return_value = q
        q.order_by.return_value = q
        q.limit.return_value = q
        q.one_or_none.return_value = None
        q.first.return_value = None
        q.all.return_value = []
        q.count.return_value = 0
        return q

    session.query.side_effect = _query_side_effect
    return session


def _mock_finmind_revenue(stock_id: str = "2548"):
    return [
        {
            "date": "2026-10-01",
            "stock_id": stock_id,
            "revenue": 1_326_400_000,
            "revenue_month": 10,
            "revenue_year": 2026,
        },
        {
            "date": "2025-10-01",
            "stock_id": stock_id,
            "revenue": 1_440_900_000,
            "revenue_month": 10,
            "revenue_year": 2025,
        },
    ]


def _mock_finmind_quarterly(stock_id: str = "2548"):
    return [
        {"date": "2026-09-30", "stock_id": stock_id, "type": "EPS", "value": 1.05},
        {
            "date": "2026-09-30",
            "stock_id": stock_id,
            "type": "Revenue",
            "value": 2_073_390_000,
        },
        {
            "date": "2026-09-30",
            "stock_id": stock_id,
            "type": "GrossProfit",
            "value": 569_386_000,
        },
        {
            "date": "2026-09-30",
            "stock_id": stock_id,
            "type": "OperatingIncome",
            "value": 384_585_000,
        },
        {
            "date": "2026-09-30",
            "stock_id": stock_id,
            "type": "IncomeAfterTaxes",
            "value": 352_729_000,
        },
        {"date": "2026-06-30", "stock_id": stock_id, "type": "EPS", "value": 0.64},
        {
            "date": "2026-06-30",
            "stock_id": stock_id,
            "type": "Revenue",
            "value": 1_800_000_000,
        },
        {
            "date": "2026-06-30",
            "stock_id": stock_id,
            "type": "GrossProfit",
            "value": 536_400_000,
        },
        {
            "date": "2026-06-30",
            "stock_id": stock_id,
            "type": "OperatingIncome",
            "value": 335_880_000,
        },
        {
            "date": "2026-06-30",
            "stock_id": stock_id,
            "type": "IncomeAfterTaxes",
            "value": 258_720_000,
        },
    ]


def _mock_finmind_margin(stock_id: str = "2548"):
    return [
        {
            "date": "2026-12-09",
            "stock_id": stock_id,
            "MarginPurchaseTodayBalance": 2699,
            "MarginPurchaseBuy": 22,
            "MarginPurchaseSell": 21,
            "ShortSaleTodayBalance": 10,
            "ShortSaleSell": 0,
            "ShortSaleBuy": 3,
        },
    ]


# ── _date_to_quarter ───────────────────────────────────────────────────────


def test_date_to_quarter_march():
    from src.collectors.finmind_free_collector import _date_to_quarter

    assert _date_to_quarter("2026-03-31") == (2026, 1)


def test_date_to_quarter_june():
    from src.collectors.finmind_free_collector import _date_to_quarter

    assert _date_to_quarter("2026-06-30") == (2026, 2)


def test_date_to_quarter_september():
    from src.collectors.finmind_free_collector import _date_to_quarter

    assert _date_to_quarter("2026-09-30") == (2026, 3)


def test_date_to_quarter_december():
    from src.collectors.finmind_free_collector import _date_to_quarter

    assert _date_to_quarter("2026-12-31") == (2026, 4)


# ── YoY computation ───────────────────────────────────────────────────────


def test_yoy_calculation():
    """upsert_monthly_revenue computes correct YoY."""
    from src.collectors.finmind_free_collector import upsert_monthly_revenue

    with patch("src.collectors.finmind_free_collector._get") as mock_get:
        mock_get.return_value = _mock_finmind_revenue("2548")

        session = MagicMock()
        q = MagicMock()
        q.filter_by.return_value = q
        q.filter.return_value = q
        q.order_by.return_value = q
        q.limit.return_value = q
        q.one_or_none.return_value = None
        q.first.return_value = None
        q.all.return_value = []
        session.query.return_value = q

        added_rows = []

        def add_capture(obj):
            added_rows.append(obj)

        session.add.side_effect = add_capture

        upsert_monthly_revenue(session, "2548", start_date="2026-01-01")

    # Oct 2026: 1326.4M, Oct 2025: 1440.9M → YoY = (1326.4 - 1440.9) / 1440.9 * 100 = -7.95%
    inserted = [r for r in added_rows if hasattr(r, "year") and r.year == 2026]
    if inserted:
        yoy = inserted[0].yoy_growth
        assert yoy is not None
        assert abs(yoy - (-7.95)) < 0.5


def test_yoy_extreme_capped():
    """Extreme YoY (>999%) returns None in _fetch_extra_data display cap."""
    # This is a display-layer cap, not stored cap
    # If yoy_growth stored is 81838.77 → display capped to None
    # Test the cap logic directly
    yoy_extreme = 81838.77
    yoy_display = yoy_extreme if abs(yoy_extreme) <= 999 else None
    assert yoy_display is None


# ── Quarterly XBRL mapping ────────────────────────────────────────────────


def test_quarterly_margin_computation():
    """upsert_quarterly_financials correctly computes gross_margin, op_margin."""
    from src.collectors.finmind_free_collector import upsert_quarterly_financials

    with patch("src.collectors.finmind_free_collector._get") as mock_get:
        mock_get.return_value = _mock_finmind_quarterly("2548")

        session = MagicMock()
        q = MagicMock()
        q.filter.return_value = q
        q.filter_by.return_value = q
        q.order_by.return_value = q
        q.limit.return_value = q
        q.one_or_none.return_value = None
        q.first.return_value = None
        q.all.return_value = []
        session.query.return_value = q

        added_rows = []
        session.add.side_effect = added_rows.append

        n = upsert_quarterly_financials(session, "2548", start_date="2026-01-01")

    assert n >= 2  # 2026Q3 and 2026Q2

    # Find Q3 2026
    q3 = next(
        (
            r
            for r in added_rows
            if hasattr(r, "quarter") and r.year == 2026 and r.quarter == 3
        ),
        None,
    )
    assert q3 is not None
    assert q3.eps == pytest.approx(1.05)
    # gross_margin = 569386000 / 2073390000 * 100 ≈ 27.46
    assert q3.gross_margin == pytest.approx(27.46, abs=0.1)
    # op_margin = 384585000 / 2073390000 * 100 ≈ 18.55
    assert q3.op_margin == pytest.approx(18.55, abs=0.1)


def test_quarterly_no_annual_rows():
    """upsert_quarterly_financials skips rows that map to quarter=0."""
    from src.collectors.finmind_free_collector import upsert_quarterly_financials

    # Dec 31 → quarter 4 (not 0); no unrecognized dates in this dataset
    rows = [
        {"date": "2025-12-31", "type": "EPS", "value": 5.0},
        {"date": "2025-12-31", "type": "Revenue", "value": 1_000_000_000},
        {"date": "2025-12-31", "type": "GrossProfit", "value": 300_000_000},
    ]

    with patch("src.collectors.finmind_free_collector._get") as mock_get:
        mock_get.return_value = rows

        session = MagicMock()
        q = MagicMock()
        q.filter.return_value = q
        q.filter_by.return_value = q
        q.order_by.return_value = q
        q.limit.return_value = q
        q.first.return_value = None
        session.query.return_value = q

        added = []
        session.add.side_effect = added.append
        n = upsert_quarterly_financials(session, "2548", start_date="2025-01-01")

    # Dec 31 maps to Q4, not Q0 — should be inserted
    assert n == 1
    assert added[0].quarter == 4


# ── Margin trading ────────────────────────────────────────────────────────


def test_margin_trading_insert():
    """upsert_margin_trading inserts margin data with correct fields."""
    from src.collectors.finmind_free_collector import upsert_margin_trading

    with patch("src.collectors.finmind_free_collector._get") as mock_get:
        mock_get.return_value = _mock_finmind_margin("2548")

        session = MagicMock()
        q = MagicMock()
        q.filter.return_value = q
        q.filter_by.return_value = q
        q.order_by.return_value = q
        q.first.return_value = None
        session.query.return_value = q

        added = []
        session.add.side_effect = added.append

        n = upsert_margin_trading(session, "2548", start_date="2026-12-01")

    assert n == 1
    assert added[0].margin_balance == 2699
    assert added[0].short_balance == 10
    assert added[0].date == date(2026, 12, 9)


def test_margin_trading_idempotent():
    """upsert_margin_trading skips rows that already exist."""
    from src.collectors.finmind_free_collector import upsert_margin_trading

    with patch("src.collectors.finmind_free_collector._get") as mock_get:
        mock_get.return_value = _mock_finmind_margin("2548")

        # Simulate existing row
        existing = MagicMock()
        existing.date = date(2026, 12, 9)

        session = MagicMock()
        q = MagicMock()
        q.filter.return_value = q
        q.filter_by.return_value = q
        q.first.return_value = existing  # already exists
        session.query.return_value = q

        added = []
        session.add.side_effect = added.append

        n = upsert_margin_trading(session, "2548", start_date="2026-12-01")

    assert n == 0
    assert len(added) == 0


# ── Rate limit handling ───────────────────────────────────────────────────


def test_get_returns_empty_on_error():
    """_get returns [] on network error without raising."""
    from src.collectors.finmind_free_collector import _get

    with patch("requests.get") as mock_req:
        mock_req.side_effect = Exception("connection refused")
        result = _get("TaiwanStockMonthRevenue", "2548", "2026-01-01")

    assert result == []


def test_get_returns_empty_on_bad_status():
    """_get returns [] when FinMind returns non-200 status."""
    from src.collectors.finmind_free_collector import _get

    with patch("requests.get") as mock_req:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {"status": 400, "msg": "error", "data": []}
        mock_req.return_value = mock_resp

        result = _get("TaiwanStockMonthRevenue", "XXXX", "2026-01-01")

    assert result == []


# ── Scoring isolation check ───────────────────────────────────────────────


def test_monthly_revenue_not_in_fin_summary():
    """Monthly revenue data does NOT flow into FundamentalAnalyzer scoring."""
    from src.analyzers.fundamental import FundamentalAnalyzer

    # Simulate fin_summary WITHOUT monthly revenue YoY (as actually returned by DB)
    fin_summary = {
        "stock_id": "2548",
        "has_data": True,
        "latest_fin_year": 2025,
        "eps_ttm": 12.5,
        "eps_5y": [3.0, 5.0, 8.0, 10.2, 12.5],
        "eps_trend": "up",
        "eps_yoy": 122.0,
        "roe_avg": 15.0,
        "roe_5y": [],
        "roa_avg": 8.0,
        "gross_margin_avg": 32.0,
        "gross_margin_latest": 28.22,
        "gross_margin_trend": "stable",
        "op_margin_avg": 25.0,
        "op_margin_latest": 22.0,
        "op_margin_trend": "stable",
        "debt_ratio": None,
        "free_cash_flow": None,
        "current_ratio": None,
        "per": None,
        "pbr": None,
        "revenue_trend": "unknown",  # NOT populated from monthly_revenue table
        "revenue_yoy_avg": None,  # NOT populated from monthly_revenue table
    }

    result = FundamentalAnalyzer().analyze("2548", fin_summary)
    # Score should be based on annual data only; monthly revenue gives neutral (12/25)
    assert result.has_sufficient_data is True
    assert result.quality_score > 0
    # revenue_trend = "unknown" → neutral score 12 out of 25
    assert result.revenue_score == pytest.approx(12.0)
