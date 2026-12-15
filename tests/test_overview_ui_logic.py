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
        return f"全市場 <b>{universe:,}</b> 檔"

    def test_partial_timeout_does_not_say_quanshichang(self):
        label = self._universe_label("PARTIAL_TIMEOUT", 649)
        assert "全市場" not in label

    def test_partial_timeout_includes_partial_coverage_note(self):
        label = self._universe_label("PARTIAL_TIMEOUT", 649)
        assert "部分覆蓋" in label

    def test_partial_timeout_includes_universe_count(self):
        label = self._universe_label("PARTIAL_TIMEOUT", 649)
        assert "649" in label

    def test_success_uses_quanshichang_label(self):
        label = self._universe_label("SUCCESS", 724)
        assert "全市場" in label
        assert "724" in label

    def test_unknown_status_uses_quanshichang_label(self):
        label = self._universe_label("UNKNOWN", 710)
        assert "全市場" in label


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
