"""
rr_calculator.py — 共用風險報酬比（R/R）計算（B M1-M10）

目的（B 驗收）：
  先前 R/R 在多處 inline 計算（main._compute_rr、overview 交易計畫、
  live_entry_service.live_rr），且皆為「毛 R/R」；淨額另由 backtest_service 以
  ROUND_TRIP_COST 分開處理。本模組提供單一共用函式，同時回傳毛 / 淨 R/R，
  供 Decision Center、Live Entry、Backtest 一致使用。

定義：
  risk        = entry - stop            （每股風險，須 > 0）
  reward_gross = target - entry          （每股毛報酬）
  reward_net   = target - entry - 來回成本（每股淨報酬）
    其中來回成本 = entry * round_trip_cost_pct / 100
  rr_gross = reward_gross / risk
  rr_net   = reward_net   / risk

不修改任何策略門檻或模型權重；僅為計算與顯示的共用工具。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# 與 backtest_service.ROUND_TRIP_COST 一致的保守來回成本（%）。
DEFAULT_ROUND_TRIP_COST_PCT = 0.585


@dataclass(frozen=True)
class RRResult:
    """毛 / 淨 R/R 計算結果。"""

    rr_gross: Optional[float]
    rr_net: Optional[float]
    risk_per_share: Optional[float]
    reward_gross_per_share: Optional[float]
    reward_net_per_share: Optional[float]
    round_trip_cost_pct: float


def compute_rr(
    entry: Optional[float],
    stop: Optional[float],
    target: Optional[float],
    *,
    round_trip_cost_pct: float = DEFAULT_ROUND_TRIP_COST_PCT,
) -> RRResult:
    """計算毛 / 淨 R/R。輸入無效（None、risk<=0）時回傳 None 欄位。

    Args:
        entry:  進場價（或即時價，供 live R/R 使用）
        stop:   停損價
        target: 目標價（通常 target1）
        round_trip_cost_pct: 來回交易成本（%），預設 0.585

    Returns:
        RRResult（毛/淨 R/R 及每股明細）
    """
    try:
        e, s, t = float(entry), float(stop), float(target)
    except (TypeError, ValueError):
        return RRResult(None, None, None, None, None, round_trip_cost_pct)

    risk = e - s
    if risk <= 0:
        return RRResult(None, None, None, None, None, round_trip_cost_pct)

    cost_per_share = e * round_trip_cost_pct / 100.0
    reward_gross = t - e
    reward_net = reward_gross - cost_per_share

    rr_gross = round(reward_gross / risk, 2)
    rr_net = round(reward_net / risk, 2)
    return RRResult(
        rr_gross=rr_gross,
        rr_net=rr_net,
        risk_per_share=round(risk, 4),
        reward_gross_per_share=round(reward_gross, 4),
        reward_net_per_share=round(reward_net, 4),
        round_trip_cost_pct=round_trip_cost_pct,
    )


def compute_rr_gross(
    entry: Optional[float], stop: Optional[float], target: Optional[float]
) -> Optional[float]:
    """Backward-compatible helper: returns gross R/R only (matches old _compute_rr)."""
    return compute_rr(entry, stop, target).rr_gross
