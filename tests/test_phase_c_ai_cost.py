"""
Phase C AI-COST tests:
  C1 — _context_hash includes Phase B fields (margin + rev_history)
  C2 — DAILY_BUDGET_USD constant and daily cost in get_monthly_usage()
  C3 — _budget_exceeded() returns True when daily limit hit
  C4 — _budget_exceeded() returns True when monthly limit hit
  C5 — analyze() falls back to mock when budget exceeded
  C6 — cache key changes when margin_date changes
  C7 — get_monthly_usage() returns all required keys
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from src.services.ai_providers.base import StockDataContext

# ─── Fixtures ──────────────────────────────────────────────────────────────


def _base_ctx(**kwargs) -> StockDataContext:
    defaults = dict(
        stock_id="2330",
        stock_name="台積電",
        as_of_date="2026-12-15",
        has_technical=True,
        total_score=70.0,
        setup_type="pullback_buy",
        chip_date="2026-12-13",
        chip_foreign_net=1000.0,
    )
    defaults.update(kwargs)
    return StockDataContext(**defaults)


# ─── C1: _context_hash includes Phase B fields ─────────────────────────────


class TestC1ContextHash:
    def test_hash_changes_when_margin_date_changes(self):
        from src.services.ai_research_service import _context_hash

        ctx1 = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_ratio=4.0,
        )
        ctx2 = _base_ctx(
            has_margin=True,
            margin_date="2026-12-14",
            margin_balance=5000.0,
            short_ratio=4.0,
        )
        assert _context_hash(ctx1) != _context_hash(ctx2)

    def test_hash_changes_when_margin_balance_changes(self):
        from src.services.ai_research_service import _context_hash

        ctx1 = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_ratio=4.0,
        )
        ctx2 = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=6000.0,
            short_ratio=4.0,
        )
        assert _context_hash(ctx1) != _context_hash(ctx2)

    def test_hash_changes_when_short_ratio_changes(self):
        from src.services.ai_research_service import _context_hash

        ctx1 = _base_ctx(has_margin=True, margin_date="2026-12-13", short_ratio=4.0)
        ctx2 = _base_ctx(has_margin=True, margin_date="2026-12-13", short_ratio=30.0)
        assert _context_hash(ctx1) != _context_hash(ctx2)

    def test_hash_changes_when_rev_history_added(self):
        from src.services.ai_research_service import _context_hash

        ctx1 = _base_ctx(rev_history=[])
        ctx2 = _base_ctx(
            rev_history=[
                {"year": 2026, "month": 11, "revenue_mn": 250000.0, "yoy": 12.5}
            ]
        )
        assert _context_hash(ctx1) != _context_hash(ctx2)

    def test_hash_stable_when_data_unchanged(self):
        from src.services.ai_research_service import _context_hash

        ctx = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_ratio=4.0,
        )
        assert _context_hash(ctx) == _context_hash(ctx)

    def test_hash_no_margin_vs_margin_different(self):
        from src.services.ai_research_service import _context_hash

        ctx_no = _base_ctx(has_margin=False)
        ctx_yes = _base_ctx(
            has_margin=True, margin_date="2026-12-13", margin_balance=5000.0
        )
        assert _context_hash(ctx_no) != _context_hash(ctx_yes)


# ─── C2: Daily budget constant and get_monthly_usage() keys ────────────────


class TestC2DailyBudget:
    def test_daily_budget_constant_exists(self):
        from src.services.ai_research_service import DAILY_BUDGET_USD

        assert DAILY_BUDGET_USD > 0
        assert isinstance(DAILY_BUDGET_USD, float)

    def test_daily_budget_default_is_2(self):
        # Default should be $2/day (reasonable for research use)
        with patch.dict(os.environ, {}, clear=False):
            # Remove env override if present
            env = {
                k: v
                for k, v in os.environ.items()
                if k != "AI_RESEARCH_DAILY_BUDGET_USD"
            }
            with patch.dict(os.environ, env, clear=True):
                import importlib

                import src.services.ai_research_service as svc

                importlib.reload(svc)
                assert svc.DAILY_BUDGET_USD == 2.0

    def test_get_monthly_usage_returns_daily_keys(self):
        from src.services.ai_research_service import get_monthly_usage

        usage = get_monthly_usage()
        required_keys = {
            "calls",
            "cost_usd",
            "budget_usd",
            "budget_remaining_usd",
            "daily_cost_usd",
            "daily_budget_usd",
            "daily_remaining_usd",
        }
        for key in required_keys:
            assert key in usage, f"Missing key: {key}"

    def test_daily_remaining_calculated_correctly(self):
        from src.services.ai_research_service import get_monthly_usage

        usage = get_monthly_usage()
        expected = round(usage["daily_budget_usd"] - usage["daily_cost_usd"], 4)
        assert abs(usage["daily_remaining_usd"] - expected) < 1e-6


# ─── C3/C4: _budget_exceeded() ─────────────────────────────────────────────


class TestC3C4BudgetExceeded:
    @staticmethod
    def _make_cache(tmp_path: Path) -> Path:
        db = tmp_path / "test_usage.db"
        conn = sqlite3.connect(str(db))
        conn.execute("""
            CREATE TABLE ai_research_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stock_id TEXT, provider TEXT,
                input_tokens INTEGER, output_tokens INTEGER,
                cost_usd REAL, called_at TEXT
            )
        """)
        conn.commit()
        conn.close()
        return db

    @staticmethod
    def _insert(db: Path, cost: float, provider: str = "claude", when: str = None):
        if when is None:
            when = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(str(db))
        conn.execute(
            "INSERT INTO ai_research_usage (stock_id,provider,input_tokens,output_tokens,cost_usd,called_at) VALUES (?,?,?,?,?,?)",
            ("2330", provider, 1000, 500, cost, when),
        )
        conn.commit()
        conn.close()

    def test_budget_not_exceeded_when_zero_usage(self, tmp_path):
        from src.services.ai_research_service import _budget_exceeded

        db = self._make_cache(tmp_path)
        with patch("src.services.ai_research_service._CACHE_DB", db):
            assert _budget_exceeded() is False

    def test_daily_budget_exceeded(self, tmp_path):
        from src.services.ai_research_service import DAILY_BUDGET_USD, _budget_exceeded

        db = self._make_cache(tmp_path)
        self._insert(db, DAILY_BUDGET_USD + 0.01)
        with patch("src.services.ai_research_service._CACHE_DB", db):
            assert _budget_exceeded() is True

    def test_monthly_budget_exceeded(self, tmp_path):
        from src.services.ai_research_service import (
            DAILY_BUDGET_USD,
            MONTHLY_BUDGET_USD,
            _budget_exceeded,
        )

        db = self._make_cache(tmp_path)
        # Spread cost over many small entries today — keep each below daily limit
        # but accumulate above monthly limit
        per_call = DAILY_BUDGET_USD * 0.1
        calls_needed = int(MONTHLY_BUDGET_USD / per_call) + 2
        # Spread across different minutes of today to stay within daily limit per check
        # Use monthly limit that's well above daily: monthly=10, daily=2, so 5 days * 2 = 10
        # Actually the simplest: mock _budget_exceeded internals to test only monthly path
        from src.services.ai_research_service import MONTHLY_BUDGET_USD

        # Insert total monthly cost > MONTHLY_BUDGET but each daily chunk < DAILY_BUDGET
        # Trick: insert all in past days (not today) so daily stays 0
        for i in range(calls_needed):
            past_day = (
                datetime.now(timezone.utc)
                .replace(day=1, hour=i % 24, minute=i % 60)
                .isoformat()
            )
            self._insert(db, per_call, when=past_day)
        with patch("src.services.ai_research_service._CACHE_DB", db):
            assert _budget_exceeded() is True

    def test_exactly_at_limit_is_exceeded(self, tmp_path):
        from src.services.ai_research_service import DAILY_BUDGET_USD, _budget_exceeded

        db = self._make_cache(tmp_path)
        self._insert(db, DAILY_BUDGET_USD)
        with patch("src.services.ai_research_service._CACHE_DB", db):
            assert _budget_exceeded() is True

    def test_mock_calls_not_counted_in_budget(self, tmp_path):
        from src.services.ai_research_service import DAILY_BUDGET_USD, _budget_exceeded

        db = self._make_cache(tmp_path)
        self._insert(db, DAILY_BUDGET_USD * 100, provider="mock")
        with patch("src.services.ai_research_service._CACHE_DB", db):
            assert _budget_exceeded() is False


# ─── C5: analyze() falls back to mock when budget exceeded ─────────────────


class TestC5AnalyzeFallback:
    def test_analyze_uses_mock_when_daily_budget_exceeded(self):
        from src.services.ai_research_service import analyze

        # Simulate daily budget exceeded
        with patch(
            "src.services.ai_research_service._budget_exceeded", return_value=True
        ):
            with patch(
                "src.services.ai_research_service._select_provider",
                return_value="claude",
            ):
                with patch(
                    "src.services.ai_research_service.build_context"
                ) as mock_ctx:
                    with patch(
                        "src.services.ai_research_service.get_cached", return_value=None
                    ):
                        with patch("src.services.ai_research_service.set_cache"):
                            mock_ctx.return_value = StockDataContext(
                                stock_id="2330",
                                stock_name="台積電",
                                as_of_date="2026-12-15",
                            )
                            result = analyze("2330", "2026-12-15", use_cache=False)

        # Must fall back to mock (not claude)
        assert result.provider == "mock"
        assert result.is_mock is True
        assert result.error is None

    def test_analyze_uses_claude_when_budget_ok(self):
        """When budget not exceeded and claude selected, ClaudeProvider is instantiated."""
        from src.services.ai_providers.base import AIResearchResult
        from src.services.ai_research_service import analyze

        fake_result = AIResearchResult(
            stock_id="2330",
            stock_name="台積電",
            as_of_date="2026-12-15",
            provider="claude",
            summary="test",
        )

        with patch(
            "src.services.ai_research_service._budget_exceeded", return_value=False
        ):
            with patch(
                "src.services.ai_research_service._select_provider",
                return_value="claude",
            ):
                with patch(
                    "src.services.ai_research_service.build_context"
                ) as mock_ctx:
                    with patch(
                        "src.services.ai_research_service.get_cached", return_value=None
                    ):
                        with patch("src.services.ai_research_service.set_cache"):
                            mock_ctx.return_value = StockDataContext(
                                stock_id="2330",
                                stock_name="台積電",
                                as_of_date="2026-12-15",
                            )
                            with patch(
                                "src.services.ai_providers.claude_provider.ClaudeProvider.is_available",
                                return_value=True,
                            ):
                                with patch(
                                    "src.services.ai_providers.claude_provider.ClaudeProvider.analyze",
                                    return_value=fake_result,
                                ):
                                    result = analyze(
                                        "2330", "2026-12-15", use_cache=False
                                    )

        assert result.provider == "claude"


# ─── C6: Cache key invalidation on data change ─────────────────────────────


class TestC6CacheKeyInvalidation:
    def test_cache_key_differs_when_margin_date_changes(self):
        from src.services.ai_research_service import _context_hash, _make_cache_key

        ctx1 = _base_ctx(
            has_margin=True,
            margin_date="2026-12-13",
            margin_balance=5000.0,
            short_ratio=4.0,
        )
        ctx2 = _base_ctx(
            has_margin=True,
            margin_date="2026-12-14",
            margin_balance=5000.0,
            short_ratio=4.0,
        )
        hash1 = _context_hash(ctx1)
        hash2 = _context_hash(ctx2)
        key1 = _make_cache_key("2330", "2026-12-15", hash1, "v1")
        key2 = _make_cache_key("2330", "2026-12-15", hash2, "v1")
        assert key1 != key2

    def test_cache_key_stable_for_same_data(self):
        from src.services.ai_research_service import _context_hash, _make_cache_key

        ctx = _base_ctx(
            has_margin=True, margin_date="2026-12-13", margin_balance=5000.0
        )
        h = _context_hash(ctx)
        assert _make_cache_key("2330", "2026-12-15", h, "v1") == _make_cache_key(
            "2330", "2026-12-15", h, "v1"
        )

    def test_cache_key_includes_model_version(self):
        from src.services.ai_research_service import _make_cache_key

        k1 = _make_cache_key("2330", "2026-12-15", "abc123", "v1")
        # MODEL_VERSION is baked in — same call always same key
        k2 = _make_cache_key("2330", "2026-12-15", "abc123", "v1")
        assert k1 == k2  # stable
        # Different prompt_version → different key
        k3 = _make_cache_key("2330", "2026-12-15", "abc123", "v2")
        assert k1 != k3


# ─── C7: Cron pipeline (Step 9) is architecturally separated ───────────────


class TestC7CronSeparation:
    """
    Verify the cron pipeline script does NOT import ai_research_service,
    ensuring Step 9 API calls are never charged to the AI Research budget.
    """

    def test_cron_script_does_not_import_ai_research(self):
        import ast

        cron_path = (
            Path(__file__).parent.parent
            / "scripts"
            / "hybrid_shadow_cron_integrated.py"
        )
        if not cron_path.exists():
            pytest.skip("Cron script not present in feature-dev")

        source = cron_path.read_text()
        tree = ast.parse(source)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert (
                        "ai_research" not in alias.name
                    ), f"Cron script imports ai_research: {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert (
                    "ai_research" not in module
                ), f"Cron script imports from ai_research: {module}"

    def test_ai_research_service_not_in_main_pipeline_imports(self):
        import ast

        main_path = Path(__file__).parent.parent / "src" / "pipelines" / "main.py"
        if not main_path.exists():
            pytest.skip("main.py pipeline not present in feature-dev")

        source = main_path.read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = getattr(node, "module", "") or ""
                names = [alias.name for alias in getattr(node, "names", [])]
                assert (
                    "ai_research" not in module
                ), f"main.py imports ai_research: {module}"
                for name in names:
                    assert (
                        "ai_research" not in name
                    ), f"main.py imports ai_research: {name}"
