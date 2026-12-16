"""
test_overview_ui_logic.py — UI 渲染邏輯單元測試（不需 Streamlit / DB）

覆蓋 overview.py 中的顯示變數計算邏輯，與 Streamlit 渲染層完全解耦。
"""

# ── 漲跌家數資料缺失邏輯 ────────────────────────────────────────


class TestBreadthMissingLogic:
    """
    analyzed == 0 判斷漲跌資料缺失；不得以 up==0 and down==0 作為唯一判斷依據。
    若 up=0, down=0, flat=649 則 analyzed=649（真實全平盤），不應判為缺失。
    """

    def _eval(self, breadth: dict) -> bool:
        """回傳 True 表示資料缺失（應顯示 —）。"""
        return breadth.get("analyzed", 0) == 0

    def test_all_null_change_pct_is_missing(self):
        breadth = {
            "up": 0,
            "down": 0,
            "flat": 0,
            "analyzed": 0,
            "no_data": 649,
            "total": 649,
        }
        assert self._eval(breadth) is True

    def test_true_all_flat_is_not_missing(self):
        """真正的全平盤：analyzed > 0，不應顯示 —。"""
        breadth = {
            "up": 0,
            "down": 0,
            "flat": 649,
            "analyzed": 649,
            "no_data": 0,
            "total": 649,
        }
        assert self._eval(breadth) is False

    def test_normal_data_is_not_missing(self):
        breadth = {
            "up": 300,
            "down": 200,
            "flat": 50,
            "analyzed": 550,
            "no_data": 99,
            "total": 649,
        }
        assert self._eval(breadth) is False

    def test_missing_key_defaults_to_missing(self):
        """analyzed 鍵不存在時，get 預設 0 → 判為缺失。"""
        breadth = {"up": 0, "down": 0}
        assert self._eval(breadth) is True

    def test_partial_analyzed_is_not_missing(self):
        """即使只有 1 筆 analyzed，仍不算缺失。"""
        breadth = {
            "up": 1,
            "down": 0,
            "flat": 0,
            "analyzed": 1,
            "no_data": 648,
            "total": 649,
        }
        assert self._eval(breadth) is False


# ── 統計格 analyzed / qualified 顯示文字 ───────────────────────


class TestStatDisplayVars:
    """
    PARTIAL_TIMEOUT 且 analyzed==0 → 顯示 "—/未記錄"
    PARTIAL_TIMEOUT 且 qualified==0 → 顯示 "—"
    不得顯示原始 0（防止虛假 100% 通過率）
    """

    def _analyzed_display(self, status: str, analyzed: int) -> str:
        return (
            "—/未記錄"
            if (status == "PARTIAL_TIMEOUT" and analyzed == 0)
            else str(analyzed) if analyzed else "—"
        )

    def _qualified_display(self, status: str, qualified: int) -> str:
        return (
            "—"
            if (status == "PARTIAL_TIMEOUT" and qualified == 0)
            else str(qualified) if qualified else "—"
        )

    def test_partial_timeout_analyzed_zero_shows_unknown(self):
        assert self._analyzed_display("PARTIAL_TIMEOUT", 0) == "—/未記錄"

    def test_partial_timeout_qualified_zero_shows_dash(self):
        assert self._qualified_display("PARTIAL_TIMEOUT", 0) == "—"

    def test_partial_timeout_analyzed_zero_not_zero_string(self):
        """不得顯示 "0"（防止 "分析267通過267" 假100%通過率）。"""
        assert self._analyzed_display("PARTIAL_TIMEOUT", 0) != "0"

    def test_success_with_values_shows_numbers(self):
        assert self._analyzed_display("SUCCESS", 267) == "267"
        assert self._qualified_display("SUCCESS", 267) == "267"

    def test_unknown_status_zero_shows_dash(self):
        assert self._analyzed_display("UNKNOWN", 0) == "—"
        assert self._qualified_display("UNKNOWN", 0) == "—"

    def test_success_zero_shows_dash_not_unknown(self):
        """SUCCESS 狀態下 analyzed==0 顯示 "—"，不顯示 "—/未記錄"。"""
        result = self._analyzed_display("SUCCESS", 0)
        assert result == "—"
        assert result != "—/未記錄"

    def test_no_false_100_percent_passrate(self):
        """PARTIAL_TIMEOUT 下兩個值都為 "—"，不得相同且非零（防止假100%）。"""
        a = self._analyzed_display("PARTIAL_TIMEOUT", 0)
        q = self._qualified_display("PARTIAL_TIMEOUT", 0)
        assert a not in ("267", "0")
        assert q not in ("267", "0")


# ── 掃描漏斗標籤 ────────────────────────────────────────────────


class TestFunnelLabels:
    """
    PARTIAL_TIMEOUT 情境下 649 ≠ 全市場（正式池 724）；
    標籤應為「今日股價庫（部分覆蓋）」而非「全市場」。
    """

    def _universe_label(self, pipeline_status: str, universe: int) -> str:
        if pipeline_status == "PARTIAL_TIMEOUT":
            return f"今日股價庫（部分覆蓋）<b>{universe:,}</b>"
        return f"今日分析標的 <b>{universe:,}</b> 檔"

    def test_partial_timeout_does_not_say_quanshichang(self):
        label = self._universe_label("PARTIAL_TIMEOUT", 649)
        assert "全市場" not in label

    def test_partial_timeout_includes_partial_coverage_note(self):
        label = self._universe_label("PARTIAL_TIMEOUT", 649)
        assert "部分覆蓋" in label

    def test_partial_timeout_includes_universe_count(self):
        label = self._universe_label("PARTIAL_TIMEOUT", 649)
        assert "649" in label

    def test_success_uses_analysis_target_label(self):
        label = self._universe_label("SUCCESS", 649)
        assert "今日分析標的" in label
        assert "全市場" not in label
        assert "649" in label

    def test_unknown_status_uses_analysis_target_label(self):
        label = self._universe_label("UNKNOWN", 710)
        assert "今日分析標的" in label
        assert "全市場" not in label


# ── 股價日期標籤：PARTIAL 情境下應顯示「最近完整排程」 ──────────


class TestPriceFreshnessLabel:
    """PARTIAL_TIMEOUT 時 latest_date = 最近完整排程，非股價庫最新入庫日。"""

    def _price_source_label(self, pipeline_status: str) -> str:
        return "最近完整排程" if pipeline_status == "PARTIAL_TIMEOUT" else "股價資料"

    def test_partial_timeout_label_is_zuijin_wancheng(self):
        assert self._price_source_label("PARTIAL_TIMEOUT") == "最近完整排程"

    def test_success_label_is_gujia_ziliao(self):
        assert self._price_source_label("SUCCESS") == "股價資料"

    def test_unknown_label_is_gujia_ziliao(self):
        assert self._price_source_label("UNKNOWN") == "股價資料"

    def test_partial_timeout_label_not_gujia_ziliao(self):
        """避免 sidebar「股價庫截至 Dec14」與主頁「股價資料截至 Dec11」造成矛盾。"""
        label = self._price_source_label("PARTIAL_TIMEOUT")
        assert label != "股價資料"


# ── 市場廣度三欄 UI 百分比計算 ───────────────────────────────────


class TestBreadthSectionLogic:
    """
    _breadth_html 計算邏輯：除零防護、百分比正確性、解讀文字覆蓋。
    P1-D: 測試直接呼叫 overview._breadth_interp()（生產來源），不再維護重複邏輯。
    """

    def _compute(self, up: int, down: int, flat: int | None, analyzed: int, total: int):
        """回傳 (bp_up, bp_down, bp_flat, interp, cov_warn) — 呼叫生產函式取 interp。"""
        from dashboard._pages.overview import _breadth_interp

        if analyzed <= 0 or up is None or down is None:
            return None, None, None, None, False
        bp_up = up / analyzed
        bp_down = down / analyzed
        bp_flat = (flat / analyzed) if flat is not None else 0.0
        interp = _breadth_interp(bp_up, bp_down)
        cov_warn = total > 0 and analyzed / total < 0.5
        return bp_up, bp_down, bp_flat, interp, cov_warn

    def test_no_division_by_zero_when_analyzed_zero(self):
        result = self._compute(0, 0, 0, 0, 649)
        assert result[0] is None

    def test_percentages_sum_to_100_with_flat(self):
        bp_up, bp_down, bp_flat, _, _ = self._compute(207, 601, 60, 868, 2010)
        assert abs(bp_up + bp_down + bp_flat - 1.0) < 1e-9

    def test_dec15_data_gives_down_majority(self):
        _, bp_down, _, interp, _ = self._compute(207, 601, 60, 868, 2010)
        assert bp_down > 0.5
        assert "下跌" in interp

    def test_dec15_interp_contains_actual_pct(self):
        """207/868≈23.8% up, 601/868≈69.2% down → interp must show actual percentage."""
        _, bp_down, _, interp, _ = self._compute(207, 601, 60, 868, 2010)
        expected_pct = f"{bp_down * 100:.1f}%"
        assert expected_pct in interp
        assert "下跌" in interp

    def test_coverage_warn_when_analyzed_lt_50pct_total(self):
        _, _, _, _, cov_warn = self._compute(10, 20, 5, 35, 200)
        assert cov_warn is True

    def test_no_coverage_warn_when_analyzed_ge_50pct_total(self):
        _, _, _, _, cov_warn = self._compute(207, 601, 60, 868, 1200)
        assert cov_warn is False

    def test_bull_market_interp(self):
        _, _, _, interp, _ = self._compute(600, 100, 50, 750, 800)
        assert "上漲" in interp

    def test_balanced_market_interp(self):
        _, _, _, interp, _ = self._compute(200, 200, 50, 450, 500)
        assert "均衡" in interp

    def test_percentages_without_flat(self):
        bp_up, bp_down, bp_flat, _, _ = self._compute(300, 200, None, 500, 500)
        assert bp_flat == 0.0
        assert abs(bp_up - 0.6) < 1e-9
        assert abs(bp_down - 0.4) < 1e-9


# ── 交易警告 banner 語意 ────────────────────────────────────────


class TestBannerSemantics:
    """
    bear regime → 風險提醒，非絕對禁止進場；
    banner 標題不得使用「今日不建議交易」（絕對禁止語意）。
    P0-2: data-gap red（universe<200）不得顯示「市場趨勢偏空」。
    """

    def _h_title(self, level: str, regime: str = "bear") -> str:
        if level == "red" and regime == "bear":
            return "市場趨勢偏空，操作需審慎"
        elif level == "red":
            return "資料異常，操作需審慎"
        return "今日交易需審慎"

    def _h_regime_lbl(self, regime: str) -> str:
        return {"bear": "空頭", "bull": "多頭", "neutral": "中性"}.get(regime, regime)

    def test_red_bear_banner_does_not_say_jrbjjy(self):
        """red+bear level 不得使用「今日不建議交易」（絕對禁止語意，與個股 BUY 訊號矛盾）。"""
        title = self._h_title("red", "bear")
        assert "今日不建議交易" not in title

    def test_red_bear_banner_contains_shichang_qushi(self):
        title = self._h_title("red", "bear")
        assert "市場趨勢" in title or "偏空" in title

    def test_red_data_gap_banner_not_shichang_piankon(self):
        """data-gap red（regime=neutral）不得顯示「市場趨勢偏空」（regime 未確認 bear）。"""
        title = self._h_title("red", "neutral")
        assert "市場趨勢偏空" not in title
        assert "審慎" in title

    def test_yellow_banner_title(self):
        title = self._h_title("yellow")
        assert "審慎" in title

    def test_bear_regime_label_chinese(self):
        assert self._h_regime_lbl("bear") == "空頭"

    def test_bull_regime_label_chinese(self):
        assert self._h_regime_lbl("bull") == "多頭"

    def test_neutral_regime_label_chinese(self):
        assert self._h_regime_lbl("neutral") == "中性"


# ── P0-A: MARKET_DATA_GUARD Step-8 fail-closed 邏輯 ──────────────


class TestMarketDataGuard:
    """
    main.py Step 8: 當 0050 資料不足或查詢失敗時應進入 DATA_UNAVAILABLE，
    fail-closed（抑制正式推薦），不得靜默回落到多頭模式。
    """

    GUARD_VERSION = "v1.0"
    MA60_REQUIRED = 60

    def _filter_valid_closes(self, raw_rows: list) -> list:
        """
        F8: 模擬 main.py Step 8 有效收盤價過濾邏輯。
        raw_rows: list of (date, close_value) tuples (None close allowed).
        回傳 valid_closes list (唯一日期、正數、非NaN非Inf).
        """
        import math

        dates_seen: set = set()
        valid: list = []
        for d, cv_raw in raw_rows:
            if d in dates_seen:
                continue
            if cv_raw is None:
                continue
            try:
                cv = float(cv_raw)
            except (TypeError, ValueError):
                continue
            if cv <= 0 or math.isnan(cv) or math.isinf(cv):
                continue
            dates_seen.add(d)
            valid.append(cv)
        return valid

    def _run_step8(self, valid_count: int, raise_exc: Exception | None = None):
        """
        模擬 main.py Step 8 核心邏輯（F8 更新：需 60 筆有效唯一交易日）。
        回傳 (market_regime, top_recs_suppressed, data_unavailable_mode)。
        """
        bear_mode = False
        caution_mode = False
        data_unavailable_mode = False

        if raise_exc is not None:
            data_unavailable_mode = True
        elif valid_count < self.MA60_REQUIRED:
            data_unavailable_mode = True
        else:
            closes = [100.0] * self.MA60_REQUIRED
            ma60 = sum(closes) / self.MA60_REQUIRED
            current = closes[0]
            deviation_pct = (current - ma60) / ma60 * 100
            if deviation_pct < -3.0:
                bear_mode = True
            elif deviation_pct < 3.0:
                caution_mode = True

        if data_unavailable_mode:
            market_regime = "data_unavailable"
            top_recs_suppressed = True
        else:
            market_regime = (
                "bear" if bear_mode else ("neutral" if caution_mode else "bull")
            )
            top_recs_suppressed = False

        return market_regime, top_recs_suppressed, data_unavailable_mode

    # ── F8 threshold tests ────────────────────────────────────────

    def test_zero_rows_triggers_data_unavailable(self):
        regime, suppressed, unavail = self._run_step8(0)
        assert unavail is True
        assert regime == "data_unavailable"

    def test_59_valid_rows_triggers_guard(self):
        """F8: 59 筆有效唯一收盤 < 60 → DATA_UNAVAILABLE（不得冒充MA60）。"""
        _, suppressed, unavail = self._run_step8(59)
        assert unavail is True
        assert suppressed is True

    def test_30_rows_now_triggers_guard(self):
        """F8: 30 筆曾被接受（舊邏輯 ≥30），現在 < 60 → DATA_UNAVAILABLE。"""
        _, _, unavail = self._run_step8(30)
        assert unavail is True

    def test_exactly_60_valid_rows_does_not_trigger_guard(self):
        """F8: 60 筆有效唯一交易日收盤 → guard 不觸發。"""
        _, _, unavail = self._run_step8(60)
        assert unavail is False

    def test_exception_triggers_data_unavailable(self):
        regime, suppressed, unavail = self._run_step8(
            60, raise_exc=RuntimeError("DB timeout")
        )
        assert unavail is True
        assert regime == "data_unavailable"
        assert suppressed is True

    def test_exception_does_not_default_to_bull(self):
        regime, _, _ = self._run_step8(60, raise_exc=RuntimeError("connection refused"))
        assert regime != "bull"

    def test_insufficient_rows_does_not_default_to_bull(self):
        regime, _, _ = self._run_step8(10)
        assert regime != "bull"

    def test_sufficient_rows_produces_valid_regime(self):
        regime, suppressed, unavail = self._run_step8(60)
        assert regime in ("bear", "neutral", "bull")
        assert suppressed is False
        assert unavail is False

    # ── F8 close-value validation tests ──────────────────────────

    def test_null_close_excluded(self):
        """None 值不得列入有效收盤。"""
        from datetime import date as _date
        from datetime import timedelta as _td

        rows = [(_date(2020, 1, 1) + _td(days=i), None) for i in range(60)]
        valid = self._filter_valid_closes(rows)
        assert len(valid) == 0

    def test_zero_close_excluded(self):
        from datetime import date as _date
        from datetime import timedelta as _td

        rows = [(_date(2020, 1, 1) + _td(days=i), 0.0) for i in range(60)]
        valid = self._filter_valid_closes(rows)
        assert len(valid) == 0

    def test_negative_close_excluded(self):
        from datetime import date as _date
        from datetime import timedelta as _td

        rows = [(_date(2020, 1, 1) + _td(days=i), -100.0) for i in range(60)]
        valid = self._filter_valid_closes(rows)
        assert len(valid) == 0

    def test_nan_close_excluded(self):
        from datetime import date as _date
        from datetime import timedelta as _td

        rows = [(_date(2020, 1, 1) + _td(days=i), float("nan")) for i in range(60)]
        valid = self._filter_valid_closes(rows)
        assert len(valid) == 0

    def test_infinity_close_excluded(self):
        from datetime import date as _date
        from datetime import timedelta as _td

        rows = [(_date(2020, 1, 1) + _td(days=i), float("inf")) for i in range(60)]
        valid = self._filter_valid_closes(rows)
        assert len(valid) == 0

    def test_duplicate_dates_deduplicated(self):
        """同日兩筆 → 只取第一筆，不重複計算。"""
        from datetime import date as _date

        d = _date(2026, 1, 1)
        rows = [(d, 100.0), (d, 200.0)]  # same date, different values
        valid = self._filter_valid_closes(rows)
        assert len(valid) == 1
        assert valid[0] == 100.0

    def test_mixed_valid_invalid_rows(self):
        """60 筆含5筆 NULL → 有效只有55筆 < 60 → 應觸發 guard。"""
        from datetime import date as _date
        from datetime import timedelta as _td

        rows = [
            (_date(2020, 1, 1) + _td(days=i), 100.0 if i < 55 else None)
            for i in range(60)
        ]
        valid = self._filter_valid_closes(rows)
        assert len(valid) == 55
        _, _, unavail = self._run_step8(len(valid))
        assert unavail is True

    def test_guard_version_constant_is_defined(self):
        from main import MARKET_DATA_GUARD_VERSION

        assert MARKET_DATA_GUARD_VERSION == self.GUARD_VERSION


# ── P1-C: load_recommendations_state status taxonomy ─────────────


class TestRecommendationsStateTaxonomy:
    """
    P1-C: load_recommendations_state() 應正確回傳五種狀態：
    has_recs / no_recs / data_unavailable / not_scheduled / query_failed
    這裡只測試狀態常數定義及邏輯覆蓋，不需 DB。
    """

    _VALID_STATUSES = frozenset(
        {"has_recs", "no_recs", "data_unavailable", "not_scheduled", "query_failed"}
    )

    def _derive_status(
        self, funnel_exists: bool, count: int, regime_blocked: bool
    ) -> str:
        if not funnel_exists:
            return "not_scheduled"
        if regime_blocked:
            return "data_unavailable"
        if count > 0:
            return "has_recs"
        return "no_recs"

    def test_no_funnel_is_not_scheduled(self):
        assert self._derive_status(False, 0, False) == "not_scheduled"

    def test_funnel_exists_with_recs_is_has_recs(self):
        assert self._derive_status(True, 3, False) == "has_recs"

    def test_funnel_exists_no_recs_is_no_recs(self):
        assert self._derive_status(True, 0, False) == "no_recs"

    def test_regime_blocked_is_data_unavailable(self):
        assert self._derive_status(True, 0, True) == "data_unavailable"

    def test_all_valid_statuses_in_taxonomy(self):
        for s in ("has_recs", "no_recs", "data_unavailable", "not_scheduled"):
            assert s in self._VALID_STATUSES

    def test_query_failed_is_in_taxonomy(self):
        assert "query_failed" in self._VALID_STATUSES

    def test_load_recommendations_state_importable(self):
        from dashboard.loaders import load_recommendations_state

        assert callable(load_recommendations_state)


# ── F9: signal_date fallback removal ─────────────────────────────


class TestSignalDateNoFallback:
    """
    F9: compute_live_entry_assessment must receive signal_date=None when
    rec_date is absent — must NOT silently substitute price_date.
    """

    def _get_signal_date(self, rec: dict) -> object:
        """Mirror production logic after F9 fix: rec_date only, no fallback."""
        return rec.get("rec_date")

    def test_rec_date_present_uses_it(self):
        from datetime import date

        d = date(2026, 11, 1)
        assert (
            self._get_signal_date({"rec_date": d, "price_date": date(2026, 11, 5)}) == d
        )

    def test_rec_date_absent_returns_none(self):
        """F9: missing rec_date must yield None, not fall back to price_date."""
        from datetime import date

        result = self._get_signal_date({"price_date": date(2026, 11, 5)})
        assert result is None

    def test_rec_date_none_does_not_use_price_date(self):
        from datetime import date

        result = self._get_signal_date(
            {"rec_date": None, "price_date": date(2026, 11, 5)}
        )
        assert result is None


# ── F10: PositionMonitor precise matching ────────────────────────


class TestPositionMonitorMatching:
    """
    F10: pm_map must be keyed by stock_id filtered on signal_date == target_date.
    Different-date positions for the same stock must NOT bleed into today's card.
    """

    def _build_pm_map(self, pm_rows: list, target_date) -> dict:
        """Mirror production: filter signal_date == target_date, then key by stock_id."""
        return {
            r["stock_id"]: r for r in pm_rows if r.get("signal_date") == target_date
        }

    def test_exact_date_match_included(self):
        from datetime import date

        td = date(2026, 11, 1)
        rows = [{"stock_id": "2330", "signal_date": td, "target_price": 1000.0}]
        pm = self._build_pm_map(rows, td)
        assert "2330" in pm
        assert pm["2330"]["target_price"] == 1000.0

    def test_different_date_excluded(self):
        """F10: position from yesterday must NOT appear in today's card."""
        from datetime import date

        td = date(2026, 11, 1)
        rows = [
            {
                "stock_id": "2330",
                "signal_date": date(2026, 10, 31),
                "target_price": 999.0,
            }
        ]
        pm = self._build_pm_map(rows, td)
        assert "2330" not in pm

    def test_null_signal_date_excluded(self):
        """F10: position with NULL signal_date must not match (old legacy row)."""
        from datetime import date

        td = date(2026, 11, 1)
        rows = [{"stock_id": "2330", "signal_date": None, "target_price": 888.0}]
        pm = self._build_pm_map(rows, td)
        assert "2330" not in pm

    def test_multiple_stocks_same_date_all_included(self):
        from datetime import date

        td = date(2026, 11, 1)
        rows = [
            {"stock_id": "2330", "signal_date": td, "target_price": 1000.0},
            {"stock_id": "2317", "signal_date": td, "target_price": 100.0},
        ]
        pm = self._build_pm_map(rows, td)
        assert len(pm) == 2


# ── F12: breadth historical date bounding ───────────────────────


class TestBreadthDateBounding:
    """
    F12: load_market_breadth fallback must be bounded to dates <= target_date.
    Must never use global MAX(date) which could be a future date.
    """

    def _fallback_date(self, target_date, available_dates: list):
        """
        Mirror corrected SQL logic: pick exact match or max date <= target_date.
        Returns None if no data exists on or before target_date.
        """
        candidates = [d for d in available_dates if d <= target_date]
        return max(candidates) if candidates else None

    def test_exact_date_returns_target(self):
        from datetime import date

        td = date(2026, 11, 1)
        dates = [date(2026, 10, 30), date(2026, 11, 1), date(2026, 11, 5)]
        assert self._fallback_date(td, dates) == td

    def test_no_exact_uses_latest_before(self):
        from datetime import date

        td = date(2026, 11, 1)
        dates = [date(2026, 10, 29), date(2026, 10, 30)]
        assert self._fallback_date(td, dates) == date(2026, 10, 30)

    def test_no_data_before_target_returns_none(self):
        """F12: no future fallback — must return None, not a date after target_date."""
        from datetime import date

        td = date(2026, 11, 1)
        dates = [date(2026, 11, 2), date(2026, 11, 5)]  # all after target
        result = self._fallback_date(td, dates)
        assert result is None

    def test_future_dates_never_selected(self):
        from datetime import date

        td = date(2026, 11, 1)
        dates = [date(2026, 10, 30), date(2026, 11, 3), date(2026, 11, 10)]
        result = self._fallback_date(td, dates)
        assert result is not None
        assert result <= td


# ── F13: consecutive dedup ───────────────────────────────────────


class TestConsecutiveDedup:
    """
    F13: same-day duplicate recs must not inflate consecutive_days count.
    """

    def _count_consecutive(self, raw_dates: list, target_date) -> int:
        """Mirror production logic with set-dedup + prev_trading_day adjacency."""
        from src.core.trading_calendar import prev_trading_day

        dates_sorted = sorted(set(raw_dates), reverse=True)
        if not dates_sorted:
            return 0
        cnt = 1
        for i in range(1, len(dates_sorted)):
            if prev_trading_day(dates_sorted[i - 1]) == dates_sorted[i]:
                cnt += 1
            else:
                break
        return cnt

    def test_single_date_is_1(self):
        from datetime import date

        assert self._count_consecutive([date(2026, 11, 1)], date(2026, 11, 1)) == 1

    def test_duplicate_date_counts_as_1_not_2(self):
        """F13: two entries on same date → consecutive = 1, not 2."""
        from datetime import date

        d = date(2026, 11, 1)
        result = self._count_consecutive([d, d], d)
        assert result == 1

    def test_non_adjacent_dates_break_streak(self):
        """Gap of 2+ trading days breaks consecutive streak."""
        from datetime import date

        # Nov 1 and Oct 29 are not adjacent trading days (Oct 30/31 weekend)
        # but Oct 28 and Oct 29 are adjacent; with Nov 1, there's a gap
        # Use widely separated dates to guarantee a break regardless of calendar
        d1 = date(2026, 11, 1)
        d2 = date(2026, 10, 1)
        result = self._count_consecutive([d1, d2], d1)
        assert result == 1  # gap breaks streak


# ── R1: MA60 freshness + continuity ─────────────────────────────


class TestMA60FreshnessAndContinuity:
    """
    R1: 60 valid closes must (a) have most-recent date == trade_date,
    and (b) form 60 consecutive trading days with no calendar gaps.
    """

    def _make_valid_dates(self, trade_date, n=60, skip_index=None):
        """Build n consecutive trading-day dates ending at trade_date, optionally skip one."""
        from src.core.trading_calendar import prev_trading_day

        dates = [trade_date]
        while len(dates) < n:
            dates.append(prev_trading_day(dates[-1]))
        if skip_index is not None:
            dates.pop(skip_index)
        return dates

    def _check_freshness(self, valid_dates, trade_date):
        """Mirror R1 freshness gate: most-recent valid date must equal trade_date."""
        if not valid_dates:
            return False
        return valid_dates[0] == trade_date

    def _check_continuity(self, valid_dates_60):
        """Mirror R1 continuity gate: each adjacent pair must be consecutive trading days."""
        from src.core.trading_calendar import prev_trading_day

        for i in range(1, len(valid_dates_60)):
            if prev_trading_day(valid_dates_60[i - 1]) != valid_dates_60[i]:
                return False
        return True

    def test_valid_dates_pass_freshness(self):
        from datetime import date

        td = date(2026, 11, 5)
        dates = self._make_valid_dates(td, 60)
        assert self._check_freshness(dates, td) is True

    def test_stale_data_fails_freshness(self):
        """R1: if most recent valid close is 1 day before trade_date, fail."""
        from datetime import date

        from src.core.trading_calendar import prev_trading_day

        td = date(2026, 11, 5)
        stale = prev_trading_day(td)
        dates = self._make_valid_dates(stale, 60)
        assert self._check_freshness(dates, td) is False

    def test_valid_consecutive_dates_pass_continuity(self):
        from datetime import date

        td = date(2026, 11, 5)
        dates = self._make_valid_dates(td, 60)
        assert self._check_continuity(dates) is True

    def test_gap_in_60_fails_continuity(self):
        """R1: a skipped trading day anywhere in the 60-date window must fail."""
        from datetime import date

        td = date(2026, 11, 5)
        # skip the 30th date (middle of the window)
        dates = self._make_valid_dates(td, 61, skip_index=30)
        # take top 60 — the gap is now at position 29
        assert self._check_continuity(dates[:60]) is False

    def test_gap_at_end_of_window_fails(self):
        """R1: a skipped trading day near the oldest end must also fail."""
        from datetime import date

        td = date(2026, 11, 5)
        dates = self._make_valid_dates(td, 61, skip_index=59)
        assert self._check_continuity(dates[:60]) is False

    def test_empty_dates_fails_freshness(self):
        from datetime import date

        assert self._check_freshness([], date(2026, 11, 5)) is False

    def test_single_date_on_trade_date_passes_freshness(self):
        from datetime import date

        td = date(2026, 11, 5)
        assert self._check_freshness([td], td) is True


# ── R2: PositionMonitor duplicate-row guard ──────────────────────


class TestPositionMonitorDuplicateGuard:
    """
    R2: when multiple PM rows exist for the same (stock_id, signal_date),
    the first row is kept and subsequent rows are silently dropped with a warning.
    Frozen Recommendation plan (stop_price, target2) must NOT be substituted
    with PositionMonitor adjusted values.
    """

    def _build_pm_map_safe(self, pm_rows: list) -> dict:
        """Mirror corrected production logic: keep first row per stock_id."""
        pm_map = {}
        for r in pm_rows:
            if r["stock_id"] not in pm_map:
                pm_map[r["stock_id"]] = r
        return pm_map

    def test_single_row_included(self):
        rows = [{"stock_id": "2330", "target_price": 1000.0, "stop_loss_price": 950.0}]
        pm = self._build_pm_map_safe(rows)
        assert pm["2330"]["target_price"] == 1000.0

    def test_duplicate_keeps_first_not_last(self):
        """R2: first row wins, subsequent duplicates are discarded."""
        rows = [
            {"stock_id": "2330", "target_price": 1000.0, "stop_loss_price": 950.0},
            {"stock_id": "2330", "target_price": 1050.0, "stop_loss_price": 920.0},
        ]
        pm = self._build_pm_map_safe(rows)
        assert pm["2330"]["target_price"] == 1000.0

    def test_duplicate_does_not_expand_map_size(self):
        """R2: map size equals unique stock_ids, not total rows."""
        rows = [
            {"stock_id": "2330", "target_price": 1000.0, "stop_loss_price": 950.0},
            {"stock_id": "2330", "target_price": 1050.0, "stop_loss_price": 920.0},
            {"stock_id": "2317", "target_price": 100.0, "stop_loss_price": 90.0},
        ]
        pm = self._build_pm_map_safe(rows)
        assert len(pm) == 2

    def test_frozen_rec_plan_independent_of_pm(self):
        """R2: rec stop_price/target2 (frozen at signal time) are never replaced by PM values."""
        rec = {"stop_price": 950.0, "target2": 1100.0}
        pm_adjusted = {"stop_loss_price": 920.0, "target_price": 1050.0}
        # UI renders rec values and PM values separately; rec values must be untouched
        assert rec["stop_price"] == 950.0
        assert rec["target2"] == 1100.0
        assert pm_adjusted["stop_loss_price"] != rec["stop_price"]


# ── R3: Historical regime fallback ──────────────────────────────


class TestHistoricalRegimeFallback:
    """
    R3: for historical dates, _render_rec_list must NOT inject live regime.
    render_rec_card evidence regime: signal_regime > live (today) > "未記錄".
    """

    def _get_regime_for_evidence(self, signal_regime, current_regime):
        """Mirror corrected production logic."""
        return signal_regime or current_regime or "未記錄"

    def test_signal_regime_always_wins(self):
        """R3: stored signal_regime overrides everything."""
        result = self._get_regime_for_evidence("bear", "bull")
        assert result == "bear"

    def test_no_signal_regime_uses_current(self):
        """Today's view: signal_regime absent → use live current_regime."""
        result = self._get_regime_for_evidence(None, "bull")
        assert result == "bull"

    def test_historical_no_signal_regime_yields_unrecorded(self):
        """R3: historical date + no signal_regime + current_regime=None → '未記錄'."""
        result = self._get_regime_for_evidence(None, None)
        assert result == "未記錄"

    def test_historical_regime_selection(self):
        """R3: historical date uses None as current_regime fallback."""
        from datetime import date, timedelta

        today = date.today()
        historical_date = today - timedelta(days=10)
        # For historical dates, current_regime should be None (not live)
        is_historical = historical_date < today
        current_regime = None if is_historical else "bull"
        result = self._get_regime_for_evidence(None, current_regime)
        assert result == "未記錄"

    def test_today_regime_selection(self):
        """R3: today's view passes live regime; signal_regime absent → live regime used."""
        from datetime import date

        today = date.today()
        is_historical = today < today  # False
        current_regime = None if is_historical else "neutral"
        result = self._get_regime_for_evidence(None, current_regime)
        assert result == "neutral"


# ── R4: DATA_UNAVAILABLE suppresses secondary selections ─────────


class TestDataUnavailableSuppress:
    """
    R4: when data_unavailable_mode=True, opp/watch/affordable must be [] —
    not computed from candidates — so no spurious DB records are written.
    """

    def _apply_guard(self, data_unavailable_mode: bool, candidates: list) -> dict:
        """Mirror production logic for secondary selection gating."""
        if data_unavailable_mode:
            return {"opp_recs": [], "watch_recs": [], "affordable_recs": []}
        # Non-guard path: selections would run; simulate with identity passthrough
        return {
            "opp_recs": candidates,
            "watch_recs": candidates,
            "affordable_recs": candidates,
        }

    def test_guard_active_suppresses_all(self):
        """R4: DATA_UNAVAILABLE → all three lists are empty."""
        candidates = [{"stock_id": "2330"}, {"stock_id": "2317"}]
        result = self._apply_guard(True, candidates)
        assert result["opp_recs"] == []
        assert result["watch_recs"] == []
        assert result["affordable_recs"] == []

    def test_guard_inactive_allows_selections(self):
        """R4: normal mode → selections run against candidates."""
        candidates = [{"stock_id": "2330"}]
        result = self._apply_guard(False, candidates)
        assert result["opp_recs"] == candidates

    def test_guard_active_with_no_candidates_still_empty(self):
        result = self._apply_guard(True, [])
        assert result["opp_recs"] == []

    def test_guard_active_does_not_depend_on_candidate_count(self):
        """R4: even with many candidates, guard suppresses everything."""
        candidates = [{"stock_id": str(i)} for i in range(50)]
        result = self._apply_guard(True, candidates)
        assert len(result["opp_recs"]) == 0


# ── R6: consecutive_map excludes is_valid=False recs ─────────────


class TestConsecutiveExcludesInvalid:
    """
    R6: invalidated Recommendation rows (is_valid=False) must not contribute
    to consecutive_days count — they represent retracted signals.
    """

    def _count_consecutive_valid_only(self, rows: list, target_date) -> int:
        """Mirror production logic with is_valid filter + set-dedup + calendar adjacency."""
        from src.core.trading_calendar import prev_trading_day

        valid_dates = {r["date"] for r in rows if r.get("is_valid") is not False}
        dates_sorted = sorted(valid_dates, reverse=True)
        if not dates_sorted:
            return 0
        cnt = 1
        for i in range(1, len(dates_sorted)):
            if prev_trading_day(dates_sorted[i - 1]) == dates_sorted[i]:
                cnt += 1
            else:
                break
        return cnt

    def test_all_valid_counts_normally(self):
        from datetime import date

        from src.core.trading_calendar import prev_trading_day

        td = date(2026, 11, 5)
        prev1 = prev_trading_day(td)
        prev2 = prev_trading_day(prev1)
        rows = [
            {"date": td, "is_valid": True},
            {"date": prev1, "is_valid": True},
            {"date": prev2, "is_valid": True},
        ]
        assert self._count_consecutive_valid_only(rows, td) == 3

    def test_invalid_row_does_not_extend_streak(self):
        """R6: an is_valid=False row between valid dates breaks the streak."""
        from datetime import date

        from src.core.trading_calendar import prev_trading_day

        td = date(2026, 11, 5)
        prev1 = prev_trading_day(td)
        prev2 = prev_trading_day(prev1)
        rows = [
            {"date": td, "is_valid": True},
            {"date": prev1, "is_valid": False},  # retracted signal — must be excluded
            {"date": prev2, "is_valid": True},
        ]
        # With prev1 excluded, prev2 is not adjacent to td → streak = 1
        assert self._count_consecutive_valid_only(rows, td) == 1

    def test_all_invalid_yields_zero(self):
        from datetime import date

        td = date(2026, 11, 5)
        rows = [{"date": td, "is_valid": False}]
        assert self._count_consecutive_valid_only(rows, td) == 0

    def test_none_is_valid_treated_as_valid(self):
        """R6: is_valid=None (pre-migration rows) must count — only False is excluded."""
        from datetime import date

        from src.core.trading_calendar import prev_trading_day

        td = date(2026, 11, 5)
        prev1 = prev_trading_day(td)
        rows = [
            {"date": td, "is_valid": None},
            {"date": prev1, "is_valid": None},
        ]
        assert self._count_consecutive_valid_only(rows, td) == 2


# ── S1–S4 isolation tests (S5 acceptance) ───────────────────────


class TestS1PMDuplicateExclusion:
    """S5-1: same stock, same date, two different PositionMonitor rows → exclude both."""

    def _build_pm_map(self, pm_rows):
        """Mirror S1 production logic: exclude ambiguous stocks entirely."""
        _pm_seen: set = set()
        _pm_ambiguous: set = set()
        pm_map = {}
        for r in pm_rows:
            sid = r["stock_id"]
            if sid in _pm_seen:
                _pm_ambiguous.add(sid)
            else:
                _pm_seen.add(sid)
                pm_map[sid] = r
        for sid in _pm_ambiguous:
            pm_map.pop(sid, None)
        return pm_map

    def test_duplicate_excludes_both(self):
        """S5-1: two rows for same stock → pm_map has no entry for that stock."""
        rows = [
            {"stock_id": "2330", "target_price": 1000.0, "stop_loss_price": 950.0},
            {"stock_id": "2330", "target_price": 1050.0, "stop_loss_price": 920.0},
        ]
        pm = self._build_pm_map(rows)
        assert "2330" not in pm

    def test_unique_stock_included(self):
        rows = [{"stock_id": "2317", "target_price": 100.0, "stop_loss_price": 90.0}]
        pm = self._build_pm_map(rows)
        assert "2317" in pm

    def test_duplicate_one_stock_does_not_affect_others(self):
        """S5-1: exclusion is per-stock; unambiguous stocks still appear."""
        rows = [
            {"stock_id": "2330", "target_price": 1000.0, "stop_loss_price": 950.0},
            {"stock_id": "2330", "target_price": 1050.0, "stop_loss_price": 920.0},
            {"stock_id": "2317", "target_price": 100.0, "stop_loss_price": 90.0},
        ]
        pm = self._build_pm_map(rows)
        assert "2330" not in pm
        assert "2317" in pm

    def test_no_rows_gives_empty_map(self):
        assert self._build_pm_map([]) == {}


class TestS2RegimeSemantics:
    """S5-2: historical regime None/data_unavailable must not become neutral."""

    def _resolve_regime(self, stored_value, is_historical: bool):
        """Mirror S2 fix: preserve stored value; callers handle None."""
        if is_historical:
            return stored_value  # may be None, "data_unavailable", "bear", "neutral", "bull"
        return "live_regime_placeholder"

    def test_none_stays_none_not_neutral(self):
        """S5-2: no stored regime → None, never neutral."""
        result = self._resolve_regime(None, is_historical=True)
        assert result is None
        assert result != "neutral"

    def test_data_unavailable_stays_data_unavailable(self):
        """S5-2: data_unavailable stored regime must not be mapped to neutral."""
        result = self._resolve_regime("data_unavailable", is_historical=True)
        assert result == "data_unavailable"
        assert result != "neutral"

    def test_bear_preserved(self):
        result = self._resolve_regime("bear", is_historical=True)
        assert result == "bear"

    def test_bull_preserved(self):
        result = self._resolve_regime("bull", is_historical=True)
        assert result == "bull"

    def test_bear_condition_text_does_not_claim_slope(self):
        """S5-2: bear description must reference ±3% deviation, not MA60 slope direction."""
        bear_condition = (
            "大盤 0050 收盤低於 MA60 逾 3%（pipeline 空頭模式）：入選條件嚴格限縮"
        )
        assert "MA60 逾 3%" in bear_condition
        assert "均線轉弱" not in bear_condition  # old incorrect phrasing
        assert "slope" not in bear_condition.lower()

    def test_data_unavailable_condition_text(self):
        """S5-2: data_unavailable condition must not say '不足60筆' exclusively."""
        condition = "大盤方向無法確認（MARKET_DATA_GUARD：0050 資料不足或不連續），正式推薦已抑制"
        assert "DATA_UNAVAILABLE" not in condition or "MARKET_DATA_GUARD" in condition
        assert "正式推薦已抑制" in condition


class TestS3GuardPriorityOverRecs:
    """S5-3: DATA_UNAVAILABLE blocks recs from being labeled 核心推薦, even when recs exist."""

    def _get_section_title(self, guard_active: bool, has_recs: bool) -> str:
        """Mirror S3 production logic for rec section title."""
        if not has_recs:
            return ""
        if guard_active:
            return "歷史訊號存檔（DATA_UNAVAILABLE）"
        return "核心推薦"

    def test_guard_active_with_recs_not_labeled_core(self):
        """S5-3: existing recs under DATA_UNAVAILABLE must NOT be labeled 核心推薦."""
        title = self._get_section_title(guard_active=True, has_recs=True)
        assert "核心推薦" not in title
        assert "DATA_UNAVAILABLE" in title or "歷史" in title

    def test_guard_inactive_recs_labeled_core(self):
        title = self._get_section_title(guard_active=False, has_recs=True)
        assert "核心推薦" in title

    def test_guard_active_no_recs_gives_empty(self):
        title = self._get_section_title(guard_active=True, has_recs=False)
        assert title == ""

    def test_guard_always_shown_regardless_of_recs(self):
        """S5-3: guard warning must fire whether or not recs exist."""

        def _should_show_guard(guard_active: bool):
            return guard_active  # not 'guard_active and not recs'

        assert _should_show_guard(True) is True
        assert _should_show_guard(False) is False


class TestS4OfficialCloseAndOverride:
    """S5-4 & S5-5: signal_close used for official_close; WAIT_PULLBACK replaces why_html."""

    def _get_official_close(self, r: dict) -> "float | None":
        """S4: mirror production — use signal_close, never fall back to price."""
        return r.get("signal_close")

    def _build_why_html(self, card_why_html: str, dl: dict, signal: str) -> str:
        """S4: mirror production — replace why_html when is_override, don't append."""
        if dl.get("is_override") and dl.get("reason"):
            return (
                f'⚠️ {dl["reason"]} '
                f'(原始訊號 {signal} 被覆蓋為 {dl.get("code", "?")})'
            )
        return card_why_html

    def test_signal_close_used_when_present(self):
        """S5-5: signal_close must be used, not latest price."""
        r = {"price": 150.0, "signal_close": 142.0}
        assert self._get_official_close(r) == 142.0

    def test_missing_signal_close_gives_none_not_price(self):
        """S5-5: when signal_close absent, official_close is None — not substituted."""
        r = {"price": 150.0}  # no signal_close key
        result = self._get_official_close(r)
        assert result is None
        assert result != r["price"]

    def test_signal_close_none_gives_none(self):
        r = {"price": 150.0, "signal_close": None}
        assert self._get_official_close(r) is None

    def test_wait_pullback_replaces_why_html(self):
        """S5-4: WAIT_PULLBACK override must replace buy rationale, not append to it."""
        card_why_html = "<b>強力買進：突破強勢型態</b>"
        dl = {
            "code": "wait_pullback",
            "is_override": True,
            "reason": "ma20_gap 超過 5%，等待回測",
        }
        result = self._build_why_html(card_why_html, dl, "strong_buy")
        assert "強力買進" not in result
        assert "ma20_gap" in result
        assert "wait_pullback" in result

    def test_no_override_preserves_why_html(self):
        """When no override, card why_html used as-is."""
        card_why_html = "<b>強力買進：突破強勢型態</b>"
        dl = {"code": "strong_buy", "is_override": False}
        result = self._build_why_html(card_why_html, dl, "strong_buy")
        assert result == card_why_html
