"""
pages/live_monitor.py — 📡 Live Decision Monitor

每 N 秒自動更新盤中即時股價，判斷 AI 訊號的進場條件是否仍成立。

設計原則：
  - AI 原始訊號（BUY ★）固定不變，來自每日收盤後分析
  - BUY ≠ Good Entry：模型看好 Setup，不等於現在進場 R/R 合理
  - 盤中只判斷「現在能不能執行這個 BUY 計畫」
  - State Transition 寫入 DB：狀態改變時透過 live_execution_service 落地，
    供日後 Forward 研究（門檻最佳化、RAPID_DROP 效果驗證等）
"""

import logging
from datetime import date

import streamlit as st

logger = logging.getLogger(__name__)


def _post_market_status_label(ld, cur_price, rec, date_status) -> tuple:
    """
    Pure-presentation: derive after-hours entry status label from price vs zone.
    Returns (label, bg_color, text_color, icon).
    Does NOT affect effective entry status or strategy thresholds.
    """
    if date_status != "valid" or cur_price is None:
        return "資料不足，無法判斷", "#f5f5f5", "#888", "⚪"

    entry_low = (rec or {}).get("entry_low")
    entry_high = (rec or {}).get("entry_high")

    if entry_low is not None and entry_high is not None:
        if entry_low <= cur_price <= entry_high:
            return "收盤價位於進場區", "#e8f5e9", "#2e7d32", "🟢"
        return "收盤價已超出進場區", "#fff3e0", "#e65100", "🟠"

    # No entry zone (SELL/WAIT signals with no zone defined)
    if ld.label == "可進場":
        return "收盤價位於進場區", "#e8f5e9", "#2e7d32", "🟢"

    return "等待進場確認", "#e3f2fd", "#1565c0", "🔵"


def _effective_signal_date(sel_date: date) -> date:
    """
    Live Monitor 的 signal_date 解析：
      - 盤中（sel_date == today, 且今天是交易日）→ 監控前一交易日的訊號
        （signal_date = prev_trading_day(today)，execution_date = today）
      - 其他（歷史查詢 / 非交易日）→ 直接用 sel_date

    設計緣由：模型在收盤後產生訊號（signal_date = 10/13），
    實際可執行是下一交易日（execution_date = 10/14）。
    如果 UI 直接用 today(10/14) 查推薦，會找不到任何資料。
    """
    from src.core.trading_calendar import is_trading_day, prev_trading_day

    today = date.today()
    if sel_date == today and is_trading_day(today):
        prev = prev_trading_day(today)
        return prev if prev is not None else sel_date
    return sel_date


def _select_live_signals(signal_date: date) -> "tuple[list, dict]":
    """
    Single pipeline：回傳 (eligible_recs, diagnostics)。

    直接查 Recommendation + DailyPrice（不經過 @st.cache_data 的 load_db_recommendations），
    確保 count pass 與 eligible list 使用完全相同的 filter 邏輯與 source of truth。

    diagnostics keys：
      signal_date, exec_date, total_recs, buy_count,
      excl_invalid, excl_non_core, excl_lifecycle, not_yet_executable,
      eligible_count, eligible_stocks [(sid, name)]
    """
    from src.core.trading_calendar import next_trading_day
    from src.database import Recommendation, get_session

    today = date.today()
    exec_date = next_trading_day(signal_date)

    # ── single DB pass：count + select（不經過 load_db_recommendations 的 cache）────
    s = get_session()
    all_rows = (
        s.query(
            Recommendation.id,
            Recommendation.stock_id,
            Recommendation.stock_name,
            Recommendation.trade_signal,
            Recommendation.tier,
            Recommendation.is_valid,
            Recommendation.lifecycle_status,
            Recommendation.entry_low,
            Recommendation.entry_high,
            Recommendation.stop_price,
            Recommendation.target1,
            Recommendation.setup_type,
        )
        .filter(Recommendation.date == signal_date)
        .all()
    )

    # 訊號價：signal_date 的收盤價（DailyPrice）
    buy_sids = [r.stock_id for r in all_rows if r.trade_signal in ("buy", "strong_buy")]
    price_map: dict = {}
    if buy_sids:
        from src.database import DailyPrice

        price_rows = (
            s.query(DailyPrice.stock_id, DailyPrice.close)
            .filter(DailyPrice.date == signal_date, DailyPrice.stock_id.in_(buy_sids))
            .all()
        )
        price_map = {r.stock_id: r.close for r in price_rows}
    s.close()

    total_recs = len(all_rows)
    buy_rows = [r for r in all_rows if r.trade_signal in ("buy", "strong_buy")]
    # Core Picks BUY：只計 tier='recommend' 的 BUY 訊號，與 eligible 邏輯一致
    core_recs = [r for r in all_rows if r.tier == "recommend"]
    core_buy_rows = [r for r in buy_rows if r.tier == "recommend"]

    excl_invalid = excl_non_core = excl_lifecycle = not_yet_executable = 0
    if exec_date is not None and exec_date > today:
        # not_yet_executable 只計 Core Picks BUY（eligible 的真實候選數）
        not_yet_executable = len(core_buy_rows)
    else:
        for r in buy_rows:
            if r.is_valid is False:
                excl_invalid += 1
            elif r.tier != "recommend":
                excl_non_core += 1
            elif r.lifecycle_status in ("invalidated", "superseded"):
                excl_lifecycle += 1

    # ── eligible list（相同 filter 邏輯，直接從 all_rows 建構）────────────
    eligible = [
        {
            "sid": r.stock_id,
            "name": r.stock_name or r.stock_id,
            "trade_signal": r.trade_signal,
            "price": price_map.get(r.stock_id),
            "entry_low": r.entry_low,
            "entry_high": r.entry_high,
            "stop_price": r.stop_price,
            "target1": r.target1,
            "setup_type": r.setup_type,
            "rec_db_id": r.id,
            "rec_date": signal_date,
        }
        for r in buy_rows
        if r.tier == "recommend"
        and r.is_valid is not False
        and r.lifecycle_status not in ("invalidated", "superseded")
        and (exec_date is None or exec_date <= today)
    ]

    # overnight context for exec_date（read-only from DB，不呼叫外部 API）
    overnight_ctx = None
    if exec_date is not None:
        try:
            from src.services.overnight_service import get_overnight_context

            overnight_ctx = get_overnight_context(exec_date)
        except Exception:
            pass

    diag: dict = {
        "signal_date": signal_date,
        "exec_date": exec_date,
        "total_recs": total_recs,
        "core_recs_count": len(core_recs),
        "buy_count": len(buy_rows),  # 全 tier BUY（資訊用）
        "core_buy_count": len(core_buy_rows),  # Core Picks BUY（eligible 邏輯基準）
        "excl_invalid": excl_invalid,
        "excl_non_core": excl_non_core,
        "excl_lifecycle": excl_lifecycle,
        "not_yet_executable": not_yet_executable,  # 現為 core_buy_rows 數量
        "eligible_count": len(eligible),
        "eligible_stocks": [(r.get("sid"), r.get("name")) for r in eligible],
        "overnight_ctx": overnight_ctx,
    }

    return eligible, diag


def _render_overnight_diagnostics(ctx) -> None:
    """Render overnight context fields inside the diagnostics expander."""
    from src.engines.overnight_risk import risk_reasons_from_json
    from src.presentation.live_presenter import LivePresenter

    st.markdown(
        f"**🌙 隔夜市場**：{LivePresenter.overnight_risk_badge(ctx.risk_level)}　"
        f"<span style='font-size:0.75rem;color:#888'>"
        f"US {ctx.us_market_date or '—'} · {ctx.data_quality} · {ctx.overnight_rule_version}"
        f"</span>",
        unsafe_allow_html=True,
    )
    c1, c2 = st.columns(2)
    with c1:
        st.markdown(
            f"S&P 500 `{LivePresenter.fmt_pct(ctx.sp500_return_pct)}`　"
            f"Nasdaq `{LivePresenter.fmt_pct(ctx.nasdaq_return_pct)}`　"
            f"SOX `{LivePresenter.fmt_pct(ctx.sox_return_pct)}`"
        )
    with c2:
        vix_str = f"{ctx.vix_close:.1f}" if ctx.vix_close else "—"
        vix_chg = (
            f" ({LivePresenter.fmt_pct(ctx.vix_change_pct)})"
            if ctx.vix_change_pct
            else ""
        )
        st.markdown(
            f"VIX `{vix_str}{vix_chg}`　"
            f"Fetched `{ctx.fetched_at.strftime('%H:%M') if ctx.fetched_at else '—'}`"
        )

    reasons = risk_reasons_from_json(ctx.risk_reasons_json or "[]")
    if reasons:
        st.markdown(
            "　".join(
                f"`{r.code}` {r.message}（{LivePresenter.fmt_pct(r.value)}）"
                for r in reasons
            )
        )


def _render_signal_diagnostics(sel_date: date, signal_date: date, diag: dict) -> None:
    """預設收合的診斷 expander；Core Picks BUY > 0 但 eligible = 0 時自動展開。"""
    core_buy = diag.get("core_buy_count", diag["buy_count"])
    all_buy = diag["buy_count"]
    eligible = diag["eligible_count"]
    # 只有 Core Picks BUY 存在但尚不可執行才顯示 warn
    warn = core_buy > 0 and eligible == 0
    header = (
        "⚠️ 診斷資訊（Core Picks BUY 存在但 Eligible = 0）" if warn else "🔍 診斷資訊"
    )

    with st.expander(header, expanded=warn):
        c1, c2 = st.columns(2)
        with c1:
            st.markdown(f"**Execution Date**：{sel_date}")
            st.markdown(f"**Signal Date**：{signal_date}")
            # ── 區分全 tier vs Core Picks ──────────────────────────
            total = diag["total_recs"]
            core_cnt = diag.get("core_recs_count", "—")
            st.markdown(
                f"**Recommendations**：{total}　"
                f"<span style='font-size:0.85em;color:#888'>（Core Picks {core_cnt} ／ 其他 tier {total - core_cnt if isinstance(core_cnt, int) else '—'}）</span>",
                unsafe_allow_html=True,
            )
            st.markdown(
                f"**BUY / BUY★**：Core Picks {core_buy}　"
                f"<span style='font-size:0.85em;color:#888'>（全 tier {all_buy}，含 Watch / Opportunity）</span>",
                unsafe_allow_html=True,
            )
            st.markdown(f"**Eligible Live Signals**：{eligible}")
        with c2:
            if diag["eligible_stocks"]:
                names = "、".join(
                    f"{name}（{sid}）" if name else sid
                    for sid, name in diag["eligible_stocks"]
                )
                st.markdown(f"**監控**：{names}")
            else:
                st.markdown("**監控**：無")
            excl_parts = [
                f"Invalid {diag['excl_invalid']}",
                f"Non-Core {diag['excl_non_core']}",
                f"Expired {diag['excl_lifecycle']}",
                f"Not Yet Executable {diag['not_yet_executable']}",
            ]
            st.markdown(f"**排除**：{'｜'.join(excl_parts)}")

        # Overnight context section
        ctx = diag.get("overnight_ctx")
        if ctx is not None:
            st.markdown("---")
            _render_overnight_diagnostics(ctx)
        else:
            st.markdown("---")
            st.markdown("**🌙 隔夜市場**：⚪ 尚未建立（盤前由 Collector 自動取得）")

        if diag["total_recs"] == 0:
            st.error(f"⛔ {signal_date} 無任何 Recommendation（pipeline 可能未執行）。")
        elif warn:
            reasons = []
            if diag["excl_non_core"]:
                reasons.append(
                    f"{diag['excl_non_core']} 個 Non-Core（tier ≠ recommend）"
                )
            if diag["excl_invalid"]:
                reasons.append(f"{diag['excl_invalid']} 個 Invalid（is_valid=False）")
            if diag["excl_lifecycle"]:
                reasons.append(
                    f"{diag['excl_lifecycle']} 個 Expired（停損或 Superseded）"
                )
            if diag["not_yet_executable"]:
                st.warning(
                    f"⚠️ {signal_date} 有 **{core_buy} 個 Core Picks BUY**，"
                    f"但 execution_date = {diag['exec_date']} > today（尚未可執行）。\n\n"
                    f"另有 {all_buy - core_buy} 個 Watch/Opportunity tier BUY 訊號，"
                    f"不納入正式 Core Picks 監控。"
                )
            elif reasons:
                st.warning(
                    f"⚠️ {signal_date} 有 {core_buy} 個 Core Picks BUY，Eligible = 0。\n\n"
                    f"排除原因：{'、'.join(reasons)}"
                )


def _live_cards(
    recs: list,
    market_map: dict,
    signal_date: "date",
    interval: int = 10,
    overnight_ctx=None,
) -> None:
    """
    Live 卡片內容，由外部 fragment 包裝以支援動態刷新頻率。
    狀態轉換（State Transition）透過 live_execution_service 寫入 DB。
    """
    from dashboard.loaders import load_avg_volumes
    from src.collectors.intraday_collector import (
        best_price,
        fetch_intraday,
        quote_date_status,
    )
    from src.engines.live_decision import evaluate_entry_status, market_session_label
    from src.presentation.live_presenter import LivePresenter
    from src.services.live_execution_service import record_if_transition

    _presenter = LivePresenter()

    session_label = market_session_label()
    is_live = session_label == "盤中"

    stock_ids = [r["sid"] for r in recs]
    quotes = fetch_intraday(stock_ids, market_map=market_map)
    avg_vols = load_avg_volumes(tuple(stock_ids))

    # 每個 (stock_id, signal_date) 的最後記錄狀態，跨 fragment 刷新保留
    if "lm_status_map" not in st.session_state:
        st.session_state["lm_status_map"] = {}
    status_map: dict = st.session_state["lm_status_map"]

    signal_date_str = str(signal_date)

    import zoneinfo
    from datetime import datetime

    now_str = datetime.now(zoneinfo.ZoneInfo("Asia/Taipei")).strftime("%H:%M:%S")
    status_color = "#00897b" if is_live else "#78909c"
    refresh_span = (
        f'<span style="font-size:0.72rem;color:#00897b">🔄 每 {interval} 秒自動刷新</span>'
        if is_live
        else ""
    )
    st.markdown(
        f'<div style="display:flex;align-items:center;gap:10px;margin-bottom:12px">'
        f'<span style="background:{status_color};color:white;padding:3px 10px;'
        f'border-radius:12px;font-size:0.75rem;font-weight:700">{session_label}</span>'
        f'<span style="font-size:0.72rem;color:#888">最後更新：{now_str}</span>'
        f"{refresh_span}"
        f"</div>",
        unsafe_allow_html=True,
    )

    if not recs:
        st.info("今日無 BUY / BUY★ 推薦，無需監控。")
        return

    cols = st.columns(2)
    for idx, rec in enumerate(recs):
        sid = rec["sid"]
        name = rec.get("name") or sid
        quote = quotes.get(sid)

        cur_price = best_price(quote) if quote else None  # 只取真實成交（z 欄位）
        intraday_low = quote.low if quote else None
        date_status = quote_date_status(quote) if quote else "unknown"
        # fail-closed：只有 date_status=="valid" 才允許輸出正向進場訊號
        date_known = date_status == "valid"

        ld = evaluate_entry_status(
            cur_price, rec, intraday_low=intraday_low, date_known=date_known
        )

        # State Transition → DB
        # session_state 只作 cache 以避免每輪都打 DB query。
        # 只有 cache 顯示「可能有變化（或此 session 首次見到此股）」才呼叫
        # record_if_transition()，由它自己查 DB 做最終確認。
        map_key = (sid, signal_date_str)
        new_st = ld.status.value
        if status_map.get(map_key) != new_st:
            record_if_transition(
                stock_id=sid,
                signal_date=signal_date,
                ld=ld,
                rec=rec,
                quote_trade_date=quote.trade_date if quote else None,
                quote_quality=date_status,
            )
            status_map[map_key] = new_st

        sig_price = rec.get("price")
        avg_vol_20d = avg_vols.get(sid)
        rel_vol = (
            round(quote.volume / avg_vol_20d, 2)
            if quote and quote.volume and avg_vol_20d and avg_vol_20d > 0
            else None
        )
        card = _presenter.present(
            rec,
            ld,
            quote,
            date_status,
            overnight_ctx,
            rel_vol=rel_vol,
            is_live=is_live,
        )

        # ── Level 1：精簡卡片（新順序：狀態 → 價格 → 計劃 → 量 → 條件 → 觀察）
        # After-hours: show price-vs-zone presentation label instead of live label.
        # Presentation only — does not change effective entry status or thresholds.
        if not is_live:
            _pm_label, _pm_bg, _pm_color, _pm_icon = _post_market_status_label(
                ld, cur_price, rec, date_status
            )
            _status_badge = (
                f'<span style="display:inline-flex;align-items:center;gap:5px;'
                f"background:{_pm_bg};color:{_pm_color};border-radius:16px;"
                f'padding:4px 10px;font-size:0.78rem;font-weight:700">'
                f"{_pm_icon} {_pm_label}</span>"
            )
        else:
            _status_badge = card.status_badge_html

        html = f"""
<div style="border:1px solid {card.border_color}33;border-left:4px solid {card.border_color};
            border-radius:10px;padding:14px 16px;background:#fff;margin-bottom:4px">

  <!-- 標題列 -->
  <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:8px">
    <div>
      <div style="font-size:1rem;font-weight:700">{name}</div>
      <div style="font-size:0.72rem;color:#888">{sid}</div>
    </div>
    <div style="text-align:right">
      <div style="font-size:1.1rem;font-weight:900;color:{card.signal_color}">
        {card.signal_label}
        <span style="font-size:0.65rem;color:#2e7d32;font-weight:600">正式推薦</span>
      </div>
    </div>
  </div>

  <!-- 1. 目前進場狀態 + 2. 白話判斷原因 -->
  <div style="margin-bottom:8px">
    {_status_badge}
    <div style="font-size:0.72rem;color:#555;margin-top:4px;line-height:1.5">{card.reason}</div>
  </div>

  <!-- 3. 最新報價 -->
  <div style="display:flex;align-items:baseline;gap:10px;margin-bottom:4px">
    <div>
      <div style="font-size:0.65rem;color:#aaa;margin-bottom:1px">{card.price_label}</div>
      <div style="font-size:1.5rem;font-weight:800">{card.price_display}</div>
    </div>
    <div style="margin-top:12px">{card.delta_html}</div>
  </div>

  <!-- 隔夜市場（精簡：風險燈號 + 建議標籤） -->
  {card.overnight_l1_html}

  <!-- 4. 理想進場區間 + 5. 預期R/R + 6. 成交量 -->
  <div style="font-size:0.68rem;color:#888;background:#f8f9fa;
              border-radius:6px;padding:5px 8px;margin-top:6px">
    {card.plan_str}
    {card.rr_plain_block}
    {card.volume_html}
  </div>

  <!-- 7. 已滿足/未滿足進場條件 -->
  {card.conditions_html}

  <!-- 8. 接下來需要觀察什麼 -->
  {card.next_watch_html}

  <!-- 底部注意 -->
  <div style="margin-top:6px;font-size:0.63rem;color:#bdbdbd">
    研究觀察訊號，不代表所有買進條件均已成立，非正式操作指令
  </div>
</div>"""

        # ── Level 2 & 3 expanders ────────────────────────────────────────
        with cols[idx % 2]:
            st.html(html)

            with st.expander("📊 情境說明", expanded=card.l2_expanded):
                if card.buy_note_html:
                    st.html(card.buy_note_html)
                if card.drop_html:
                    st.html(card.drop_html)
                st.html(card.overnight_full_html)

            with st.expander("🔬 進階技術說明", expanded=False):
                if card.plain_html:
                    st.html(card.plain_html)
                col_a, col_b = st.columns(2)
                with col_a:
                    if sig_price:
                        st.caption(f"訊號參考價：NT$ {sig_price:,.1f}")
                    if ld.intraday_low:
                        st.caption(f"盤中觀察低點：{ld.intraday_low:.1f}")
                    if ld.rr_current is not None and ld.rr_current > 0:
                        st.caption(f"毛 R/R（現價計）：{ld.rr_current:.2f}x")
                with col_b:
                    if date_status != "valid":
                        st.caption(f"報價狀態：{date_status}")
                    if cur_price and sig_price:
                        diff_pct = (cur_price - sig_price) / sig_price * 100
                        st.caption(f"vs 訊號價：{diff_pct:+.1f}%")
                    if rel_vol is not None and avg_vol_20d:
                        st.caption(
                            f"量比計算：{rel_vol:.2f}x（當日量/20D日均量 {avg_vol_20d:,.0f}千股）"
                        )

            # ── 登記買入（永遠顯示，不受進場狀態/收盤/WAIT 限制）──────────
            # 此按鈕登記使用者已完成的實際成交，非系統發出買進指令。
            try:
                from dashboard._pages.overview import _register_buy_form

                _register_buy_form(rec)
            except Exception:
                pass


def _live_actual_cards(
    enriched_positions: list, market_map: dict, interval: int = 10
) -> None:
    """
    P5: Intraday monitoring cards for all ACTUAL open positions.
    Uses fetch_intraday + compute_position_state; shows stop/T1/T2 warnings.
    Does NOT write to DB; read-only intraday display.
    """
    import zoneinfo
    from datetime import datetime

    from src.collectors.intraday_collector import (
        best_price,
        fetch_intraday,
        quote_date_status,
    )
    from src.services.position_analysis_engine import Code, compute_position_state

    if not enriched_positions:
        st.caption("無開倉持倉")
        return

    stock_ids = [e["stock_id"] for e in enriched_positions]
    quotes = fetch_intraday(stock_ids, market_map=market_map)

    now_cst = datetime.now(zoneinfo.ZoneInfo("Asia/Taipei")).strftime("%H:%M:%S")
    st.caption(f"最後更新：{now_cst}　每 {interval} 秒自動刷新")

    cols = st.columns(2)
    for idx, e in enumerate(enriched_positions):
        sid = e["stock_id"]
        name = e.get("stock_name", sid)
        quote = quotes.get(sid)
        cur_price = best_price(quote) if quote else None
        date_status = quote_date_status(quote) if quote else "unknown"

        # Merge intraday price into enriched dict (non-destructive copy)
        pos = dict(e)
        if cur_price is not None and date_status == "valid":
            pos["current_price"] = cur_price
            pos["price_stale"] = False
        elif cur_price is not None:
            pos["current_price"] = cur_price
            pos["price_stale"] = True  # date unknown — treat as potentially stale

        state = compute_position_state(pos)

        # Choose background color based on severity
        _ALERT_CODES = {
            Code.STOP_TRIGGERED,
            Code.AT_T2,
            Code.AT_T1,
            Code.ELEVATED_ALERT,
        }
        is_alert = state.code in _ALERT_CODES

        with cols[idx % 2]:
            border_color = state.color if is_alert else "#e0e0e0"
            st.markdown(
                f'<div style="border:2px solid {border_color};border-radius:8px;'
                f'padding:10px 12px;margin-bottom:8px;background:{state.bg}">'
                f'<div style="font-weight:700;font-size:0.9rem">{name}（{sid}）</div>'
                f'<div style="font-size:0.8rem;color:{state.color};margin-top:4px">'
                f"{state.icon} {state.label}</div>"
                f'<div style="font-size:0.78rem;color:#555;margin-top:4px;line-height:1.4">'
                f"{state.summary[:120] + '…' if len(state.summary) > 120 else state.summary}"
                f"</div>"
                f'<div style="font-size:0.72rem;color:#888;margin-top:4px">'
                f"現價：{cur_price:.2f} | 均成本：{e.get('avg_cost') or '—'} | "
                f"停損：{e.get('effective_stop') or '—'}"
                f"</div>"
                f"</div>",
                unsafe_allow_html=True,
            )


def page_live_monitor(sel_date: date) -> None:
    st.markdown("### 📡 Live Decision Monitor")
    st.caption("AI 訊號每日收盤後固定。盤中只更新「現在能不能執行」的即時判斷。")

    # sel_date = today 時，盤中實際應監控前一交易日的訊號（execution_date = today）
    signal_date = _effective_signal_date(sel_date)

    # T3: share guard state with today's pipeline — live monitor must respect the same
    # DATA_UNAVAILABLE gate as the overview page. Historical BUY signals or existing
    # Recommendation rows do not bypass the guard for the signal_date.
    try:
        from dashboard.loaders import load_recommendations_state as _load_rec_state

        _guard_state = _load_rec_state(signal_date)
        _lm_guard_active = _guard_state["status"] == "data_unavailable"
    except Exception:
        _lm_guard_active = (
            False  # fail-open only here: guard state unknown ≠ guard confirmed
        )

    if _lm_guard_active:
        st.error(
            "🔒 **大盤資料不足（DATA_UNAVAILABLE）**：MARKET_DATA_GUARD 已抑制 "
            f"{signal_date} 正式推薦。盤中即時觀察僅供歷史訊號追蹤，今日不得視為可執行進場依據。"
        )

    buy_recs, diag = _select_live_signals(signal_date)

    if signal_date != sel_date:
        st.caption(f"🗓 監控 {signal_date} 訊號（execution_date = {sel_date}）")

    _render_signal_diagnostics(sel_date, signal_date, diag)

    # ── P5: ACTUAL 持倉盤中監控 ─────────────────────────────────────────────
    _actual_positions: list = []
    _actual_market_map: dict = {}
    try:
        from src.database import ActualPosition, Stock, get_session
        from src.services.actual_position_service import enrich_positions_full

        _as = get_session()
        _ap_rows = (
            _as.query(ActualPosition)
            .filter(ActualPosition.status == "open")
            .order_by(ActualPosition.open_date.desc())
            .all()
        )
        if _ap_rows:
            _actual_positions = enrich_positions_full(_as, _ap_rows)
            _ap_stock_ids = [e["stock_id"] for e in _actual_positions]
            _stk_rows = _as.query(Stock).filter(Stock.stock_id.in_(_ap_stock_ids)).all()
            _actual_market_map = {s.stock_id: s.market for s in _stk_rows}
        _as.close()
    except Exception as _exc:
        logger.error("P5 ACTUAL load failed: %s", _exc, exc_info=True)

    if _actual_positions:
        st.markdown("#### 💼 持倉盤中監控（ACTUAL 開倉）")
        st.caption(
            "即時確認停損 / 停利條件是否觸發。停損條件觸發不等於自動成交，需您自行操作。"
        )

        # Snapshot freshness (shared resolver — identical logic to 我的持股 page, C2).
        try:
            from dashboard.freshness import resolve_snapshot_freshness as _rsf
            from src.services.position_snapshot_service import get_latest_snapshot

            _fs = get_session()
            try:
                _latest_snap = None
                for _e in _actual_positions:
                    _pid = _e.get("id")
                    if _pid is None:
                        continue
                    _snap = get_latest_snapshot(_fs, _pid)
                    if _snap and _snap.get("snapshot_date"):
                        _sd = date.fromisoformat(str(_snap["snapshot_date"])[:10])
                        if _latest_snap is None or _sd > _latest_snap:
                            _latest_snap = _sd
                _lm_state, _lm_caption = _rsf(
                    latest_snapshot_date=_latest_snap,
                    today=date.today(),
                    session=_fs,
                )
                st.caption(_lm_caption)
            finally:
                _fs.close()
        except Exception as _lm_fr_err:
            logger.debug("live_monitor freshness unavailable: %s", _lm_fr_err)

        # selectbox 在 fragment 外
        col_ap1, col_ap2, _ = st.columns([2, 2, 4])
        with col_ap1:
            ap_refresh = st.selectbox(
                "持倉刷新頻率",
                options=[10, 30, 60],
                index=0,
                format_func=lambda x: f"每 {x} 秒",
                key="lm_ap_refresh",
            )
        with col_ap2:
            st.metric("監控持倉數", len(_actual_positions))

        @st.fragment(run_every=f"{ap_refresh}s")
        def _actual_auto_refresh():
            _live_actual_cards(
                _actual_positions, _actual_market_map, interval=ap_refresh
            )

        _actual_auto_refresh()

        st.markdown("---")

    if not buy_recs:
        if diag["total_recs"] == 0:
            st.info(f"📭 {signal_date} 無 Recommendation 資料（pipeline 可能未執行）。")
        else:
            st.info(f"📭 {signal_date} 無可監控的 BUY 訊號。")
        return

    try:
        from src.database import Stock, get_session

        s = get_session()
        stocks = (
            s.query(Stock)
            .filter(Stock.stock_id.in_([r["sid"] for r in buy_recs]))
            .all()
        )
        s.close()
        market_map = {stk.stock_id: stk.market for stk in stocks}
    except Exception:
        market_map = {}

    # selectbox 必須在 fragment 外，才能讀到最新值
    col_cfg1, col_cfg2, _ = st.columns([2, 2, 4])
    with col_cfg1:
        refresh_interval = st.selectbox(
            "自動刷新頻率",
            options=[5, 10, 30, 60],
            index=1,
            format_func=lambda x: f"每 {x} 秒",
            key="lm_refresh",
        )
    with col_cfg2:
        st.metric("監控標的數", len(buy_recs))

    with st.expander("📋 今日 BUY 推薦", expanded=False):
        for r in buy_recs:
            sig = "BUY ★" if r.get("trade_signal") == "strong_buy" else "BUY"
            setup = r.get("setup_type") or "—"
            st.markdown(
                f"**{r.get('name', r['sid'])}** ({r['sid']}) — "
                f"`{sig}` · {setup} · 訊號價 NT$ {r.get('price', '—')}"
            )

    st.markdown("---")

    # 動態 fragment：每次 page_live_monitor 重新執行時（selectbox 改變），以新 interval 重建
    overnight_ctx = diag.get("overnight_ctx")

    @st.fragment(run_every=f"{refresh_interval}s")
    def _auto_refresh():
        _live_cards(
            buy_recs,
            market_map,
            signal_date=signal_date,
            interval=refresh_interval,
            overnight_ctx=overnight_ctx,
        )

    _auto_refresh()
