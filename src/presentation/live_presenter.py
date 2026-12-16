"""
live_presenter.py — Translation layer for Live Monitor card display.

Reads from: frozen rec dict, LiveDecision (ld), intraday quote, OvernightContext.
Never re-derives: LiveStatus, RAPID_DROP thresholds, overnight risk levels,
                  ExecutionGuidance decisions, BUY/WAIT/SELL signals, rr_current.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class LiveCard:
    """Pre-built HTML fragments for one live signal card."""

    # ── Header ─────────────────────────────────────────────────────────────
    signal_label: str  # "BUY ★" or "BUY"
    signal_color: str  # hex (#1a7f4b / #2ecc71)
    border_color: str  # from ld.color (live engine state — pass-through)

    # ── Level 1: always visible ─────────────────────────────────────────
    price_display: str  # HTML: formatted current price with status handling
    delta_html: str  # HTML: % change vs frozen signal price
    status_badge_html: str  # HTML: live status badge (pass-through from ld)
    reason: str  # live engine reason text (pass-through from ld.reason)
    overnight_l1_html: str  # HTML: compact risk icon + guidance badge
    plan_str: str  # plain text: "進場 X–X　停損 X　T1 X"
    rr_display: (
        str  # HTML: R/R value with VISUAL_ONLY color coding (compact, for raw details)
    )
    rr_plain_block: (
        str  # HTML: "現在進場划算嗎？" block with net R/R + plain description
    )

    # ── Level 1 extensions ──────────────────────────────────────────────
    volume_html: str  # HTML: 成交量活躍程度（量比 vs 20D均量）
    conditions_html: str  # HTML: 已滿足/未滿足進場條件清單
    next_watch_html: str  # HTML: 接下來需要觀察什麼（依狀態動態）
    price_label: str  # 盤中即時 / 今日收盤 / 最新報價

    # ── Level 2: expander content ───────────────────────────────────────
    buy_note_html: str  # HTML: BUY ≠ good-entry note
    plain_html: str  # HTML: wrapped ld.plain_text
    drop_html: str  # HTML: drop scenario three-stage display
    overnight_full_html: str  # HTML: full overnight card with index detail

    # ── Expansion control ────────────────────────────────────────────────
    l2_expanded: bool  # True for RAPID_DROP / WATCHING_LOW / ENTRY_RECONFIRMED


class LivePresenter:
    """
    Translate live engine state into LiveCard display DTO.

    Input:  rec dict (frozen signal), ld (LiveDecision), quote, overnight_ctx
    Output: LiveCard with pre-built HTML fragments for each display level.

    Forbidden: re-deriving LiveStatus, overnight risk, execution guidance,
               BUY/WAIT/SELL signals, entry/stop/target prices, rr_current.
    """

    # Overnight risk level → (icon, text_color, bg_color, label)
    _RISK_META: dict[str, tuple] = {
        "GREEN": ("🟢", "#00897b", "#e0f2f1", "穩定"),
        "YELLOW": ("🟡", "#f57f17", "#fff8e1", "偏弱"),
        "RED": ("🔴", "#c62828", "#ffebee", "高風險"),
        "UNKNOWN": ("⚪", "#78909c", "#eceff1", "資料不足"),
    }

    # VISUAL_ONLY: R/R thresholds below affect badge colour only.
    # They do NOT affect execution guidance or trading decisions.
    _RR_VISUAL_HIGH = 2.0
    _RR_VISUAL_MID = 1.0

    def present(
        self,
        rec: dict,
        ld: object,
        quote: object | None,
        date_status: str,
        overnight_ctx: object | None,
        rel_vol: float | None = None,
        is_live: bool = False,
    ) -> LiveCard:
        from src.engines.live_decision import LiveStatus

        trade_signal = rec.get("trade_signal", "")
        sig_price = rec.get("price")
        entry_low = rec.get("entry_low")
        entry_high = rec.get("entry_high")
        stop_p = rec.get("stop_price")
        t1 = rec.get("target1")
        cur_price = getattr(ld, "current_price", None)

        drop_statuses = (
            LiveStatus.RAPID_DROP,
            LiveStatus.WATCHING_LOW,
            LiveStatus.ENTRY_RECONFIRMED,
        )

        if is_live and date_status == "valid":
            _price_label = "盤中即時"
        elif date_status == "valid":
            _price_label = "今日收盤"
        elif date_status == "stale":
            _price_label = "上一交易日收盤"
        else:
            _price_label = "最新報價"

        return LiveCard(
            signal_label=("BUY ★" if trade_signal == "strong_buy" else "BUY"),
            signal_color=("#1a7f4b" if trade_signal == "strong_buy" else "#2ecc71"),
            border_color=ld.color,
            price_display=self.price_display_html(quote, cur_price, date_status),
            delta_html=(
                self.price_delta_html(cur_price, sig_price, "vs 昨日訊號價")
                if (cur_price and sig_price)
                else ""
            ),
            status_badge_html=self.status_badge_html(ld),
            reason=ld.reason,
            overnight_l1_html=self.overnight_l1_html(
                overnight_ctx, trade_signal, ld.status
            ),
            plan_str=self.plan_str_from_rec(entry_low, entry_high, stop_p, t1),
            rr_display=self.rr_html(ld),
            rr_plain_block=self.rr_plain_block_html(ld),
            volume_html=self.volume_detail_html(rel_vol),
            conditions_html=self.entry_conditions_html(ld, entry_low, entry_high),
            next_watch_html=self.next_watch_html(ld, entry_low, entry_high, stop_p),
            price_label=_price_label,
            buy_note_html=self.buy_note_html(ld),
            plain_html=self.plain_text_html(ld.plain_text),
            drop_html=(self.drop_scenario_html(ld, sig_price) if sig_price else ""),
            overnight_full_html=self.overnight_card_html(
                overnight_ctx, trade_signal, ld.status
            ),
            l2_expanded=(ld.status in drop_statuses),
        )

    # ── Static / class-method HTML builders ────────────────────────────

    @staticmethod
    def fmt_pct(v: float | None) -> str:
        if v is None:
            return "—"
        sign = "+" if v >= 0 else ""
        return f"{sign}{v:.1f}%"

    @classmethod
    def overnight_risk_badge(cls, risk_level: str) -> str:
        icon, color, bg, label = cls._RISK_META.get(
            risk_level, cls._RISK_META["UNKNOWN"]
        )
        return (
            f'<span style="background:{bg};color:{color};'
            f'font-weight:700;padding:2px 9px;border-radius:10px;font-size:0.78rem">'
            f"{icon} {label}</span>"
        )

    @staticmethod
    def status_badge_html(ld: object) -> str:
        return (
            f'<span style="background:{ld.bg};color:{ld.color};'
            f'font-weight:700;padding:3px 10px;border-radius:12px;font-size:0.8rem">'
            f"{ld.icon} {ld.label}</span>"
        )

    @staticmethod
    def price_delta_html(current: float, reference: float, label: str) -> str:
        diff = current - reference
        pct = diff / reference * 100
        color = "#00897b" if diff >= 0 else "#e53935"
        sign = "+" if diff >= 0 else ""
        return (
            f'<span style="font-size:0.68rem;color:{color}">'
            f"{label} {sign}{pct:.1f}%</span>"
        )

    @staticmethod
    def plain_text_html(plain_text: str) -> str:
        if not plain_text:
            return ""
        return (
            f'<div style="background:#fffde7;border-radius:6px;padding:8px 10px;'
            f'margin:6px 0;font-size:0.72rem;color:#555;line-height:1.55">'
            f"💬 {plain_text}</div>"
        )

    @staticmethod
    def rr_plain_description(rr: float | None) -> str:
        """White-language R/R description. No guarantees implied."""
        if rr is None or rr <= 0:
            return "目前無法合理評估風險報酬"
        if rr < 1.0:
            return "預計獲利小於承擔的風險"
        if rr < 1.5:
            return f"獲利空間僅略高於風險（{rr:.1f}x）"
        return f"預計獲利為承擔風險的 {rr:.1f} 倍"

    @staticmethod
    def rr_per_100_text(rr: float | None) -> str:
        """每承擔100元風險，預計可獲利XXX元。Returns '' if unavailable."""
        if rr is None or rr <= 0:
            return ""
        profit = round(rr * 100)
        return f"每承擔 100 元風險，預計可獲利約 {profit} 元。"

    @staticmethod
    def volume_plain_description(rel_vol: float | None) -> str:
        """Convert rel_vol multiplier to plain-language %. Preserves estimation caveat."""
        if rel_vol is None:
            return ""
        pct = round((rel_vol - 1.0) * 100)
        if abs(pct) < 5:
            return "成交量接近正常水準"
        if pct > 0:
            return f"成交量較預期正常水準多約 {pct}%"
        return f"成交量較預期正常水準少約 {abs(pct)}%"

    @staticmethod
    def volume_detail_html(rel_vol: float | None) -> str:
        """成交量活躍程度：量比 + 白話說明。量比=當日成交量/20D日均量。"""
        if rel_vol is None:
            return (
                '<div style="font-size:0.70rem;color:#bbb;margin-top:3px">'
                "📊 成交量：無 20D 均量資料</div>"
            )
        pct = round((rel_vol - 1.0) * 100)
        if rel_vol >= 1.5:
            color, word = "#00897b", "成交活躍"
        elif rel_vol >= 0.8:
            color, word = "#555", "成交正常"
        elif rel_vol >= 0.5:
            color, word = "#f57f17", "成交偏低"
        else:
            color, word = "#e53935", "成交清淡"
        sign = "+" if pct >= 0 else ""
        return (
            f'<div style="font-size:0.70rem;margin-top:3px">'
            f'<span style="color:#888">📊 成交量：</span>'
            f'<span style="color:{color};font-weight:600">{rel_vol:.1f}x 均量</span>'
            f'<span style="font-size:0.65rem;color:#aaa;margin-left:5px">'
            f"{word}（{sign}{pct}%）</span>"
            f"</div>"
        )

    @staticmethod
    def entry_conditions_html(
        ld: object,
        entry_low: float | None,
        entry_high: float | None,
    ) -> str:
        """已滿足/未滿足進場條件清單（依狀態動態）。"""
        from src.engines.live_decision import LiveStatus

        status = getattr(ld, "status", None)
        cur = getattr(ld, "current_price", None)
        rr = getattr(ld, "rr_current", None)
        items: list[tuple[str, str, str]] = []  # (icon, text, color)

        if cur and entry_low and entry_high:
            mid = (entry_low + entry_high) / 2
            if entry_low <= cur <= entry_high:
                items.append(
                    (
                        "✅",
                        f"現價 {cur:.1f} 在進場區間 {entry_low:.1f}–{entry_high:.1f}",
                        "#2e7d32",
                    )
                )
            elif cur < entry_low:
                diff_pct = (entry_low - cur) / mid * 100
                items.append(
                    (
                        "⬇️",
                        f"現價 {cur:.1f} 低於進場區間（差 {diff_pct:.1f}%）",
                        "#1565c0",
                    )
                )
            else:
                diff_pct = (cur - entry_high) / mid * 100
                items.append(
                    (
                        "⬆️",
                        f"現價 {cur:.1f} 高於進場區間（超 {diff_pct:.1f}%）",
                        "#f57f17",
                    )
                )

        if rr is not None and rr > 0:
            if rr >= 1.0:
                items.append(("✅", f"R/R {rr:.1f}x（報酬 > 風險）", "#2e7d32"))
            else:
                items.append(
                    ("❌", f"R/R {rr:.1f}x（報酬 < 風險，不建議進場）", "#e53935")
                )

        if status == LiveStatus.RAPID_DROP:
            items.append(("⚠️", "今日急跌中，暫緩進場", "#f57f17"))
        elif status == LiveStatus.WATCHING_LOW:
            items.append(("🔵", "急跌後觀察低點，等待止穩", "#1565c0"))
        elif status == LiveStatus.ENTRY_RECONFIRMED:
            items.append(("🔄", "急跌後技術轉強，條件改善", "#558b2f"))
        elif status == LiveStatus.CANCEL:
            items.append(("❌", "已跌破停損，訊號失效", "#e53935"))
        elif status == LiveStatus.STOP_WARNING:
            items.append(("🔴", "接近停損，需特別留意", "#c62828"))

        if not items:
            return ""
        rows = "".join(
            f'<div style="font-size:0.70rem;color:{c};margin-top:2px">{icon} {txt}</div>'
            for icon, txt, c in items
        )
        return (
            '<div style="margin-top:5px;padding:6px 8px;background:#f8f9fa;'
            'border-radius:6px">' + rows + "</div>"
        )

    @staticmethod
    def next_watch_html(
        ld: object,
        entry_low: float | None,
        entry_high: float | None,
        stop_p: float | None,
    ) -> str:
        """接下來需要觀察什麼（依狀態動態，不套用相同文字）。"""
        from src.engines.live_decision import LiveStatus

        status = getattr(ld, "status", None)
        cur = getattr(ld, "current_price", None)
        ilow = getattr(ld, "intraday_low", None)

        if status == LiveStatus.IN_RANGE:
            txt = (
                "現價在理想進場區間內。"
                + (
                    ""
                    if entry_low is None
                    else f"觀察是否維持在 {entry_low:.1f}–{entry_high:.1f}，"
                )
                + "確認成交量配合（建議 ≥ 1x 均量）後可考慮進場。"
            )
        elif status == LiveStatus.ABOVE_RANGE:
            if entry_high and cur:
                diff = cur - entry_high
                txt = f"現價高出進場上限 {diff:.1f} 元。等待回踩至 {entry_high:.1f} 以下，不追高。"
            else:
                txt = "現價高於理想進場區間。等待回踩再評估，不追高。"
        elif status == LiveStatus.CHASING:
            txt = "現價明顯高於訊號價，追高風險大。等待較大幅度回踩後再評估。"
        elif status == LiveStatus.BELOW_RANGE:
            if stop_p and cur and cur < stop_p:
                txt = f"現價 {cur:.1f} 已低於停損 {stop_p:.1f}。訊號可能即將失效，建議放棄本次進場。"
            elif entry_low:
                txt = f"現價低於進場區間下限 {entry_low:.1f}。若跌破停損則放棄；等待反彈回區間再評估。"
            else:
                txt = "現價低於理想進場區間。若跌破停損則放棄進場。"
        elif status == LiveStatus.RAPID_DROP:
            if ilow:
                txt = f"今日急跌，盤中低點 {ilow:.1f}。暫緩進場，等待今日收盤確認方向不再加速下行。"
            else:
                txt = "今日急跌中。暫緩進場，等待今日收盤確認方向。"
        elif status == LiveStatus.WATCHING_LOW:
            if ilow:
                txt = f"盤中低點 {ilow:.1f} 守穩中。若現價反彈超過低點 1%，轉為「急跌後轉強」訊號。"
            else:
                txt = "觀察低點能否守穩，等待反彈確認方向再決定。"
        elif status == LiveStatus.ENTRY_RECONFIRMED:
            txt = "急跌後已轉強，可小心嘗試進場。量能需配合，不追高，停損維持原設定。"
        elif status == LiveStatus.STOP_WARNING:
            if stop_p:
                txt = f"接近停損 {stop_p:.1f}，僅剩極小緩衝空間。若繼續下跌則訊號失效，不建議新倉。"
            else:
                txt = "接近停損，風險極高，不建議進場。"
        elif status == LiveStatus.CANCEL:
            txt = "已跌破停損，本訊號失效。等待下一個新訊號。"
        elif status == LiveStatus.DATE_UNKNOWN:
            txt = "報價日期未確認，無法判斷進場時機。等待盤中確認。"
        else:
            return ""

        return (
            '<div style="margin-top:6px;padding:6px 8px;background:#fffde7;'
            'border-left:3px solid #f9a825;border-radius:0 6px 6px 0">'
            '<div style="font-size:0.65rem;color:#9e9e9e;margin-bottom:2px">👀 接下來觀察</div>'
            f'<div style="font-size:0.70rem;color:#555;line-height:1.5">{txt}</div>'
            "</div>"
        )

    @classmethod
    def rr_html(cls, ld: object) -> str:
        """
        Render R/R display (compact, for card footer use).

        VISUAL_ONLY: _RR_VISUAL_HIGH / _RR_VISUAL_MID colour thresholds determine
        badge colour only — they do NOT affect execution guidance or trading decisions.
        """
        rr = getattr(ld, "rr_current", None)
        if rr is None or rr <= 0:
            return ""

        if rr >= cls._RR_VISUAL_HIGH:
            color = "#00897b"
        elif rr >= cls._RR_VISUAL_MID:
            color = "#f57f17"
        else:
            color = "#e53935"

        from src.engines.live_decision import LiveStatus

        price_note = (
            f'<span style="color:#aaa;font-size:0.65rem">'
            f"（以 {ld.current_price:.1f} 計）</span>"
            if (
                getattr(ld, "status", None)
                in (LiveStatus.RAPID_DROP, LiveStatus.WATCHING_LOW)
                and getattr(ld, "current_price", None)
            )
            else ""
        )
        return (
            f'<span style="color:{color};font-weight:700"> R/R {rr:.1f}x</span>'
            f"{price_note}"
        )

    @classmethod
    def rr_plain_block_html(cls, ld: object) -> str:
        """
        Structured R/R block for card footer: title + net R/R + plain description.

        VISUAL_ONLY colour thresholds — no effect on execution guidance.
        """
        rr = getattr(ld, "rr_current", None)
        if rr is None or rr <= 0:
            desc = cls.rr_plain_description(None)
            return (
                f'<div style="margin-top:5px">'
                f'<span style="font-size:0.65rem;color:#9e9e9e">現在進場划算嗎？　</span>'
                f'<span style="font-size:0.72rem;color:#9e9e9e">{desc}</span>'
                f"</div>"
            )

        if rr >= cls._RR_VISUAL_HIGH:
            color = "#00897b"
        elif rr >= cls._RR_VISUAL_MID:
            color = "#f57f17"
        else:
            color = "#e53935"

        desc = cls.rr_plain_description(rr)
        per100 = cls.rr_per_100_text(rr)
        per100_html = (
            f'<span style="font-size:0.65rem;color:#78909c;margin-left:4px">{per100}</span>'
            if per100
            else ""
        )
        return (
            f'<div style="margin-top:5px">'
            f'<span style="font-size:0.65rem;color:#9e9e9e">現在進場划算嗎？　</span>'
            f'<span style="color:{color};font-weight:700;font-size:0.78rem">淨 R/R {rr:.1f}x</span>'
            f'<span style="font-size:0.72rem;color:#555;margin-left:6px">{desc}</span>'
            f"{per100_html}"
            f"</div>"
        )

    @classmethod
    def overnight_card_html(
        cls, ctx: object | None, trade_signal: str, live_status: object
    ) -> str:
        if ctx is None:
            return (
                '<div style="margin:6px 0;padding:6px 10px;background:#f5f5f5;'
                'border-radius:6px;font-size:0.72rem;color:#9e9e9e">'
                "🌙 隔夜市場資料尚未取得（盤前自動建立）</div>"
            )

        from src.engines.execution_guidance import (
            evaluate_execution_guidance,
            guidance_meta,
        )
        from src.engines.overnight_risk import RISK_UNKNOWN

        risk_level = ctx.risk_level or RISK_UNKNOWN
        icon, color, bg, label = cls._RISK_META.get(
            risk_level, cls._RISK_META["UNKNOWN"]
        )

        rows_parts = []
        if ctx.nasdaq_return_pct is not None:
            rows_parts.append(f"Nasdaq {cls.fmt_pct(ctx.nasdaq_return_pct)}")
        if ctx.sox_return_pct is not None:
            rows_parts.append(f"SOX {cls.fmt_pct(ctx.sox_return_pct)}")
        if ctx.sp500_return_pct is not None:
            rows_parts.append(f"S&P {cls.fmt_pct(ctx.sp500_return_pct)}")
        if ctx.vix_close is not None:
            rows_parts.append(f"VIX {ctx.vix_close:.1f}")
        index_row = "　".join(rows_parts) if rows_parts else "—"

        guidance_result = evaluate_execution_guidance(
            trade_signal=trade_signal,
            live_status=live_status,
            overnight_risk=risk_level,
        )
        gmeta = guidance_meta(guidance_result.guidance)

        guidance_html = (
            f'<div style="margin-top:5px;font-size:0.72rem">'
            f'<span style="background:{gmeta["bg"]};color:{gmeta["color"]};'
            f'font-weight:700;padding:2px 8px;border-radius:8px">'
            f'{gmeta["icon"]} {gmeta["label"]}</span>'
            f'<span style="color:#666;margin-left:8px">{guidance_result.plain_text}</span>'
            f"</div>"
        )
        if guidance_result.caution and guidance_result.caution_text:
            guidance_html += (
                f'<div style="font-size:0.68rem;color:#e65100;margin-top:3px">'
                f"{guidance_result.caution_text}</div>"
            )

        return (
            f'<div style="margin:8px 0;padding:8px 10px;background:{bg};'
            f'border-left:3px solid {color};border-radius:0 6px 6px 0">'
            f'<div style="font-size:0.67rem;color:#999;margin-bottom:2px">🌙 隔夜市場風險</div>'
            f'<div style="font-size:0.85rem;font-weight:700;color:{color}">'
            f"{icon} {label}</div>"
            f'<div style="font-size:0.72rem;color:#555;margin-top:3px">{index_row}</div>'
            f"{guidance_html}"
            f"</div>"
        )

    @classmethod
    def overnight_l1_html(
        cls, ctx: object | None, trade_signal: str, live_status: object
    ) -> str:
        if ctx is None:
            return (
                '<div style="font-size:0.7rem;color:#aaa;margin:4px 0">'
                "🌙 隔夜市場尚未取得</div>"
            )

        from src.engines.execution_guidance import (
            evaluate_execution_guidance,
            guidance_meta,
        )
        from src.engines.overnight_risk import RISK_UNKNOWN

        risk_level = ctx.risk_level or RISK_UNKNOWN
        icon, color, _bg, label = cls._RISK_META.get(
            risk_level, cls._RISK_META["UNKNOWN"]
        )
        risk_span = (
            f'<span style="color:{color};font-weight:700;font-size:0.72rem">'
            f"{icon} {label}</span>"
        )
        guidance_result = evaluate_execution_guidance(
            trade_signal=trade_signal,
            live_status=live_status,
            overnight_risk=risk_level,
        )
        gmeta = guidance_meta(guidance_result.guidance)
        guidance_span = (
            f'<span style="background:{gmeta["bg"]};color:{gmeta["color"]};'
            f"font-weight:700;padding:2px 8px;border-radius:8px;font-size:0.68rem;"
            f'margin-left:6px">{gmeta["icon"]} {gmeta["label"]}</span>'
        )
        return (
            f'<div style="display:flex;align-items:center;margin:4px 0">'
            f'<span style="font-size:0.67rem;color:#999;margin-right:6px">🌙</span>'
            f"{risk_span}{guidance_span}</div>"
        )

    @staticmethod
    def drop_scenario_html(ld: object, sig_price: float) -> str:
        from src.engines.live_decision import LiveStatus

        drop_statuses = (
            LiveStatus.RAPID_DROP,
            LiveStatus.WATCHING_LOW,
            LiveStatus.ENTRY_RECONFIRMED,
        )
        if getattr(ld, "status", None) not in drop_statuses:
            return ""

        cur = getattr(ld, "current_price", None)
        ilow = getattr(ld, "intraday_low", None)

        if ilow and cur and ilow < sig_price:
            cur_color = (
                "#558b2f" if ld.status == LiveStatus.ENTRY_RECONFIRMED else "#1565c0"
            )
            narrative = (
                f'<span style="color:#333">{sig_price:.1f}</span>'
                f' <span style="color:#e53935">↘ {ilow:.1f} 最低</span>'
                f' <span style="color:{cur_color}">↗ {cur:.1f} 現價</span>'
            )
        elif cur:
            narrative = (
                f'<span style="color:#333">{sig_price:.1f}</span>'
                f' <span style="color:#e53935">↘ {cur:.1f}</span>'
            )
        else:
            narrative = f'<span style="color:#333">{sig_price:.1f}</span>'

        stage = {
            LiveStatus.RAPID_DROP: 1,
            LiveStatus.WATCHING_LOW: 2,
            LiveStatus.ENTRY_RECONFIRMED: 3,
        }[ld.status]

        stage_colors = {1: "#f57f17", 2: "#1565c0", 3: "#558b2f"}
        stage_labels = ["急跌暫緩", "觀察低點", "轉強確認"]

        def _stage_span(i: int) -> str:
            is_current = i == stage
            is_done = i < stage
            if is_current:
                clr = stage_colors[i]
                return f'<span style="color:{clr};font-weight:700">● {stage_labels[i - 1]}</span>'
            if is_done:
                return f'<span style="color:#aaa">✓ {stage_labels[i - 1]}</span>'
            return f'<span style="color:#ddd">○ {stage_labels[i - 1]}</span>'

        stages_html = " <span style='color:#bbb'>→</span> ".join(
            _stage_span(i) for i in [1, 2, 3]
        )

        ilow_row = ""
        if ilow:
            stop_note = (
                f'<span style="color:#aaa;font-size:0.65rem"> '
                f"（盤中觀察點，非模型停損 {ld.stop_price:.1f}）</span>"
                if getattr(ld, "stop_price", None)
                else ""
            )
            ilow_row = (
                f'<div style="font-size:0.72rem;color:#555;margin-top:5px">'
                f'今日盤中觀察低點：<strong style="color:#1565c0">{ilow:.1f}</strong>'
                f"{stop_note}</div>"
            )

        border_color = stage_colors.get(stage, "#f57f17")
        return (
            f'<div style="margin:8px 0;padding:8px 10px;background:#f8f9fa;'
            f'border-left:3px solid {border_color};border-radius:0 6px 6px 0">'
            f'<div style="font-size:0.67rem;color:#999;margin-bottom:3px">今日價格走勢</div>'
            f'<div style="font-size:0.82rem;font-weight:600">{narrative}</div>'
            f'<div style="font-size:0.68rem;margin-top:5px">{stages_html}</div>'
            f"{ilow_row}"
            f"</div>"
        )

    @staticmethod
    def price_display_html(
        quote: object | None,
        cur_price: float | None,
        date_status: str,
    ) -> str:
        if date_status == "stale":
            html = '<span style="color:#e53935">⚠ 舊交易日資料</span>'
            if quote and getattr(quote, "trade_date", None):
                td = quote.trade_date
                html += (
                    f'<span style="font-size:0.62rem;color:#e53935">'
                    f" ({td[:4]}/{td[4:6]}/{td[6:]})</span>"
                )
            return html
        if date_status == "unknown" and not cur_price:
            return '<span style="color:#78909c">⚪ 日期未確認</span>'
        if cur_price:
            html = f"NT$ {cur_price:,.1f}"
            if quote and getattr(quote, "update_time", None):
                html += (
                    f'<span style="font-size:0.62rem;color:#aaa">'
                    f" ({quote.update_time})</span>"
                )
            return html
        html = '<span style="color:#f57f17">無即時成交</span>'
        if quote and getattr(quote, "update_time", None):
            html += (
                f'<span style="font-size:0.62rem;color:#aaa">'
                f" ({quote.update_time})</span>"
            )
        return html

    @staticmethod
    def buy_note_html(ld: object) -> str:
        from src.engines.live_decision import LiveStatus

        drop_statuses = (
            LiveStatus.RAPID_DROP,
            LiveStatus.WATCHING_LOW,
            LiveStatus.ENTRY_RECONFIRMED,
        )
        if getattr(ld, "status", None) not in drop_statuses:
            return ""
        if ld.status == LiveStatus.ENTRY_RECONFIRMED:
            return (
                '<div style="font-size:0.67rem;color:#558b2f;margin-top:3px">'
                "轉強觀察訊號 — 進場條件改善，但非正式 BUY 確認；仍需自行評估量價結構</div>"
            )
        rr = getattr(ld, "rr_current", None)
        # VISUAL_ONLY: rr < 1.5 selects stronger caution wording; does not affect execution guidance
        if rr is not None and rr < 1.5:
            return (
                f'<div style="font-size:0.67rem;color:#e65100;margin-top:3px">'
                f"BUY = 模型看好此 Setup ≠ 現價 R/R {rr:.1f}x 就是好時機</div>"
            )
        return (
            '<div style="font-size:0.67rem;color:#888;margin-top:3px">'
            "BUY = 模型看好此 Setup，非現在即可進場的指令</div>"
        )

    @staticmethod
    def plan_str_from_rec(
        entry_low: float | None,
        entry_high: float | None,
        stop_p: float | None,
        t1: float | None,
    ) -> str:
        parts = []
        if entry_low and entry_high:
            parts.append(f"進場 {entry_low:.1f}–{entry_high:.1f}")
        if stop_p:
            parts.append(f"停損 {stop_p:.1f}")
        if t1:
            parts.append(f"第一停利 {t1:.1f}")
        return "　".join(parts) if parts else "交易計劃待補"
