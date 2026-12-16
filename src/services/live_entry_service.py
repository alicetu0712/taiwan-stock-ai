"""
live_entry_service.py — 盤中進場評估服務（Shadow / 觀察模式）

架構說明：
  本服務屬於 Live Entry Assessment Layer，與 Daily Analysis Layer 嚴格分離：
  - Daily Analysis Layer: 官方訊號（每日 16:30 pipeline 生成，append-only，不可覆寫）
  - Live Entry Assessment Layer: 盤中即時評估（shadow 模式，不寫入正式 DB）

執行限制：
  正式策略驗證完成前，盤中衍生訊號僅作觀察或 Shadow 使用。
  禁止覆寫正式歷史訊號、污染正式收盤資料、擅自修改策略權重或啟用 V3。

資料來源：
  - 官方訊號: Neon/SQLite recommendations + forward_signals
  - 盤中即時價: src/collectors/intraday_collector (TWSE MIS API, ~5s delay)
  - 20D 平均量: SQLite daily_prices (最近 20 交易日平均成交量)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)


class LiveEntryState(str, Enum):
    """
    盤中進場評估狀態（9態狀態機）

    State transition diagram (simplified):
      MONITORING → WAITING_BREAKOUT → BREAKOUT_CONFIRMED → WAITING_PULLBACK → PULLBACK_ENTRY
                                    ↓
                              FAILED_BREAKOUT
      Any state → SIGNAL_EXPIRED (超過有效期)
      Any state → CONDITIONS_NOT_MET (缺量/缺確認)
      Any state → OVERBOUGHT_WARNING (超漲)
    """

    WAITING_BREAKOUT = "waiting_breakout"  # 等待突破：官方訊號有效，價格尚未突破進場區
    BREAKOUT_CONFIRMED = "breakout_confirmed"  # 突破確認：今日突破並有量
    WAITING_PULLBACK = "waiting_pullback"  # 等待回測：突破後等回測確認
    PULLBACK_ENTRY = "pullback_entry"  # 回測買點：突破後回測至前高附近
    FAILED_BREAKOUT = "failed_breakout"  # 突破失敗：突破後回落前高下方
    OVERBOUGHT_WARNING = "overbought_warning"  # 超漲警戒：短期漲幅過大（>5% ATR）
    CONDITIONS_NOT_MET = "conditions_not_met"  # 技術條件未達：缺量或其他確認條件
    SIGNAL_EXPIRED = (
        "signal_expired"  # 訊號過期：超過有效期限（預設 20 日曆日，非交易日）
    )
    MONITORING = "monitoring"  # 觀察中：無即時報價或市場休市


# Human-readable labels for display
_STATE_LABELS: dict[str, str] = {
    LiveEntryState.WAITING_BREAKOUT: "等待突破",
    LiveEntryState.BREAKOUT_CONFIRMED: "突破確認 ✓",
    LiveEntryState.WAITING_PULLBACK: "等待回測",
    LiveEntryState.PULLBACK_ENTRY: "回測買點",
    LiveEntryState.FAILED_BREAKOUT: "突破失敗 ✗",
    LiveEntryState.OVERBOUGHT_WARNING: "超漲警戒 ⚠",
    LiveEntryState.CONDITIONS_NOT_MET: "條件未達",
    LiveEntryState.SIGNAL_EXPIRED: "訊號過期",
    LiveEntryState.MONITORING: "觀察中",
}

_STATE_COLORS: dict[str, str] = {
    LiveEntryState.WAITING_BREAKOUT: "#f57f17",  # amber
    LiveEntryState.BREAKOUT_CONFIRMED: "#2e7d32",  # green
    LiveEntryState.WAITING_PULLBACK: "#1565c0",  # blue
    LiveEntryState.PULLBACK_ENTRY: "#00897b",  # teal
    LiveEntryState.FAILED_BREAKOUT: "#c62828",  # red
    LiveEntryState.OVERBOUGHT_WARNING: "#e65100",  # deep orange
    LiveEntryState.CONDITIONS_NOT_MET: "#78909c",  # blue-grey
    LiveEntryState.SIGNAL_EXPIRED: "#616161",  # grey
    LiveEntryState.MONITORING: "#90a4ae",  # light blue-grey
}


@dataclass
class UnmetCondition:
    """尚未滿足的進場條件"""

    code: str  # 條件代碼（VOLUME / PRICE_RANGE / SETUP）
    description: str  # 中文描述


@dataclass
class LiveEntryAssessment:
    """
    單支股票的盤中進場評估（Shadow only — 不寫入正式 DB）

    欄位說明：
      state               當前評估狀態（LiveEntryState）
      state_label         狀態顯示文字（中文）
      state_color         顯示顏色（hex）
      live_price          最新即時成交價（None = 無報價）
      live_price_time     報價時間（HH:MM:SS）
      quote_quality       "valid" / "stale" / "unknown"
      price_vs_official   即時價 vs 官方訊號收盤（百分比，正=漲）
      entry_low           官方進場區下緣
      entry_high          官方進場區上緣
      next_key_price      下一個關鍵價位（突破目標 or 支撐位）
      next_key_label      關鍵價位描述
      live_rr             即時 R/R（以 live_price 計算；None = 無法計算）
      unmet_conditions    尚未滿足的進場條件清單
      rel_volume          相對成交量（today_volume / avg_20d_volume × 100%）
      reason_vs_official  與官方訊號的差異說明
      is_shadow           永遠為 True（確保 shadow constraint）
      computed_at         評估時間 ISO string
    """

    state: LiveEntryState
    state_label: str
    state_color: str
    live_price: Optional[float] = None
    live_price_time: Optional[str] = None
    quote_quality: str = "unknown"
    price_vs_official: Optional[float] = None  # %
    entry_low: Optional[float] = None
    entry_high: Optional[float] = None
    next_key_price: Optional[float] = None
    next_key_label: str = ""
    live_rr: Optional[float] = None  # gross R/R at live price
    live_rr_net: Optional[float] = None  # net R/R (after round-trip cost)
    unmet_conditions: list[UnmetCondition] = field(default_factory=list)
    rel_volume: Optional[float] = None  # e.g. 1.5 = 150% of 20D avg
    reason_vs_official: str = ""
    is_shadow: bool = True  # invariant: always True
    computed_at: str = field(
        default_factory=lambda: datetime.now().strftime("%H:%M:%S")
    )

    def __post_init__(self) -> None:
        if not self.is_shadow:
            raise ValueError(
                "LiveEntryAssessment.is_shadow must be True (shadow constraint)"
            )


# Display label for the relative-volume metric. IMPORTANT (C3 honesty):
# the value is a LINEAR time-proportional estimate, NOT a true same-period
# historical relative volume. We must never claim it is the latter.
RELATIVE_VOLUME_LABEL = "時間比例估算量比"
RELATIVE_VOLUME_CAVEAT = (
    "此為「時間比例估算量比」：以交易時段經過比例線性推估全日量，"
    "再與 20TD 日均量比較。並非真正同時段歷史盤中成交量曲線比較；"
    "早盤波動大，僅供粗略參考。"
)


def compute_relative_volume(
    intraday_volume: Optional[float],
    avg_20d_volume: Optional[float],
    current_time_cst: Optional[datetime] = None,
) -> Optional[float]:
    """
    計算「時間比例估算量比」（C3 — NOT a true same-period relative volume）。

    誠實說明（C3）：
        本函式以「交易時段經過比例」線性推估全日量，再與 20TD 日均量比較。
        這 **不是** 真正的同時段歷史相對量 —— 真正的同時段相對量需要歷史盤中
        成交量曲線（intraday volume profile），本平台尚未蒐集該資料。
        因此回傳值僅為粗略估算，UI 必須以 RELATIVE_VOLUME_LABEL
        （「時間比例估算量比」）標示，不得宣稱為真正同時段相對量。

    Args:
        intraday_volume:   目前累計成交量（千股；單位須與 avg_20d_volume 一致）
        avg_20d_volume:    過去 20TD 日均量（千股；已排除當日未完成及污染資料）
        current_time_cst:  評估時間（台灣時間），用於線性時間調整；None 則不調整

    Returns:
        時間比例估算量比，e.g. 1.5 ≈ 推估全日量為 20D 均量的 150%；None = 無法計算

    線性時間調整（估算，非真實曲線）：
        full_day = 270 分鐘（09:00-13:30）
        elapsed  = 目前時間距 09:00 分鐘數（clamp 至 [1, 270]）
        time_factor = elapsed / full_day
        estimated_full_day = intraday_volume / time_factor
        ratio = estimated_full_day / avg_20d_volume
              = intraday_volume / (avg_20d_volume * time_factor)
    """
    if intraday_volume is None or avg_20d_volume is None or avg_20d_volume <= 0:
        return None

    time_factor = 1.0
    if current_time_cst is not None:
        market_open = current_time_cst.replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        full_day_minutes = 270.0
        elapsed = (current_time_cst - market_open).total_seconds() / 60.0
        elapsed = max(1.0, min(elapsed, full_day_minutes))
        time_factor = elapsed / full_day_minutes

    if time_factor <= 0:
        return None

    expected_at_this_time = avg_20d_volume * time_factor
    return round(intraday_volume / expected_at_this_time, 2)


def compute_live_entry_assessment(
    *,
    official_close: Optional[float],
    official_trade_signal: str,
    official_setup_type: str,
    entry_low: Optional[float],
    entry_high: Optional[float],
    stop_price: Optional[float],
    target1: Optional[float],
    signal_date: Optional[date],
    live_price: Optional[float],
    live_price_time: Optional[str],
    quote_quality: str,
    intraday_volume: Optional[float],
    avg_20d_volume: Optional[float],
    current_time_cst: Optional[datetime] = None,
    max_signal_days: int = 20,
) -> LiveEntryAssessment:
    """
    計算盤中進場評估（Shadow only）。

    輸入來源：
      official_* 欄位    → Recommendation 資料表（官方訊號，昨日生成）
      live_price, ...    → IntradayQuote（即時報價）
      avg_20d_volume     → 過去 20TD SQLite daily_prices 平均成交量

    Returns:
        LiveEntryAssessment（is_shadow=True，不寫入 DB）
    """
    today = date.today()

    # ── 訊號過期檢查 ──────────────────────────────────────────────
    if signal_date is not None:
        days_since = (today - signal_date).days
        if days_since > max_signal_days:
            return _make_assessment(
                state=LiveEntryState.SIGNAL_EXPIRED,
                live_price=live_price,
                live_price_time=live_price_time,
                quote_quality=quote_quality,
                entry_low=entry_low,
                entry_high=entry_high,
                official_close=official_close,
                stop_price=stop_price,
                target1=target1,
                reason=f"訊號生成於 {signal_date}，已逾 {days_since} 日曆日（上限 {max_signal_days} 日曆日）",
                intraday_volume=intraday_volume,
                avg_20d_volume=avg_20d_volume,
                current_time_cst=current_time_cst,
            )

    # ── 無即時報價 ────────────────────────────────────────────────
    if live_price is None or quote_quality == "stale":
        return _make_assessment(
            state=LiveEntryState.MONITORING,
            live_price=live_price,
            live_price_time=live_price_time,
            quote_quality=quote_quality,
            entry_low=entry_low,
            entry_high=entry_high,
            official_close=official_close,
            stop_price=stop_price,
            target1=target1,
            reason=(
                "無即時報價或報價為昨日資料"
                if quote_quality == "stale"
                else "市場休市或報價未刷新"
            ),
            intraday_volume=intraday_volume,
            avg_20d_volume=avg_20d_volume,
            current_time_cst=current_time_cst,
        )

    rel_vol = compute_relative_volume(intraday_volume, avg_20d_volume, current_time_cst)
    unmet: list[UnmetCondition] = []

    # ── 量能條件（時間比例估算量比，非真正同時段相對量 — C3）─────────
    if rel_vol is not None and rel_vol < 0.8:
        unmet.append(
            UnmetCondition(
                code="VOLUME",
                description=f"{RELATIVE_VOLUME_LABEL}偏低（約 {rel_vol:.1f}x 20D 日均量），突破可信度不足",
            )
        )

    # ── 官方訊號 sell/reduce → 不評估進場 ────────────────────────
    if official_trade_signal in ("sell", "reduce"):
        return _make_assessment(
            state=LiveEntryState.CONDITIONS_NOT_MET,
            live_price=live_price,
            live_price_time=live_price_time,
            quote_quality=quote_quality,
            entry_low=entry_low,
            entry_high=entry_high,
            official_close=official_close,
            stop_price=stop_price,
            target1=target1,
            reason=f"官方訊號為 {official_trade_signal}，不評估進場",
            unmet=unmet,
            intraday_volume=intraday_volume,
            avg_20d_volume=avg_20d_volume,
            current_time_cst=current_time_cst,
        )

    # ── 無進場區間 ────────────────────────────────────────────────
    if entry_low is None or entry_high is None:
        unmet.append(
            UnmetCondition(
                code="PRICE_RANGE",
                description="官方訊號未設定進場區間，無法評估突破條件",
            )
        )
        return _make_assessment(
            state=LiveEntryState.CONDITIONS_NOT_MET,
            live_price=live_price,
            live_price_time=live_price_time,
            quote_quality=quote_quality,
            entry_low=entry_low,
            entry_high=entry_high,
            official_close=official_close,
            stop_price=stop_price,
            target1=target1,
            reason="缺少官方進場區間",
            unmet=unmet,
            intraday_volume=intraday_volume,
            avg_20d_volume=avg_20d_volume,
            current_time_cst=current_time_cst,
        )

    # ── 超漲警戒 ─────────────────────────────────────────────────
    if official_close and official_close > 0:
        pct_above_close = (live_price - official_close) / official_close * 100
        # > 5% 以上漲幅（相對昨收）視為追高風險
        if pct_above_close > 5.0:
            reason = f"即時價 {live_price:.1f} 較昨收 {official_close:.1f} 已漲 {pct_above_close:.1f}%，追高風險"
            return _make_assessment(
                state=LiveEntryState.OVERBOUGHT_WARNING,
                live_price=live_price,
                live_price_time=live_price_time,
                quote_quality=quote_quality,
                entry_low=entry_low,
                entry_high=entry_high,
                official_close=official_close,
                stop_price=stop_price,
                target1=target1,
                reason=reason,
                unmet=unmet,
                intraday_volume=intraday_volume,
                avg_20d_volume=avg_20d_volume,
                current_time_cst=current_time_cst,
            )

    # ── 突破失敗：即時價低於進場區下緣超過 2% ─────────────────────
    if live_price < entry_low * 0.98:
        return _make_assessment(
            state=LiveEntryState.FAILED_BREAKOUT,
            live_price=live_price,
            live_price_time=live_price_time,
            quote_quality=quote_quality,
            entry_low=entry_low,
            entry_high=entry_high,
            official_close=official_close,
            stop_price=stop_price,
            target1=target1,
            reason=f"即時價 {live_price:.1f} 低於進場區 {entry_low:.1f}（-{(1-live_price/entry_low)*100:.1f}%）",
            unmet=unmet,
            intraday_volume=intraday_volume,
            avg_20d_volume=avg_20d_volume,
            current_time_cst=current_time_cst,
        )

    # ── 突破確認：即時價高於進場區上緣，且量不偏低 ───────────────
    if live_price > entry_high and not any(c.code == "VOLUME" for c in unmet):
        return _make_assessment(
            state=LiveEntryState.BREAKOUT_CONFIRMED,
            live_price=live_price,
            live_price_time=live_price_time,
            quote_quality=quote_quality,
            entry_low=entry_low,
            entry_high=entry_high,
            official_close=official_close,
            stop_price=stop_price,
            target1=target1,
            reason=(
                f"突破進場區上緣 {entry_high:.1f}，量能確認（{rel_vol:.1f}x）"
                if rel_vol
                else f"突破進場區上緣 {entry_high:.1f}"
            ),
            next_key_price=target1,
            next_key_label="目標一",
            unmet=unmet,
            intraday_volume=intraday_volume,
            avg_20d_volume=avg_20d_volume,
            current_time_cst=current_time_cst,
        )

    # ── 突破但無量：等待回測確認 ──────────────────────────────────
    if live_price > entry_high and any(c.code == "VOLUME" for c in unmet):
        return _make_assessment(
            state=LiveEntryState.WAITING_PULLBACK,
            live_price=live_price,
            live_price_time=live_price_time,
            quote_quality=quote_quality,
            entry_low=entry_low,
            entry_high=entry_high,
            official_close=official_close,
            stop_price=stop_price,
            target1=target1,
            reason=f"突破 {entry_high:.1f} 但量能偏低（{rel_vol:.1f}x），等待回測 {entry_high:.1f} 附近確認",
            next_key_price=entry_high,
            next_key_label="前突破點回測",
            unmet=unmet,
            intraday_volume=intraday_volume,
            avg_20d_volume=avg_20d_volume,
            current_time_cst=current_time_cst,
        )

    # ── 在進場區內（entry_low <= price <= entry_high） ─────────────
    if entry_low <= live_price <= entry_high:
        state = (
            LiveEntryState.PULLBACK_ENTRY
            if official_setup_type in ("near_breakout", "pullback_buy")
            else LiveEntryState.WAITING_BREAKOUT
        )
        return _make_assessment(
            state=state,
            live_price=live_price,
            live_price_time=live_price_time,
            quote_quality=quote_quality,
            entry_low=entry_low,
            entry_high=entry_high,
            official_close=official_close,
            stop_price=stop_price,
            target1=target1,
            reason=f"即時價 {live_price:.1f} 在進場區 [{entry_low:.1f}–{entry_high:.1f}] 內",
            next_key_price=entry_high,
            next_key_label="突破確認目標",
            unmet=unmet,
            intraday_volume=intraday_volume,
            avg_20d_volume=avg_20d_volume,
            current_time_cst=current_time_cst,
        )

    # ── 預設：等待突破 ────────────────────────────────────────────
    return _make_assessment(
        state=LiveEntryState.WAITING_BREAKOUT,
        live_price=live_price,
        live_price_time=live_price_time,
        quote_quality=quote_quality,
        entry_low=entry_low,
        entry_high=entry_high,
        official_close=official_close,
        stop_price=stop_price,
        target1=target1,
        reason=f"即時價 {live_price:.1f} 尚未進入進場區 [{entry_low:.1f}–{entry_high:.1f}]",
        next_key_price=entry_low,
        next_key_label="進場區下緣",
        unmet=unmet,
        intraday_volume=intraday_volume,
        avg_20d_volume=avg_20d_volume,
        current_time_cst=current_time_cst,
    )


# ── 私有輔助 ─────────────────────────────────────────────────────────────────


def _make_assessment(
    *,
    state: LiveEntryState,
    live_price: Optional[float],
    live_price_time: Optional[str],
    quote_quality: str,
    entry_low: Optional[float],
    entry_high: Optional[float],
    official_close: Optional[float],
    stop_price: Optional[float],
    target1: Optional[float],
    reason: str,
    next_key_price: Optional[float] = None,
    next_key_label: str = "",
    unmet: Optional[list[UnmetCondition]] = None,
    intraday_volume: Optional[float] = None,
    avg_20d_volume: Optional[float] = None,
    current_time_cst: Optional[datetime] = None,
) -> LiveEntryAssessment:
    """組裝 LiveEntryAssessment，計算 live_rr（毛/淨）和 price_vs_official。"""
    price_vs_official: Optional[float] = None
    if live_price and official_close and official_close > 0:
        price_vs_official = round(
            (live_price - official_close) / official_close * 100, 2
        )

    # Shared gross/net R/R (B M1-M10): single source of truth for all R/R.
    from src.services.rr_calculator import compute_rr

    _rr = compute_rr(live_price, stop_price, target1)
    live_rr = _rr.rr_gross
    live_rr_net = _rr.rr_net

    rel_vol = compute_relative_volume(intraday_volume, avg_20d_volume, current_time_cst)

    return LiveEntryAssessment(
        state=state,
        state_label=_STATE_LABELS[state],
        state_color=_STATE_COLORS[state],
        live_price=live_price,
        live_price_time=live_price_time,
        quote_quality=quote_quality,
        price_vs_official=price_vs_official,
        entry_low=entry_low,
        entry_high=entry_high,
        next_key_price=next_key_price,
        next_key_label=next_key_label,
        live_rr=live_rr,
        live_rr_net=live_rr_net,
        unmet_conditions=unmet or [],
        rel_volume=rel_vol,
        reason_vs_official=reason,
        is_shadow=True,
    )


def get_state_label(state: LiveEntryState) -> str:
    return _STATE_LABELS.get(state, state.value)


def get_state_color(state: LiveEntryState) -> str:
    return _STATE_COLORS.get(state, "#90a4ae")
