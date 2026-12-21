"""
position_analysis_engine.py — 持倉狀態分析核心引擎 v2.0

職責：
  接收已 enriched 的持倉 dict（含股價、MA、交易計畫快照），
  回傳結構化 PositionState。

設計原則：
  - Pure function：不查 DB，不依賴 Streamlit。
  - 無 UI import：可供 snapshot service、position UI、live monitor 共用。
  - Fail-closed：有效報價觸及停損 → STOP_TRIGGERED，即使其他資料缺失。
  - 過期報價不偽裝：stale price ≠ 即時停損觸發。
  - 不捏造：缺少計畫時顯示 NO_PLAN，不推估停損停利。
  - MA20<MA60 或距停損<3% 是技術警戒，非正式賣出規則。

狀態優先順序（高 → 低）：
  1. DATA_INSUFFICIENT  — 無有效報價（None 或 stale）
  2. STOP_TRIGGERED     — cp ≤ stop（有效報價）
  3. AT_T2              — cp ≥ t2（有效報價）
  4. AT_T1              — cp ≥ t1（有效報價）
  5. ELEVATED_ALERT     — 距停損 ≤ 3% 或 MA20<MA60（技術警戒，非 SELL 規則）
  6. ACTIVE             — cp ≥ mwac，MA20≥MA60
  7. HOLD_OBSERVE       — cp < mwac（但停損未觸發）
  8. NO_PLAN            — 無 stop 且無 t1
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

DECISION_RULE_VERSION = "v2.0"

# 距停損警戒閾值（百分比，可調整）
NEAR_STOP_ALERT_PCT: float = 3.0


# ── State codes ────────────────────────────────────────────────────────────────


class Code:
    DATA_INSUFFICIENT = "DATA_INSUFFICIENT"
    STOP_TRIGGERED = "STOP_TRIGGERED"
    AT_T2 = "AT_T2"
    AT_T1 = "AT_T1"
    ELEVATED_ALERT = "ELEVATED_ALERT"
    ACTIVE = "ACTIVE"
    HOLD_OBSERVE = "HOLD_OBSERVE"
    NO_PLAN = "NO_PLAN"


_LABEL_MAP = {
    Code.DATA_INSUFFICIENT: ("⚪", "資料不足", "#9e9e9e", "#f5f5f5"),
    Code.STOP_TRIGGERED: ("🔴", "停損條件觸發", "#c62828", "#ffebee"),
    Code.AT_T2: ("🏆", "第二停利條件觸發", "#1b5e20", "#e8f5e9"),
    Code.AT_T1: ("🎯", "第一停利條件觸發", "#2e7d32", "#e8f5e9"),
    Code.ELEVATED_ALERT: ("📉", "提高警戒", "#e65100", "#fff3e0"),
    Code.ACTIVE: ("🟢", "趨勢維持", "#1565c0", "#e3f2fd"),
    Code.HOLD_OBSERVE: ("🔵", "持有觀察", "#6a1b9a", "#f3e5f5"),
    Code.NO_PLAN: ("🔵", "尚無完整交易計畫", "#546e7a", "#eceff1"),
}


@dataclass
class PositionState:
    code: str
    label: str
    icon: str
    color: str
    bg: str
    summary: str
    favorable: list = field(default_factory=list)
    risk: list = field(default_factory=list)
    next_watch: list = field(default_factory=list)
    exit_trigger: str = ""
    reason_codes: list = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    original_thesis_status: str = "CANNOT_VERIFY"
    data_quality: str = "PARTIAL"
    price_date: Optional[str] = None
    computed_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    )
    decision_rule_version: str = DECISION_RULE_VERSION
    # Delta vs previous snapshot (populated by snapshot service)
    prev_code: Optional[str] = None
    state_changed: bool = False


# ── Helpers ────────────────────────────────────────────────────────────────────


def _sf(x) -> Optional[float]:
    """Safe float conversion."""
    if x is None:
        return None
    try:
        import math

        f = float(x)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return None


def _pct(a: float, b: float) -> float:
    """(a - b) / b * 100"""
    return (a - b) / b * 100


def _dist_str(cp: float, price: float, label: str) -> str:
    pct = _pct(price, cp)
    return f"{label} {price:.2f}（距現價 {pct:+.1f}%）"


def _make_state(code: str, **kwargs) -> PositionState:
    icon, label, color, bg = _LABEL_MAP.get(code, ("⚪", code, "#888", "#f5f5f5"))
    return PositionState(
        code=code, label=label, icon=icon, color=color, bg=bg, **kwargs
    )


# ── Main engine function ───────────────────────────────────────────────────────


def compute_position_state(
    pos: dict,
    ta: Optional[dict] = None,
    today: Optional[date] = None,
    prev_snapshot: Optional[dict] = None,
) -> PositionState:
    """
    Compute PositionState from enriched position dict.

    Args:
        pos:           Output of enrich_positions_full() — contains stock price,
                       MA, effective_stop/t1/t2, price_stale, etc.
        ta:            Optional TA dict from _compute_technical_analysis().
                       Provides MA5/10, vol_ratio, support/resistance, rs_vs_0050.
        today:         Date for freshness calculation. Defaults to date.today().
        prev_snapshot: Optional previous day's snapshot dict for delta computation.

    Returns:
        PositionState — structured state with all required fields.
    """
    if today is None:
        today = date.today()

    cp = _sf(pos.get("current_price"))
    mwac = _sf(pos.get("avg_cost"))
    stop = _sf(pos.get("effective_stop"))
    t1 = _sf(pos.get("effective_t1"))
    t2 = _sf(pos.get("effective_t2"))
    ma20 = _sf(pos.get("ma20")) or (ta.get("ma20") if ta else None)
    ma60 = _sf(pos.get("ma60")) or (ta.get("ma60") if ta else None)
    ma20 = _sf(ma20)
    ma60 = _sf(ma60)
    stale = pos.get("price_stale")  # None = no data; True = stale; False = fresh
    p_date = pos.get("price_date")

    # ── Evidence bag ──────────────────────────────────────────────────────────
    evidence: dict = {}
    if cp is not None:
        evidence["current_price"] = cp
    if mwac is not None:
        evidence["avg_cost"] = mwac
    if stop is not None:
        evidence["stop_price"] = stop
    if t1 is not None:
        evidence["t1_price"] = t1
    if t2 is not None:
        evidence["t2_price"] = t2
    if ma20 is not None:
        evidence["ma20"] = ma20
    if ma60 is not None:
        evidence["ma60"] = ma60
    if ta and ta.get("available"):
        for k in ("ma5", "ma10", "vol_ratio", "support", "resistance", "rs_vs_0050"):
            v = ta.get(k)
            if v is not None:
                evidence[k] = v

    # ── Original thesis status ─────────────────────────────────────────────────
    snap = pos.get("original_plan")
    orig_thesis = _assess_thesis(pos, ta, snap)

    # ── Data quality ──────────────────────────────────────────────────────────
    dq = _data_quality(pos)

    # ── STATE MACHINE (priority order) ────────────────────────────────────────

    # 1. No valid price — DATA_INSUFFICIENT
    if cp is None or stale is True:
        reason = "股價資料不足" if cp is None else f"股價資料過期（最後：{p_date}）"
        state = _make_state(
            Code.DATA_INSUFFICIENT,
            summary=(
                f"{reason}，停損停利條件無法即時確認。"
                "依原始交易計畫的停損價執行出場判斷。"
            ),
            risk=[reason, "無法確認停損條件是否已達到"],
            next_watch=([f"停損 {stop:.2f}（需確認成交）" if stop else "確認最新股價"]),
            exit_trigger="依原始計畫停損；報價回復後重新確認",
            reason_codes=["PRICE_UNAVAILABLE" if cp is None else "PRICE_STALE"],
            evidence=evidence,
            original_thesis_status=orig_thesis,
            data_quality=dq,
            price_date=p_date,
        )
        return _add_delta(state, prev_snapshot)

    # 2. STOP_TRIGGERED — valid price at or below stop
    if stop and cp <= stop:
        dist = _pct(cp, stop)
        state = _make_state(
            Code.STOP_TRIGGERED,
            summary=(
                f"現價 {cp:.2f} 已觸及停損 {stop:.2f}（{dist:+.1f}%）。"
                "停損條件達到。價格觸及不等於實際成交，需您確認並操作。"
            ),
            favorable=[],
            risk=[
                f"現價 {cp:.2f} ≤ 停損 {stop:.2f}（{dist:+.1f}%）",
                "繼續持有承受超過原始風險敞口",
            ],
            next_watch=[
                f"停損 {stop:.2f} 是原始計畫出場點",
                f"均成本 {mwac:.2f}（回本需 {_pct(mwac, cp):+.1f}%）" if mwac else "",
            ],
            exit_trigger=f"已觸發：現價 {cp:.2f} ≤ 停損 {stop:.2f}",
            reason_codes=["STOP_TRIGGERED"],
            evidence=evidence,
            original_thesis_status=orig_thesis,
            data_quality=dq,
            price_date=p_date,
        )
        return _add_delta(state, prev_snapshot)

    # 3. AT_T2 — valid price at or above T2
    if t2 and cp >= t2:
        pct_vs_mwac = _pct(cp, mwac) if mwac else None
        state = _make_state(
            Code.AT_T2,
            summary=(
                f"第二停利 T2 {t2:.2f} 已達到（現價 {cp:.2f}）。"
                "依原始交易計畫可考慮全部出場。價格觸及不等於實際成交。"
            ),
            favorable=[
                f"T2 {t2:.2f} 已達到",
                f"持倉獲利 {pct_vs_mwac:+.1f}%（vs MWAC）" if pct_vs_mwac else "",
            ],
            risk=["達到目標後可能反轉，需確認是否依計畫出場"],
            next_watch=[f"T2 {t2:.2f} 是原始最終目標"],
            exit_trigger=f"已觸發：現價 {cp:.2f} ≥ T2 {t2:.2f}",
            reason_codes=["AT_T2"],
            evidence=evidence,
            original_thesis_status=orig_thesis,
            data_quality=dq,
            price_date=p_date,
        )
        return _add_delta(state, prev_snapshot)

    # 4. AT_T1 — valid price at or above T1 (but below T2)
    if t1 and cp >= t1:
        pct_vs_mwac = _pct(cp, mwac) if mwac else None
        state = _make_state(
            Code.AT_T1,
            summary=(
                f"第一停利 T1 {t1:.2f} 已達到（現價 {cp:.2f}）。"
                "依原始計畫可考慮部分出場，剩餘持倉目標 T2。"
                "價格觸及不等於實際成交。"
            ),
            favorable=[
                f"T1 {t1:.2f} 已達到",
                f"持倉獲利 {pct_vs_mwac:+.1f}%（vs MWAC）" if pct_vs_mwac else "",
            ],
            risk=[
                f"T2 {t2:.2f} 仍需再漲 {_pct(t2, cp):+.1f}%" if t2 else "",
                "部分出場後剩餘持倉仍面臨停損風險",
            ],
            next_watch=[
                f"T2 {t2:.2f}（下一目標）" if t2 else "",
                f"停損 {stop:.2f}（剩餘持倉保護）" if stop else "",
            ],
            exit_trigger=f"T1已觸發；下一目標 T2 {t2:.2f}" if t2 else "T1已觸發",
            reason_codes=["AT_T1"],
            evidence=evidence,
            original_thesis_status=orig_thesis,
            data_quality=dq,
            price_date=p_date,
        )
        return _add_delta(state, prev_snapshot)

    # 5. ELEVATED_ALERT — MA20<MA60 OR within 3% of stop (technical warning, not SELL rule)
    alert_reasons: list[str] = []
    alert_evidence: list[str] = []
    if stop and cp <= stop * (1 + NEAR_STOP_ALERT_PCT / 100):
        near_pct = _pct(cp, stop)
        alert_reasons.append("NEAR_STOP")
        alert_evidence.append(
            f"距停損 {near_pct:+.1f}%（停損 {stop:.2f}，警戒閾值 {NEAR_STOP_ALERT_PCT}%）"
        )
    if ma20 and ma60 and ma20 < ma60:
        alert_reasons.append("MA_BEARISH")
        alert_evidence.append(f"MA20 {ma20:.1f} < MA60 {ma60:.1f}（空頭排列）")

    if alert_reasons:
        pct_vs_mwac = _pct(cp, mwac) if mwac else None
        state = _make_state(
            Code.ELEVATED_ALERT,
            summary=(
                "。".join(alert_evidence)
                + "。此為技術警戒，不等同正式 SELL 訊號，不是已驗證的賣出策略。"
                "停損條件尚未觸發。"
            ),
            favorable=[
                (
                    f"停損 {stop:.2f} 仍高於現價（緩衝 {_pct(cp, stop):+.1f}%）"
                    if stop
                    else ""
                ),
                (
                    f"現價 {cp:.2f} 高於均成本（{pct_vs_mwac:+.1f}%）"
                    if pct_vs_mwac and pct_vs_mwac > 0
                    else ""
                ),
            ],
            risk=alert_evidence,
            next_watch=[
                f"停損 {stop:.2f}（原始計畫保護線）" if stop else "",
                f"觀察 MA20 是否重回 MA60 {ma60:.1f}" if ma60 else "",
            ],
            exit_trigger=f"停損條件：現價跌至 {stop:.2f}" if stop else "依原始計畫停損",
            reason_codes=alert_reasons,
            evidence=evidence,
            original_thesis_status=orig_thesis,
            data_quality=dq,
            price_date=p_date,
        )
        return _add_delta(state, prev_snapshot)

    # 6–7. No plan check
    if not stop and not t1:
        state = _make_state(
            Code.NO_PLAN,
            summary=(
                f"現價 {cp:.2f}。尚未設定停損或停利目標，"
                "停損停利條件判斷不可用。請前往「修改計畫」設定。"
            ),
            favorable=[
                f"現價 {cp:.2f}"
                + (
                    f"（vs MWAC +{_pct(cp, mwac):+.1f}%）"
                    if mwac and cp >= mwac
                    else ""
                )
            ],
            risk=["尚無停損價，無法計算最大損失"],
            next_watch=["設定停損及停利目標"],
            exit_trigger="尚未設定，依原始計畫或個人判斷",
            reason_codes=["NO_PLAN"],
            evidence=evidence,
            original_thesis_status=orig_thesis,
            data_quality=dq,
            price_date=p_date,
        )
        return _add_delta(state, prev_snapshot)

    # 6. ACTIVE — cp ≥ mwac
    if mwac and cp >= mwac:
        pct_vs_mwac = _pct(cp, mwac)
        favorable = [
            f"現價 {cp:.2f} 高於均成本 {mwac:.2f}（+{pct_vs_mwac:.1f}%）",
        ]
        if ma20 and ma60 and ma20 >= ma60:
            favorable.append(f"MA20 {ma20:.1f} ≥ MA60 {ma60:.1f}（多頭排列）")
        if stop:
            favorable.append(f"停損緩衝 {_pct(cp, stop):.1f}%（停損 {stop:.2f}）")

        risk = []
        if t1:
            risk.append(f"距 T1 仍需再漲 {_pct(t1, cp):.1f}%")

        state = _make_state(
            Code.ACTIVE,
            summary=(
                f"現價 {cp:.2f} 高於均成本 {mwac:.2f}（+{pct_vs_mwac:.1f}%）"
                + (f"，距 T1 {_pct(t1, cp):+.1f}%" if t1 else "")
                + (f"，距停損 {_pct(cp, stop):+.1f}%" if stop else "")
                + "。趨勢結構維持。"
            ),
            favorable=[f for f in favorable if f],
            risk=[r for r in risk if r],
            next_watch=[
                f"T1 {t1:.2f}（距現價 {_pct(t1, cp):+.1f}%）" if t1 else "",
                f"停損 {stop:.2f}（距現價 {_pct(cp, stop):+.1f}%）" if stop else "",
            ],
            exit_trigger=f"停損條件：現價跌至 {stop:.2f}" if stop else "依原始計畫停損",
            reason_codes=["ACTIVE"],
            evidence=evidence,
            original_thesis_status=orig_thesis,
            data_quality=dq,
            price_date=p_date,
        )
        return _add_delta(state, prev_snapshot)

    # 7. HOLD_OBSERVE — cp < mwac, but no stop triggered, no alert
    pct_vs_mwac = _pct(cp, mwac) if mwac else None
    state = _make_state(
        Code.HOLD_OBSERVE,
        summary=(
            f"現價 {cp:.2f} 低於均成本 {mwac:.2f}（{pct_vs_mwac:+.1f}%）"
            + (f"，距停損 {_pct(cp, stop):+.1f}%" if stop else "")
            + "。停損條件尚未觸發。今日未推薦不等於應賣出。"
        ),
        favorable=[
            f"停損緩衝 {_pct(cp, stop):.1f}%（停損 {stop:.2f}）" if stop else "",
            (
                f"MA20 {ma20:.1f} ≥ MA60 {ma60:.1f}（多頭排列）"
                if ma20 and ma60 and ma20 >= ma60
                else ""
            ),
        ],
        risk=[
            f"現價低於均成本 {pct_vs_mwac:+.1f}%" if pct_vs_mwac is not None else "",
        ],
        next_watch=[
            f"均成本 {mwac:.2f}（回本線）" if mwac else "",
            f"T1 {t1:.2f}（距現價 {_pct(t1, cp):+.1f}%）" if t1 else "",
            f"停損 {stop:.2f}（距現價 {_pct(cp, stop):+.1f}%）" if stop else "",
        ],
        exit_trigger=f"停損條件：現價跌至 {stop:.2f}" if stop else "依原始計畫停損",
        reason_codes=["HOLD_OBSERVE"],
        evidence=evidence,
        original_thesis_status=orig_thesis,
        data_quality=dq,
        price_date=p_date,
    )
    return _add_delta(state, prev_snapshot)


# ── Helper: original thesis assessment ────────────────────────────────────────


def _assess_thesis(pos: dict, ta: Optional[dict], snap: Optional[dict]) -> str:
    """
    Assess whether original buy thesis evidence is still present.
    Returns: SUPPORTED | WEAKENED | CANNOT_VERIFY | NO_PLAN
    """
    if not snap:
        return "NO_PLAN"

    cp = _sf(pos.get("current_price"))
    ma20 = _sf(pos.get("ma20")) or (ta.get("ma20") if ta else None)
    ma60 = _sf(pos.get("ma60")) or (ta.get("ma60") if ta else None)

    if cp is None:
        return "CANNOT_VERIFY"

    # Basic check: price above MA20 (buy thesis usually requires uptrend)
    if ma20 and cp > ma20:
        if ma60 and ma20 > ma60:
            return "SUPPORTED"
        return "WEAKENED"
    if ma20 and cp < ma20 * 0.97:
        return "WEAKENED"
    return "CANNOT_VERIFY"


# ── Helper: data quality assessment ───────────────────────────────────────────


def _data_quality(pos: dict) -> str:
    """
    Assess data quality based on what's available.
    Returns: COMPLETE | PARTIAL | PRICE_ONLY | UNAVAILABLE
    """
    has_price = (
        pos.get("current_price") is not None and pos.get("price_stale") is not True
    )
    has_ma = pos.get("ma20") is not None and pos.get("ma60") is not None
    has_chip = pos.get("chip_latest_date") is not None
    has_plan = (
        pos.get("effective_stop") is not None or pos.get("effective_t1") is not None
    )

    if not has_price:
        return "UNAVAILABLE"
    if has_price and has_ma and has_plan:
        if has_chip:
            return "COMPLETE"
        return "PARTIAL"
    if has_price and not has_ma:
        return "PRICE_ONLY"
    return "PARTIAL"


# ── Helper: delta from previous snapshot ──────────────────────────────────────


def _add_delta(state: PositionState, prev: Optional[dict]) -> PositionState:
    """Populate prev_code and state_changed from previous snapshot dict."""
    if prev is None:
        return state
    prev_code = prev.get("status_code")
    if prev_code:
        state.prev_code = prev_code
        state.state_changed = prev_code != state.code
    return state
