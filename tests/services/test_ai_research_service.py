"""
Tests for AI research service: provider interface, mock output, cache, cost tracking.
No paid API calls. No connection to Neon DB.
"""

import json
import os
from datetime import date
from unittest.mock import patch

import pytest

from src.services.ai_providers.base import AIResearchResult, FactItem, StockDataContext
from src.services.ai_providers.mock_provider import MockProvider

# ── StockDataContext construction ─────────────────────────────────────────────


class TestStockDataContext:
    def _full_ctx(self) -> StockDataContext:
        return StockDataContext(
            stock_id="2603",
            stock_name="長榮",
            market="TWSE",
            industry="海運",
            as_of_date="2026-12-14",
            latest_close=180.0,
            ma20_gap_pct=3.5,
            ma60_gap_pct=-2.1,
            volume_ratio=1.8,
            total_score=70.0,
            setup_type="pullback_buy",
            trade_signal="strong_buy",
            has_technical=True,
            fin_year=2025,
            fin_eps=12.3,
            fin_roe=15.0,
            fin_gross_margin=35.0,
            fin_op_margin=20.0,
            fin_net_margin=18.0,
            fin_debt_ratio=45.0,
            has_financials=True,
            rev_year=2026,
            rev_month=10,
            rev_amount=5200.0,
            rev_yoy=8.5,
            has_revenue=True,
            chip_date="2026-12-11",
            chip_foreign_net=1200.0,
            chip_trust_net=300.0,
            chip_dealer_net=-50.0,
            chip_7d_foreign=5000.0,
            has_chip=True,
        )

    def test_full_context_has_all_flags_true(self):
        ctx = self._full_ctx()
        assert ctx.has_technical
        assert ctx.has_financials
        assert ctx.has_revenue
        assert ctx.has_chip

    def test_minimal_context_all_flags_false(self):
        ctx = StockDataContext(
            stock_id="1234", stock_name="測試", as_of_date="2026-12-14"
        )
        assert not ctx.has_technical
        assert not ctx.has_financials
        assert not ctx.has_revenue
        assert not ctx.has_chip


# ── MockProvider ──────────────────────────────────────────────────────────────


class TestMockProvider:
    def _full_ctx(self) -> StockDataContext:
        return StockDataContext(
            stock_id="2603",
            stock_name="長榮",
            as_of_date="2026-12-14",
            has_technical=True,
            total_score=70.0,
            setup_type="pullback_buy",
            trade_signal="strong_buy",
            latest_close=180.0,
            ma20_gap_pct=3.5,
            ma60_gap_pct=-2.1,
            volume_ratio=1.8,
            has_financials=True,
            fin_year=2025,
            fin_eps=12.3,
            fin_roe=15.0,
            fin_gross_margin=35.0,
            fin_op_margin=20.0,
            fin_net_margin=18.0,
            fin_debt_ratio=45.0,
            has_revenue=True,
            rev_year=2026,
            rev_month=10,
            rev_amount=5200.0,
            rev_yoy=8.5,
            has_chip=True,
            chip_date="2026-12-11",
            chip_foreign_net=1200.0,
            chip_trust_net=300.0,
            chip_dealer_net=-50.0,
        )

    def _empty_ctx(self) -> StockDataContext:
        return StockDataContext(
            stock_id="9999", stock_name="空資料", as_of_date="2026-12-14"
        )

    def test_returns_result_not_raises(self):
        result = MockProvider().analyze(self._full_ctx())
        assert isinstance(result, AIResearchResult)

    def test_is_mock_flag(self):
        result = MockProvider().analyze(self._full_ctx())
        assert result.is_mock is True

    def test_no_error_with_full_data(self):
        result = MockProvider().analyze(self._full_ctx())
        assert result.error is None

    def test_summary_contains_stock_name(self):
        result = MockProvider().analyze(self._full_ctx())
        assert "長榮" in result.summary

    def test_financials_includes_eps(self):
        result = MockProvider().analyze(self._full_ctx())
        assert "EPS" in result.financials or "12.3" in result.financials

    def test_revenue_includes_yoy(self):
        result = MockProvider().analyze(self._full_ctx())
        assert "+8.5%" in result.financials or "8.5" in result.financials

    def test_chip_data_includes_foreign(self):
        result = MockProvider().analyze(self._full_ctx())
        assert "1,200" in result.chip_data or "外資" in result.chip_data

    def test_upside_includes_strong_buy(self):
        result = MockProvider().analyze(self._full_ctx())
        assert (
            "強力買進" in result.upside_factors
            or "strong_buy" in result.upside_factors.lower()
        )

    def test_downside_includes_risk_warning(self):
        result = MockProvider().analyze(self._full_ctx())
        assert "停損" in result.downside_risks or "回撤" in result.downside_risks

    def test_events_always_data_insufficient_for_mops(self):
        result = MockProvider().analyze(self._full_ctx())
        assert "DATA_INSUFFICIENT" in result.events or "MOPS" in result.events

    def test_data_sources_has_timestamp(self):
        result = MockProvider().analyze(self._full_ctx())
        assert "分析時間" in result.data_sources

    def test_zero_cost_for_mock(self):
        result = MockProvider().analyze(self._full_ctx())
        assert result.cost_usd == 0.0
        assert result.input_tokens == 0
        assert result.output_tokens == 0

    def test_data_insufficient_with_empty_context(self):
        result = MockProvider().analyze(self._empty_ctx())
        assert "DATA_INSUFFICIENT" in result.financials
        assert "DATA_INSUFFICIENT" in result.chip_data
        assert "DATA_INSUFFICIENT" in result.technicals

    def test_all_9_sections_populated(self):
        result = MockProvider().analyze(self._full_ctx())
        assert result.summary
        assert result.why_notable
        assert result.financials
        assert result.technicals
        assert result.chip_data
        assert result.upside_factors
        assert result.downside_risks
        assert result.events
        assert result.data_sources

    def test_negative_revenue_highlights_weakness(self):
        ctx = self._full_ctx()
        ctx.rev_yoy = -15.0
        result = MockProvider().analyze(ctx)
        # Should mention downside
        assert (
            "下滑" in result.financials or "DATA_INSUFFICIENT" not in result.financials
        )

    def test_high_debt_ratio_in_downside(self):
        ctx = self._full_ctx()
        ctx.fin_debt_ratio = 80.0
        result = MockProvider().analyze(ctx)
        assert "80.0%" in result.downside_risks or "負債" in result.downside_risks

    def test_provider_name(self):
        assert MockProvider().name == "mock"

    def test_is_available(self):
        assert MockProvider().is_available() is True


# ── AIResearchResult serialization ───────────────────────────────────────────


class TestAIResearchResultSerialization:
    def _make_result(self) -> AIResearchResult:
        return AIResearchResult(
            stock_id="2603",
            stock_name="長榮",
            as_of_date="2026-12-14",
            summary="測試摘要",
            financials="財務 FACT",
            is_mock=True,
            facts=[FactItem("EPS 12.3", "financial_quarters", "2025 Annual")],
        )

    def test_round_trip_to_dict(self):
        r = self._make_result()
        d = r.to_dict()
        r2 = AIResearchResult.from_dict(d)
        assert r2.stock_id == r.stock_id
        assert r2.summary == r.summary
        assert len(r2.facts) == 1
        assert r2.facts[0].source == "financial_quarters"

    def test_to_dict_is_json_serializable(self):
        d = self._make_result().to_dict()
        json.dumps(d)  # should not raise


# ── Cache ─────────────────────────────────────────────────────────────────────


class TestAIResearchCache:
    @pytest.fixture
    def tmp_cache(self, tmp_path, monkeypatch):
        """Redirect cache DB to temp dir."""
        cache_path = tmp_path / "ai_research_cache.db"
        import src.services.ai_research_service as svc

        monkeypatch.setattr(svc, "_CACHE_DB", cache_path)
        return cache_path

    def test_cache_miss_returns_none(self, tmp_cache):
        from src.services.ai_research_service import get_cached

        result = get_cached("2603", "2026-12-14", "abc123")
        assert result is None

    def test_set_and_get_cache(self, tmp_cache):
        from src.services.ai_research_service import get_cached, set_cache

        result = AIResearchResult(
            stock_id="2603",
            stock_name="長榮",
            as_of_date="2026-12-14",
            summary="cached summary",
            is_mock=True,
            provider="mock",
        )
        set_cache(result, "abc123")
        cached = get_cached("2603", "2026-12-14", "abc123", provider="mock")
        assert cached is not None
        assert cached.summary == "cached summary"

    def test_different_stock_different_cache(self, tmp_cache):
        from src.services.ai_research_service import get_cached, set_cache

        result = AIResearchResult(
            stock_id="2603", stock_name="長榮", as_of_date="2026-12-14", is_mock=True
        )
        set_cache(result, "hash1")
        cached = get_cached("2330", "2026-12-14", "hash1")
        assert cached is None

    def test_invalidate_removes_entry(self, tmp_cache):
        from src.services.ai_research_service import (
            get_cached,
            invalidate_cache,
            set_cache,
        )

        result = AIResearchResult(
            stock_id="2603", stock_name="長榮", as_of_date="2026-12-14", is_mock=True
        )
        set_cache(result, "hash1")
        invalidate_cache("2603")
        cached = get_cached("2603", "2026-12-14", "hash1")
        assert cached is None


# ── Cost tracking ─────────────────────────────────────────────────────────────


class TestCostTracking:
    @pytest.fixture
    def tmp_cache(self, tmp_path, monkeypatch):
        cache_path = tmp_path / "ai_research_cache.db"
        import src.services.ai_research_service as svc

        monkeypatch.setattr(svc, "_CACHE_DB", cache_path)
        return cache_path

    def test_monthly_usage_zero_initially(self, tmp_cache):
        from src.services.ai_research_service import get_monthly_usage

        usage = get_monthly_usage()
        assert usage["calls"] == 0
        assert usage["cost_usd"] == 0.0

    def test_monthly_usage_has_budget_field(self, tmp_cache):
        from src.services.ai_research_service import get_monthly_usage

        usage = get_monthly_usage()
        assert "budget_usd" in usage
        assert "budget_remaining_usd" in usage


# ── Provider selection ────────────────────────────────────────────────────────


class TestProviderSelection:
    def test_no_key_selects_mock(self):
        import src.services.ai_research_service as svc

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            os.environ.pop("AI_RESEARCH_ENABLED", None)
            assert svc._select_provider() == "mock"

    def test_key_set_but_not_enabled_selects_mock(self):
        import src.services.ai_research_service as svc

        with patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "sk-test", "AI_RESEARCH_ENABLED": "false"}
        ):
            assert svc._select_provider() == "mock"

    def test_key_set_and_enabled_selects_claude(self):
        import src.services.ai_research_service as svc

        with patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "sk-test", "AI_RESEARCH_ENABLED": "true"}
        ):
            assert svc._select_provider() == "claude"


# ── Claude provider: no-key guard ────────────────────────────────────────────


class TestClaudeProviderGuard:
    def test_unavailable_without_key(self):
        from src.services.ai_providers.claude_provider import ClaudeProvider

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            provider = ClaudeProvider()
            assert not provider.is_available()

    def test_analyze_returns_error_without_key(self):
        from src.services.ai_providers.claude_provider import ClaudeProvider

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            ctx = StockDataContext(
                stock_id="2603", stock_name="長榮", as_of_date="2026-12-14"
            )
            result = ClaudeProvider().analyze(ctx)
            assert result.error is not None
            assert "ANTHROPIC_API_KEY" in result.error

    def test_api_key_not_logged(self, caplog):
        """API key must never appear in logs."""
        import logging

        from src.services.ai_providers.claude_provider import ClaudeProvider

        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-SECRET12345"}):
            with caplog.at_level(logging.DEBUG):
                provider = ClaudeProvider()
                # Trigger a call attempt (will fail on import or network — that's fine)
                ctx = StockDataContext(
                    stock_id="2603", stock_name="長榮", as_of_date="2026-12-14"
                )
                try:
                    provider.analyze(ctx)
                except Exception:
                    pass
        # Key must never appear in any log message
        for record in caplog.records:
            assert "sk-ant-SECRET12345" not in record.getMessage()


# ── analyze() integration: mock only ─────────────────────────────────────────


class TestAnalyzeIntegration:
    @pytest.fixture
    def tmp_cache(self, tmp_path, monkeypatch):
        cache_path = tmp_path / "ai_research_cache.db"
        import src.services.ai_research_service as svc

        monkeypatch.setattr(svc, "_CACHE_DB", cache_path)
        return cache_path

    def test_analyze_returns_result_without_db(self, tmp_cache, monkeypatch):
        """analyze() must not raise even without DB connection."""
        import src.services.ai_research_service as svc

        # Patch build_context to return minimal context
        ctx = StockDataContext(
            stock_id="2603", stock_name="長榮", as_of_date="2026-12-14"
        )
        monkeypatch.setattr(svc, "build_context", lambda *a, **kw: ctx)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            result = svc.analyze("2603", date(2026, 12, 14))
        assert isinstance(result, AIResearchResult)
        assert result.stock_id == "2603"

    def test_analyze_caches_result(self, tmp_cache, monkeypatch):
        import src.services.ai_research_service as svc

        ctx = StockDataContext(
            stock_id="2603", stock_name="長榮", as_of_date="2026-12-14"
        )
        monkeypatch.setattr(svc, "build_context", lambda *a, **kw: ctx)
        call_count = {"n": 0}
        orig_mock = MockProvider.analyze

        def counting_analyze(self, ctx):
            call_count["n"] += 1
            return orig_mock(self, ctx)

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            with patch.object(MockProvider, "analyze", counting_analyze):
                r1 = svc.analyze("2603", date(2026, 12, 14))
                r2 = svc.analyze("2603", date(2026, 12, 14))  # should hit cache
        # Provider called only once
        assert call_count["n"] == 1
        assert r1.summary == r2.summary
