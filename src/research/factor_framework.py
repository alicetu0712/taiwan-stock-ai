"""
factor_framework.py — AI 因子研究框架

定義：
  - FactorDefinition：因子規格（factor_id, version, computation, missing_treatment, hypothesis）
  - FACTOR_CATALOG：12 個財務/籌碼/技術因子
  - ComparisonSpec：M0/M1/M2/M3 比較規格
  - ModelSpec：單一策略模型描述

Forward-safety 規則：
  - FactorSnapshot 快照只在進場日（factor_date）寫入一次
  - 禁止事後回填歷史快照
  - 所有因子計算只能使用 factor_date 當日或之前已公開的資料
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class FactorDefinition:
    """單一因子的完整規格。"""

    factor_id: str
    name: str
    version: str
    category: str
    computation: str
    missing_treatment: str
    hypothesis: str
    unit: str = ""
    lower_is_better: bool = False


# ── 12 因子目錄 ───────────────────────────────────────────────

FACTOR_CATALOG: Dict[str, FactorDefinition] = {
    # ── 基本面因子 ─────────────────────────────────────────────────
    "F01": FactorDefinition(
        factor_id="F01",
        name="TTM EPS",
        version="v1",
        category="fundamental",
        computation="過去12個月每股稅後盈餘（使用最新公布的四季累加）",
        missing_treatment="fill_zero_flag",
        hypothesis="TTM EPS > 0 是基本獲利門檻；較高 EPS 與較佳中期績效正相關",
        unit="TWD/share",
    ),
    "F02": FactorDefinition(
        factor_id="F02",
        name="ROE（最近年報）",
        version="v1",
        category="fundamental",
        computation="最近一個完整年報的股東權益報酬率 = 稅後淨利 / 平均股東權益",
        missing_treatment="fill_median_by_industry",
        hypothesis="高 ROE（>15%）公司在牛市中趨勢延續性較強",
        unit="%",
    ),
    "F03": FactorDefinition(
        factor_id="F03",
        name="月營收 YoY 成長率",
        version="v1",
        category="fundamental",
        computation="最新月營收相對同期的年增率（%）",
        missing_treatment="fill_zero_flag",
        hypothesis="月營收 YoY > 10% 的公司在接下來 20 TD 表現優於大盤",
        unit="%",
    ),
    "F04": FactorDefinition(
        factor_id="F04",
        name="毛利率",
        version="v1",
        category="fundamental",
        computation="最近季報的毛利率 = 毛利 / 營收",
        missing_treatment="fill_median_by_industry",
        hypothesis="毛利率持續高於行業中位數的公司具有定價能力護城河",
        unit="%",
    ),
    "F05": FactorDefinition(
        factor_id="F05",
        name="負債比率",
        version="v1",
        category="fundamental",
        computation="最近季報負債比率 = 總負債 / 總資產",
        missing_treatment="fill_median_by_industry",
        hypothesis="負債比率 > 60% 是財務壓力警示，高槓桿公司在市場修正時跌幅較大",
        unit="%",
        lower_is_better=True,
    ),
    # ── 籌碼因子 ──────────────────────────────────────────────────
    "F06": FactorDefinition(
        factor_id="F06",
        name="外資 5 日累積買超",
        version="v1",
        category="chip",
        computation="過去 5 個交易日外資累積買超股數（正為買超，負為賣超）",
        missing_treatment="fill_zero",
        hypothesis="外資連續 5 日買超的股票在接下來 10 TD 有正向動能",
        unit="千股",
    ),
    "F07": FactorDefinition(
        factor_id="F07",
        name="投信 5 日累積買超",
        version="v1",
        category="chip",
        computation="過去 5 個交易日投信累積買超股數",
        missing_treatment="fill_zero",
        hypothesis="投信買超通常與基本面研究深度相關，具有資訊優勢",
        unit="千股",
    ),
    "F08": FactorDefinition(
        factor_id="F08",
        name="三大法人 1 日淨買超",
        version="v1",
        category="chip",
        computation="當日三大法人合計買超股數（外資 + 投信 + 自營商）",
        missing_treatment="fill_zero",
        hypothesis="三大法人單日大幅淨買超（> 1 萬張）當日動能延續至次日",
        unit="千股",
    ),
    # ── 技術因子 ──────────────────────────────────────────────────
    "F09": FactorDefinition(
        factor_id="F09",
        name="MA20 乖離率",
        version="v1",
        category="technical",
        computation="(收盤 - MA20) / MA20 × 100%",
        missing_treatment="fill_zero_flag",
        hypothesis="輕微正乖離（+2% 到 +8%）是突破起跑點；過度乖離（>15%）是追高風險",
        unit="%",
    ),
    "F10": FactorDefinition(
        factor_id="F10",
        name="成交量比（近 5 日均量）",
        version="v1",
        category="technical",
        computation="今日成交量 / 過去 5 日平均成交量",
        missing_treatment="fill_one",
        hypothesis="量比 > 1.5 配合價格突破是有效突破信號",
        unit="ratio",
    ),
    "F11": FactorDefinition(
        factor_id="F11",
        name="RSI14",
        version="v1",
        category="technical",
        computation="14 日 RSI（Wilder's RSI）",
        missing_treatment="fill_fifty_flag",
        hypothesis="RSI 50-70 為多頭動能區間；RSI < 30 是超賣反彈機會",
        unit="0-100",
    ),
    "F12": FactorDefinition(
        factor_id="F12",
        name="52 週相對強度",
        version="v1",
        category="technical",
        computation="(收盤 - 52週低點) / (52週高點 - 52週低點)，值域 0-1",
        missing_treatment="fill_zero_flag",
        hypothesis="強勢股（相對強度 > 0.7）的中期動能持續性優於弱勢股",
        unit="0-1",
    ),
}


@dataclass
class ModelSpec:
    """單一策略模型規格（用於 M0-M3 比較）。"""

    model_id: str
    name: str
    description: str
    signal_source: str
    entry_rule: str
    factors_used: List[str] = field(default_factory=list)


@dataclass
class ComparisonSpec:
    """
    M0/M1/M2/M3 比較規格。

    設計原則：
    - 相同機會宇宙（opportunity universe）：所有模型從同一個 OPP 集合中選股
    - 相同交易成本：買 0.1425% + 賣 0.4425%（含稅）
    - 相同基準：加權指數（0050 作為 proxy）
    - 相同評估窗口：20 TD 和 60 TD
    - Cluster-aware CI：同一股票在不同日期的信號使用 jackknife 估計
    """

    opportunity_universe: str = "candidate_strategy_signals WHERE strategy_id='OPP'"
    benchmark_proxy: str = "0050"
    evaluation_windows_td: List[int] = field(default_factory=lambda: [20, 60])
    trading_cost_buy_pct: float = 0.001425
    trading_cost_sell_pct: float = 0.004425
    min_mature_for_inference: int = 30
    ci_method: str = "jackknife"
    ci_confidence: float = 0.95
    models: List[ModelSpec] = field(default_factory=list)


def build_default_comparison() -> ComparisonSpec:
    """回傳標準 M0-M3 比較規格。"""
    return ComparisonSpec(
        models=[
            ModelSpec(
                model_id="M0",
                name="機會宇宙基準",
                description="純機會宇宙（OPP）等權買入，無任何篩選",
                signal_source="OPP",
                entry_rule="等權買入所有 OPP 信號",
                factors_used=[],
            ),
            ModelSpec(
                model_id="M1",
                name="V8.0 規則篩選（現行）",
                description="現行 V8.0 規則篩選：breakout + near_breakout 型態 + score >= 65",
                signal_source="C1,C2,C3",
                entry_rule="V8.0 信號且 setup_type in (breakout, near_breakout)",
                factors_used=["F09", "F10", "F11"],
            ),
            ModelSpec(
                model_id="M2",
                name="基本面強化篩選",
                description="在 M1 基礎上加入財務品質篩選（F01 EPS > 0, F02 ROE > 10%, F03 月營收 YoY > 0）",
                signal_source="C1,C2,C3",
                entry_rule="M1 條件 AND F01>0 AND F02>10 AND F03>0",
                factors_used=["F01", "F02", "F03", "F09", "F10", "F11"],
            ),
            ModelSpec(
                model_id="M3",
                name="籌碼強化篩選",
                description="在 M1 基礎上加入法人動向（F06 外資5日買超 > 0, F08 當日三大法人 > 0）",
                signal_source="C1,C2,C3",
                entry_rule="M1 條件 AND F06>0 AND F08>0",
                factors_used=["F06", "F07", "F08", "F09", "F10", "F11"],
            ),
        ]
    )


def get_factor(factor_id: str) -> Optional[FactorDefinition]:
    """按 factor_id 取得因子定義。"""
    return FACTOR_CATALOG.get(factor_id)


def list_factors_by_category(category: str) -> List[FactorDefinition]:
    """列出指定類別的所有因子。"""
    return [f for f in FACTOR_CATALOG.values() if f.category == category]
