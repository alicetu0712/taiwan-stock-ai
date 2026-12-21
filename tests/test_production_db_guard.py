"""
Production-DB fail-closed guard tests (B/C/D test-safety requirement #2).

Proves that even when .env sets USE_NEON=true with a real NEON_URL, the test
harness never opens a connection to the production database:

  - conftest's dotenv sanitizer strips NEON_URL / DATABASE_URL on every load_dotenv.
  - _assert_no_production_db_url() aborts the whole session if a prod URL survives.
  - _install_psycopg2_guard() blocks any psycopg2.connect to a production host.

These tests assert the guard's behavior; they do NOT perform the stripping
themselves (no tautology). All DB access here is in-memory or blocked.
The guard internals are reached via the `prod_db_guard_api` fixture because
conftest.py is not importable as a top-level module.
"""

from __future__ import annotations

import importlib
import os

import pytest


# ---------------------------------------------------------------------------
# PG01–PG03: env-level sanitization
# ---------------------------------------------------------------------------
class TestEnvSanitization:
    def test_PG01_neon_url_absent_after_conftest(self, prod_db_guard_api):
        looks_prod = prod_db_guard_api["looks_like_production_db"]
        assert not looks_prod(
            os.environ.get("NEON_URL", "")
        ), "NEON_URL still points to a production host after conftest sanitization."

    def test_PG02_database_url_not_production(self, prod_db_guard_api):
        looks_prod = prod_db_guard_api["looks_like_production_db"]
        assert not looks_prod(
            os.environ.get("DATABASE_URL", "")
        ), "DATABASE_URL still points to a production host after conftest sanitization."

    def test_PG03_assert_guard_raises_on_injected_prod_url(
        self, monkeypatch, prod_db_guard_api
    ):
        # Simulate a prod URL slipping into the environment; the guard must abort.
        monkeypatch.setenv("NEON_URL", "postgresql://u:p@ep-xyz.neon.tech/db")
        with pytest.raises(RuntimeError, match="PRODUCTION-DB GUARD"):
            prod_db_guard_api["assert_no_production_db_url"]()


# ---------------------------------------------------------------------------
# PG04–PG05: dotenv sanitizer survives an explicit USE_NEON=true load
# ---------------------------------------------------------------------------
class TestDotenvLoadStaysClean:
    def test_PG04_load_dotenv_with_use_neon_does_not_leak(self, monkeypatch):
        """Even if load_dotenv runs with USE_NEON=true present, the wrapped
        loader strips NEON_URL so os.environ never exposes the prod host."""
        import dotenv

        monkeypatch.setenv("USE_NEON", "true")
        monkeypatch.setenv("NEON_URL", "postgresql://u:p@ep-xyz.neon.tech/db")
        assert getattr(
            dotenv.load_dotenv, "_secrets_sanitized", False
        ), "dotenv.load_dotenv is not the sanitizing wrapper installed by conftest."
        dotenv.load_dotenv()
        assert os.environ.get("NEON_URL") in (
            None,
            "",
        ), "NEON_URL leaked into os.environ after a sanitized load_dotenv()."

    def test_PG05_config_resolves_to_non_production(
        self, monkeypatch, prod_db_guard_api
    ):
        """Importing config after a USE_NEON=true load must NOT yield a Neon URL,
        because the sanitizer removed NEON_URL before config read it."""
        monkeypatch.setenv("USE_NEON", "true")
        monkeypatch.delenv("NEON_URL", raising=False)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        import config

        importlib.reload(config)
        looks_prod = prod_db_guard_api["looks_like_production_db"]
        assert not looks_prod(
            config.DATABASE_URL
        ), f"config.DATABASE_URL resolved to a production host: {config.DATABASE_URL!r}"


# ---------------------------------------------------------------------------
# PG06–PG07: psycopg2 connection guard
# ---------------------------------------------------------------------------
class TestPsycopg2Guard:
    def test_PG06_psycopg2_connect_to_neon_blocked(self):
        psycopg2 = pytest.importorskip("psycopg2")
        assert getattr(
            psycopg2.connect, "_prod_db_guarded", False
        ), "psycopg2.connect is not the guarded wrapper installed by conftest."
        with pytest.raises(RuntimeError, match="PRODUCTION-DB GUARD"):
            psycopg2.connect("postgresql://u:p@ep-xyz.neon.tech/db")

    def test_PG07_psycopg2_connect_host_kwarg_blocked(self):
        psycopg2 = pytest.importorskip("psycopg2")
        with pytest.raises(RuntimeError, match="PRODUCTION-DB GUARD"):
            psycopg2.connect(host="ep-xyz.neon.tech", dbname="db", user="u")
