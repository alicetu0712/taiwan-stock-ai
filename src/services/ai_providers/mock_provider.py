"""
Mock provider — deterministic summaries from actual data, no LLM calls.
Default when ANTHROPIC_API_KEY is absent or AI research is not explicitly enabled.

Rules:
  - Only state what the data shows; never infer from zero or missing values
  - Annual (Q0) data labelled "全年年報"; quarterly (Q1-4) labelled "Qn 季報"
  - DATA_INSUFFICIENT = truly no record, not zero revenue / zero EPS
  - Section 8 (watch_next) always generated from available signals
"""

from __future__ import annotations

from datetime import datetime, timezone

from src.services.ai_providers.base import (
    AIResearchResult,
    BaseAIProvider,
    FactItem,
    StockDataContext,
)

PROMPT_VERSION = "mock-v2"


def _fmt_pct(v, suffix="") -> str:
    if v is None:
        return "DATA_INSUFFICIENT"
    sign = "+" if v >= 0 else ""
    return f"{sign}{v:.1f}%{suffix}"


def _trend(v: float | None) -> str:
    if v is None:
        return "DATA_INSUFFICIENT"
    if v > 10:
        return "明顯成長"
    if v > 2:
        return "小幅成長"
    if v >= -2:
        return "持平"
    if v > -10:
        return "小幅下滑"
    return "明顯下滑"


def _period_label(ctx: StockDataContext) -> str:
    """Return human-readable period label for financial data."""
    if ctx.fin_quarter is None or ctx.fin_quarter == 0:
        return f"{ctx.fin_year}年全年年報"
    return f"{ctx.fin_year}年Q{ctx.fin_quarter}季報"


class MockProvider(BaseAIProvider):
    """Deterministic rule-based summary. No API calls, no cost."""

    @property
    def name(self) -> str:
        return "mock"

    def analyze(self, ctx: StockDataContext) -> AIResearchResult:
        now = datetime.now(timezone.utc).isoformat()
        facts: list[FactItem] = []

        # ── 財務面 ──────────────────────────────────────────────────
        fin_parts = []
        if ctx.has_financials and ctx.fin_year:
            period = _period_label(ctx)
            if ctx.fin_eps is not None:
                fin_parts.append(f"EPS {ctx.fin_eps:+.2f}元")
            if ctx.fin_roe is not None:
                fin_parts.append(f"ROE {ctx.fin_roe:.1f}%")
            if ctx.fin_gross_margin is not None:
                fin_parts.append(f"毛利率 {ctx.fin_gross_margin:.1f}%")
            if ctx.fin_op_margin is not None:
                fin_parts.append(f"營業利益率 {ctx.fin_op_margin:.1f}%")
            if ctx.fin_debt_ratio is not None:
                fin_parts.append(f"負債比率 {ctx.fin_debt_ratio:.1f}%")
            fin_text = (
                period + "：" + "，".join(fin_parts) + "。"
                if fin_parts
                else f"{period}：財務欄位暫缺。"
            )
            facts.append(FactItem(fin_text, "financial_quarters", period))
        else:
            fin_text = "DATA_INSUFFICIENT：無財務年報/季報資料。"

        # ── 月營收 ────────────────────────────────────────────────
        rev_text = ""
        if ctx.has_revenue and ctx.rev_year and ctx.rev_month:
            rev_parts = []
            if ctx.rev_amount is not None:
                rev_parts.append(f"月營收 {ctx.rev_amount:,.0f}百萬")
            if ctx.rev_yoy is not None:
                rev_parts.append(
                    f"YoY {_fmt_pct(ctx.rev_yoy)}（{_trend(ctx.rev_yoy)}）"
                )
            if ctx.rev_prev_month_amount and ctx.rev_amount:
                mom = (
                    (ctx.rev_amount - ctx.rev_prev_month_amount)
                    / ctx.rev_prev_month_amount
                    * 100
                )
                rev_parts.append(f"MoM {_fmt_pct(mom)}")
            rev_text = (
                f" {ctx.rev_year}/{ctx.rev_month:02d}：" + "，".join(rev_parts) + "。"
                if rev_parts
                else ""
            )
            facts.append(
                FactItem(
                    rev_text.strip(),
                    "monthly_revenue",
                    f"{ctx.rev_year}-{ctx.rev_month:02d}",
                )
            )
        else:
            rev_text = " DATA_INSUFFICIENT：無月營收資料。"

        fin_section = fin_text + rev_text

        # ── 技術面 ────────────────────────────────────────────────
        if ctx.has_technical:
            close_str = f"NT${ctx.latest_close:,.1f}" if ctx.latest_close else "—"
            ma20_str = _fmt_pct(ctx.ma20_gap_pct)
            ma60_str = _fmt_pct(ctx.ma60_gap_pct)
            setup_str = ctx.setup_type or "未分類"
            sig_str = ctx.trade_signal or "—"
            score_str = f"{ctx.total_score:.0f}分" if ctx.total_score else "—"
            vol_str = f"{ctx.volume_ratio:.1f}x" if ctx.volume_ratio else "—"
            rs60_str = _fmt_pct(ctx.rs60_pct, "") if ctx.rs60_pct is not None else ""
            rs60_note = f"，RS60 {rs60_str}" if rs60_str else ""
            tech_text = (
                f"收盤 {close_str}，MA20 乖離 {ma20_str}，MA60 乖離 {ma60_str}{rs60_note}。"
                f"型態：{setup_str}，訊號：{sig_str}，評分 {score_str}，相對量能 {vol_str}。"
            )
            facts.append(
                FactItem(tech_text, "daily_prices + analysis_results", ctx.as_of_date)
            )
        else:
            tech_text = "DATA_INSUFFICIENT：無技術面/評分資料。"

        # ── 法人籌碼 ────────────────────────────────────────────────
        if ctx.has_chip and ctx.chip_date:
            chip_parts = []
            if ctx.chip_foreign_net is not None:
                chip_parts.append(f"外資 {ctx.chip_foreign_net:+,.0f}張")
            if ctx.chip_trust_net is not None:
                chip_parts.append(f"投信 {ctx.chip_trust_net:+,.0f}張")
            if ctx.chip_dealer_net is not None:
                chip_parts.append(f"自營商 {ctx.chip_dealer_net:+,.0f}張")
            chip_text = f"{ctx.chip_date}：" + "，".join(chip_parts) + "。"
            if ctx.chip_7d_foreign is not None:
                chip_text += f" 外資7日累計 {ctx.chip_7d_foreign:+,.0f}張。"
            if ctx.chip_days_stale is not None and ctx.chip_days_stale > 5:
                chip_text += (
                    f" ⚠️ 籌碼資料已 {ctx.chip_days_stale} 天未更新，請注意時效性。"
                )
            facts.append(FactItem(chip_text, "institutional_data", ctx.chip_date))
        else:
            chip_text = "DATA_INSUFFICIENT：三大法人資料僅含 Oct-Dec 2026 區間。"

        # ── 融資融券 ────────────────────────────────────────────
        if ctx.has_margin and ctx.margin_date:
            margin_parts = []
            if ctx.margin_balance is not None:
                margin_parts.append(f"融資餘額 {ctx.margin_balance:,.0f}張")
                # Change %
                if ctx.margin_balance_prev and ctx.margin_balance_prev > 0:
                    chg_pct = (
                        (ctx.margin_balance - ctx.margin_balance_prev)
                        / ctx.margin_balance_prev
                        * 100
                    )
                    sign = "+" if chg_pct >= 0 else ""
                    margin_parts.append(f"（日增減 {sign}{chg_pct:.1f}%）")
            if ctx.short_balance is not None:
                margin_parts.append(f"融券餘額 {ctx.short_balance:,.0f}張")
            if ctx.short_ratio is not None:
                margin_parts.append(f"券資比 {ctx.short_ratio:.1f}%")
                if ctx.short_ratio > 25:
                    margin_parts.append("⚠️ 券資比偏高（>25%），軋空風險需留意")
            margin_text = f"{ctx.margin_date}：" + "，".join(margin_parts) + "。"
            facts.append(FactItem(margin_text, "margin_trading", ctx.margin_date))
        else:
            margin_text = "DATA_INSUFFICIENT：無融資融券資料（本股可能不可信用交易）。"

        # ── 上漲因素 ─────────────────────────────────────────────
        upside = []
        if ctx.has_revenue and ctx.rev_yoy is not None and ctx.rev_yoy > 5:
            upside.append(f"月營收年增 {ctx.rev_yoy:+.1f}%，營收動能正面。")
        if (
            ctx.has_chip
            and ctx.chip_foreign_net is not None
            and ctx.chip_foreign_net > 0
        ):
            upside.append(f"外資當日買超 {ctx.chip_foreign_net:+,.0f}張，籌碼有支撐。")
        if (
            ctx.has_technical
            and ctx.ma20_gap_pct is not None
            and 0 < ctx.ma20_gap_pct < 10
        ):
            upside.append("股價在月線上方，短期趨勢偏多。")
        if ctx.trade_signal == "strong_buy":
            upside.append("V8.0 訊號達強力買進門檻，多項條件同步符合。")
        upside_text = (
            " ".join(upside)
            if upside
            else "DATA_INSUFFICIENT：無足夠資料分析上漲因素。"
        )

        # ── 下跌風險 ────────────────────────────────────────────
        downside = []
        if ctx.has_revenue and ctx.rev_yoy is not None and ctx.rev_yoy < -10:
            downside.append(f"月營收年減 {abs(ctx.rev_yoy):.1f}%，基本面走弱。")
        if (
            ctx.has_financials
            and ctx.fin_debt_ratio is not None
            and ctx.fin_debt_ratio > 70
        ):
            downside.append(
                f"負債比率 {ctx.fin_debt_ratio:.1f}%，財務槓桿較高，注意利率風險。"
            )
        if (
            ctx.has_technical
            and ctx.ma60_gap_pct is not None
            and ctx.ma60_gap_pct < -15
        ):
            downside.append(
                f"股價低於季線 {abs(ctx.ma60_gap_pct):.1f}%，中期趨勢偏空。"
            )
        if (
            ctx.has_chip
            and ctx.chip_7d_foreign is not None
            and ctx.chip_7d_foreign < -1000
        ):
            downside.append(
                f"外資7日合計賣超 {abs(ctx.chip_7d_foreign):,.0f}張，主力籌碼流出。"
            )
        if ctx.has_margin and ctx.short_ratio is not None and ctx.short_ratio > 25:
            downside.append(f"券資比達 {ctx.short_ratio:.1f}%，融券空方壓力顯著。")
        # Always include base stop-loss reminder
        downside.append("過去134筆同類型信號研究：約75%最大回撤超過-7%，停損紀律重要。")
        downside_text = " ".join(downside)

        # ── 值得關注的原因 ──────────────────────────────────────
        why = []
        if ctx.trade_signal == "strong_buy":
            score_note = f"評分 {ctx.total_score:.0f}分" if ctx.total_score else ""
            why.append(f"V8.0 訊號為強力買進（{score_note}）。")
        elif ctx.trade_signal == "buy":
            why.append("V8.0 訊號為買進。")
        if ctx.setup_type:
            setup_map = {
                "pullback_buy": "回調承接型態：前期漲勢後整理，等待反彈。",
                "breakout": "突破型態：股價突破前高或整理區，動能強。",
                "near_breakout": "接近突破：尚未確認，需觀察成交量確認。",
                "pullback_hold": "持有型回調：已進場者觀察支撐是否有效。",
            }
            why.append(setup_map.get(ctx.setup_type, f"型態：{ctx.setup_type}。"))
        why_text = " ".join(why) if why else "DATA_INSUFFICIENT：無評分或訊號資料。"

        # ── 白話摘要 ─────────────────────────────────────────────
        status_parts = []
        if ctx.has_technical and ctx.total_score:
            status_parts.append(f"評分 {ctx.total_score:.0f}分")
        if ctx.has_revenue and ctx.rev_yoy is not None:
            status_parts.append(
                f"營收{'成長' if ctx.rev_yoy > 2 else '下滑' if ctx.rev_yoy < -2 else '持平'}"
            )
        if ctx.has_chip and ctx.chip_foreign_net is not None:
            status_parts.append("外資買超" if ctx.chip_foreign_net > 0 else "外資賣超")
        if status_parts:
            summary = (
                f"{ctx.stock_name}（{ctx.stock_id}）目前 "
                + "、".join(status_parts)
                + f"。{why_text}"
            )
        else:
            summary = (
                f"{ctx.stock_name}（{ctx.stock_id}）資料暫不完整，以下為現有資料摘要。"
            )

        # ── 重大消息 ──────────────────────────────────────────────
        if ctx.has_events and ctx.recent_events:
            ev_lines = []
            for ev in ctx.recent_events[:3]:
                title = (ev.get("title") or "")[:80]
                pub = (ev.get("published_at") or "")[:10]
                q = ev.get("source_quality") or "unknown"
                q_label = "官方" if q == "official" else q
                date_str = pub if pub else "日期不明"
                title_safe = (
                    title.replace("&", "&amp;")
                    .replace("<", "&lt;")
                    .replace(">", "&gt;")
                )
                ev_lines.append(f"• [{date_str}][{q_label}] {title_safe}")
            events_text = "<br>".join(ev_lines)
            events_text += "<br><small style='color:#9e9e9e'>來源：TWSE MOPS；TPEx 未涵蓋。</small>"
            facts.append(
                FactItem(
                    f"{len(ctx.recent_events)} 筆公司事件（最新：{ctx.recent_events[0].get('published_at', '')}）",
                    "company_events",
                    ctx.as_of_date,
                )
            )
        else:
            events_text = (
                "DATA_INSUFFICIENT：本股尚無 MOPS 重大事件記錄。"
                "如需查詢，請至公開資訊觀測站 mops.twse.com.tw 輸入股票代號。"
            )

        # ── 接下來需要觀察什麼（Section 8） ──────────────────────
        watch = []
        if ctx.setup_type == "near_breakout":
            watch.append("成交量是否放大確認突破——無量突破多為假突破。")
        elif ctx.setup_type == "pullback_buy":
            watch.append("回調是否止穩、收盤價是否守住關鍵均線（MA20）。")
        elif ctx.setup_type == "breakout":
            watch.append("突破後是否維持，以及是否出現回測不破確認訊號。")
        if ctx.has_revenue:
            watch.append("下次月營收公告（約次月10日）：持續追蹤YoY趨勢。")
        if ctx.has_financials:
            period_next = "下季財報" if (ctx.fin_quarter or 0) > 0 else "下年度年報"
            watch.append(f"留意{period_next}是否維持獲利能力。")
        if ctx.has_chip and ctx.chip_foreign_net is not None:
            if ctx.chip_foreign_net > 0:
                watch.append("外資是否持續買進——若連續3日以上買超，籌碼面強化。")
            else:
                watch.append("外資是否轉為買超——目前賣超，觀察籌碼面是否改善。")
        if ctx.has_margin and ctx.margin_balance is not None:
            if ctx.margin_balance_prev and ctx.margin_balance_prev > 0:
                trend = ctx.margin_balance - ctx.margin_balance_prev
                if trend > 0:
                    watch.append("融資餘額持續增加，注意追高風險——下跌時強迫賣壓較大。")
                else:
                    watch.append("融資餘額減少，停損壓力已初步釋放，觀察是否持續去化。")
        if not watch:
            watch = ["DATA_INSUFFICIENT：資料不足以提供具體觀察建議。"]
        watch_text = " ".join(f"• {w}" for w in watch)

        # ── 資料來源 ────────────────────────────────────────────
        sources = []
        if ctx.has_financials:
            sources.append(f"財務資料（{_period_label(ctx)}，financial_quarters）")
        if ctx.has_revenue:
            sources.append(
                f"月營收（{ctx.rev_year}/{ctx.rev_month:02d}，monthly_revenue）"
            )
        if ctx.has_chip:
            sources.append(f"三大法人（{ctx.chip_date}，institutional_data）")
        if ctx.has_technical:
            sources.append(
                f"技術面/評分（{ctx.as_of_date}，daily_prices + analysis_results）"
            )
        if ctx.has_margin:
            sources.append(f"融資融券（{ctx.margin_date}，margin_trading）")
        if ctx.has_events:
            sources.append(
                f"MOPS 重大事件（最新：{ctx.recent_events[0].get('published_at', '?')}，company_events；僅 TWSE）"
            )
        else:
            sources.append("MOPS 重大事件：無資料")
        sources_text = (
            "分析時間：" + now[:19] + "Z。"
            "資料來源：" + "；".join(sources) + "。"
            " 此為免費規則摘要（無 LLM 呼叫）。"
        )

        return AIResearchResult(
            stock_id=ctx.stock_id,
            stock_name=ctx.stock_name,
            as_of_date=ctx.as_of_date,
            summary=summary,
            why_notable=why_text,
            financials=fin_section,
            technicals=tech_text,
            chip_data=chip_text,
            margin_risk=margin_text,
            upside_factors=upside_text,
            downside_risks=downside_text,
            events=events_text,
            data_sources=sources_text,
            watch_next=watch_text,
            provider=self.name,
            model_version="mock-deterministic-v2",
            prompt_version=PROMPT_VERSION,
            analysis_timestamp=now,
            facts=facts,
            is_mock=True,
        )
