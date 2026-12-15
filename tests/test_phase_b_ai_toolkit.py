"""
Phase B AI-Toolkit tests:
  B1 — StockDataContext / AIResearchResult schema (margin + rev_history)
  B2 — MockProvider margin_risk generation
  B3 — MockProvider downside_risks / watch_next margin integration
  B4 — MockProvider rev_history field accepted (no crash)
  B5 — ai_research_card.py margin_risk display logic
  B6 — ai_research_service.build_context() issues margin + rev_history queries
"""

from __future__ import annotations

from dataclasses import fields
from unittest.mock import MagicMock, patch

import pytest  # noqa: F401 — used by fixture

from src.services.ai_providers.base import AIResearchResult, StockDataContext
from src.services.ai_providers.mock_provider import MockProvider

# ─── Fixtures ──────────────────────────────────────────────────────────────


def _base_ctx(**kwargs) -> StockDataContext:
    defaults = dict(
        stock_id="2330",
        stock_name="台積電",
        as_of_date="2026-12-15",
        has_technical=True,
        latest_close=950.0,
        ma20_gap_pct=2.5,
        ma60_gap_pct=5.0,
        volume_ratio=1.3,
        total_score=72.0,
        setup_type="pullback_buy",
        trade_signal="buy",
        has_financials=True,
        fin_year=2025,
        fin_quarter=0,
        fin_eps=42.5,
        fin_roe=25.0,
        fin_gross_margin=55.0,
        fin_op_margin=42.0,
        fin_net_margin=38.0,
        fin_debt_ratio=28.0,
        has_revenue=True,
        rev_year=2026,
        rev_month=11,
        rev_amount=250_000.0,
        rev_yoy=12.5,
        has_chip=True,
        chip_date="2026-12-13",
        chip_foreign_net=1500.0,
        chip_trust_net=200.0,
        chip_dealer_net=-50.0,
        chip_7d_foreign=5000.0,
    )
    defaults.update(kwargs)
    return StockDataContext(**defaults)


# ─── B1: Schema ────────────────────────────────────────────────────────────


class TestB1Schema:
    def test_stock_data_context_margin_fields_exist(self):
        field_names = {f.name for f in fields(StockDataContext)}
        for name in [
            "margin_date",
            "margin_balance",
            "margin_buy",
            "margin_sell",
            "margin_balance_prev",
            "short_balance",
            "short_ratio",
            "has_margin",
        ]:
            assert name in field_names, f"Missing field: {name}"

    def test_stock_data_context_rev_history_exists(self):
        field_names = {f.name for f in fields(StockDataContext)}
        assert "rev_history" in field_names

    def test_rev_history_default_is_list(self):
        ctx = StockDataContext(stock_id="X", stock_name="X")
        assert ctx.rev_history == []
        assert ctx.has_margin is False

    def test_ai_research_result_margin_risk_exists(self):
        field_names = {f.name for f in fields(AIResearchResult)}
        assert "margin_risk" in field_names

    def test_ai_research_result_margin_risk_default_empty(self):
        r = AIResearchResult(stock_id="X", stock_name="X", as_of_date="2026-12-15")
        assert r.margin_risk == ""

    def test_to_dict_includes_margin_risk(self):
        r = AIResearchResult(
            stock_id="X", stock_name="X", as_of_date="2026-12-15", margin_risk="test"
        )
        d = r.to_dict()
        assert d["margin_risk"] == "test"

    def test_from_dict_roundtrip_margin_risk(self):
        r = AIResearchResult(
            stock_id="X", stock_name="X", as_of_date="2026-12-15", margin_risk="test"
        )
        r2 = AIResearchResult.from_dict(r.to_dict())
        assert r2.margin_risk == "test"


# ─── B2: MockProvider margin_risk generation ───────────────────────────────


class TestB2MarginRisk:
    def test_no_margin_data_returns_data_insufficient(self):
        ctx = _base_ctx(has_margin=False)
        result = MockProvider().analyze(ctx)
        assert result.margin_risk.startswith("DATA_INSUFFICIENT")

    def test_margin_data_present_returns_non_empty(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_balance=200.0,
            short_ratio=4.0,
        )
        result = MockProvider().analyze(ctx)
        assert "融資" in result.margin_risk
        assert result.margin_risk != ""

    def test_margin_risk_includes_date(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_balance=200.0,
            short_ratio=4.0,
        )
        result = MockProvider().analyze(ctx)
        assert "2026-12-13" in result.margin_risk

    def test_margin_risk_includes_balance(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_balance=None,
            short_ratio=None,
        )
        result = MockProvider().analyze(ctx)
        assert "5,000" in result.margin_risk

    def test_high_short_ratio_triggers_warning(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_balance=1500.0,
            short_ratio=30.0,
        )
        result = MockProvider().analyze(ctx)
        assert "30.0%" in result.margin_risk
        assert "25%" in result.margin_risk or "偏高" in result.margin_risk

    def test_normal_short_ratio_no_warning(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_balance=500.0,
            short_ratio=10.0,
        )
        result = MockProvider().analyze(ctx)
        assert "偏高" not in result.margin_risk or "10.0%" in result.margin_risk
        # Must not trigger the high warning
        assert "券資比偏高" not in result.margin_risk

    def test_margin_source_in_data_sources(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_balance=200.0,
            short_ratio=4.0,
        )
        result = MockProvider().analyze(ctx)
        assert "margin_trading" in result.data_sources

    def test_no_margin_source_absent_from_data_sources(self):
        ctx = _base_ctx(has_margin=False)
        result = MockProvider().analyze(ctx)
        assert "margin_trading" not in result.data_sources

    def test_margin_change_pct_shown_when_prev_available(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5500.0,
            margin_balance_prev=5000.0,
            short_balance=200.0,
            short_ratio=3.6,
        )
        result = MockProvider().analyze(ctx)
        # 5500/5000 - 1 = +10%
        assert "10.0%" in result.margin_risk or "+10" in result.margin_risk


# ─── B3: downside_risks / watch_next margin integration ────────────────────


class TestB3MarginIntegration:
    def test_high_short_ratio_appears_in_downside_risks(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_balance=1500.0,
            short_ratio=30.0,
        )
        result = MockProvider().analyze(ctx)
        assert "融券" in result.downside_risks or "券資比" in result.downside_risks

    def test_low_short_ratio_not_in_downside_risks(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_balance=200.0,
            short_ratio=4.0,
        )
        result = MockProvider().analyze(ctx)
        # low ratio should not trigger the downside warning
        assert "30" not in result.downside_risks

    def test_rising_margin_balance_in_watch_next(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5500.0,
            margin_balance_prev=5000.0,
            short_balance=200.0,
            short_ratio=3.6,
        )
        result = MockProvider().analyze(ctx)
        assert "融資" in result.watch_next

    def test_falling_margin_balance_in_watch_next(self):
        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=4500.0,
            margin_balance_prev=5000.0,
            short_balance=200.0,
            short_ratio=4.4,
        )
        result = MockProvider().analyze(ctx)
        assert "融資" in result.watch_next


# ─── B4: rev_history accepted without crash ────────────────────────────────


class TestB4RevHistory:
    def test_rev_history_in_context_no_crash(self):
        ctx = _base_ctx(
            rev_history=[
                {"year": 2026, "month": 11, "revenue_mn": 250_000.0, "yoy": 12.5},
                {"year": 2026, "month": 10, "revenue_mn": 240_000.0, "yoy": 10.0},
                {"year": 2026, "month": 9, "revenue_mn": 230_000.0, "yoy": 8.0},
            ]
        )
        result = MockProvider().analyze(ctx)
        assert result.error is None
        assert result.stock_id == "2330"

    def test_empty_rev_history_no_crash(self):
        ctx = _base_ctx(rev_history=[])
        result = MockProvider().analyze(ctx)
        assert result.error is None

    def test_result_is_mock(self):
        ctx = _base_ctx()
        result = MockProvider().analyze(ctx)
        assert result.is_mock is True
        assert result.provider == "mock"


# ─── B5: ai_research_card margin_risk display ──────────────────────────────


class TestB5CardDisplay:
    """
    Unit tests for the margin_risk display logic in ai_research_card.
    Tests the _section_html helper and the conditional that guards it,
    without invoking full Streamlit rendering (which requires session_state).
    """

    def _build_sections_html(self, result: AIResearchResult) -> str:
        """Replicate the sections_html building logic from the card."""
        from dashboard._ai_components.ai_research_card import _section_html

        sections_html = ""
        if result.error:
            sections_html += _section_html("❌ 錯誤", result.error, "#c62828")
        else:
            sections_html += _section_html("💡 白話摘要", result.summary, "#1565c0")
            sections_html += _section_html("🔍 值得關注", result.why_notable, "#2e7d32")
            sections_html += _section_html("📊 公司營運", result.financials)
            tech_chip = result.technicals
            if result.chip_data and not result.chip_data.startswith(
                "DATA_INSUFFICIENT"
            ):
                tech_chip += " " + result.chip_data
            sections_html += _section_html("📈 技術面及籌碼", tech_chip)
            # This is the logic we added in Phase B:
            if result.margin_risk and not result.margin_risk.startswith(
                "DATA_INSUFFICIENT"
            ):
                sections_html += _section_html(
                    "💳 融資融券", result.margin_risk, "#e65100"
                )
            sections_html += _section_html(
                "⬆️ 上漲因素", result.upside_factors, "#2e7d32"
            )
            sections_html += _section_html(
                "⬇️ 下跌風險", result.downside_risks, "#c62828"
            )
            sections_html += _section_html("📢 重大事件", result.events)
            if result.watch_next:
                sections_html += _section_html(
                    "👁️ 接下來觀察", result.watch_next, "#6a1b9a"
                )
        return sections_html

    def test_margin_risk_shown_when_data_present(self):
        result = AIResearchResult(
            stock_id="2330",
            stock_name="台積電",
            as_of_date="2026-12-15",
            summary="test",
            why_notable="test",
            financials="test",
            technicals="tech",
            chip_data="chip",
            margin_risk="2026-12-13：融資餘額 5,000張，融券餘額 200張，券資比 4.0%。",
            upside_factors="up",
            downside_risks="down",
            events="DATA_INSUFFICIENT",
            watch_next="watch",
            data_sources="sources",
            provider="mock",
        )
        html = self._build_sections_html(result)
        assert "融資融券" in html
        assert "5,000張" in html

    def test_margin_risk_hidden_when_data_insufficient(self):
        result = AIResearchResult(
            stock_id="2330",
            stock_name="台積電",
            as_of_date="2026-12-15",
            summary="test",
            why_notable="test",
            financials="test",
            technicals="tech",
            chip_data="chip",
            margin_risk="DATA_INSUFFICIENT：無融資融券資料（本股可能不可信用交易）。",
            upside_factors="up",
            downside_risks="down",
            events="DATA_INSUFFICIENT",
            watch_next="watch",
            data_sources="sources",
            provider="mock",
        )
        html = self._build_sections_html(result)
        assert "融資融券" not in html

    def test_margin_risk_hidden_when_empty(self):
        result = AIResearchResult(
            stock_id="2330",
            stock_name="台積電",
            as_of_date="2026-12-15",
            summary="test",
            why_notable="test",
            financials="test",
            technicals="tech",
            chip_data="chip",
            margin_risk="",
            upside_factors="up",
            downside_risks="down",
            events="DATA_INSUFFICIENT",
            watch_next="watch",
            data_sources="sources",
            provider="mock",
        )
        html = self._build_sections_html(result)
        assert "融資融券" not in html

    def test_other_sections_still_render_with_margin(self):
        result = AIResearchResult(
            stock_id="2330",
            stock_name="台積電",
            as_of_date="2026-12-15",
            summary="summary_text",
            why_notable="notable_text",
            financials="fin_text",
            technicals="tech_text",
            chip_data="chip_text",
            margin_risk="margin info here",
            upside_factors="up_text",
            downside_risks="down_text",
            events="DATA_INSUFFICIENT",
            watch_next="watch_text",
            data_sources="sources_text",
            provider="mock",
        )
        html = self._build_sections_html(result)
        for fragment in ["summary_text", "notable_text", "up_text", "down_text"]:
            assert fragment in html, f"Missing section content: {fragment}"

    def test_section_html_helper_produces_title(self):
        from dashboard._ai_components.ai_research_card import _section_html

        html = _section_html("💳 融資融券", "some content", "#e65100")
        assert "融資融券" in html
        assert "some content" in html


# ─── B6: ai_research_service build_context queries ─────────────────────────


class TestB6ServiceContext:
    """Verify build_context issues margin + rev_history queries."""

    def _make_mock_session(self, margin_rows=None, rev_hist_rows=None):
        """Return a mock session that returns empty results for all queries."""
        mock_session = MagicMock()
        mock_session.__enter__ = lambda s: mock_session
        mock_session.__exit__ = MagicMock(return_value=False)

        # Different execute calls need different return values
        # We track by SQL text substring
        def execute_side_effect(query, params=None):
            mock_result = MagicMock()
            sql = str(query)
            if "margin_trading" in sql:
                mock_result.fetchall.return_value = margin_rows or []
            elif "monthly_revenue" in sql and params and "LIMIT 3" in sql:
                mock_result.fetchall.return_value = rev_hist_rows or []
            elif "monthly_revenue" in sql:
                mock_result.fetchone.return_value = None
                mock_result.fetchall.return_value = []
            else:
                mock_result.fetchone.return_value = None
                mock_result.fetchall.return_value = []
            return mock_result

        mock_session.execute.side_effect = execute_side_effect
        return mock_session

    def _make_null_session(self):
        mock_session = MagicMock()
        mock_session.__enter__ = lambda s: mock_session
        mock_session.__exit__ = MagicMock(return_value=False)
        mock_session.execute.return_value = MagicMock(
            fetchone=MagicMock(return_value=None),
            fetchall=MagicMock(return_value=[]),
        )
        return mock_session

    def test_build_context_margin_query_executed(self):
        """build_context must call execute with 'margin_trading' in SQL."""
        from src.services.ai_research_service import build_context

        mock_session = self._make_null_session()
        with patch("src.database.get_session", return_value=mock_session):
            build_context("2330", "2026-12-15")

        sql_calls = [str(call[0][0]) for call in mock_session.execute.call_args_list]
        assert any(
            "margin_trading" in s for s in sql_calls
        ), f"margin_trading query not found in: {sql_calls}"

    def test_build_context_rev_history_query_executed(self):
        """build_context must call execute with 'monthly_revenue' + LIMIT 3."""
        from src.services.ai_research_service import build_context

        mock_session = self._make_null_session()
        with patch("src.database.get_session", return_value=mock_session):
            build_context("2330", "2026-12-15")

        sql_calls = [str(call[0][0]) for call in mock_session.execute.call_args_list]
        rev_hist_calls = [s for s in sql_calls if "monthly_revenue" in s and "3" in s]
        assert (
            rev_hist_calls
        ), f"monthly_revenue LIMIT 3 query not found in: {sql_calls}"

    def test_build_context_no_margin_rows_sets_has_margin_false(self):
        """When margin_trading returns empty, ctx.has_margin must be False."""
        from src.services.ai_research_service import build_context

        mock_session = self._make_null_session()
        with patch("src.database.get_session", return_value=mock_session):
            ctx = build_context("2330", "2026-12-15")

        assert ctx.has_margin is False

    def test_build_context_with_margin_rows_sets_has_margin_true(self):
        """When margin_trading returns a row, ctx.has_margin must be True."""
        from src.services.ai_research_service import build_context

        mock_session = MagicMock()
        mock_session.__enter__ = lambda s: mock_session
        mock_session.__exit__ = MagicMock(return_value=False)

        margin_row = ("2026-12-13", 5000.0, 200.0, 180.0, 300.0)

        def execute_side_effect(query, params=None):
            mock_result = MagicMock()
            sql = str(query)
            if "margin_trading" in sql:
                mock_result.fetchall.return_value = [margin_row]
            else:
                mock_result.fetchone.return_value = None
                mock_result.fetchall.return_value = []
            return mock_result

        mock_session.execute.side_effect = execute_side_effect

        with patch("src.database.get_session", return_value=mock_session):
            ctx = build_context("2330", "2026-12-15")

        assert ctx.has_margin is True
        assert ctx.margin_date == "2026-12-13"
        assert ctx.margin_balance == 5000.0

    def test_build_context_no_rev_history_rows_sets_empty_list(self):
        """When monthly_revenue LIMIT 3 returns empty, ctx.rev_history must be []."""
        from src.services.ai_research_service import build_context

        mock_session = self._make_null_session()
        with patch("src.database.get_session", return_value=mock_session):
            ctx = build_context("2330", "2026-12-15")

        assert ctx.rev_history == []
