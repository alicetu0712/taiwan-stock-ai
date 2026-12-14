"""Tests for factor_framework.py — factor definitions and comparison spec."""

from datetime import date

from src.research.factor_framework import (
    FACTOR_CATALOG,
    ComparisonSpec,
    FactorDefinition,
    build_default_comparison,
    get_factor,
    list_factors_by_category,
)

# ── FACTOR_CATALOG structure ──────────────────────────────────────────────────


class TestFactorCatalog:
    def test_has_12_factors(self):
        assert len(FACTOR_CATALOG) == 12

    def test_all_ids_f01_to_f12(self):
        for i in range(1, 13):
            fid = f"F{i:02d}"
            assert fid in FACTOR_CATALOG, f"Missing {fid}"

    def test_all_factors_have_name(self):
        for fid, f in FACTOR_CATALOG.items():
            assert f.name, f"{fid} has empty name"

    def test_all_factors_have_computation(self):
        for fid, f in FACTOR_CATALOG.items():
            assert f.computation, f"{fid} has empty computation"

    def test_all_factors_have_missing_treatment(self):
        for fid, f in FACTOR_CATALOG.items():
            assert f.missing_treatment, f"{fid} has empty missing_treatment"

    def test_all_factors_have_hypothesis(self):
        for fid, f in FACTOR_CATALOG.items():
            assert f.hypothesis, f"{fid} has empty hypothesis"

    def test_all_factors_have_category(self):
        allowed = {"fundamental", "chip", "technical"}
        for fid, f in FACTOR_CATALOG.items():
            assert f.category in allowed, f"{fid} has unexpected category: {f.category}"

    def test_fundamental_factors_count(self):
        assert len(list_factors_by_category("fundamental")) == 5

    def test_chip_factors_count(self):
        assert len(list_factors_by_category("chip")) == 3

    def test_technical_factors_count(self):
        assert len(list_factors_by_category("technical")) == 4

    def test_total_coverage_by_category(self):
        total = sum(
            len(list_factors_by_category(c))
            for c in ["fundamental", "chip", "technical"]
        )
        assert total == 12

    def test_f01_ttm_eps_is_fundamental(self):
        assert FACTOR_CATALOG["F01"].category == "fundamental"

    def test_f06_foreign_5d_is_chip(self):
        assert FACTOR_CATALOG["F06"].category == "chip"

    def test_f09_ma20_is_technical(self):
        assert FACTOR_CATALOG["F09"].category == "technical"

    def test_f05_debt_ratio_lower_is_better(self):
        assert FACTOR_CATALOG["F05"].lower_is_better is True

    def test_f01_higher_is_better(self):
        assert FACTOR_CATALOG["F01"].lower_is_better is False


# ── get_factor / list_factors_by_category ────────────────────────────────────


class TestGetFactor:
    def test_valid_id_returns_definition(self):
        f = get_factor("F01")
        assert isinstance(f, FactorDefinition)
        assert f.factor_id == "F01"

    def test_invalid_id_returns_none(self):
        assert get_factor("F99") is None

    def test_case_sensitive(self):
        assert get_factor("f01") is None

    def test_all_12_retrievable(self):
        for i in range(1, 13):
            assert get_factor(f"F{i:02d}") is not None


class TestListFactorsByCategory:
    def test_unknown_category_returns_empty(self):
        assert list_factors_by_category("unknown") == []

    def test_fundamental_all_have_correct_category(self):
        factors = list_factors_by_category("fundamental")
        for f in factors:
            assert f.category == "fundamental"

    def test_chip_all_have_correct_category(self):
        factors = list_factors_by_category("chip")
        for f in factors:
            assert f.category == "chip"


# ── ComparisonSpec ────────────────────────────────────────────────────────────


class TestComparisonSpec:
    def test_default_spec_has_correct_costs(self):
        spec = ComparisonSpec()
        assert abs(spec.trading_cost_buy_pct - 0.001425) < 1e-9
        assert abs(spec.trading_cost_sell_pct - 0.004425) < 1e-9

    def test_default_evaluation_windows(self):
        spec = ComparisonSpec()
        assert 20 in spec.evaluation_windows_td
        assert 60 in spec.evaluation_windows_td

    def test_benchmark_is_0050(self):
        spec = ComparisonSpec()
        assert spec.benchmark_proxy == "0050"

    def test_ci_method_is_jackknife(self):
        spec = ComparisonSpec()
        assert spec.ci_method == "jackknife"

    def test_min_mature_threshold(self):
        spec = ComparisonSpec()
        assert spec.min_mature_for_inference >= 30


# ── build_default_comparison ──────────────────────────────────────────────────


class TestBuildDefaultComparison:
    def setup_method(self):
        self.spec = build_default_comparison()

    def test_has_4_models(self):
        assert len(self.spec.models) == 4

    def test_model_ids_are_m0_to_m3(self):
        ids = {m.model_id for m in self.spec.models}
        assert ids == {"M0", "M1", "M2", "M3"}

    def test_m0_is_opportunity_baseline(self):
        m0 = next(m for m in self.spec.models if m.model_id == "M0")
        assert m0.signal_source == "OPP"
        assert m0.factors_used == []

    def test_m1_uses_technical_factors(self):
        m1 = next(m for m in self.spec.models if m.model_id == "M1")
        assert "F09" in m1.factors_used
        assert "F10" in m1.factors_used

    def test_m2_uses_fundamental_factors(self):
        m2 = next(m for m in self.spec.models if m.model_id == "M2")
        assert "F01" in m2.factors_used
        assert "F02" in m2.factors_used
        assert "F03" in m2.factors_used

    def test_m3_uses_chip_factors(self):
        m3 = next(m for m in self.spec.models if m.model_id == "M3")
        assert "F06" in m3.factors_used
        assert "F08" in m3.factors_used

    def test_all_models_have_names(self):
        for m in self.spec.models:
            assert m.name

    def test_all_models_have_descriptions(self):
        for m in self.spec.models:
            assert m.description

    def test_opportunity_universe_references_opp(self):
        assert "OPP" in self.spec.opportunity_universe

    def test_round_trip_cost_matches_calculator(self):
        # Must match TRADING_COST_BUY_PCT + TRADING_COST_SELL_PCT in calculator
        from src.research.candidate_outcome_calculator import (
            TRADING_COST_BUY_PCT,
            TRADING_COST_SELL_PCT,
        )

        spec = build_default_comparison()
        assert abs(spec.trading_cost_buy_pct - TRADING_COST_BUY_PCT) < 1e-9
        assert abs(spec.trading_cost_sell_pct - TRADING_COST_SELL_PCT) < 1e-9


# ── FactorSnapshot PIT audit fields ──────────────────────────────────────────


class TestFactorSnapshotPITSchema:
    """
    P5: write-once UQ is NOT a full PIT guarantee.
    Full PIT requires: published_at <= decision_cutoff = factor_date.
    """

    def _make_session(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker

        from src.database import Base

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(
            engine,
            tables=[
                Base.metadata.tables["stocks"],
                Base.metadata.tables["factor_snapshots"],
            ],
        )
        with engine.connect() as conn:
            conn.execute(
                text(
                    "INSERT INTO stocks (stock_id, name, market) VALUES ('2330', '台積電', 'TWSE')"
                )
            )
            conn.commit()
        return sessionmaker(bind=engine)()

    def test_pit_audit_fields_exist(self):
        from src.database import FactorSnapshot

        col_names = {c.key for c in FactorSnapshot.__table__.columns}
        assert "decision_cutoff" in col_names
        assert "published_at" in col_names
        assert "source_table" in col_names
        assert "source_period" in col_names
        assert "computed_at" in col_names

    def test_valid_pit_snapshot_stored(self):
        from src.database import FactorSnapshot

        session = self._make_session()
        snap = FactorSnapshot(
            stock_id="2330",
            factor_id="F03",
            factor_version="v1",
            factor_date=date(2026, 12, 14),
            value=12.5,
            decision_cutoff=date(2026, 12, 14),
            published_at=date(2026, 12, 10),  # published before decision_cutoff ✓
            source_table="monthly_revenue",
            source_period="2026-11",
        )
        session.add(snap)
        session.commit()
        q = (
            session.query(FactorSnapshot)
            .filter_by(stock_id="2330", factor_id="F03")
            .first()
        )
        assert q is not None
        assert q.decision_cutoff == date(2026, 12, 14)
        assert q.published_at == date(2026, 12, 10)
        assert q.source_table == "monthly_revenue"
        assert q.source_period == "2026-11"

    def test_pit_violation_detected_at_query_time(self):
        from src.database import FactorSnapshot

        session = self._make_session()
        # Simulate lookahead: published AFTER the factor_date
        snap = FactorSnapshot(
            stock_id="2330",
            factor_id="F01",
            factor_version="v1",
            factor_date=date(2026, 11, 1),
            decision_cutoff=date(2026, 11, 1),
            published_at=date(2026, 12, 15),  # LOOKAHEAD: published after entry date
            source_table="financial_quarters",
            source_period="2026-Q3",
            value=8.5,
        )
        session.add(snap)
        session.commit()
        # Detect PIT violations by comparing published_at > decision_cutoff
        from sqlalchemy import text

        violations = session.execute(text("""
            SELECT COUNT(*) FROM factor_snapshots
            WHERE published_at > decision_cutoff
              AND published_at IS NOT NULL
              AND decision_cutoff IS NOT NULL
        """)).scalar()
        assert violations == 1  # the lookahead snapshot is detected

    def test_missing_published_at_allowed_but_flags_uncertainty(self):
        from src.database import FactorSnapshot

        session = self._make_session()
        snap = FactorSnapshot(
            stock_id="2330",
            factor_id="F06",
            factor_version="v1",
            factor_date=date(2026, 12, 14),
            value=500.0,
            decision_cutoff=date(2026, 12, 14),
            published_at=None,  # technical factors: same-day, no publish delay
            source_table="institutional_data",
            source_period="2026-12-14",
            is_missing=False,
        )
        session.add(snap)
        session.commit()
        q = (
            session.query(FactorSnapshot)
            .filter_by(stock_id="2330", factor_id="F06")
            .first()
        )
        assert q.published_at is None  # allowed for real-time data
        assert q.source_table == "institutional_data"

    def test_write_once_constraint_enforced(self):
        from sqlalchemy.exc import IntegrityError

        from src.database import FactorSnapshot

        session = self._make_session()
        snap1 = FactorSnapshot(
            stock_id="2330",
            factor_id="F09",
            factor_version="v1",
            factor_date=date(2026, 12, 14),
            value=3.5,
        )
        session.add(snap1)
        session.commit()
        snap2 = FactorSnapshot(
            stock_id="2330",
            factor_id="F09",
            factor_version="v1",
            factor_date=date(2026, 12, 14),
            value=4.0,  # duplicate key
        )
        session.add(snap2)
        import pytest

        with pytest.raises(IntegrityError):
            session.commit()
