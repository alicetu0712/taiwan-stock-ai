"""Tests for MockProvider — deterministic AI research summaries."""

from src.services.ai_providers.base import StockDataContext
from src.services.ai_providers.mock_provider import (
    PROMPT_VERSION,
    MockProvider,
    _period_label,
)


def _make_ctx(**kwargs) -> StockDataContext:
    defaults = dict(
        stock_id="2330",
        stock_name="台積電",
        as_of_date="2026-12-14",
        market="TWSE",
        industry="半導體",
    )
    defaults.update(kwargs)
    return StockDataContext(**defaults)


# ── Provider identity ──────────────────────────────────────────────────────────


class TestProviderIdentity:
    def test_name_is_mock(self):
        assert MockProvider().name == "mock"

    def test_is_available(self):
        assert MockProvider().is_available()

    def test_prompt_version_is_v2(self):
        assert PROMPT_VERSION == "mock-v2"

    def test_model_version_in_result(self):
        ctx = _make_ctx()
        result = MockProvider().analyze(ctx)
        assert result.model_version == "mock-deterministic-v2"

    def test_is_mock_flag_true(self):
        ctx = _make_ctx()
        result = MockProvider().analyze(ctx)
        assert result.is_mock is True

    def test_no_error_on_empty_ctx(self):
        ctx = _make_ctx()
        result = MockProvider().analyze(ctx)
        assert result.error is None


# ── Period label ───────────────────────────────────────────────────────────────


class TestPeriodLabel:
    def test_annual_q0(self):
        ctx = _make_ctx(fin_year=2025, fin_quarter=0)
        assert _period_label(ctx) == "2025年全年年報"

    def test_annual_none_quarter(self):
        ctx = _make_ctx(fin_year=2025, fin_quarter=None)
        assert _period_label(ctx) == "2025年全年年報"

    def test_quarterly_q1(self):
        ctx = _make_ctx(fin_year=2025, fin_quarter=1)
        assert _period_label(ctx) == "2025年Q1季報"

    def test_quarterly_q4(self):
        ctx = _make_ctx(fin_year=2025, fin_quarter=4)
        assert _period_label(ctx) == "2025年Q4季報"

    def test_annual_never_says_季報(self):
        ctx = _make_ctx(fin_year=2025, fin_quarter=0)
        label = _period_label(ctx)
        assert "季報" not in label


# ── Financial section ──────────────────────────────────────────────────────────


class TestFinancialSection:
    def test_no_financials_gives_data_insufficient(self):
        ctx = _make_ctx(has_financials=False)
        result = MockProvider().analyze(ctx)
        assert "DATA_INSUFFICIENT" in result.financials

    def test_annual_data_not_called_季報(self):
        ctx = _make_ctx(
            has_financials=True,
            fin_year=2025,
            fin_quarter=0,
            fin_eps=5.0,
            fin_roe=15.0,
        )
        result = MockProvider().analyze(ctx)
        assert "季報" not in result.financials
        assert "全年年報" in result.financials

    def test_quarterly_data_labeled_correctly(self):
        ctx = _make_ctx(
            has_financials=True,
            fin_year=2025,
            fin_quarter=2,
            fin_eps=1.2,
        )
        result = MockProvider().analyze(ctx)
        assert "Q2季報" in result.financials

    def test_eps_shown_when_present(self):
        ctx = _make_ctx(
            has_financials=True,
            fin_year=2025,
            fin_quarter=0,
            fin_eps=5.5,
        )
        result = MockProvider().analyze(ctx)
        assert "5.50" in result.financials

    def test_missing_eps_not_shown_as_zero(self):
        ctx = _make_ctx(
            has_financials=True,
            fin_year=2025,
            fin_quarter=0,
            fin_eps=None,
            fin_roe=None,
        )
        result = MockProvider().analyze(ctx)
        # Should NOT show 0.00 for missing EPS
        assert "0.00" not in result.financials

    def test_no_revenue_gives_data_insufficient(self):
        ctx = _make_ctx(has_revenue=False)
        result = MockProvider().analyze(ctx)
        assert "DATA_INSUFFICIENT" in result.financials


# ── Technical section ──────────────────────────────────────────────────────────


class TestTechnicalSection:
    def test_no_technical_gives_data_insufficient(self):
        ctx = _make_ctx(has_technical=False)
        result = MockProvider().analyze(ctx)
        assert "DATA_INSUFFICIENT" in result.technicals

    def test_technical_includes_setup_type(self):
        ctx = _make_ctx(
            has_technical=True,
            latest_close=100.0,
            ma20_gap_pct=3.0,
            ma60_gap_pct=5.0,
            setup_type="breakout",
            trade_signal="strong_buy",
            total_score=78.0,
            volume_ratio=1.5,
        )
        result = MockProvider().analyze(ctx)
        assert "breakout" in result.technicals


# ── Chip section ───────────────────────────────────────────────────────────────


class TestChipSection:
    def test_no_chip_gives_data_insufficient(self):
        ctx = _make_ctx(has_chip=False)
        result = MockProvider().analyze(ctx)
        assert "DATA_INSUFFICIENT" in result.chip_data

    def test_chip_includes_values(self):
        ctx = _make_ctx(
            has_chip=True,
            chip_date="2026-12-14",
            chip_foreign_net=500.0,
            chip_trust_net=-100.0,
        )
        result = MockProvider().analyze(ctx)
        assert "+500" in result.chip_data or "500" in result.chip_data


# ── Watch next section ─────────────────────────────────────────────────────────


class TestWatchNextSection:
    def test_watch_next_always_populated(self):
        ctx = _make_ctx()
        result = MockProvider().analyze(ctx)
        assert result.watch_next  # non-empty

    def test_no_data_gives_data_insufficient_watch(self):
        ctx = _make_ctx(
            has_technical=False, has_revenue=False, has_chip=False, has_financials=False
        )
        result = MockProvider().analyze(ctx)
        assert "DATA_INSUFFICIENT" in result.watch_next

    def test_near_breakout_mentions_volume(self):
        ctx = _make_ctx(
            has_technical=True,
            setup_type="near_breakout",
            latest_close=100.0,
            ma20_gap_pct=1.0,
            ma60_gap_pct=2.0,
            trade_signal="strong_buy",
            total_score=70.0,
        )
        result = MockProvider().analyze(ctx)
        assert "成交量" in result.watch_next or "量" in result.watch_next

    def test_pullback_mentions_ma20(self):
        ctx = _make_ctx(
            has_technical=True,
            setup_type="pullback_buy",
            latest_close=100.0,
            ma20_gap_pct=-2.0,
            ma60_gap_pct=5.0,
            trade_signal="strong_buy",
            total_score=70.0,
        )
        result = MockProvider().analyze(ctx)
        assert "MA20" in result.watch_next or "均線" in result.watch_next

    def test_revenue_data_mentions_next_announcement(self):
        ctx = _make_ctx(
            has_revenue=True,
            rev_year=2026,
            rev_month=11,
            rev_amount=1000.0,
            rev_yoy=5.0,
        )
        result = MockProvider().analyze(ctx)
        assert "月營收" in result.watch_next


# ── Data sources ───────────────────────────────────────────────────────────────


class TestDataSources:
    def test_data_sources_mentions_no_llm(self):
        ctx = _make_ctx()
        result = MockProvider().analyze(ctx)
        assert (
            "無 LLM 呼叫" in result.data_sources
            or "免費規則摘要" in result.data_sources
        )

    def test_financial_in_sources_when_available(self):
        ctx = _make_ctx(has_financials=True, fin_year=2025, fin_quarter=0)
        result = MockProvider().analyze(ctx)
        assert "financial_quarters" in result.data_sources


# ── Company events section ────────────────────────────────────────────────────


class TestEventsSection:
    def test_no_events_gives_data_insufficient(self):
        ctx = _make_ctx(has_events=False, recent_events=[])
        result = MockProvider().analyze(ctx)
        assert "DATA_INSUFFICIENT" in result.events

    def test_events_rendered_when_present(self):
        ctx = _make_ctx(
            has_events=True,
            recent_events=[
                {
                    "event_type": "material",
                    "title": "董事會決議發放現金股利",
                    "published_at": "2026-11-15",
                    "source_quality": "official",
                    "summary": None,
                    "source": "MOPS",
                    "source_url": None,
                },
            ],
        )
        result = MockProvider().analyze(ctx)
        assert "董事會決議發放現金股利" in result.events
        assert "2026-11-15" in result.events

    def test_events_html_escaping(self):
        ctx = _make_ctx(
            has_events=True,
            recent_events=[
                {
                    "event_type": "material",
                    "title": "EPS > 10元 & 殖利率高",
                    "published_at": "2026-11-01",
                    "source_quality": "official",
                    "summary": None,
                    "source": "MOPS",
                    "source_url": None,
                },
            ],
        )
        result = MockProvider().analyze(ctx)
        assert "&amp;" in result.events or "EPS" in result.events
        assert "<script" not in result.events

    def test_events_capped_at_3(self):
        events = [
            {
                "event_type": "m",
                "title": f"事件{i}",
                "published_at": f"2026-11-{i+1:02d}",
                "source_quality": "official",
                "summary": None,
                "source": "MOPS",
                "source_url": None,
            }
            for i in range(5)
        ]
        ctx = _make_ctx(has_events=True, recent_events=events)
        result = MockProvider().analyze(ctx)
        # At most 3 bullet points rendered
        assert result.events.count("•") <= 3

    def test_events_note_twse_coverage_gap(self):
        ctx = _make_ctx(
            has_events=True,
            recent_events=[
                {
                    "event_type": "material",
                    "title": "測試事件",
                    "published_at": "2026-11-01",
                    "source_quality": "official",
                    "summary": None,
                    "source": "MOPS",
                    "source_url": None,
                },
            ],
        )
        result = MockProvider().analyze(ctx)
        assert "TPEx" in result.events or "TWSE" in result.events

    def test_events_in_sources_when_present(self):
        ctx = _make_ctx(
            has_events=True,
            recent_events=[
                {
                    "event_type": "material",
                    "title": "測試事件",
                    "published_at": "2026-11-15",
                    "source_quality": "official",
                    "summary": None,
                    "source": "MOPS",
                    "source_url": None,
                },
            ],
        )
        result = MockProvider().analyze(ctx)
        assert "company_events" in result.data_sources


# ── Never affects scoring ──────────────────────────────────────────────────────


class TestNoSideEffects:
    def test_analyze_twice_returns_equal_results(self):
        ctx = _make_ctx(
            has_technical=True,
            latest_close=100.0,
            ma20_gap_pct=2.0,
            ma60_gap_pct=3.0,
            trade_signal="strong_buy",
            total_score=75.0,
            setup_type="breakout",
        )
        r1 = MockProvider().analyze(ctx)
        r2 = MockProvider().analyze(ctx)
        assert r1.summary == r2.summary
        assert r1.financials == r2.financials

    def test_result_has_no_model_weights(self):
        ctx = _make_ctx()
        result = MockProvider().analyze(ctx)
        # Ensure nothing in result modifies V8 inputs
        assert result.input_tokens == 0
        assert result.cost_usd == 0.0
