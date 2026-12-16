"""
pages/overview.py — 今日分析頁（今日推薦 + 市場摘要 + Watch List）
"""

import logging
import re
from datetime import date

import streamlit as st

from dashboard.loaders import (
    load_analysis_results,
    load_candidate_pool_data,
    load_current_regime,
    load_db_recommendations,
    load_evidence_stats,
    load_exec_logs,
    load_latest_completed_date,
    load_latest_signal_date,
    load_market_breadth,
    load_market_health,
    load_pipeline_funnel,
    load_pipeline_status_for_date,
    load_recommendations_state,
    load_report,
    load_stock_names,
    load_stock_prices,
    parse_market_summary,
    parse_recs_from_report,
)

logger = logging.getLogger(__name__)


def _breadth_interp(bp_up: float, bp_down: float) -> str:
    """P1-D: single-source breadth interpretation text (also used by tests directly)."""
    pct_up = bp_up * 100
    pct_down = bp_down * 100
    if bp_down >= 0.9:
        return f"有資料股票 {pct_down:.1f}% 下跌，市場賣壓極大"
    if bp_down >= 0.7:
        return f"有資料股票 {pct_down:.1f}% 下跌，市場氣氛明顯偏弱"
    if bp_down >= 0.5:
        return f"有資料股票 {pct_down:.1f}% 下跌，市場氣氛偏弱"
    if bp_up >= 0.9:
        return f"有資料股票 {pct_up:.1f}% 上漲，市場氣氛極度偏強"
    if bp_up >= 0.7:
        return f"有資料股票 {pct_up:.1f}% 上漲，市場氣氛明顯偏強"
    if bp_up >= 0.5:
        return f"有資料股票 {pct_up:.1f}% 上漲，市場氣氛偏強"
    return f"漲跌相對均衡（漲 {pct_up:.1f}% / 跌 {pct_down:.1f}%），市場方向不明"


def _historical_analog_html(ev: dict) -> str:
    """歷史類似情境統計 HTML 片段。"""
    re_ev = ev.get("research", {})
    r_n = re_ev.get("n", 0)
    if r_n < 5:
        return ""
    r20 = re_ev.get("alpha_20d", {})
    r60 = re_ev.get("alpha_60d", {})
    tier_emoji = re_ev.get("tier_emoji", "🔴")
    median_20 = r20.get("median")
    wr_20 = r20.get("winrate")
    p25_20 = r20.get("p25")
    p75_20 = r20.get("p75")
    median_60 = r60.get("median")
    wr_60 = r60.get("winrate")
    if median_20 is None:
        return (
            f'<div style="font-size:0.7rem;color:#888;padding:4px 0">'
            f"📊 歷史相似情境 {r_n} 次 {tier_emoji}，統計數據尚在累積。</div>"
        )
    sign20 = "+" if median_20 >= 0 else ""
    range_str = (
        f"{p25_20:+.1f}% ～ {p75_20:+.1f}%"
        if (p25_20 is not None and p75_20 is not None)
        else "—"
    )
    m60_str = (
        f"60D 中位數 {median_60:+.1f}%　60D 勝率 {wr_60:.0f}%"
        if median_60 is not None
        else ""
    )
    return f"""
<div style="background:#f8f9fa;border:1px dashed #cfd8dc;border-radius:8px;padding:9px 12px;margin:4px 0 10px">
  <div style="font-size:0.62rem;font-weight:700;color:#78909c;letter-spacing:.05em;margin-bottom:5px">
    📊 歷史相似走勢　{tier_emoji} {r_n} 次類似情境
  </div>
  <div style="font-size:0.75rem;color:#333;line-height:1.75">
    20D 中位數 <b>{sign20}{median_20:.1f}%</b>
    25–75% 範圍 <b>{range_str}</b>
    20D 勝率 <b>{wr_20:.0f}%</b>
    {f"<br>{m60_str}" if m60_str else ""}
  </div>
  <div style="font-size:0.62rem;color:#aaa;margin-top:4px">
    以上為相同 Setup × 市場情境的歷史分布，非 AI 預測。實際路徑受多種因素影響。
  </div>
</div>"""


def _render_trading_reference(
    selected_date: date,
    recs: list,
    latest_date: "date | None" = None,
    pipeline_status: str = "UNKNOWN",
) -> None:
    """今日交易參考：分析日 / 適用交易日 / 進場摘要 / 報價聲明。"""
    from config import ENTRY_QUALITY

    try:
        from src.core.trading_calendar import next_trading_day

        next_td = next_trading_day(selected_date)
    except Exception:
        next_td = None

    today = date.today()
    days_old = (today - selected_date).days
    chase_gap = ENTRY_QUALITY.get("chase_gap_pct", 5.0)
    td_label = next_td.strftime("%Y/%m/%d") if next_td else "—"

    # ── 持久性資料時間標示（永遠顯示）─────────────────────────────
    # Signal As-of = selected_date（訊號分析日）
    # Price As-of  = latest_date（最近成功執行日，作為資料更新狀態的 proxy）
    # 注意：two values can differ; latest_date may be None if execution_log has no success
    from dashboard.components import data_freshness_banner

    _sig_lag = days_old  # calendar days since selected_date
    _price_as_of = latest_date  # may differ from selected_date
    _price_lag = (today - latest_date).days if latest_date else -1

    data_freshness_banner(selected_date, _sig_lag, source_label="AI 訊號", compact=True)
    if _price_as_of and _price_as_of != selected_date:
        # PARTIAL_TIMEOUT: latest_date = last execution_log success (not daily_prices MAX);
        # label as "最近完整排程" to distinguish from sidebar's "股價庫截至" (MAX date)
        _price_source_label = (
            "最近完整排程" if pipeline_status == "PARTIAL_TIMEOUT" else "股價資料"
        )
        data_freshness_banner(
            _price_as_of, _price_lag, source_label=_price_source_label, compact=True
        )

    # — freshness note —
    freshness_html = ""
    if days_old > 1:
        freshness_html = f"""
<div style="font-size:15px;color:#ffb74d;margin-top:12px;padding:9px 14px;
            background:rgba(255,183,77,0.12);border-radius:8px;border-left:3px solid #ff8c00;
            line-height:1.5">
  ⚠️ 此訊號已有 <strong>{days_old}</strong> 天，次日進場窗口可能已過。
</div>"""
    elif latest_date and latest_date > selected_date:
        freshness_html = f"""
<div style="font-size:15px;color:#80cbc4;margin-top:12px;padding:9px 14px;
            background:rgba(128,203,196,0.1);border-radius:8px;border-left:3px solid #4db6ac;
            line-height:1.5">
  🔄 資料庫最新分析：<strong>{latest_date}</strong>（側邊欄可切換日期）
</div>"""

    # — signal processing —
    buy_recs = [
        r
        for r in recs
        if (r.get("trade_signal") or "").lower() in ("buy", "strong_buy")
    ]
    wait_recs = [r for r in recs if (r.get("trade_signal") or "").lower() == "wait"]

    sig_html = ""
    if buy_recs:
        desktop_rows = ""
        mobile_cards = ""

        for r in buy_recs:
            name = r.get("name") or r.get("sid", "—")
            sid = r.get("sid", "")
            entry_low = r.get("entry_low")
            entry_high = r.get("entry_high")
            stop_p = r.get("stop_price")
            t1 = r.get("target1")
            ma20_gap = r.get("ma20_gap")
            price = r.get("price")
            price_date = r.get("price_date")

            chase_badge = ""
            if ma20_gap is not None and abs(ma20_gap) > chase_gap:
                chase_badge = (
                    '<span style="font-size:13px;color:#ff7043;background:rgba(255,112,67,0.2);'
                    'padding:2px 8px;border-radius:10px;margin-left:8px;white-space:nowrap">'
                    "⚡ 高乖離</span>"
                )

            price_note = ""
            if price:
                src = (
                    "前收盤" if (price_date and price_date < selected_date) else "收盤"
                )
                price_note = (
                    f'<span style="font-size:13px;opacity:0.55;margin-left:7px;font-weight:400">'
                    f"{src} {price:.1f}</span>"
                )

            if entry_low and entry_high:
                entry_str = f"{entry_low:.1f}–{entry_high:.1f}"
            elif entry_low:
                entry_str = f"≥{entry_low:.1f}"
            else:
                entry_str = "—"
            stop_str = f"{stop_p:.1f}" if stop_p else "—"
            t1_str = f"{t1:.1f}" if t1 else "—"

            # desktop row
            desktop_rows += f"""
<tr style="border-bottom:1px solid rgba(255,255,255,0.06)">
  <td style="padding:12px 24px 12px 0;vertical-align:top;white-space:nowrap">
    <div style="font-size:19px;font-weight:700;color:#fff;line-height:1.2">
      {name}{price_note}
    </div>
    <div style="font-size:13px;color:rgba(255,255,255,0.42);margin-top:3px">
      {sid}{chase_badge}
    </div>
  </td>
  <td style="padding:12px 24px 12px 0;vertical-align:top">
    <div style="font-size:21px;font-weight:700;color:#00e5ff;line-height:1.2">{entry_str}</div>
    <div style="font-size:13px;color:rgba(255,255,255,0.38);margin-top:3px">NT$</div>
  </td>
  <td style="padding:12px 24px 12px 0;vertical-align:top">
    <div style="font-size:19px;font-weight:600;color:#ef9a9a;line-height:1.2">{stop_str}</div>
    <div style="font-size:13px;color:rgba(255,255,255,0.38);margin-top:3px">NT$</div>
  </td>
  <td style="padding:12px 0;vertical-align:top">
    <div style="font-size:19px;font-weight:600;color:#a5d6a7;line-height:1.2">{t1_str}</div>
    <div style="font-size:13px;color:rgba(255,255,255,0.38);margin-top:3px">NT$</div>
  </td>
</tr>"""

            # mobile card
            mobile_cards += f"""
<div style="background:rgba(255,255,255,0.07);border-radius:10px;padding:16px;margin-bottom:12px">
  <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px">
    <div>
      <div style="font-size:19px;font-weight:700;color:#fff;line-height:1.2">{name}</div>
      <div style="font-size:13px;color:rgba(255,255,255,0.45);margin-top:3px">{sid}{price_note}</div>
    </div>
    {f'<div style="margin-top:2px">{chase_badge}</div>' if chase_badge else ''}
  </div>
  <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px">
    <div style="background:rgba(0,229,255,0.1);border:1px solid rgba(0,229,255,0.25);
                border-radius:8px;padding:10px;text-align:center">
      <div style="font-size:12px;color:#80deea;font-weight:600;margin-bottom:5px;letter-spacing:.03em">進場區間</div>
      <div style="font-size:17px;font-weight:700;color:#00e5ff;line-height:1.2">{entry_str}</div>
    </div>
    <div style="background:rgba(239,154,154,0.1);border:1px solid rgba(239,154,154,0.25);
                border-radius:8px;padding:10px;text-align:center">
      <div style="font-size:12px;color:#ef9a9a;font-weight:600;margin-bottom:5px;letter-spacing:.03em">停損</div>
      <div style="font-size:17px;font-weight:600;color:#ef9a9a;line-height:1.2">{stop_str}</div>
    </div>
    <div style="background:rgba(165,214,167,0.1);border:1px solid rgba(165,214,167,0.25);
                border-radius:8px;padding:10px;text-align:center">
      <div style="font-size:12px;color:#a5d6a7;font-weight:600;margin-bottom:5px;letter-spacing:.03em">目標1</div>
      <div style="font-size:17px;font-weight:600;color:#a5d6a7;line-height:1.2">{t1_str}</div>
    </div>
  </div>
</div>"""

        sig_html = f"""
<div style="margin-top:18px">
  <div style="font-size:16px;font-weight:600;color:rgba(255,255,255,0.65);
              margin-bottom:14px;letter-spacing:.02em">
    BUY 訊號 · {len(buy_recs)} 檔
  </div>
  <div class="trd-ref-desktop">
    <table style="width:100%;border-collapse:collapse">
      <thead>
        <tr style="border-bottom:1px solid rgba(255,255,255,0.15)">
          <th style="text-align:left;padding:0 24px 10px 0;font-size:15px;font-weight:600;
                     color:rgba(255,255,255,0.5)">標的</th>
          <th style="text-align:left;padding:0 24px 10px 0;font-size:15px;font-weight:600;
                     color:rgba(255,255,255,0.5)">進場區間</th>
          <th style="text-align:left;padding:0 24px 10px 0;font-size:15px;font-weight:600;
                     color:rgba(255,255,255,0.5)">停損</th>
          <th style="text-align:left;padding:0 0 10px 0;font-size:15px;font-weight:600;
                     color:rgba(255,255,255,0.5)">目標1</th>
        </tr>
      </thead>
      <tbody>{desktop_rows}</tbody>
    </table>
  </div>
  <div class="trd-ref-mobile">{mobile_cards}</div>
</div>"""

    elif recs:
        wait_names = "、".join(
            r.get("name") or r.get("sid", "") for r in (wait_recs or recs)[:3]
        )
        sig_html = (
            f'<div style="margin-top:16px;font-size:17px;color:rgba(255,255,255,0.6);font-weight:500">'
            f"等待進場 — {wait_names}</div>"
        )
    else:
        if pipeline_status in ("UNKNOWN", "PENDING"):
            _no_rec_msg = "資料尚未就緒，請等待今日分析完成。"
        elif pipeline_status == "PARTIAL_TIMEOUT":
            _no_rec_msg = "排程未完整執行，本日暫無推薦訊號，僅供觀察。"
        else:
            _no_rec_msg = (
                "今日無符合條件的股票。目前市場偏空，條件嚴格，建議等待市場轉向再進場。"
            )
        sig_html = (
            f'<div style="margin-top:16px;font-size:17px;color:rgba(255,255,255,0.4)">'
            f"{_no_rec_msg}</div>"
        )

    disclaimer = """
<div style="font-size:15px;color:#78909c;margin-top:16px;
            border-top:1px solid rgba(255,255,255,0.09);padding-top:14px;line-height:1.65">
  ⚠️ 所有報價為前一日收盤，非盤中即時報價。進場前請確認當日市場報價。
</div>"""

    # Pre-compute PARTIAL badge to avoid inline conditional in f-string
    if pipeline_status not in ("SUCCESS", "UNKNOWN", "PENDING"):
        _pt_badge = (
            "<div>"
            '<div style="font-size:15px;color:rgba(255,255,255,0.5);margin-bottom:5px">排程狀態</div>'
            '<div style="font-size:13px;font-weight:700;color:#ffb74d;'
            "background:rgba(255,183,77,0.15);padding:3px 8px;border-radius:5px;"
            'border:1px solid rgba(255,183,77,0.3);display:inline-block">'
            "⚠ 觀察訊號（排程超時）</div></div>"
        )
    else:
        _pt_badge = ""

    responsive_css = """
<style>
  .trd-ref-desktop { display: block; }
  .trd-ref-mobile  { display: none;  }
  @media (max-width: 640px) {
    .trd-ref-desktop { display: none;  }
    .trd-ref-mobile  { display: block; }
  }
</style>"""

    st.markdown(
        f"""{responsive_css}
<div style="background:linear-gradient(140deg,#0d1b2a 0%,#1b263b 100%);border-radius:14px;
            padding:22px 26px 18px;margin:10px 0 18px;color:white;
            box-shadow:0 4px 16px rgba(0,0,0,0.3)">
  <div style="font-size:23px;font-weight:600;letter-spacing:.01em;margin-bottom:16px;
              line-height:1">今日交易參考</div>
  <div style="display:flex;gap:36px;flex-wrap:wrap">
    <div>
      <div style="font-size:15px;color:rgba(255,255,255,0.5);margin-bottom:5px">訊號分析日</div>
      <div style="font-size:21px;font-weight:700;color:#fff">{selected_date.strftime("%Y/%m/%d")}</div>
    </div>
    <div>
      <div style="font-size:15px;color:rgba(255,255,255,0.5);margin-bottom:5px">適用交易日</div>
      <div style="font-size:21px;font-weight:700;color:#00e5ff">{td_label}</div>
    </div>
    {_pt_badge}
  </div>
  {sig_html}
  {freshness_html}
  {disclaimer}
</div>""",
        unsafe_allow_html=True,
    )


def _render_candidate_pool(stock_prices: dict) -> None:
    """進場候選追蹤池 UI（取代原 New Opportunities + Watch List）。"""
    pool_data = load_candidate_pool_data()

    # Issue 3: 明確顯示 DB 錯誤，不以空清單掩蓋
    if pool_data.get("error"):
        st.error(f"候選資料讀取失敗：{pool_data['error']}")
        return

    active = pool_data["active"]
    recent_exits = pool_data["recent_exits"]
    stats = pool_data["stats"]
    today_history = pool_data["today_history"]

    if not active and not recent_exits:
        st.info("候選追蹤池目前沒有記錄。系統正式上線後開始累積。")
        return

    # Issue 9: 最近一次成功分析的交易日（不用 date.today()）
    as_of_date = None
    if active:
        as_of_date = max(c.last_checked_date for c in active)
    elif recent_exits:
        as_of_date = max(c.exit_date for c in recent_exits if c.exit_date)
    as_of_label = f"{as_of_date} 分析日資料" if as_of_date else "最新分析日資料"

    # ── 狀態分組 ───────────────────────────────────────────────
    # Issue 10: 加入 wait_pullback 群組
    near_entry_group = [c for c in active if c.status == "near_entry"]
    wait_pullback_group = [c for c in active if c.status == "wait_pullback"]
    watching_group = [c for c in active if c.status in ("watching", "overdue")]

    # Issue 9: 用 as_of_date 判斷「最新交易日新進」，不用 today()
    new_entries = [c for c in active if as_of_date and c.first_seen_date == as_of_date]

    # ── 接近進場（near_entry）──────────────────────────────────
    if near_entry_group:
        st.markdown(
            f'<div class="section-title">接近進場（{len(near_entry_group)} 檔）'
            f'<span style="font-size:0.75rem;font-weight:400;color:#90a4ae;margin-left:8px">'
            f"型態接近突破確認，進場條件即將成立</span></div>",
            unsafe_allow_html=True,
        )
        for c in near_entry_group:
            _render_candidate_card(c, today_history, stock_prices, highlight=True)

    # ── 等待回檔（wait_pullback）─────────────────────────────
    if wait_pullback_group:
        st.markdown(
            f'<div class="section-title">等待回檔（{len(wait_pullback_group)} 檔）'
            f'<span style="font-size:0.75rem;font-weight:400;color:#90a4ae;margin-left:8px">'
            f"現價偏高，等回測至合理進場區後再考慮進場</span></div>",
            unsafe_allow_html=True,
        )
        for c in wait_pullback_group:
            _render_candidate_card(c, today_history, stock_prices, highlight=False)

    # ── 觀察中（watching / overdue）───────────────────────────
    if watching_group:
        st.markdown(
            f'<div class="section-title">觀察中（{len(watching_group)} 檔）'
            f'<span style="font-size:0.75rem;font-weight:400;color:#90a4ae;margin-left:8px">'
            f"符合追蹤條件，尚未接近進場時機</span></div>",
            unsafe_allow_html=True,
        )
        for c in watching_group:
            _render_candidate_card(c, today_history, stock_prices, highlight=False)

    # Issue 9: 標示最新交易日新進，不說「今日」
    if new_entries:
        new_names = "、".join((c.stock_name or c.stock_id) for c in new_entries[:5])
        extra = (
            f"等 {len(new_entries)} 檔"
            if len(new_entries) > 5
            else f"{len(new_entries)} 檔"
        )
        st.caption(f"最新交易日新進候選（{as_of_label}）：{new_names}（{extra}）")

    if not active:
        st.info("目前沒有符合追蹤條件的候選股票。")

    # ── 最近退出 ──────────────────────────────────────────────
    if recent_exits:
        latest_exit_date = max(c.exit_date for c in recent_exits if c.exit_date)
        latest_exit_list = [c for c in recent_exits if c.exit_date == latest_exit_date]
        if latest_exit_list:
            with st.expander(
                f"最近退出紀錄（{latest_exit_date} · {len(latest_exit_list)} 檔）"
            ):
                for c in latest_exit_list:
                    reason_map = {
                        "TRIGGERED_BUY": "正式 BUY 觸發",
                        "THESIS_FAILED": "技術型態失效或賣出訊號",
                        "EXPIRED": f"觀察滿 {c.trading_days_watched} 交易日未觸發 BUY",
                        "NOT_IN_UNIVERSE": "不再出現於分析宇宙",
                    }
                    raw_reason = c.exit_reason or ""
                    reason_key = (
                        raw_reason.split(":")[0] if ":" in raw_reason else raw_reason
                    )
                    reason_text = reason_map.get(reason_key, raw_reason or "—")
                    icon = "✅" if reason_key == "TRIGGERED_BUY" else "❌"
                    name = c.stock_name or c.stock_id
                    st.markdown(
                        f"{icon} **{name}**（{c.stock_id}）— "
                        f"退出：{reason_text}  ·  "
                        f"觀察 {c.trading_days_watched or 0} 個交易日"
                    )

    # ── 追蹤統計（折疊）──────────────────────────────────────────
    if stats["n_total"] > 0:
        with st.expander("候選追蹤統計"):
            col1, col2, col3, col4 = st.columns(4)
            col1.metric("累計入池", stats["n_total"])
            col2.metric("觀察中", stats["n_active"])
            col3.metric("已觸發 BUY", stats["n_buy"])
            col4.metric("已失效／逾期", stats["n_exited"])
            if stats["sufficient_data"]:
                col_a, col_b = st.columns(2)
                col_a.metric(
                    "平均等待交易日",
                    f"{stats['avg_wait_days']:.1f}" if stats["avg_wait_days"] else "—",
                )
                col_b.metric(
                    "BUY 轉換率",
                    (
                        f"{stats['conversion_rate']:.1f}%"
                        if stats["conversion_rate"]
                        else "—"
                    ),
                    help="分母 = 已完成週期（觸發BUY + 失效退出），不含仍在觀察的候選",
                )
            else:
                st.caption("資料累積中（需 ≥ 5 個完成週期才計算轉換率）")
            st.caption(
                "以上為候選池追蹤指標，不等於策略交易績效。"
                "正式績效請見 Evidence Dashboard。"
            )


def _render_candidate_card(
    cand, today_history: dict, stock_prices: dict, highlight: bool = False
) -> None:
    """渲染單一候選卡片。"""
    name = cand.stock_name or cand.stock_id
    sid = cand.stock_id
    price = stock_prices.get(sid)
    price_str = f"NT$ {price:,.1f}" if price else "—"

    days = cand.trading_days_watched or 0
    overdue = cand.status == "overdue"

    # 狀態徽章（Issue 10）
    status_badges = {
        "near_entry": (
            '<span style="background:#e65100;color:#fff;border-radius:4px;'
            'padding:2px 8px;font-size:0.68rem;font-weight:700">接近進場</span>',
            "#1a1a2e",
            "#e65100",
        ),
        "wait_pullback": (
            '<span style="background:#6a1b9a;color:#fff;border-radius:4px;'
            'padding:2px 8px;font-size:0.68rem;font-weight:700">等待回檔</span>',
            "#0d0d1a",
            "#6a1b9a",
        ),
        "watching": (
            '<span style="background:#1565c0;color:#fff;border-radius:4px;'
            'padding:2px 8px;font-size:0.68rem;font-weight:700">觀察中</span>',
            "#0d0d1a",
            "#1565c0",
        ),
        "overdue": (
            '<span style="background:#5d4037;color:#fff;border-radius:4px;'
            'padding:2px 8px;font-size:0.68rem;font-weight:700">觀察逾期</span>',
            "#0d0d1a",
            "#5d4037",
        ),
    }
    badge_html, bg_color, border_color = status_badges.get(
        cand.status, ("", "#0d0d1a", "#444")
    )

    # 觀察天數顯示
    overdue_warn = (
        ' <span style="color:#ff7043;font-size:0.7rem">（逾期）</span>'
        if overdue
        else ""
    )
    days_str = f"已觀察 {days} 個交易日{overdue_warn}"

    # 今日變化
    history = today_history.get(cand.id)
    change_text = history.change_notes if history else "—"
    change_is_new = change_text == "新進候選追蹤池"
    change_color = "#4caf50" if change_is_new else "#90a4ae"

    # 為什麼值得觀察（entry_reason）
    watch_why = cand.entry_reason or "—"

    # 還差什麼（missing conditions）
    missing = cand.current_missing_conditions or "持續觀察各項技術指標"

    # 退出條件說明
    exit_cond_map = {
        "breakout": "突破失敗、量縮回落或型態轉為 breakdown",
        "near_breakout": "突破失敗、下跌跌破近期低點或訊號轉賣",
        "pullback_buy": "跌破 MA10/MA20 且無力收復",
        "pullback_hold": "跌破 MA20 收盤",
        "trending": "趨勢結構破壞（跌破 MA60 或 breakdown 型態）",
    }
    exit_when = exit_cond_map.get(
        cand.entry_setup_type or "none", "達第 20 個交易日仍無 BUY 訊號，或技術型態失效"
    )

    score_str = f"{cand.latest_total_score:.0f}" if cand.latest_total_score else "—"

    st.markdown(
        f"""
<div style="background:{bg_color};border:1px solid {border_color};border-radius:8px;
     padding:12px 16px;margin-bottom:8px">
  <div style="display:flex;justify-content:space-between;align-items:center;
       flex-wrap:wrap;gap:6px;margin-bottom:8px">
    <div>
      {badge_html}
      <span style="font-weight:700;font-size:1rem;color:#f0f6fc;margin-left:8px">{name}</span>
      <span style="color:#aaa;font-size:0.75rem;margin-left:6px">{sid} · {price_str}</span>
    </div>
    <span style="color:#90a4ae;font-size:0.72rem">{days_str}</span>
  </div>
  <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:0.78rem">
    <div>
      <div style="color:#78909c;font-size:0.65rem;text-transform:uppercase;
           letter-spacing:.04em;margin-bottom:2px">為什麼值得觀察</div>
      <div style="color:#cfd8dc">{watch_why}</div>
    </div>
    <div>
      <div style="color:#78909c;font-size:0.65rem;text-transform:uppercase;
           letter-spacing:.04em;margin-bottom:2px">距離 BUY 還差什麼</div>
      <div style="color:#ffe082">{missing}</div>
    </div>
    <div>
      <div style="color:#78909c;font-size:0.65rem;text-transform:uppercase;
           letter-spacing:.04em;margin-bottom:2px">今日變化</div>
      <div style="color:{change_color}">{change_text}</div>
    </div>
    <div>
      <div style="color:#78909c;font-size:0.65rem;text-transform:uppercase;
           letter-spacing:.04em;margin-bottom:2px">退出條件</div>
      <div style="color:#ef9a9a;font-size:0.72rem">{exit_when}</div>
    </div>
  </div>
  <div style="margin-top:6px;color:#546e7a;font-size:0.68rem">
    綜合 {score_str} 分 · 型態：{cand.latest_setup_type or "—"} ·
    首次入池：{cand.first_seen_date}
  </div>
</div>""",
        unsafe_allow_html=True,
    )


def _price_pos_chart_html(
    price,
    stop_p,
    entry_low,
    entry_high,
    t1,
    t2=None,
    live_price=None,
    price_date=None,
    source_label=None,
) -> str:
    """Compact horizontal price-position strip.

    Only renders levels that exist in the data — never invents support/resistance.
    Returns "" if minimum viable levels are absent.
    """
    curr = live_price if live_price is not None else price
    if curr is None or stop_p is None:
        return ""
    # Need at least one upside target
    if t1 is None and entry_high is None:
        return ""

    all_vals = [
        v for v in [stop_p, entry_low, entry_high, curr, t1, t2] if v is not None
    ]
    if len(all_vals) < 2:
        return ""

    min_v = min(all_vals) * 0.9975
    max_v = max(all_vals) * 1.0025
    span = max_v - min_v
    if span <= 0:
        return ""

    def _p(v: float) -> float:
        return max(1.5, min(98.5, (v - min_v) / span * 100))

    # Position badge
    if entry_low is not None and entry_high is not None:
        if curr < entry_low:
            badge = (
                "<span style='background:#e3f2fd;color:#1565c0;font-size:0.58rem;"
                "font-weight:700;padding:1px 7px;border-radius:8px'>現價低於進場區</span>"
            )
        elif curr > entry_high:
            badge = (
                "<span style='background:#fff3e0;color:#e65100;font-size:0.58rem;"
                "font-weight:700;padding:1px 7px;border-radius:8px'>現價高於進場區</span>"
            )
        else:
            badge = (
                "<span style='background:#e8f5e9;color:#2e7d32;font-size:0.58rem;"
                "font-weight:700;padding:1px 7px;border-radius:8px'>現價位於進場區</span>"
            )
    else:
        badge = ""

    # Entry zone band
    entry_band = ""
    if entry_low is not None and entry_high is not None:
        el_p, eh_p = _p(entry_low), _p(entry_high)
        entry_band = (
            f"<div style='position:absolute;top:3px;bottom:3px;"
            f"left:{el_p:.1f}%;width:{eh_p - el_p:.1f}%;"
            f"background:#fff9c4;border:1px solid #f9a825;border-radius:2px'>"
            f"<span style='position:absolute;left:50%;transform:translateX(-50%);top:-13px;"
            f"font-size:0.46rem;color:#e65100;font-weight:700;white-space:nowrap'>"
            f"建議買進區間</span>"
            f"</div>"
        )

    # Price markers (vertical lines)
    markers = ""
    for v, color, z in [
        (stop_p, "#c62828", 5),
        (entry_low, "#f9a825", 6),
        (entry_high, "#f9a825", 6),
        (t1, "#2e7d32", 5),
        (t2, "#66bb6a", 5),
    ]:
        if v is not None:
            markers += (
                f"<div style='position:absolute;top:0;bottom:0;"
                f"left:{_p(v):.1f}%;width:2px;background:{color};z-index:{z}'></div>"
            )
    # Current price: thicker blue line
    curr_line = (
        f"<div style='position:absolute;top:-3px;bottom:-3px;"
        f"left:{_p(curr):.1f}%;width:3px;background:#1565c0;z-index:10;border-radius:2px'>"
        f"</div>"
    )

    # Above-bar: current price label (separated to avoid overlap with zone labels)
    curr_p = _p(curr)
    _curr_text = "現價" if live_price else "昨收"
    above_curr = (
        f"<div style='position:absolute;left:{curr_p:.1f}%;"
        f"transform:translateX(-50%);bottom:2px;text-align:center;z-index:10'>"
        f"<div style='font-size:0.48rem;line-height:1.3;color:#1565c0;"
        f"font-weight:700;white-space:nowrap'>{_curr_text}</div>"
        f"<div style='font-size:0.48rem;line-height:1.3;color:#1565c0;"
        f"font-weight:700;white-space:nowrap'>{curr:.0f}</div>"
        f"</div>"
    )

    # Below-bar: price zone labels (stop, entry bounds, T1, T2)
    label_defs = [
        (stop_p, f"停損\n{stop_p:.0f}" if stop_p else None, "#c62828"),
        (entry_low, f"{entry_low:.0f}" if entry_low else None, "#e65100"),
        (entry_high, f"{entry_high:.0f}" if entry_high else None, "#e65100"),
        (t1, f"第一停利\n{t1:.0f}" if t1 else None, "#2e7d32"),
        (t2, f"第二停利\n{t2:.0f}" if t2 else None, "#388e3c"),
    ]
    labels = ""
    for v, text, color in label_defs:
        if v is None or not text:
            continue
        p = _p(v)
        lines = "".join(
            f"<div style='font-size:0.5rem;line-height:1.3;color:{color};"
            f"font-weight:700;white-space:nowrap'>{ln}</div>"
            for ln in text.split("\n")
        )
        labels += (
            f"<div style='position:absolute;left:{p:.1f}%;"
            f"transform:translateX(-50%);top:1px;text-align:center'>{lines}</div>"
        )

    # Source + date footer
    _src_parts = []
    if price_date:
        _src_parts.append(f"資料日期：{price_date}")
    if source_label:
        _src_parts.append(source_label)
    _src_line = "　".join(_src_parts)
    _src_html = (
        f'<div style="font-size:0.56rem;color:#9e9e9e;margin-top:2px">{_src_line}</div>'
        if _src_line else ""
    )

    # In-zone caveat
    _in_zone_warn = ""
    if entry_low is not None and entry_high is not None and curr is not None:
        if entry_low <= curr <= entry_high:
            _in_zone_warn = (
                '<div style="font-size:0.56rem;color:#e65100;margin-top:1px">'
                '現價位於進場區 ≠ 符合所有進場條件</div>'
            )

    return f"""<div style='margin:4px 0 2px;padding:0 2px'>
  <div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px'>
    <span style='font-size:0.6rem;font-weight:700;color:#90a4ae;letter-spacing:.04em'>價格位置</span>
    {badge}
  </div>
  <div style='position:relative;height:16px;overflow:visible'>
    {above_curr}
  </div>
  <div style='position:relative;height:26px;background:#eeeeee;border-radius:5px'>
    {entry_band}{markers}{curr_line}
  </div>
  <div style='position:relative;height:34px;overflow:visible'>
    {labels}
  </div>
  {_src_html}
  {_in_zone_warn}
</div>"""


def _op_plan_html(
    *,
    effective_entry_ok: bool,
    entry_low,
    entry_high,
    stop_p,
    t1,
    t2,
    why_html: str,
    inv_items: list,
    checklist: list,
    triggers,
    assessment=None,
    signal: str = "wait",
) -> str:
    """6-item operational plan block. All judgments come from existing engine outputs."""
    items = []

    # 1. 現在是否符合進場條件
    if effective_entry_ok:
        cond_icon, cond_col = "✅", "#2e7d32"
        cond_text = "現在符合進場條件"
        if assessment and hasattr(assessment, "state_label"):
            cond_text = f"現在符合進場條件（{assessment.state_label}）"
    else:
        cond_icon, cond_col = "⏸️", "#f57f17"
        if signal in ("buy", "strong_buy"):
            cond_text = "訊號為 BUY，但進場條件尚未完全成立"
        else:
            cond_text = "目前條件不足，不建議進場"
    items.append(("1. 現在是否符合進場條件", cond_icon, cond_col, cond_text))

    # 2. 什麼時候買
    if entry_low and entry_high:
        buy_text = f"進場區間 NT$ {entry_low:.1f}–{entry_high:.1f}"
    elif entry_low:
        buy_text = f"進場參考 NT$ {entry_low:.1f} 附近"
    else:
        buy_text = "進場區間待確認"
    items.append(("2. 什麼時候買", "📍", "#1565c0", buy_text))

    # 3. 什麼時候停利
    if t1 and t2:
        profit_text = f"第一停利目標 {t1:.1f}　第二停利目標 {t2:.1f}"
    elif t1:
        profit_text = f"停利目標 {t1:.1f}"
    else:
        profit_text = "停利目標尚未設定"
    items.append(("3. 什麼時候停利", "🎯", "#2e7d32", profit_text))

    # 4. 什麼情況停損
    if stop_p:
        stop_text = f"收盤跌破 {stop_p:.1f} 時停損（依正式交易計畫）"
    else:
        stop_text = "停損價尚未設定"
    items.append(("4. 什麼情況停損", "🛑", "#c62828", stop_text))

    # 5. 為什麼這樣判斷
    why_text = why_html if why_html else "—"
    items.append(("5. 為什麼這樣判斷", "💬", "#555", why_text))

    # 6. 尚未滿足的條件
    unsatisfied = []
    if inv_items:
        unsatisfied += list(inv_items[:3])
    if checklist and not effective_entry_ok:
        unsatisfied += [v for _, _, v in checklist[:3]]
    if unsatisfied:
        unsat_text = "　".join(f"❌ {u}" for u in unsatisfied[:4])
    else:
        unsat_text = "目前條件均已確認" if effective_entry_ok else "條件確認中"
    items.append(("6. 尚未滿足的條件", "📋", "#78909c", unsat_text))

    rows_html = ""
    for label, icon, color, content in items:
        rows_html += (
            f'<div style="display:flex;gap:10px;align-items:flex-start;padding:5px 0;'
            f'border-bottom:1px solid #f5f5f5">'
            f'<div style="min-width:16px;font-size:0.85rem">{icon}</div>'
            f'<div style="min-width:140px;font-size:0.63rem;color:#78909c;font-weight:700;'
            f'white-space:nowrap">{label}</div>'
            f'<div style="font-size:0.76rem;color:{color};line-height:1.55;flex:1">{content}</div>'
            f"</div>"
        )

    return (
        f'<div style="background:#f8f9fa;border-radius:8px;padding:12px 14px;margin:8px 0">'
        f'<div style="font-size:0.63rem;font-weight:700;color:#78909c;letter-spacing:.05em;'
        f'margin-bottom:6px">操作建議與交易計畫</div>'
        f"{rows_html}"
        f'<div style="font-size:0.56rem;color:#bdbdbd;margin-top:6px">'
        f"所有判斷來自 V8.0 正式訊號，不由 UI 重新計算。T1/T2 為價格目標，不代表減碼比例。"
        f"</div>"
        f"</div>"
    )


def _register_buy_form(r: dict) -> None:
    """Register actual buy form. Idempotency key prevents duplicate on rerun."""
    import uuid

    sid = r.get("sid") or r.get("stock_id", "")
    name = r.get("name", sid)
    signal_date = r.get("rec_date")
    rec_db_id = r.get("rec_db_id")

    _idem_key = f"idem_buy_from_rec_{sid}_{signal_date}"
    if _idem_key not in st.session_state:
        st.session_state[_idem_key] = str(uuid.uuid4())

    with st.expander("📝 登記買入（確認實際成交）", expanded=False):
        st.markdown(
            '<div style="background:#fff3e0;border-left:3px solid #f57f17;'
            "padding:6px 10px;border-radius:0 6px 6px 0;font-size:0.72rem;"
            'color:#e65100;margin-bottom:8px">'
            "⚠️ 此功能記錄您的<strong>實際成交</strong>。平台不自動下單，不假設成交。"
            "登記前請確認您已在券商實際買進。</div>",
            unsafe_allow_html=True,
        )
        with st.form(key=f"reg_buy_{sid}_{signal_date}", clear_on_submit=True):
            c1, c2 = st.columns(2)
            exec_date = c1.date_input("實際成交日期", value=date.today())
            exec_price = c2.number_input(
                "實際成交均價（元）",
                min_value=0.01,
                step=0.01,
                format="%.2f",
                help="填入實際成交均價，不自動帶入推薦價格",
            )
            c3, c4 = st.columns(2)
            shares = c3.number_input("股數", min_value=1, step=1, value=1000)
            fee = c4.number_input("手續費（元）", min_value=0.0, step=1.0, format="%.0f")
            notes = st.text_input("備註（選填）")
            confirmed = st.checkbox("✅ 我確認已在券商實際成交，此為真實交易記錄")

            if st.form_submit_button("📝 登記買入", type="primary"):
                if not confirmed:
                    st.error("請勾選確認已實際成交")
                elif exec_price <= 0:
                    st.error("請填寫實際成交價格")
                else:
                    try:
                        from decimal import Decimal

                        import src.services.trade_service as _tsvc
                        from src.database import ForwardSignal, get_session

                        s = get_session()

                        # Look up ForwardSignal by stock_id + signal_date
                        fs_id = None
                        if signal_date:
                            fs = (
                                s.query(ForwardSignal)
                                .filter_by(
                                    stock_id=sid,
                                    trade_date=signal_date,
                                    is_valid=True,
                                )
                                .first()
                            )
                            if fs:
                                fs_id = fs.id

                        signal_source = "AI_SIGNAL" if fs_id else "MANUAL"
                        pos = _tsvc.create_position(
                            s,
                            sid,
                            name,
                            signal_source,
                            exec_date,
                            forward_signal_id=fs_id,
                            notes=(
                                f"[從今日選股登記] rec_db_id={rec_db_id} {notes}".strip()
                            ),
                        )
                        _tsvc.add_execution(
                            s,
                            pos.id,
                            "BUY",
                            exec_date,
                            execution_price=Decimal(str(exec_price)),
                            shares=int(shares),
                            actual_fee=Decimal(str(fee)),
                            transaction_tax=Decimal("0"),
                            notes=notes,
                            idempotency_key=st.session_state[_idem_key],
                        )
                        s.commit()
                        s.close()
                        import uuid as _uuid

                        st.session_state[_idem_key] = str(_uuid.uuid4())
                        st.success(
                            f"✅ 已登記 {name}（{sid}） {int(shares)} 股 @ {exec_price:.2f}　"
                            f"{'（連結正式訊號）' if fs_id else '（手動登記）'}"
                        )
                    except _tsvc.TradeSvcError as _e:
                        st.error(f"登記失敗：{_e}")
                    except Exception as _e:
                        st.error(f"系統錯誤：{_e}")
                        import logging as _log

                        _log.getLogger(__name__).exception(
                            "register_buy failed for %s", sid
                        )


def render_rec_card(
    r: dict,
    current_regime: str = "neutral",
    portfolio_exposure: dict = None,
    live_prices: dict = None,
    avg_volumes: dict = None,
    entry_blocked: bool = False,
) -> None:
    from src.engines.decision import decision_label
    from src.engines.decision import position_sizing as _ps
    from src.engines.decision import tomorrow_triggers, trade_thesis
    from src.presentation.decision_presenter import DecisionPresenter

    # ── Engine reads ──────────────────────────────────────────────
    dl = decision_label(r)
    triggers = tomorrow_triggers(r)
    thesis = trade_thesis(r)
    signal = r.get("trade_signal") or "wait"
    # P0-D: use decision_label code (may override raw signal for WAIT_PULLBACK, etc.)
    effective_entry_ok = dl.get("code") in frozenset({"buy", "strong_buy"})
    # T2: safety guard overrides entry — no actionable BUY when DATA_UNAVAILABLE
    if entry_blocked:
        effective_entry_ok = False
    setup = r.get("setup_type") or "none"
    price = r.get("price")
    entry_low = r.get("entry_low")
    entry_high = r.get("entry_high")
    stop_p = r.get("stop_price")
    t1 = r.get("target1")
    t2 = r.get("target2")
    atr = r.get("atr")
    scores = r.get("scores", {})

    # ── Load evidence ─────────────────────────────────────────────
    # P0-C: use signal-time regime (stored in DB) for historical accuracy;
    # R3: fall back to live regime only when present (today); otherwise "未記錄".
    _regime_for_evidence = r.get("signal_regime") or current_regime or "未記錄"
    _ev: dict = {}
    if setup != "none" and signal != "sell":
        try:
            _ev = load_evidence_stats(setup, _regime_for_evidence)
        except Exception:
            _ev = {}

    # ── Build card via presenter ──────────────────────────────────
    card = DecisionPresenter().present(r, _ev)
    # S4: when decision_label overrides the raw signal (e.g. WAIT_PULLBACK), replace why_html
    # entirely — appending to a contradictory buy rationale produces misleading output.
    if dl.get("is_override") and dl.get("reason"):
        _why_html_display = (
            f'<span style="color:#e65100;font-size:0.82rem;font-weight:700">'
            f'⚠️ {dl["reason"]}</span>'
            f'<br><span style="font-size:0.76rem;color:#78909c">'
            f'原始訊號 {signal} 被覆蓋為 {dl.get("code", "?")}（決策中心優先）</span>'
        )
    else:
        _why_html_display = card.why_html

    # ── Live Entry Assessment (Shadow) — computed once, shown on MAIN card (C4) ──
    _live_prices = live_prices or {}
    _avg_vols = avg_volumes or {}
    sid_live = r.get("sid") or r.get("stock_id", "")
    assessment = None
    _quote_obj = None
    _signal_close = r.get("signal_close")
    # T2/T5: skip live entry entirely when guard is active or signal_close is missing.
    # entry_blocked → DATA_UNAVAILABLE, no actionable entry possible.
    # signal_close None → no valid price basis for entry zone; skip rather than guess.
    if not entry_blocked and _signal_close is not None:
        try:
            from src.collectors.intraday_collector import best_price, quote_date_status
            from src.services.live_entry_service import compute_live_entry_assessment

            _quote_obj = _live_prices.get(sid_live)
            _lp = best_price(_quote_obj) if _quote_obj else None
            _lt = _quote_obj.update_time if _quote_obj else None
            _qq = quote_date_status(_quote_obj) if _quote_obj else "unknown"
            _iv = _quote_obj.volume if _quote_obj and _quote_obj.volume else None
            # T5: use Decision Center effective signal (not raw trade_signal) so WAIT_PULLBACK
            # and other overrides propagate into live entry assessment.
            _effective_signal = dl.get("code") or r.get("trade_signal") or "wait"
            assessment = compute_live_entry_assessment(
                official_close=_signal_close,
                official_trade_signal=_effective_signal,
                official_setup_type=r.get("setup_type") or "none",
                entry_low=r.get("entry_low"),
                entry_high=r.get("entry_high"),
                stop_price=r.get("stop_price"),
                target1=r.get("target1"),
                signal_date=r.get(
                    "rec_date"
                ),  # F9: no fallback; missing date = no valid signal
                live_price=_lp,
                live_price_time=_lt,
                quote_quality=_qq,
                intraday_volume=_iv,
                avg_20d_volume=_avg_vols.get(sid_live),
            )
        except Exception:
            assessment = None

    # ── Consec badge ──────────────────────────────────────────────
    consec_html = (
        f'<span style="font-size:0.63rem;color:#546e7a;background:#eceff1;'
        f'padding:2px 7px;border-radius:10px;margin-left:6px;vertical-align:middle">'
        f"🔄 連續第 {card.consecutive} 日入選</span>"
        if card.consecutive >= 2
        else ""
    )

    # ── Trading plan ──────────────────────────────────────────────
    plan_html = ""
    plan_label = "交易計畫" if effective_entry_ok else "確認後，怎麼交易"
    plan_opacity = "1" if effective_entry_ok else "0.65"
    if price and stop_p and t1:
        risk_pts = price - stop_p
        if risk_pts > 0:
            rr = round((t1 - price) / risk_pts, 1)
            rr_col = "#00897b" if rr >= 2.0 else "#ffb300" if rr >= 1.5 else "#e53935"
            e_str = (
                f"{entry_low:.1f}–{entry_high:.1f}"
                if (entry_low and entry_high)
                else f"~{price:.1f}"
            )
            t2_str = f" / {t2:.1f}" if t2 else ""
            stop_pct = round((stop_p - price) / price * 100, 1)
            t1_pct = round((t1 - price) / price * 100, 1)
            plan_html = f"""
<div style="opacity:{plan_opacity};background:#f8f9fa;border-radius:8px;padding:10px 12px;margin:10px 0">
  <div style="font-size:0.62rem;font-weight:700;color:#78909c;letter-spacing:.05em;margin-bottom:6px">{plan_label}</div>
  <div style="display:flex;gap:7px;flex-wrap:wrap">
    <div style="flex:1;min-width:60px;background:#fff8e1;border-radius:6px;padding:5px 8px;text-align:center">
      <div style="font-size:0.58rem;color:#f57f17;font-weight:600">進場</div>
      <div style="font-size:0.84rem;font-weight:800;color:#f57f17">{e_str}</div>
    </div>
    <div style="flex:1;min-width:60px;background:#fce4ec;border-radius:6px;padding:5px 8px;text-align:center">
      <div style="font-size:0.58rem;color:#c62828;font-weight:600">停損</div>
      <div style="font-size:0.84rem;font-weight:800;color:#c62828">{stop_p:.1f}</div>
      <div style="font-size:0.58rem;color:#c62828">{stop_pct}%</div>
    </div>
    <div style="flex:1;min-width:60px;background:#e8f5e9;border-radius:6px;padding:5px 8px;text-align:center">
      <div style="font-size:0.58rem;color:#2e7d32;font-weight:600">目標</div>
      <div style="font-size:0.84rem;font-weight:800;color:#2e7d32">{t1:.1f}{t2_str}</div>
      <div style="font-size:0.58rem;color:#2e7d32">+{t1_pct}%</div>
    </div>
    <div style="flex:1;min-width:60px;background:#e3f2fd;border-radius:6px;padding:5px 8px;text-align:center">
      <div style="font-size:0.58rem;color:#1565c0;font-weight:600">R/R</div>
      <div style="font-size:0.84rem;font-weight:800;color:{rr_col}">{rr}x</div>
    </div>
  </div>
</div>"""
    elif entry_low and entry_high and effective_entry_ok:
        plan_html = f"""
<div style="background:#fff8e1;border-left:3px solid #f57f17;border-radius:0 6px 6px 0;padding:7px 11px;margin:8px 0">
  <div style="font-size:0.62rem;font-weight:700;color:#e65100;margin-bottom:2px">進場區間</div>
  <div style="font-size:0.95rem;font-weight:800;color:#e65100">NT$ {entry_low:.1f} – {entry_high:.1f}</div>
  <div style="font-size:0.62rem;color:#bf360c;margin-top:2px">停損 / 目標數據待補全</div>
</div>"""

    # ── Invalidation ──────────────────────────────────────────────
    inv_html = ""
    inv_items = (thesis.get("invalidations") or []) if thesis else []
    if inv_items:
        inv_rows = "".join(
            f'<div style="color:#c62828;font-size:0.75rem;padding:1px 0">❌ {inv}</div>'
            for inv in inv_items
        )
        inv_html = f"""
<div style="background:#fff8f8;border-left:3px solid #ef9a9a;padding:8px 12px;margin:10px 0;border-radius:0 6px 6px 0">
  <div style="font-size:0.62rem;font-weight:700;color:#b71c1c;letter-spacing:.05em;margin-bottom:5px">什麼情況代表判斷錯了</div>
  {inv_rows}
  <div style="font-size:0.7rem;color:#888;margin-top:5px;font-style:italic">{card.invalidation_text}</div>
</div>"""

    # ── Evidence 1-liner ──────────────────────────────────────────
    ev_summary_html = (
        f'<div style="font-size:0.72rem;color:#546e7a;margin-top:6px;font-style:italic">'
        f"📊 {card.evidence_summary}</div>"
        if card.evidence_summary
        else ""
    )

    # ── Price source label (Phase 3 / P0-C) ─────────────────────
    _price_date = r.get("price_date")
    _price_val = r.get("price")
    _sig_close = r.get("signal_close")
    _rec_date = r.get("rec_date")
    if _price_date and _price_val:
        _price_src_label = (
            f'<span style="font-size:0.6rem;color:#aaa;margin-left:5px">'
            f'{_price_date.strftime("%m/%d")} 收盤</span>'
        )
    else:
        _price_src_label = ""
    # P0-C: show signal-date close separately when different from latest price
    if _sig_close and _rec_date and _price_date and _rec_date != _price_date:
        _sig_close_note = (
            f'<span style="font-size:0.6rem;color:#aaa;margin-left:5px">'
            f'（訊號當日 {_rec_date.strftime("%m/%d")} 收盤 NT$ {_sig_close:,.1f}）</span>'
        )
    else:
        _sig_close_note = ""

    # ── MA20 乖離率白話 note ──────────────────────────────────────
    from config import ENTRY_QUALITY as _EQ

    _chase_gap = _EQ.get("chase_gap_pct", 5.0)
    _ma_gap = card.ma20_gap
    if _ma_gap > _chase_gap:
        _ma_border = "#ff7043"
        _ma_gap_color = "#e64a19"
        _ma_desc = f"目前股價高於月線 {_ma_gap:.1f}%，已偏離均線較遠，留意追高風險。"
        _chase_html = (
            (
                '<div style="margin-top:6px;font-size:0.76rem;color:#bf360c;'
                'background:rgba(255,112,67,0.08);padding:6px 8px;border-radius:4px;line-height:1.6">'
                "⚠️ <b>什麼是追高？</b> 股票已漲一段，才在相對高位買進，可能剛買就遇到回跌。<br>"
                "好股票不等於好買點。即使模型顯示強買，也需確認進場價格與停損風險。</div>"
            )
            if effective_entry_ok
            else ""
        )
    elif _ma_gap > 1.0:
        _ma_border = "#90a4ae"
        _ma_gap_color = "#546e7a"
        _ma_desc = f"目前股價高於月線 {_ma_gap:.1f}%，偏離適中，注意進場節奏。"
        _chase_html = ""
    elif _ma_gap >= -1.0:
        _ma_border = "#b0bec5"
        _ma_gap_color = "#78909c"
        _ma_desc = "股價接近月線，目前價格與近期均價差距不大。"
        _chase_html = ""
    else:
        _ma_border = "#7986cb"
        _ma_gap_color = "#5c6bc0"
        _ma_desc = f"目前股價低於月線 {abs(_ma_gap):.1f}%，短期走勢可能偏弱，需搭配趨勢與支撐判斷。"
        _chase_html = ""

    _ma_note_html = f"""
<div style="border-left:3px solid {_ma_border};background:#f9f9f9;padding:8px 12px;
            margin:8px 0;border-radius:0 6px 6px 0;line-height:1.55">
  <div style="font-size:0.68rem;font-weight:700;color:#78909c;letter-spacing:.04em;margin-bottom:3px">
    📐 MA20 月線乖離率 <span style="color:{_ma_gap_color};font-weight:800">{_ma_gap:+.1f}%</span>
  </div>
  <div style="font-size:0.76rem;color:#546e7a;line-height:1.55">
    MA20 是過去 20 個交易日的平均股價（月線）。{_ma_desc}
  </div>
  {_chase_html}
</div>"""

    # ── Live Entry main-card block (C4: prominent, not hidden in expander) ──
    live_block_html = ""
    if assessment is not None:
        _lp_str = f"NT${assessment.live_price:.1f}" if assessment.live_price else "—"
        _lt_str = (
            f" @ {assessment.live_price_time}" if assessment.live_price_time else ""
        )
        _diff = (
            f'<span style="color:{"#2e7d32" if (assessment.price_vs_official or 0) >= 0 else "#c62828"}">'
            f"{assessment.price_vs_official:+.1f}%</span>"
            if assessment.price_vs_official is not None
            else ""
        )
        # Quote freshness tag
        _q = assessment.quote_quality
        _q_tag = {
            "valid": ("#e8f5e9", "#2e7d32", "盤中即時"),
            "stale": ("#fff3e0", "#e65100", "昨日收盤·非即時"),
            "unknown": ("#eceff1", "#546e7a", "休市/未刷新"),
        }.get(_q, ("#eceff1", "#546e7a", _q))
        _plan_valid = assessment.state.value not in (
            "signal_expired",
            "failed_breakout",
            "conditions_not_met",
        )
        _plan_valid_str = (
            '<span style="color:#2e7d32;font-weight:700">原交易計畫仍有效</span>'
            if _plan_valid
            else '<span style="color:#c62828;font-weight:700">計畫失效/過期</span>'
        )
        _nextkey = (
            f"下一關鍵價 <b>{assessment.next_key_price:.1f}</b>（{assessment.next_key_label}）"
            if assessment.next_key_price
            else "—"
        )
        # Net R/R on main card; gross kept for expander
        from src.presentation.live_presenter import LivePresenter as _LP

        _rr_net_html = ""
        if assessment.live_rr_net is not None and assessment.live_rr_net > 0:
            _rr_val = assessment.live_rr_net
            if _rr_val >= 2.0:
                _rr_color = "#00897b"
            elif _rr_val >= 1.0:
                _rr_color = "#f57f17"
            else:
                _rr_color = "#e53935"
            _rr_desc = _LP.rr_plain_description(_rr_val)
            _rr_per100 = _LP.rr_per_100_text(_rr_val)
            _rr_net_html = (
                f'<div style="margin-top:4px">'
                f'<span style="font-size:0.65rem;color:#9e9e9e">現在進場划算嗎？　</span>'
                f'<span style="color:{_rr_color};font-weight:700;font-size:0.75rem">淨 R/R {_rr_val:.1f}x</span>'
                f'<span style="font-size:0.68rem;color:#546e7a;margin-left:6px">{_rr_desc}</span>'
                + (
                    f'<span style="font-size:0.63rem;color:#78909c;margin-left:4px">{_rr_per100}</span>'
                    if _rr_per100
                    else ""
                )
                + "</div>"
            )
        elif assessment.live_rr is None:
            _rr_net_html = (
                '<div style="margin-top:4px">'
                '<span style="font-size:0.65rem;color:#9e9e9e">現在進場划算嗎？　</span>'
                '<span style="font-size:0.68rem;color:#9e9e9e">目前無法合理評估風險報酬</span>'
                "</div>"
            )

        _relvol_html = ""
        if assessment.rel_volume is not None:
            _vol_desc = _LP.volume_plain_description(assessment.rel_volume)
            _relvol_html = (
                f'<div style="margin-top:4px">'
                f'<span style="font-size:0.65rem;color:#9e9e9e">成交量表現　</span>'
                f'<span style="font-size:0.68rem;color:#546e7a">{_vol_desc}</span>'
                f'<span style="font-size:0.6rem;color:#bdbdbd;margin-left:4px">（時間比例估算，非同時段精確比較）</span>'
                f"</div>"
            )

        live_block_html = f"""
  <!-- Live Entry (Shadow) — main card -->
  <div style="background:#f5f7fa;border:1px solid #dfe6ee;border-radius:10px;padding:10px 12px;margin:8px 0">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:5px">
      <span style="font-size:0.6rem;font-weight:700;color:#90a4ae;letter-spacing:.05em">盤中觀察（SHADOW · 非正式訊號）</span>
      <span style="background:{assessment.state_color};color:#fff;font-size:0.72rem;font-weight:700;padding:2px 9px;border-radius:11px">{assessment.state_label}</span>
    </div>
    <div style="font-size:0.8rem;font-weight:700;color:#1a1a2e">
      即時 {_lp_str}{_lt_str} {_diff}
      <span style="background:{_q_tag[0]};color:{_q_tag[1]};font-size:0.58rem;font-weight:700;padding:1px 6px;border-radius:8px;margin-left:5px">{_q_tag[2]}</span>
    </div>
    <div style="font-size:0.72rem;color:#546e7a;margin-top:3px">{_nextkey}</div>
    {_rr_net_html}
    {_relvol_html}
    <div style="margin-top:4px;font-size:0.65rem;color:#546e7a">
      {_plan_valid_str}
      <span style="color:#9e9e9e;font-size:0.63rem">· 不代表所有買進條件均已成立</span>
    </div>
  </div>"""

    # ── Level 1: Main card ────────────────────────────────────────
    st.html(f"""
<div style="border:1px solid #e0e0e0;border-radius:12px;padding:16px 18px;margin-bottom:4px;background:#fff">

  <!-- Header -->
  <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:10px">
    <div>
      <span style="font-size:1.1rem;font-weight:800;color:#1a1a2e">{card.name}</span>
      <span style="font-size:0.78rem;font-weight:400;color:#888;margin-left:6px">{card.sid}</span>
      {consec_html}
      <div style="font-size:1rem;font-weight:700;color:#333;margin-top:2px">{card.price_str}{_price_src_label}{_sig_close_note}</div>
    </div>
    <div style="text-align:right">
      <span style="background:{card.signal_bg};color:{card.signal_col};font-weight:800;font-size:0.95rem;padding:5px 14px;border-radius:20px">{dl["label"]}</span>
    </div>
  </div>

  {ev_summary_html}

  {live_block_html}

  <!-- MA20 乖離率 & 追高說明 -->
  {_ma_note_html}

  <!-- 模型資訊 -->
  <div style="font-size:0.62rem;color:#ccc;margin-top:10px;border-top:1px solid #f5f5f5;padding-top:6px;line-height:1.6">
    {card.setup_label}　分析品質 {card.conf:.0f} / 100　{card.level} 級
  </div>

</div>""")

    # ── Price Position Chart (main card, after st.html) ──────────
    _live_p_for_chart = None
    if assessment and assessment.live_price:
        _live_p_for_chart = assessment.live_price
    _pp_html = _price_pos_chart_html(
        price=price,
        stop_p=stop_p,
        entry_low=entry_low,
        entry_high=entry_high,
        t1=t1,
        t2=t2,
        live_price=_live_p_for_chart,
        price_date=r.get("price_date"),
        source_label="盤中報價" if _live_p_for_chart else "收盤價",
    )
    if _pp_html:
        st.html(_pp_html)

    # ── 操作建議與交易計畫 (replaces inline why/plan/inv blocks) ──
    _op_plan = _op_plan_html(
        effective_entry_ok=effective_entry_ok,
        entry_low=entry_low,
        entry_high=entry_high,
        stop_p=stop_p,
        t1=t1,
        t2=t2,
        why_html=_why_html_display,
        inv_items=inv_items,
        checklist=card.checklist,
        triggers=triggers,
        assessment=assessment,
        signal=signal,
    )
    st.html(_op_plan)

    # ── 登記買入 ──────────────────────────────────────────────────
    _register_buy_form(r)

    # ── Level 2: 技術分析詳情 ─────────────────────────────────────
    with st.expander("🔍 技術分析詳情", expanded=False):
        if card.pro_judgment:
            st.caption(card.pro_judgment)

        # Checklist (WAIT only)
        if card.checklist and not effective_entry_ok:
            _rows = "".join(
                f'<div style="display:flex;gap:8px;align-items:center;padding:2px 0">'
                f'<span style="width:20px">{icon}</span>'
                f'<span style="width:50px;font-weight:600;font-size:0.76rem;color:#333">{lbl}</span>'
                f'<span style="font-size:0.76rem;color:#555">{val}</span>'
                f"</div>"
                for icon, lbl, val in card.checklist
            )
            _conclusion_html = (
                f'<div style="margin-top:8px;font-size:0.75rem;color:#37474f;line-height:1.65;'
                f'border-top:1px solid #e0e0e0;padding-top:7px">{card.checklist_conclusion}</div>'
                if card.checklist_conclusion
                else ""
            )
            st.html(f"""
<div style="background:#f8f9fa;border-radius:8px;padding:10px 12px;margin:10px 0">
  <div style="font-size:0.62rem;font-weight:700;color:#78909c;letter-spacing:.05em;margin-bottom:6px">現在還差什麼</div>
  {_rows}
  {_conclusion_html}
</div>""")
            # Vol ratio plain-language note
            _vr = card.vol_ratio
            if _vr > 0:
                if _vr >= 1.5:
                    _vol_note = f"成交量為近 20 日均量的 {_vr:.1f} 倍，交易活躍；但量能放大不等於突破確認，仍需配合價格突破壓力位置。"
                elif _vr >= 1.0:
                    _vol_note = f"成交量為近 20 日均量的 {_vr:.1f} 倍，量能接近均量水準，尚無明顯放量。"
                else:
                    _vol_note = f"成交量為近 20 日均量的 {_vr:.1f} 倍（縮量），若要突破確認通常需要放量配合。"
                st.caption(f"📊 量能說明：{_vol_note}")

        # Triggers (WAIT only)
        if not effective_entry_ok and triggers:
            _trig_rows = "".join(
                f'<div style="padding:2px 0;font-size:0.76rem;color:#37474f">{t}</div>'
                for t in triggers
            )
            st.html(f"""
<div style="background:#fafafa;border-left:3px solid #90a4ae;padding:8px 12px;margin:8px 0;border-radius:0 6px 6px 0">
  <div style="font-size:0.62rem;font-weight:700;color:#546e7a;letter-spacing:.05em;margin-bottom:5px">轉為 BUY 的條件</div>
  {_trig_rows}
</div>""")

        # Scenarios
        if card.scenarios:
            _sc_rows = "".join(
                f'<div style="display:flex;gap:8px;align-items:flex-start;padding:5px 0;'
                f'border-bottom:1px solid #f0f0f0">'
                f'<span style="font-size:0.95rem;flex-shrink:0;line-height:1.4">{icon}</span>'
                f'<div><div style="font-weight:700;font-size:0.74rem;color:#333">{lbl}</div>'
                f'<div style="font-size:0.72rem;color:#555;margin-top:1px;line-height:1.5">{desc}</div></div>'
                f"</div>"
                for icon, lbl, desc in card.scenarios
            )
            st.html(f"""
<div style="background:#fafafa;border:1px solid #e8eaf0;border-radius:8px;padding:10px 12px;margin:8px 0 4px">
  <div style="font-size:0.62rem;font-weight:700;color:#78909c;letter-spacing:.05em;margin-bottom:6px">未來可能怎麼走</div>
  {_sc_rows}
</div>""")

        # Evidence panel (Research + Forward)
        if setup != "none" and signal != "sell":
            _re_ev = _ev.get("research", {})
            _fe_ev = _ev.get("forward", {})
            _narrative = _ev.get("narrative", "")
            _r_n = _re_ev.get("n", 0)
            _r_tier_emoji = _re_ev.get("tier_emoji", "🔴")
            _r_tier_label = _re_ev.get("tier_label", "樣本不足")
            _f_total = _fe_ev.get("total_recorded", 0)
            _f_m20 = _fe_ev.get("matured_20d", 0)
            _f_m60 = _fe_ev.get("matured_60d", 0)
            _f_tier_emoji = _fe_ev.get("tier_emoji", "🔴")
            _f_tier_label = _fe_ev.get("tier_label", "尚無 OOS 資料")
            _r_wr = _re_ev.get("alpha_20d", {}).get("winrate")
            _r_detail = (
                f"（{_r_n} 筆，20D 勝率 {_r_wr:.0f}%）"
                if (_r_n >= 10 and _r_wr is not None)
                else f"（{_r_n} 筆）"
            )
            _narrative_html = (
                f'<div style="font-size:0.73rem;color:#555;margin-top:7px;font-style:italic">💬 {_narrative}</div>'
                if _narrative
                else ""
            )
            st.html(
                f'<div style="background:#f8f9fa;border:1px solid #e0e0e0;border-radius:8px;'
                f'padding:10px 14px;margin-bottom:8px">'
                f'<div style="font-size:0.65rem;color:#888;font-weight:700;letter-spacing:.05em;margin-bottom:6px">驗證強度</div>'
                f'<div style="display:flex;gap:16px;flex-wrap:wrap;font-size:0.76rem;color:#333">'
                f"<span>🧪 Research：{_r_tier_emoji} {_r_tier_label} {_r_detail}</span>"
                f"<span>🔒 Forward：{_f_tier_emoji} {_f_tier_label}（20D 成熟 {_f_m20} 筆）</span>"
                f"</div>{_narrative_html}</div>"
            )
            with st.expander("📊 過去類似情境（歷史統計參考）"):
                st.caption(
                    "此為歷史類似情境統計，不是 Out-of-Sample 證據，也不是未來價格預測。"
                )
                _analog_html = _historical_analog_html(_ev)
                if _analog_html:
                    st.html(_analog_html)
                st.divider()
                st.markdown("**🧪 Research In-Sample 統計**")
                if _r_n < 10:
                    st.caption(
                        f"{_r_tier_emoji} 樣本不足（{_r_n} 筆），無法計算可靠統計。"
                    )
                else:
                    r20 = _re_ev.get("alpha_20d", {})
                    r60 = _re_ev.get("alpha_60d", {})
                    c1, c2 = st.columns(2)
                    with c1:
                        st.metric("類似情境", f"{_r_n} 次")
                        if r20.get("mean") is not None:
                            st.metric("20D Alpha 均值", f"{r20['mean']:+.1f}%")
                        if r60.get("mean") is not None:
                            st.metric("60D Alpha 均值", f"{r60['mean']:+.1f}%")
                    with c2:
                        if r20.get("winrate") is not None:
                            st.metric("20D 勝率", f"{r20['winrate']:.0f}%")
                        if r60.get("winrate") is not None:
                            st.metric("60D 勝率", f"{r60['winrate']:.0f}%")
                    st.caption(f"證據強度：{_r_tier_emoji} {_r_tier_label}")
                st.divider()
                st.markdown("**🔒 Forward Validation（真實 OOS）**")
                c3, c4 = st.columns(2)
                with c3:
                    st.metric("已記錄訊號", f"{_f_total} 筆")
                    st.metric("20D 已成熟", f"{_f_m20} 筆")
                    if _f_m20 >= 10:
                        f20 = _fe_ev.get("alpha_20d", {})
                        if f20.get("mean") is not None:
                            st.metric("20D Alpha", f"{f20['mean']:+.1f}%")
                with c4:
                    st.metric("60D 已成熟", f"{_f_m60} 筆")
                    if _f_m20 >= 10:
                        f20 = _fe_ev.get("alpha_20d", {})
                        if f20.get("winrate") is not None:
                            st.metric("20D 勝率", f"{f20['winrate']:.0f}%")
                if _f_m20 < 10:
                    st.caption(
                        f"{_f_tier_emoji} Forward 樣本累積中（{_f_m20} 筆 20D 已成熟）"
                    )
                else:
                    st.caption(f"證據強度：{_f_tier_emoji} {_f_tier_label}")

    # ── Level 2: 部位試算 (BUY only) ──────────────────────────────
    if effective_entry_ok and price and stop_p and t1 and price > stop_p:
        with st.expander("💰 部位試算", expanded=False):
            from config import POSITION_SIZING as _PS_CFG

            capital = st.session_state.get("ps_capital", _PS_CFG["capital_ntd"])
            max_risk_pct = st.session_state.get(
                "ps_max_risk_pct", _PS_CFG["max_risk_pct"]
            )
            ps = _ps(
                entry=price,
                stop=stop_p,
                capital=capital,
                max_risk_pct=max_risk_pct,
                max_single_pct=_PS_CFG["max_single_pct"],
                lot_size=_PS_CFG["lot_size"],
            )
            if ps and ps.get("lots", 0) == 0 and ps.get("min_lot_ntd"):
                st.warning(
                    f"1張需 NT${ps['min_lot_ntd']:,}，超出曝險上限，無法試算部位。"
                )
            elif ps and ps.get("lots", 0) > 0:
                cap_note = "（已達曝險上限）" if ps["capped"] else ""
                st.html(f"""
<style>
@media (max-width: 640px) {{
  .ps-grid {{ grid-template-columns: 1fr !important; }}
}}
</style>
<div class="ps-grid" style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:8px 0">
  <div style="background:#f8f9fa;border-radius:8px;padding:12px 14px">
    <div style="font-size:0.72rem;color:#888;font-weight:600;margin-bottom:4px">建議張數</div>
    <div style="font-size:1.05rem;font-weight:800;color:#1a1a2e;white-space:normal;word-break:break-word">{ps['lots']} 張{cap_note}</div>
  </div>
  <div style="background:#f8f9fa;border-radius:8px;padding:12px 14px">
    <div style="font-size:0.72rem;color:#888;font-weight:600;margin-bottom:4px">部位金額</div>
    <div style="font-size:1.05rem;font-weight:800;color:#1a1a2e;white-space:normal;word-break:break-word">NT${ps['position_ntd']:,}</div>
  </div>
  <div style="background:#f8f9fa;border-radius:8px;padding:12px 14px">
    <div style="font-size:0.72rem;color:#888;font-weight:600;margin-bottom:4px">實際風險</div>
    <div style="font-size:1.05rem;font-weight:800;color:#c62828;white-space:normal;word-break:break-word">NT${ps['actual_risk_ntd']:,}</div>
  </div>
</div>""")
                st.caption(f"風控 {max_risk_pct}% ／ 資金 NT${capital:,.0f}")

            if portfolio_exposure:
                try:
                    from src.services.portfolio_risk_service import (
                        portfolio_context_for_stock,
                    )

                    ctx = portfolio_context_for_stock(
                        r.get("industry"), portfolio_exposure
                    )
                    if ctx.get("message"):
                        if ctx["should_warn"]:
                            st.warning(f"組合角度：{ctx['message']}")
                        else:
                            st.success(f"組合角度：{ctx['message']}")
                except Exception:
                    pass

            # ── Interactive R/R Calculator ────────────────────────
            st.divider()
            st.caption(
                "**假設進場試算** — 修改進場價，即時重算 R/R（不影響原始交易計畫）"
            )
            _rr_default = float(
                (_live_p_for_chart if _live_p_for_chart else price) or price
            )
            _rr_key = f"rr_custom_entry_{r.get('sid', r.get('stock_id', ''))}"
            _custom_entry = st.number_input(
                "假設進場價 (NT$)",
                min_value=0.01,
                value=round(_rr_default, 2),
                step=0.5,
                format="%.2f",
                key=_rr_key,
            )
            # Compute using shared rr_calculator — read-only, no signal mutation
            try:
                from src.services.rr_calculator import compute_rr

                _rr_res = compute_rr(_custom_entry, stop_p, t1)
                _rr_gross_v = _rr_res.rr_gross
                _rr_net_v = _rr_res.rr_net
                _risk_pct = (
                    round((_custom_entry - stop_p) / _custom_entry * 100, 1)
                    if _custom_entry > stop_p
                    else None
                )
                _t1_pct = (
                    round((t1 - _custom_entry) / _custom_entry * 100, 1)
                    if t1 and _custom_entry > 0
                    else None
                )
                _t2_pct = (
                    round((t2 - _custom_entry) / _custom_entry * 100, 1)
                    if t2 and _custom_entry > 0
                    else None
                )
            except Exception:
                _rr_gross_v = _rr_net_v = _risk_pct = _t1_pct = _t2_pct = None

            def _fmt(v, suffix=""):
                return f"{v}{suffix}" if v is not None else "N/A"

            _rr_col = (
                "#00897b"
                if (_rr_gross_v or 0) >= 2.0
                else "#ffb300" if (_rr_gross_v or 0) >= 1.5 else "#e53935"
            )
            _t2_row = (
                f"<div style='flex:1;min-width:60px;background:#e8f5e9;"
                f"border-radius:6px;padding:5px 8px;text-align:center'>"
                f"<div style='font-size:0.56rem;color:#2e7d32;font-weight:600'>T2</div>"
                f"<div style='font-size:0.82rem;font-weight:800;color:#2e7d32'>"
                f"{t2:.1f}</div>"
                f"<div style='font-size:0.56rem;color:#2e7d32'>"
                f"{_fmt(_t2_pct, '%') if _t2_pct and _t2_pct > 0 else 'N/A'}</div></div>"
                if t2
                else ""
            )
            st.html(f"""
<div style='display:flex;gap:7px;flex-wrap:wrap;margin-top:6px'>
  <div style='flex:1;min-width:60px;background:#fce4ec;border-radius:6px;padding:5px 8px;text-align:center'>
    <div style='font-size:0.56rem;color:#c62828;font-weight:600'>停損幅度</div>
    <div style='font-size:0.82rem;font-weight:800;color:#c62828'>{stop_p:.1f}</div>
    <div style='font-size:0.56rem;color:#c62828'>{_fmt(_risk_pct, '%') if _risk_pct and _risk_pct < 0 else ('−' + str(abs(_risk_pct)) + '%' if _risk_pct else 'N/A')}</div>
  </div>
  <div style='flex:1;min-width:60px;background:#e8f5e9;border-radius:6px;padding:5px 8px;text-align:center'>
    <div style='font-size:0.56rem;color:#2e7d32;font-weight:600'>T1 目標</div>
    <div style='font-size:0.82rem;font-weight:800;color:#2e7d32'>{t1:.1f}</div>
    <div style='font-size:0.56rem;color:#2e7d32'>{('+' + str(_t1_pct) + '%') if _t1_pct and _t1_pct > 0 else 'N/A'}</div>
  </div>
  {_t2_row}
  <div style='flex:1;min-width:60px;background:#e3f2fd;border-radius:6px;padding:5px 8px;text-align:center'>
    <div style='font-size:0.56rem;color:#1565c0;font-weight:600'>毛 R/R</div>
    <div style='font-size:0.82rem;font-weight:800;color:{_rr_col}'>{(_fmt(round(_rr_gross_v, 1), 'x')) if _rr_gross_v else 'N/A'}</div>
    <div style='font-size:0.56rem;color:#546e7a'>淨 {(_fmt(round(_rr_net_v, 1), 'x')) if _rr_net_v else 'N/A'}</div>
  </div>
</div>
<div style='font-size:0.58rem;color:#aaa;margin-top:4px'>
  試算僅供參考，不影響原始計畫。停損 {stop_p:.1f}，原訂進場 {f"{entry_low:.1f}" if entry_low else "—"}–{f"{entry_high:.1f}" if entry_high else "—"}。
</div>""")

    # ── K線與情境分析 (D1-D4) ─────────────────────────────────────────────────
    _sa_sid = r.get("sid") or r.get("stock_id", "")
    if _sa_sid:
        with st.expander("📈 K 線與情境分析", expanded=False):
            try:
                from dashboard._pages.scenario_analysis import (
                    render_scenario_section as _rss,
                )

                _rss(_sa_sid, r, live_price=_live_p_for_chart)
            except Exception as _sa_err:
                import logging as _lg

                _lg.getLogger(__name__).exception(
                    "scenario_analysis failed for %s", _sa_sid
                )
                st.caption(f"K 線情境分析載入失敗：{_sa_err}")

    # ── 盤中觀察細節（Shadow）— detail view reuses main-card assessment ──
    with st.expander("📡 盤中觀察細節（Shadow）", expanded=False):
        st.caption(
            "⚠️ 正式策略驗證完成前，盤中衍生訊號僅作觀察或 Shadow 使用。"
            "不代表官方交易建議，不覆寫正式歷史訊號。"
        )
        if assessment is None:
            st.caption("盤中評估暫時無法取得（無報價或服務異常）。")
        else:
            try:
                from src.services.live_entry_service import (
                    RELATIVE_VOLUME_CAVEAT,
                    RELATIVE_VOLUME_LABEL,
                )
            except Exception:
                RELATIVE_VOLUME_LABEL, RELATIVE_VOLUME_CAVEAT = "量比", ""
            st.markdown(f"**判斷依據**：{assessment.reason_vs_official}")
            # Date/time provenance (P0-3: rec_date = signal date, price_date = latest price date)
            _rec_d = r.get("rec_date")
            _price_d = r.get("price_date")
            _date_note = f"訊號日期：{_rec_d if _rec_d else '—'}"
            if _price_d and _price_d != _rec_d:
                _date_note += f"　｜　價格日期：{_price_d}"
            st.caption(
                f"{_date_note}　｜　"
                f"行情時間：{assessment.live_price_time or '—'}　｜　"
                f"報價品質：{assessment.quote_quality}"
            )
            if assessment.live_rr is not None or assessment.live_rr_net is not None:
                _gross_str = (
                    f"毛 {assessment.live_rr:.2f}x" if assessment.live_rr else "—"
                )
                _net_str = (
                    f"淨 {assessment.live_rr_net:.2f}x"
                    if assessment.live_rr_net
                    else "—"
                )
                st.caption(f"R/R 原始值：{_gross_str}　／　{_net_str}（含交易成本）")
            if assessment.rel_volume is not None:
                st.caption(
                    f"{RELATIVE_VOLUME_LABEL}：約 {assessment.rel_volume:.1f}x 20D 日均量。{RELATIVE_VOLUME_CAVEAT}"
                )
            if assessment.unmet_conditions:
                _cond_rows = "".join(
                    f'<div style="font-size:0.72rem;color:#c62828;padding:2px 0">❌ {c.description}</div>'
                    for c in assessment.unmet_conditions
                )
                st.html(f"""
<div style="background:#fff8f8;border-left:3px solid #ef9a9a;padding:7px 10px;margin-top:6px;border-radius:0 6px 6px 0">
  <div style="font-size:0.62rem;font-weight:700;color:#b71c1c;margin-bottom:3px">尚未滿足的進場條件</div>
  {_cond_rows}
</div>""")

    # ── Level 3: 評分詳情 & 財務 ──────────────────────────────────
    with st.expander("📊 評分詳情 & 財務", expanded=False):
        st.caption(card.tech_metrics)

        if card.pt_val >= 70:
            t_lbl, t_col, t_bg = "偏強", "#2e7d32", "#e8f5e9"
        elif card.pt_val >= 50:
            t_lbl, t_col, t_bg = "普通", "#f57f17", "#fff8e1"
        else:
            t_lbl, t_col, t_bg = "偏弱", "#c62828", "#ffebee"

        _n_fin_pos, _n_fin_neg = len(card.fin_adv), len(card.fin_risk)
        if _n_fin_pos == 0 and _n_fin_neg == 0:
            f_lbl, f_col, f_bg = "—", "#888", "#f5f5f5"
        elif _n_fin_pos > _n_fin_neg:
            f_lbl, f_col, f_bg = "改善", "#2e7d32", "#e8f5e9"
        elif _n_fin_neg > _n_fin_pos:
            f_lbl, f_col, f_bg = "惡化", "#c62828", "#ffebee"
        else:
            f_lbl, f_col, f_bg = "穩定", "#1565c0", "#e3f2fd"

        _tech_rows = "".join(
            f'<div style="color:#2e7d32">✓ {a}</div>' for a in card.tech_adv[:3]
        ) + "".join(
            f'<div style="color:#c62828">⚠ {x}</div>' for x in card.tech_risk[:2]
        )
        _fin_rows = "".join(
            f'<div style="color:#2e7d32">✓ {a}</div>' for a in card.fin_adv[:3]
        ) + "".join(
            f'<div style="color:#c62828">⚠ {x}</div>' for x in card.fin_risk[:2]
        )

        st.html(f"""
<div style="margin-bottom:10px">
  <div style="display:flex;align-items:center;gap:8px;margin-bottom:4px">
    <span style="font-size:0.68rem;font-weight:700;color:#90a4ae;letter-spacing:.06em">技術面</span>
    <span style="background:{t_bg};color:{t_col};font-size:0.63rem;font-weight:700;padding:1px 8px;border-radius:10px">{t_lbl}</span>
  </div>
  <div style="font-size:0.76rem;line-height:1.65;padding-left:4px">{_tech_rows}</div>
  <div style="font-size:0.7rem;color:#666;margin-top:4px;font-style:italic">{card.plain_tech}</div>
</div>
<div style="margin-bottom:12px">
  <div style="display:flex;align-items:center;gap:8px;margin-bottom:4px">
    <span style="font-size:0.68rem;font-weight:700;color:#90a4ae;letter-spacing:.06em">基本面</span>
    <span style="background:{f_bg};color:{f_col};font-size:0.63rem;font-weight:700;padding:1px 8px;border-radius:10px">{f_lbl}</span>
  </div>
  <div style="font-size:0.76rem;line-height:1.65;padding-left:4px">{_fin_rows}</div>
  <div style="font-size:0.7rem;color:#666;margin-top:4px;font-style:italic">{card.plain_fundamental}</div>
</div>""")

        col1, col2 = st.columns(2)
        with col1:
            st.metric("綜合", f"{scores.get('total', 0):.0f}")
            st.metric("品質", f"{scores.get('quality', 0):.0f}")
            st.metric("時機", f"{scores.get('timing', 0):.0f}")
        with col2:
            st.metric("籌碼", f"{scores.get('behavior', 0):.0f}")
            st.metric("風險", f"{scores.get('risk', 0):.0f}")
            if atr:
                st.metric("ATR", f"{atr:.2f}")

        _conclusion = r.get("conclusion", "")
        if _conclusion:
            st.markdown(f"> {_conclusion}")

        _missing_raw = r.get("missing_data_factors") or ""
        _missing_list = (
            [f for f in _missing_raw.split(",") if f] if _missing_raw else []
        )
        _factor_label = {"quality": "基本面", "behavior": "籌碼"}
        if _missing_list:
            _nominal_weights = {"quality": 20, "behavior": 15}
            _missing_pct = sum(_nominal_weights.get(f, 0) for f in _missing_list)
            _completeness = 100 - _missing_pct
            _warn_items = "　".join(
                f"⚠️ {_factor_label.get(f, f)} 資料缺失" for f in _missing_list
            )
            _rw_note = "　".join(
                f"{_factor_label.get(f, f)} {_nominal_weights.get(f, 0)}% → 重分配至技術面"
                for f in _missing_list
            )
            st.html(
                f'<div style="background:#fff8e1;border:1px solid #ffe082;border-radius:7px;'
                f'padding:8px 12px;margin-bottom:8px">'
                f'<span style="font-size:0.68rem;color:#f57f17;font-weight:700">資料完整度 {_completeness}%</span>'
                f'<span style="font-size:0.68rem;color:#e65100;margin-left:10px">{_warn_items}</span>'
                f'<div style="font-size:0.63rem;color:#9e9e9e;margin-top:3px">{_rw_note}；此分數與完整資料的同分標的可信度不同</div>'
                f"</div>"
            )

        if card.dq_str:
            st.caption(card.dq_str)

        # Extra reference data (monthly revenue, quarterly, margin) — display only
        _extra_sid = r.get("sid") or r.get("stock_id", "")
        if _extra_sid:
            _render_extra_data_section(_extra_sid)

    # AI research card — display only, never affects official scoring
    _extra_sid = r.get("sid") or r.get("stock_id", "")
    if _extra_sid:
        try:
            from datetime import date as _date_cls

            from dashboard._ai_components.ai_research_card import (
                render_ai_research_card,
            )

            _extra_name = r.get("name") or r.get("stock_name") or _extra_sid
            _as_of_raw = r.get("trade_date") or r.get("signal_date")
            _as_of = (
                _date_cls.fromisoformat(str(_as_of_raw))
                if _as_of_raw
                else _date_cls.today()
            )
            render_ai_research_card(
                stock_id=_extra_sid,
                stock_name=_extra_name,
                as_of=_as_of,
            )
        except Exception as _ai_err:
            logger.debug("AI research card skipped for %s: %s", _extra_sid, _ai_err)


@st.cache_data(ttl=1800, show_spinner=False)
def _fetch_extra_data(stock_id: str) -> dict:
    """Fetch monthly revenue, quarterly financials, and margin trading for display.
    Data is display-only; does NOT affect official scoring.
    Returns dict with keys: monthly, quarterly, margin, errors.
    """
    result: dict = {"monthly": None, "quarterly": None, "margin": None, "errors": []}
    try:
        from src.database import (
            FinancialQuarter,
            MarginTrading,
            MonthlyRevenue,
            get_session,
        )

        s = get_session()
        try:
            # Monthly revenue: latest 2 months
            mr = (
                s.query(MonthlyRevenue)
                .filter_by(stock_id=stock_id)
                .order_by(MonthlyRevenue.year.desc(), MonthlyRevenue.month.desc())
                .limit(3)
                .all()
            )
            if mr:
                latest = mr[0]
                prev = mr[1] if len(mr) > 1 else None
                mom = None
                if prev and prev.revenue and latest.revenue:
                    mom = round((latest.revenue - prev.revenue) / prev.revenue * 100, 1)
                yoy_display = latest.yoy_growth
                # Cap extreme YoY for display
                if yoy_display is not None and abs(yoy_display) > 999:
                    yoy_display = None  # too extreme to show meaningfully
                result["monthly"] = {
                    "year": latest.year,
                    "month": latest.month,
                    "revenue_mn": latest.revenue,
                    "yoy": yoy_display,
                    "mom": mom,
                    "pub_date": f"{latest.year}/{latest.month + 1 if latest.month < 12 else 1:02d}/10",
                }

            # Latest quarterly: most recent quarter
            fq = (
                s.query(FinancialQuarter)
                .filter(
                    FinancialQuarter.stock_id == stock_id,
                    FinancialQuarter.quarter != 0,
                )
                .order_by(FinancialQuarter.year.desc(), FinancialQuarter.quarter.desc())
                .limit(2)
                .all()
            )
            if fq:
                q = fq[0]
                q_prev = fq[1] if len(fq) > 1 else None
                eps_chg = None
                if (
                    q_prev
                    and q_prev.eps is not None
                    and q.eps is not None
                    and q_prev.eps != 0
                ):
                    eps_chg = round((q.eps - q_prev.eps) / abs(q_prev.eps) * 100, 1)
                # Filter out nonsensical margins (construction/early-stage)
                gm = (
                    q.gross_margin
                    if q.gross_margin and 0 < q.gross_margin < 100
                    else None
                )
                om = q.op_margin if q.op_margin and -50 < q.op_margin < 100 else None
                result["quarterly"] = {
                    "year": q.year,
                    "quarter": q.quarter,
                    "eps": q.eps,
                    "eps_chg": eps_chg,
                    "gross_margin": gm,
                    "op_margin": om,
                }

            # Margin trading: latest date with balance
            mt = (
                s.query(MarginTrading)
                .filter_by(stock_id=stock_id)
                .order_by(MarginTrading.date.desc())
                .first()
            )
            if mt and mt.margin_balance is not None:
                # Get prev day for change
                mt_prev = (
                    s.query(MarginTrading)
                    .filter(
                        MarginTrading.stock_id == stock_id,
                        MarginTrading.date < mt.date,
                    )
                    .order_by(MarginTrading.date.desc())
                    .first()
                )
                mb_chg = None
                sb_chg = None
                if mt_prev:
                    if mt.margin_balance and mt_prev.margin_balance:
                        mb_chg = round(mt.margin_balance - mt_prev.margin_balance)
                    if (
                        mt.short_balance is not None
                        and mt_prev.short_balance is not None
                    ):
                        sb_chg = round(mt.short_balance - mt_prev.short_balance)
                result["margin"] = {
                    "date": str(mt.date),
                    "margin_balance": mt.margin_balance,
                    "margin_change": mb_chg,
                    "short_balance": mt.short_balance,
                    "short_change": sb_chg,
                }
        finally:
            s.close()
    except Exception as e:
        result["errors"].append(str(e))
    return result


def _render_extra_data_section(stock_id: str) -> None:
    """Render monthly revenue, quarterly, margin trading display inside expander."""
    data = _fetch_extra_data(stock_id)
    if data.get("errors"):
        return  # silent fail — extra data is non-critical

    monthly = data.get("monthly")
    quarterly = data.get("quarterly")
    margin = data.get("margin")

    if not any([monthly, quarterly, margin]):
        st.caption("額外參考資料尚未收集（每日更新）")
        return

    sections = []

    if monthly:
        rev = monthly["revenue_mn"]
        yoy = monthly["yoy"]
        mom = monthly["mom"]
        rev_str = f"{rev:.0f}M" if rev else "—"
        yoy_str = f"{yoy:+.1f}%" if yoy is not None else "—"
        mom_str = f"{mom:+.1f}%" if mom is not None else "—"
        pub = monthly.get("pub_date", "")
        sections.append(
            f'<div style="margin-bottom:8px">'
            f'<div style="font-size:0.68rem;font-weight:700;color:#90a4ae;letter-spacing:.06em;margin-bottom:2px">'
            f'月營收（{monthly["year"]}/{monthly["month"]:02d}，發布≈{pub}）</div>'
            f'<div style="font-size:0.76rem;line-height:1.65;padding-left:4px">'
            f"{rev_str} ｜ YoY {yoy_str} ｜ MoM {mom_str}"
            f"</div></div>"
        )

    if quarterly:
        eps_str = f"{quarterly['eps']:+.2f}元" if quarterly["eps"] is not None else "—"
        chg_str = (
            f"（QoQ {quarterly['eps_chg']:+.1f}%）"
            if quarterly["eps_chg"] is not None
            else ""
        )
        gm_str = (
            f"{quarterly['gross_margin']:.1f}%" if quarterly["gross_margin"] else "—"
        )
        om_str = f"{quarterly['op_margin']:.1f}%" if quarterly["op_margin"] else "—"
        sections.append(
            f'<div style="margin-bottom:8px">'
            f'<div style="font-size:0.68rem;font-weight:700;color:#90a4ae;letter-spacing:.06em;margin-bottom:2px">'
            f'最新季報（{quarterly["year"]} Q{quarterly["quarter"]}，額外參考）</div>'
            f'<div style="font-size:0.76rem;line-height:1.65;padding-left:4px">'
            f"EPS {eps_str}{chg_str} ｜ 毛利率 {gm_str} ｜ 營益率 {om_str}"
            f"</div>"
            f'<div style="font-size:0.63rem;color:#9e9e9e;padding-left:4px">單季數字；不影響正式評分（正式評分使用年報）</div>'
            f"</div>"
        )

    if margin:
        mb = margin["margin_balance"]
        mb_str = f"{mb:,.0f}" if mb else "—"
        mb_chg = margin.get("margin_change")
        mb_chg_str = f" ({mb_chg:+,.0f})" if mb_chg is not None else ""
        sb = margin.get("short_balance")
        sb_str = f"{sb:,.0f}" if sb else "—"
        sb_chg = margin.get("short_change")
        sb_chg_str = f" ({sb_chg:+,.0f})" if sb_chg is not None else ""
        sections.append(
            f'<div style="margin-bottom:8px">'
            f'<div style="font-size:0.68rem;font-weight:700;color:#90a4ae;letter-spacing:.06em;margin-bottom:2px">'
            f'融資融券（{margin["date"]}，張數）</div>'
            f'<div style="font-size:0.76rem;line-height:1.65;padding-left:4px">'
            f"融資餘額 {mb_str}{mb_chg_str} ｜ 融券餘額 {sb_str}{sb_chg_str}"
            f"</div></div>"
        )

    # News: DEFERRED
    sections.append(
        '<div style="font-size:0.63rem;color:#bdbdbd;padding-left:4px;margin-top:2px">'
        "個股重大訊息（MOPS）：尚未接通 · 一般財經新聞非個股專屬，不顯示</div>"
    )

    if sections:
        st.html(
            '<div style="border-top:1px solid #e0e0e0;padding-top:8px;margin-top:8px">'
            + "".join(sections)
            + "</div>"
        )


def _is_market_hours_cst() -> bool:
    """True if now is within TWSE continuous-trading hours (09:00–13:30 CST, Mon–Fri)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    now = datetime.now(ZoneInfo("Asia/Taipei"))
    if now.weekday() >= 5:  # Sat/Sun
        return False
    return (now.hour, now.minute) >= (9, 0) and (now.hour, now.minute) <= (13, 30)


def _live_autorefresh_and_meta() -> dict:
    """Return market-hours status. Caption is now rendered at the call site
    alongside the fragment so both share the same in_hours flag.
    """
    in_hours = _is_market_hours_cst()
    return {"in_market_hours": in_hours}


def page_today(selected_date: date) -> None:
    report = load_report(selected_date)
    logs = load_exec_logs()
    results_df = load_analysis_results(selected_date)
    mkt = parse_market_summary(report) if report else {}
    _mkt_from_report = bool(mkt.get("sentiment"))
    if not mkt.get("sentiment") and selected_date == date.today():
        # Only fall back to current regime for today; historical dates have no live fallback
        _regime = load_current_regime()
        mkt["sentiment"] = {
            "bull": "Bullish",
            "bear": "Bearish",
            "neutral": "Neutral",
        }.get(_regime, "")

    # Resolve pipeline status early so stats can use it
    latest_signal_date = load_latest_signal_date()
    latest_data_date = load_latest_completed_date()
    _redirect_target = latest_signal_date or latest_data_date
    _pipeline_status = load_pipeline_status_for_date(selected_date)

    idx_val = mkt.get("index", "—")
    idx_chg = mkt.get("change", "—")
    sentiment = mkt.get("sentiment", "—")
    try:
        _chg_val = float(str(idx_chg).replace("%", "").replace("+", ""))
        chg_color = (
            "#00c851" if _chg_val > 0 else "#ff4444" if _chg_val < 0 else "#aaaaaa"
        )
    except Exception as e:
        logger.debug(f"index change color parse failed: {e}")
        chg_color = "#aaaaaa"

    today_log = (
        logs[logs["date"] == selected_date]
        if not logs.empty
        else __import__("pandas").DataFrame()
    )
    if today_log.empty:
        try:
            from src.database import ExecutionLog, get_session

            _s = get_session()
            _el = (
                _s.query(ExecutionLog)
                .filter_by(date=selected_date)
                .order_by(ExecutionLog.id.desc())
                .first()
            )
            _s.close()
            if _el:
                import pandas as pd

                today_log = pd.DataFrame(
                    [
                        {
                            "date": _el.date,
                            "status": _el.status,
                            "analyzed": _el.total_stocks,
                            "qualified": _el.qualified_stocks,
                            "recs": _el.recommended_stocks,
                        }
                    ]
                )
        except Exception as e:
            logger.debug(f"today_log DB fallback failed: {e}")
    if not today_log.empty:
        analyzed = int(today_log.iloc[0]["analyzed"])
        qualified = int(today_log.iloc[0]["qualified"])
        status = today_log.iloc[0]["status"]
    elif _pipeline_status == "PARTIAL_TIMEOUT":
        # ExecutionLog not written (timeout before Step 10); totals unreliable.
        # AR row count is an artifact count, not the pipeline's analyzed count.
        analyzed = 0  # display as "—/未記錄"
        qualified = 0  # display as "—"
        status = "PARTIAL_TIMEOUT"
    else:
        analyzed = 0
        qualified = 0
        status = "—"

    # 直接從 recommendations 表算，避免 execution_log 記錄值與實際不符
    try:
        from sqlalchemy import text as _text

        from src.database import get_session as _gs

        _s = _gs()
        recs_cnt = (
            _s.execute(
                _text(
                    "SELECT COUNT(*) FROM recommendations WHERE date=:d AND tier='recommend' AND is_valid IS NOT FALSE"
                ),
                {"d": selected_date},
            ).scalar()
            or 0
        )
        _s.close()
    except Exception:
        recs_cnt = int(today_log.iloc[0]["recs"]) if not today_log.empty else 0

    # 漲跌家數：優先從 DailyReport 取，N/A 時計算自 daily_prices.change_pct
    _up_raw = mkt.get("up")
    _down_raw = mkt.get("down")
    _breadth_suspect = _up_raw == "0" and _down_raw == "0"

    _computed_breadth: dict = {}
    if _up_raw is None or _breadth_suspect:
        _computed_breadth = load_market_breadth(selected_date) or {}

    if _computed_breadth:
        _cb_up = _computed_breadth["up"]
        _cb_down = _computed_breadth["down"]
        if _computed_breadth.get("analyzed", 0) == 0:
            # analyzed == 0 means no change_pct rows for this date (not "all flat")
            _breadth_ok = False
        else:
            _cb_flat = _computed_breadth.get("flat", 0)
            _cb_analyzed = _computed_breadth.get("analyzed", 0)
            _cb_total = _computed_breadth.get("total", 0)
            _cb_date = _computed_breadth.get("data_date", str(selected_date))
            _breadth_ok = True
    elif not _breadth_suspect and _up_raw is not None:
        _breadth_ok = True
    else:
        _breadth_ok = False

    # --- 市場廣度三欄 UI 變數 ---
    _bdth_up_int = None
    _bdth_down_int = None
    _bdth_flat_int = None
    _bdth_analyzed = 0
    _bdth_total = 0
    _bdth_src_note = ""
    if _computed_breadth and _computed_breadth.get("analyzed", 0) > 0:
        _bdth_up_int = _cb_up
        _bdth_down_int = _cb_down
        _bdth_flat_int = _cb_flat
        _bdth_analyzed = _cb_analyzed
        _bdth_total = _cb_total
        _bdth_src_note = "計算自股價資料庫" + (
            f"（{_cb_date}，非即日）" if _cb_date != str(selected_date) else ""
        )
    elif not _breadth_suspect and _up_raw is not None:
        try:
            _bdth_up_int = int(str(_up_raw).replace(",", ""))
            _bdth_down_int = int(str(_down_raw).replace(",", ""))
            _bdth_flat_int = None
            _bdth_analyzed = _bdth_up_int + _bdth_down_int
            _bdth_src_note = "源自每日報告"
        except (ValueError, TypeError):
            pass
    if _bdth_analyzed > 0 and _bdth_up_int is not None and _bdth_down_int is not None:
        _bp_up = _bdth_up_int / _bdth_analyzed
        _bp_down = _bdth_down_int / _bdth_analyzed
        _bp_flat = (
            (_bdth_flat_int / _bdth_analyzed) if _bdth_flat_int is not None else 0.0
        )
        _lbl_up = f"{_bp_up * 100:.1f}%"
        _lbl_down = f"{_bp_down * 100:.1f}%"
        _lbl_flat = f"{_bp_flat * 100:.1f}%" if _bdth_flat_int is not None else "—"
        _bar_up_w = f"{_bp_up * 100:.1f}"
        _bar_flat_w = f"{_bp_flat * 100:.1f}"
        _bar_down_w = f"{_bp_down * 100:.1f}"
        _bdth_interp = _breadth_interp(_bp_up, _bp_down)
        _bdth_cov_warn = ""
        if _bdth_total > 0 and _bdth_analyzed / _bdth_total < 0.5:
            _bdth_cov_warn = (
                '<div style="font-size:0.62rem;color:#f39c12;margin-top:3px">'
                "目前僅反映部分市場，不代表全市場表現</div>"
            )
        _bdth_footer = (
            f"涵蓋 {_bdth_analyzed:,}/{_bdth_total:,} 檔 · {_bdth_src_note}"
            if _bdth_total > 0
            else f"共 {_bdth_analyzed:,} 檔 · {_bdth_src_note}"
        )
        _flat_col_h = (
            f'<div style="text-align:center">'
            f'<div style="font-size:1.3rem;font-weight:700;color:#90a4ae">{_bdth_flat_int:,}</div>'
            f'<div style="font-size:0.65rem;opacity:0.6;margin:2px 0">平盤</div>'
            f'<div style="font-size:0.8rem;color:#b0bec5">{_lbl_flat}</div>'
            f"</div>"
            if _bdth_flat_int is not None
            else (
                '<div style="text-align:center">'
                '<div style="font-size:1.3rem;font-weight:700;color:#90a4ae">—</div>'
                '<div style="font-size:0.65rem;opacity:0.6;margin:2px 0">平盤</div>'
                '<div style="font-size:0.8rem;color:#b0bec5">—</div>'
                "</div>"
            )
        )
        _breadth_html = (
            '<div style="margin-top:12px;padding-top:10px;border-top:1px solid rgba(255,255,255,0.1)">'
            '<div style="display:grid;grid-template-columns:1fr 1fr 1fr;text-align:center;gap:4px;margin-bottom:8px">'
            f'<div style="text-align:center">'
            f'<div style="font-size:1.3rem;font-weight:700;color:#e53935">{_bdth_up_int:,}</div>'
            f'<div style="font-size:0.65rem;opacity:0.6;margin:2px 0">上漲</div>'
            f'<div style="font-size:0.8rem;color:#ef9a9a">{_lbl_up}</div>'
            f"</div>" + _flat_col_h + f'<div style="text-align:center">'
            f'<div style="font-size:1.3rem;font-weight:700;color:#43a047">{_bdth_down_int:,}</div>'
            f'<div style="font-size:0.65rem;opacity:0.6;margin:2px 0">下跌</div>'
            f'<div style="font-size:0.8rem;color:#a5d6a7">{_lbl_down}</div>'
            f"</div>"
            f"</div>"
            f'<div style="height:5px;border-radius:3px;overflow:hidden;background:rgba(255,255,255,0.1);margin-bottom:8px">'
            f'<div style="display:flex;height:100%">'
            f'<div style="width:{_bar_up_w}%;background:#e53935"></div>'
            f'<div style="width:{_bar_flat_w}%;background:#78909c"></div>'
            f'<div style="width:{_bar_down_w}%;background:#43a047"></div>'
            f"</div>"
            f"</div>"
            f'<div style="font-size:0.78rem;color:rgba(255,255,255,0.7);margin-bottom:5px">{_bdth_interp}</div>'
            f'<div style="font-size:0.62rem;color:#78909c">{_bdth_footer}</div>'
            + _bdth_cov_warn
            + "</div>"
        )
    else:
        _breadth_html = (
            '<div style="margin-top:12px;padding-top:10px;border-top:1px solid rgba(255,255,255,0.1)">'
            '<div style="font-size:0.78rem;color:rgba(255,255,255,0.4)">漲跌廣度：資料不足，暫不判斷</div>'
            "</div>"
        )

    # 情緒標籤（含資料來源標示）
    _has_index = idx_chg not in ("—", None, "")
    _sentiment_known = sentiment in ("Bullish", "Bearish", "Neutral")

    if not _sentiment_known:
        sentiment_html = "⚪ 資料不足，暫不判斷"
    else:
        if sentiment == "Bullish":
            sentiment_html = "🟢 偏多"
        elif sentiment == "Bearish":
            sentiment_html = "🔴 偏空"
        else:
            sentiment_html = "⚪ 中性"

        # Annotate when sentiment is from regime fallback (not historical report)
        if not _mkt_from_report and selected_date == date.today():
            sentiment_html += (
                '<div style="font-size:0.62rem;color:#78909c;margin-top:2px">'
                "依目前市場趨勢</div>"
            )

        if not _breadth_ok:
            if _has_index:
                sentiment_html += (
                    '<div style="font-size:0.62rem;color:#f39c12;margin-top:2px">'
                    "依指數趨勢</div>"
                )
            else:
                sentiment_html = "⚪ 資料不足，暫不判斷"

    # Index label: show source annotation when available
    _idx_label = "加權指數" if _mkt_from_report else "加權指數（無報告）"
    _idx_note = ""
    if _mkt_from_report and idx_val not in ("—", None, ""):
        _idx_note = (
            '<div style="font-size:0.62rem;color:#78909c;margin-top:1px">'
            "源自每日報告</div>"
        )

    st.html(
        f'<div class="market-card">'
        f'<div style="display:flex;justify-content:space-between;align-items:flex-start">'
        f"<div>"
        f'<div style="font-size:0.75rem;opacity:0.7">{_idx_label}</div>'
        f'<div class="index-val">{idx_val}</div>'
        f'<div class="index-chg" style="color:{chg_color}">{idx_chg}</div>'
        f"{_idx_note}"
        f"</div>"
        f'<div style="text-align:right">'
        f'<div style="font-size:0.75rem;opacity:0.7">市場情緒</div>'
        f'<div style="font-size:1.1rem;font-weight:700;margin-top:4px">{sentiment_html}</div>'
        f"</div>"
        f"</div>"
        + _breadth_html
        + f'<div class="market-meta">{selected_date} · AI Taiwan Equity Research v6.8</div>'
        f"</div>"
    )

    # Stats: 3 cards in plain Chinese.
    # For PARTIAL_TIMEOUT: "已分析" = AR row count (what was saved), 通過條件 = "—" (unreliable).
    # For SUCCESS: use execution_log values.
    if status == "PARTIAL_TIMEOUT":
        _analyzed_val = len(results_df) if not results_df.empty else 0
        _analyzed_lbl = "已分析"
        _qualified_display = "—"
    else:
        _analyzed_val = analyzed
        _analyzed_lbl = "今日分析"
        _qualified_display = str(qualified) if qualified else "—"

    _analyzed_display = str(_analyzed_val) if _analyzed_val else "—"

    st.html(
        f'<div class="stat-grid">'
        f'<div class="stat-box"><div class="stat-val">{_analyzed_display}</div><div class="stat-lbl">{_analyzed_lbl}</div></div>'
        f'<div class="stat-box"><div class="stat-val">{_qualified_display}</div><div class="stat-lbl">通過條件</div></div>'
        f'<div class="stat-box"><div class="stat-val" style="color:#764ba2">{recs_cnt}</div><div class="stat-lbl">核心推薦</div></div>'
        f"</div>"
    )

    # Phase 4: data health (pipeline status resolved above; skip redirect if DB data exists)
    if not report:
        _has_db_data = not results_df.empty or recs_cnt > 0
        if _has_db_data:
            st.warning(
                f"⚠️ **{selected_date} 排程未完整執行** — 以下 {len(results_df):,} 筆分析結果僅供觀察，非完整正式輸出。"
            )
            # Continue rendering from DB data (no return)
        elif _redirect_target and _redirect_target != selected_date:
            _status_note = (
                "（部分完成）"
                if load_pipeline_status_for_date(_redirect_target) == "PARTIAL_TIMEOUT"
                else ""
            )
            st.info(
                f"**{selected_date} 尚無分析報告。**  \n"
                f"最新可用：**{_redirect_target}**{_status_note}"
            )
            if st.button(
                f"切換至 {_redirect_target}",
                type="primary",
                key="auto_redirect_btn",
            ):
                st.session_state["selected_date"] = _redirect_target
                st.rerun()
            return
        else:
            st.warning(f"{selected_date} 尚無分析報告，資料不足或尚未執行今日分析。")
            return

    stock_names = load_stock_names()
    stock_prices = load_stock_prices()
    recs = load_db_recommendations(selected_date)
    # F11: check rec state early so fallback sections can respect DATA_UNAVAILABLE guard
    _rec_state = load_recommendations_state(selected_date)

    for r in recs:
        if not r.get("name"):
            r["name"] = stock_names.get(r["sid"], "")
    for r in recs:
        if r["price"] is None:
            r["price"] = stock_prices.get(r["sid"])

    # Phase 2+3+4: 今日交易參考
    _render_trading_reference(selected_date, recs, latest_data_date, _pipeline_status)

    # P2: Pipeline funnel
    funnel = load_pipeline_funnel(selected_date)
    if funnel:
        universe = funnel.get("universe", 0)
        with_price = funnel.get("with_price", 0)
        hf_pass = funnel.get("hard_filter_pass", 0)
        final_rec = funnel.get("recommended", 0)
        # PARTIAL_TIMEOUT: daily_prices 649 ≠ 正式宇宙 724；不得標為「全市場」
        # 即使 SUCCESS，pipeline 分析的 universe 仍可能 < 正式宇宙，改用「今日分析標的」
        if _pipeline_status == "PARTIAL_TIMEOUT":
            _universe_label = f"今日股價庫（部分覆蓋）<b>{universe:,}</b>"
        else:
            _universe_label = f"今日分析標的 <b>{universe:,}</b> 檔"
        st.markdown(
            f"""
<div style="background:#f8f9fa;border-radius:8px;padding:7px 14px;margin:6px 0 10px;font-size:0.74rem;color:#546e7a">
  <span style="font-weight:600">今日掃描漏斗：</span>
  {_universe_label}
  → 有收盤價 <b>{with_price:,}</b>
  → 通過篩選 <b>{hf_pass}</b>
  → 核心推薦 <b>{final_rec}</b>
</div>""",
            unsafe_allow_html=True,
        )

    # No-Trade Today banner
    health = load_market_health(selected_date)
    _h_level = health.get("level", "green")
    _h_mstatus = health.get("market_status", "TRADING_DAY")
    _h_last_td = health.get("last_trading_day")

    if _h_level == "closed":
        # ── 休市日專用 banner ───────────────────────────────────
        _is_holiday = _h_mstatus == "HOLIDAY"
        _closed_label = "國定假日" if _is_holiday else "週末"
        _last_td_str = _h_last_td.strftime("%Y/%m/%d") if _h_last_td else "—"
        _note = ""
        if recs:
            _note = (
                f'<div style="font-size:0.74rem;color:#5d4037;margin-top:8px;'
                f'background:#fff3e0;border-radius:6px;padding:5px 10px">'
                f"⚠️ 以下顯示的是 <b>{_last_td_str}</b> 的歷史收盤分析，"
                f"<b>不是 {selected_date} 的新交易訊號</b>。</div>"
            )
        st.markdown(
            f"""
<div style="background:#e8f5e9;border:1.5px solid #a5d6a7;border-radius:10px;padding:12px 16px;margin:8px 0 12px">
  <div style="font-size:1.05rem;font-weight:800;color:#2e7d32;margin-bottom:4px">🟢 今日台股{_closed_label}休市</div>
  <div style="font-size:0.82rem;color:#388e3c">最近有效交易日：<b>{_last_td_str}</b></div>
  {_note}
</div>""",
            unsafe_allow_html=True,
        )

    elif _h_level in ("red", "yellow"):
        # ── 交易日異常 banner ───────────────────────────────────
        _h_regime = health.get("regime", "neutral")
        _h_pass = health.get("pass_rate", 0.0)
        _h_conds = health.get("conditions", [])
        _h_color = "#c62828" if _h_level == "red" else "#f57f17"
        _h_bg = "#ffebee" if _h_level == "red" else "#fff8e1"
        _h_border = "#ef9a9a" if _h_level == "red" else "#ffe082"
        _h_icon = "🔴" if _h_level == "red" else "🟡"
        if _h_level == "red" and _h_regime == "bear":
            _h_title = "市場趨勢偏空，操作需審慎"
        elif _h_level == "red":
            _h_title = "資料異常，操作需審慎"
        else:
            _h_title = "今日交易需審慎"
        # T4: label reflects actual regime source — pipeline ±3% vs dashboard slope.
        _h_regime_src = health.get("regime_source", "pipeline")
        _src_tag = (
            "dashboard 均線斜率" if _h_regime_src == "dashboard" else "pipeline ±3%"
        )
        _h_regime_lbl = {
            "bear": f"空頭（{_src_tag}）",
            "bull": f"多頭（{_src_tag}）",
            "neutral": f"中性（{_src_tag}）",
            "data_unavailable": "無法確認（DATA_UNAVAILABLE）",
        }.get(_h_regime or "", "未記錄")
        _cond_html = "".join(
            f'<li style="font-size:0.77rem;margin-bottom:2px">{c}</li>'
            for c in _h_conds
        )
        _h_recs_note = ""
        if _h_level == "red" and recs:
            _recs_note_body = (
                "空頭市場下風險較高，建議縮小部位、嚴格執行停損。"
                if _h_regime == "bear"
                else "資料可能不完整，以下個股技術條件仍達標（V8 策略獨立評估）。"
            )
            _h_recs_note = (
                '<div style="font-size:0.74rem;color:#5d4037;margin-top:6px;'
                'background:rgba(255,255,255,0.5);border-radius:6px;padding:5px 10px">'
                f"以下個股技術條件仍達標（V8 策略獨立評估）。{_recs_note_body}</div>"
            )
        st.markdown(
            f"""
<div style="background:{_h_bg};border:1.5px solid {_h_border};border-radius:10px;padding:12px 16px;margin:8px 0 12px">
  <div style="font-size:1.05rem;font-weight:800;color:{_h_color};margin-bottom:6px">{_h_icon} {_h_title}</div>
  <ul style="margin:0;padding-left:16px;color:{_h_color}">
    {_cond_html}
  </ul>
  {_h_recs_note}
  <div style="font-size:0.65rem;color:#888;margin-top:6px">通過率 {_h_pass:.1f}% · 市場趨勢：{_h_regime_lbl}</div>
</div>""",
            unsafe_allow_html=True,
        )

    # P3: Diversity health warning (monitor only, no scoring change)
    if len(recs) >= 2:
        from collections import Counter

        rec_industries = [r.get("industry", "") for r in recs if r.get("industry")]
        if rec_industries:
            top_ind, top_cnt = Counter(rec_industries).most_common(1)[0]
            if top_cnt == len(recs):
                st.warning(
                    f"⚠️ 多樣性監控：今日 {len(recs)} 支核心推薦均屬同一產業（{top_ind}）。"
                    f"市場今日可能高度集中，建議交叉確認是否為整體行情性現象。"
                )

    # F11 / S3: DATA_UNAVAILABLE takes priority over all recs — including existing DB records.
    # Existing recs may remain in DB for historical tracking, but must NOT be presented as
    # actionable recommendations when the market guard is active.
    _guard_active = _rec_state["status"] == "data_unavailable"
    if _guard_active:
        _guard_body = "正式推薦已由 MARKET_DATA_GUARD 抑制。" + (
            "以下存檔紀錄僅供歷史追蹤，今日大盤方向無法確認，**不得視為可執行進場依據**。"
            if recs
            else "日報及候選分析結果不代表正式推薦，不得視為進場依據。"
        )
        st.error(
            "🔒 **大盤資料不足（DATA_UNAVAILABLE）**：0050 大盤方向無法可靠確認。"
            + _guard_body
        )
    elif not recs and _rec_state["status"] == "not_scheduled":
        st.info("📅 今日排程尚未執行，或執行時資料尚未就緒。請稍後再查看。")
    elif not recs and _rec_state["status"] == "query_failed":
        st.warning("⚠️ 推薦資料查詢失敗，請確認資料庫連線狀態。")

    # F11: report reference — only shown when guard is NOT active; never labeled 核心推薦
    report_recs: list = []
    if not recs and not _guard_active and report:
        recs_section = re.search(
            r"## ③ Research Candidates.*?\n(.*?)(?=## ④|## 免責)", report, re.DOTALL
        )
        content = recs_section.group(1) if recs_section else ""
        report_recs = parse_recs_from_report(content)
        for r in report_recs:
            if r.get("price") is None:
                r["price"] = stock_prices.get(r.get("sid", ""))

    # F11: AnalysisResult fallback — only shown when guard is NOT active
    analysis_fallback_recs: list = []
    if (
        not recs
        and not _guard_active
        and results_df is not None
        and not results_df.empty
    ):
        top_df = results_df.head(8)
        for _, row in top_df.iterrows():
            sid = row["stock_id"]
            name = row.get("name") or stock_names.get(sid) or ""
            analysis_fallback_recs.append(
                {
                    "name": name,
                    "sid": sid,
                    "price": stock_prices.get(sid),
                    "level": row.get("rec_level", "C") or "C",
                    "scores": {
                        "quality": row.get("quality", 0),
                        "timing": row.get("timing", 0),
                        "behavior": row.get("behavior", 0),
                        "risk": row.get("risk", 0),
                        "total": row.get("total", 0),
                    },
                    "confidence": row.get("confidence", 0),
                    "advantages": [],
                    "risks": [],
                    "watch": [],
                    "conclusion": "",
                }
            )

    def _render_rec_list(rec_list: list) -> None:
        """共用：載入 regime/portfolio/live prices，分兩欄渲染 rec cards。"""
        # R3: for historical dates, do not inject today's live regime as fallback —
        # each card uses its stored signal_regime; None → render_rec_card falls back to "未記錄".
        current_regime = (
            load_current_regime() if selected_date >= date.today() else None
        )
        try:
            from dashboard.loaders import load_portfolio_exposure as _lpe

            portfolio_exposure = _lpe()
        except Exception:
            portfolio_exposure = {}
        _in_hours = _is_market_hours_cst()
        if _in_hours:
            st.caption(
                "🟢 盤中即時觀察模式：進場評估每 ~30 秒自動更新"
                "（行情來源：TWSE MIS，約 5 秒延遲）。此為觀察用途，非正式交易訊號。"
            )
        else:
            st.caption("⚪ 非交易時段：顯示最近一次取得的行情資料。")
        _sids = tuple(
            r.get("sid") or r.get("stock_id", "")
            for r in rec_list
            if r.get("sid") or r.get("stock_id")
        )

        def _inner():
            try:
                from dashboard.loaders import load_avg_volumes as _lav
                from dashboard.loaders import load_live_prices as _llp

                _lp = _llp(_sids) if _in_hours else {}
                _av = _lav(_sids)
            except Exception:
                _lp, _av = {}, {}
            _cols = [rec_list[i::2] for i in range(2)]
            _cl, _cr = st.columns(2)
            for _rec in _cols[0]:
                with _cl:
                    render_rec_card(
                        _rec,
                        current_regime,
                        portfolio_exposure,
                        _lp,
                        _av,
                        entry_blocked=_guard_active,
                    )
            for _rec in _cols[1]:
                with _cr:
                    render_rec_card(
                        _rec,
                        current_regime,
                        portfolio_exposure,
                        _lp,
                        _av,
                        entry_blocked=_guard_active,
                    )

        if _in_hours:
            try:
                st.fragment(run_every=30)(_inner)()
            except Exception:
                _inner()
        else:
            _inner()

    if recs:
        if _guard_active:
            # S3: guard is active — existing recs are historical archive only, not actionable.
            # Label clearly so they cannot be mistaken for today's formal recommendations.
            st.markdown(
                f'<div class="section-title">歷史訊號存檔（{len(recs)} 檔，今日 DATA_UNAVAILABLE）</div>',
                unsafe_allow_html=True,
            )
            st.caption(
                "⚠️ 以下為資料庫存檔訊號，大盤方向今日無法確認，不屬於可執行推薦，不得進場。"
            )
        else:
            # F11: only formal DB recs qualify as 核心推薦
            st.markdown(
                f'<div class="section-title">核心推薦（{len(recs)} 檔）</div>',
                unsafe_allow_html=True,
            )
        _render_rec_list(recs)
    elif report_recs:
        # F11: report reference — explicitly NOT core recommendations
        st.markdown(
            f'<div class="section-title">日報研究參考（{len(report_recs)} 檔）</div>',
            unsafe_allow_html=True,
        )
        st.caption(
            "📄 以下內容來自當日研究報告文字解析，並未通過完整 V8 策略篩選，"
            "不屬於正式推薦，僅供閱讀參考。請勿據此做出交易決策。"
        )
        _render_rec_list(report_recs)
    elif analysis_fallback_recs:
        # F11: AnalysisResult fallback — 分析宇宙，明確標示未達推薦門檻
        st.markdown(
            f'<div class="section-title">分析宇宙（{len(analysis_fallback_recs)} 檔，未達推薦門檻）</div>',
            unsafe_allow_html=True,
        )
        st.caption(
            "⚠️ 本日無符合條件的推薦標的（total_score < 65 或 confidence < 70%），"
            "以下為分析分數最高的股票，僅供參考。"
        )
        _render_rec_list(analysis_fallback_recs)
    elif not _guard_active and _rec_state["status"] not in (
        "not_scheduled",
        "query_failed",
    ):
        st.info("今日尚無分析資料，請先執行分析。")

    # ── 進場候選追蹤池 ────────────────────────────────────────
    _render_candidate_pool(stock_prices)
