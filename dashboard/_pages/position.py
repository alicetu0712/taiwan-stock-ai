"""
pages/position.py — 💼 持倉管理

頁面結構（三個分頁）：
  A. 💰 真實持倉 ACTUAL  — 使用者確認成交後建立；顯示實際損益
  B. 📊 系統模擬 PAPER   — 模型自動追蹤（position_monitor），僅供研究
  C. 📋 歷史交易紀錄     — 舊版 user_trades 唯讀歷史

嚴格隔離：ACTUAL / PAPER / RESEARCH / RECOMMENDATION
  - ACTUAL 損益完全獨立計算，不受 PAPER 影響
  - Pipeline 不自動建立 ACTUAL 持倉
  - ForwardSignal / 正式 BUY 邏輯不受修改
"""

import json as _json
import logging
import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import streamlit as st

from dashboard.loaders import load_stock_prices
from src.presentation.position_presenter import PositionPresenter

logger = logging.getLogger(__name__)

_POSITION_PRESENTER = PositionPresenter()


# ── helpers ───────────────────────────────────────────────────────────────────


def _get_neon_url() -> str:
    from dotenv import load_dotenv as _lde

    _lde(dotenv_path=Path(__file__).parent.parent.parent / ".env", override=True)
    return os.getenv("NEON_URL") or os.getenv("DATABASE_URL") or ""


@st.cache_data(ttl=120)
def load_positions(status: str = "active") -> list:
    """PAPER: 直連 Neon 讀取 position_monitor，不依賴 get_session()。"""
    neon_url = _get_neon_url()
    if not neon_url:
        return []
    if neon_url.startswith("sqlite"):
        try:
            from sqlalchemy import select

            from src.database import PositionMonitor, get_session

            s = get_session()
            rows = (
                s.execute(
                    select(PositionMonitor)
                    .where(PositionMonitor.status == status)
                    .order_by(PositionMonitor.date_entered.desc())
                )
                .scalars()
                .all()
            )
            result = [
                {
                    "id": r.id,
                    "stock_id": r.stock_id,
                    "name": r.stock_name or r.stock_id,
                    "date_entered": str(r.date_entered),
                    "entry_price": r.entry_price,
                    "target_price": r.target_price,
                    "stop_loss_price": r.stop_loss_price,
                    "target_pct": r.target_pct,
                    "stop_loss_pct": r.stop_loss_pct,
                    "position_pct": r.position_pct,
                    "rec_level": r.rec_level,
                    "rec_score": r.rec_score,
                    "rationale": r.ai_price_rationale or "",
                    "status": r.status,
                    "exit_date": str(r.exit_date) if r.exit_date else None,
                    "exit_price": r.exit_price,
                    "exit_reason": r.exit_reason,
                    "pnl_pct": r.pnl_pct,
                    "mc_result": _json.loads(r.mc_result or "null"),
                }
                for r in rows
            ]
            s.close()
            return result
        except Exception as e:
            logger.warning(f"load_positions SQLite failed: {e}")
            return []
    try:
        import psycopg

        conn = psycopg.connect(neon_url)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, stock_id, stock_name, date_entered, entry_price,
                   target_price, stop_loss_price, target_pct, stop_loss_pct,
                   position_pct, rec_level, rec_score, confidence, ai_price_rationale,
                   status, exit_date, exit_price, exit_reason, pnl_pct, mc_result
            FROM position_monitor
            WHERE status = %s
            ORDER BY date_entered DESC
        """,
            (status,),
        )
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        cur.close()
        conn.close()
        result = []
        for row in rows:
            r = dict(zip(cols, row))
            r["name"] = r.pop("stock_name") or r["stock_id"]
            r["rationale"] = r.pop("ai_price_rationale") or ""
            r["mc_result"] = _json.loads(r["mc_result"]) if r.get("mc_result") else None
            r["date_entered"] = (
                str(r["date_entered"]) if r.get("date_entered") else None
            )
            r["exit_date"] = str(r["exit_date"]) if r.get("exit_date") else None
            result.append(r)
        return result
    except Exception as e:
        logger.warning(f"load_positions failed: {e}")
        return []


def _load_actual_enriched(include_closed: bool = False) -> list:
    """
    載入 ACTUAL 持倉並加入最新股價、損益、MA、持有TD等資訊。
    不使用 @st.cache_data（使用者剛記錄成交時需立即看到更新）。
    """
    try:
        from src.database import ActualPosition, get_session
        from src.services.actual_position_service import enrich_positions_full
        from src.services.trade_service import get_active_positions

        s = get_session()
        if include_closed:
            from sqlalchemy import select

            positions = (
                s.execute(
                    select(ActualPosition).order_by(ActualPosition.open_date.desc())
                )
                .scalars()
                .all()
            )
        else:
            positions = get_active_positions(s)
        enriched = enrich_positions_full(s, positions)
        s.close()
        return enriched
    except Exception as e:
        logger.warning(f"_load_actual_enriched failed: {e}")
        return []


def _pnl_color(v) -> str:
    if v is None:
        return "#888"
    return "#e53935" if v < 0 else "#43a047" if v > 0 else "#888"


def _pnl_str(v, pct=None) -> str:
    if v is None:
        return "—"
    s = f"{v:+,.0f}"
    if pct is not None:
        s += f"（{pct:+.1f}%）"
    return s


# ── P2: Position status computation ──────────────────────────────────────────


def _compute_position_status(e: dict, ta: dict) -> dict:
    """
    Maps existing computed status_code + TA to 6 user-visible states.
    Does NOT add new trading rules — only presents existing computed status.

    States:
      趨勢維持  — ACTIVE, MA20≥MA60, cp≥mwac
      持有觀察  — ACTIVE, MA20≥MA60, cp<mwac
      減碼評估  — TREND_WEAK (MA20<MA60); note: research observation, not official exit rule
      停利條件觸發 — AT_T1 or AT_T2
      停損條件觸發 — STOP_TRIGGERED
      資料不足  — DATA_INSUFFICIENT or stale price
    """
    sc = e.get("status_code", "ACTIVE")
    cp = e.get("current_price")
    mwac = e.get("avg_cost")
    stop = e.get("effective_stop")
    t1 = e.get("effective_t1")
    t2 = e.get("effective_t2")
    ma20 = e.get("ma20")
    ma60 = e.get("ma60")

    def _d(price):
        if price and cp:
            return f"（距現價 {(price - cp) / cp * 100:+.1f}%）"
        return ""

    if sc == "DATA_INSUFFICIENT" or cp is None or e.get("price_stale") is True:
        return {
            "label": "資料不足",
            "code": "DATA_INSUFFICIENT",
            "color": "#888",
            "bg": "#f5f5f5",
            "icon": "⚪",
            "summary": "股價資料不足或超過 5 天未更新，損益及條件判斷暫無法評估。",
            "favorable": [],
            "risk": ["股價資料不足，無法評估持股狀況"],
            "next_watch": ["等待股價資料更新後重新評估"],
            "exit_trigger": "依原始交易計畫執行；資料恢復後重新確認條件",
        }

    if sc == "STOP_TRIGGERED" or (stop and cp <= stop):
        dist = f"{(cp - stop) / stop * 100:+.1f}%" if stop else ""
        return {
            "label": "停損條件觸發",
            "code": "STOP_TRIGGERED",
            "color": "#c62828",
            "bg": "#ffebee",
            "icon": "🔴",
            "summary": (
                f"現價 {cp:.2f} 已觸及或跌破停損 {stop:.2f}（{dist}）。"
                "停損條件達到，需您自行決定是否依原始計畫出場。"
                if stop
                else f"現價 {cp:.2f} 觸及停損條件。"
            ),
            "favorable": [],
            "risk": [
                f"現價低於原始停損價 {stop:.2f}" if stop else "停損條件觸發",
                "繼續持有承受超過原始風險敞口",
            ],
            "next_watch": [
                f"停損 {stop:.2f}（原始計畫出場點）",
                (
                    f"均成本 {mwac:.2f}（回本需 {(mwac - cp) / cp * 100:+.1f}%）"
                    if mwac
                    else ""
                ),
            ],
            "exit_trigger": f"已觸發：現價 {cp:.2f} ≤ 停損 {stop:.2f}",
        }

    if sc == "AT_T2" or (t2 and cp >= t2):
        return {
            "label": "停利條件觸發",
            "code": "AT_T2",
            "color": "#1b5e20",
            "bg": "#e8f5e9",
            "icon": "🏆",
            "summary": (
                f"第二停利 T2 {t2:.2f} 已達到（現價 {cp:.2f}）。"
                "依原始交易計畫可考慮全部出場。"
                if t2
                else "第二停利條件已達到。"
            ),
            "favorable": [
                f"T2 {t2:.2f} 達到{_d(t2)}" if t2 else "停利目標達到",
                f"持倉獲利 {(cp - mwac) / mwac * 100:+.1f}%（vs MWAC）" if mwac else "",
            ],
            "risk": ["達到目標後可能反轉，需確認是否出場"],
            "next_watch": [f"T2 {t2:.2f} 是原始最終目標"],
            "exit_trigger": f"已觸發：現價 {cp:.2f} ≥ T2 {t2:.2f}",
        }

    if sc == "AT_T1" or (t1 and cp >= t1):
        # C3: distinguish T1 sub-states using existing status field (display-only).
        # "partially_closed" = DB records confirm partial exit already executed.
        # "open" = price hit T1 but no exit records yet.
        # "T1 fully completed" cannot be asserted without explicit plan evidence — not shown.
        _has_partial = e.get("status") == "partially_closed"
        # C3 label: "partially_closed" only means DB exit records exist, NOT that those
        # exits correspond to T1. Cannot assert T1 completion without plan attribution.
        _t1_label = (
            "T1 價格已觸及；有部分出場紀錄（未確認是否為 T1 出場）"
            if _has_partial
            else "T1 價格已觸及；尚無部分出場紀錄"
        )
        _t1_summary = (
            (
                f"第一停利 T1 {t1:.2f} 已達到（現價 {cp:.2f}）。"
                + (
                    "資料庫有部分出場紀錄，但無法確認是否為 T1 出場；剩餘持倉依原始計畫目標 T2。"
                    if _has_partial
                    else "尚無部分出場紀錄。依原始計畫可考慮部分出場，剩餘持倉目標 T2。"
                )
            )
            if t1
            else (
                "第一停利條件已達到。有部分出場紀錄（未確認是否為 T1 出場）。"
                if _has_partial
                else "第一停利條件已達到。尚無部分出場紀錄。"
            )
        )
        return {
            "label": _t1_label,
            "code": "AT_T1",
            "color": "#2e7d32",
            "bg": "#e8f5e9",
            "icon": "🎯",
            "summary": _t1_summary,
            "favorable": [
                f"T1 {t1:.2f} 達到{_d(t1)}" if t1 else "第一停利目標達到",
                f"持倉獲利 {(cp - mwac) / mwac * 100:+.1f}%（vs MWAC）" if mwac else "",
            ],
            "risk": [
                f"T2 {t2:.2f} 仍需再漲 {(t2 - cp) / cp * 100:+.1f}%" if t2 else "",
                "部分出場後剩餘持倉仍面臨停損風險",
            ],
            "next_watch": [
                f"T2 {t2:.2f}（下一目標）" if t2 else "",
                f"停損 {stop:.2f}（剩餘持倉保護）" if stop else "",
            ],
            "exit_trigger": f"T1已觸發；T2目標 {t2:.2f}" if t2 else "T1已觸發",
        }

    if sc == "TREND_WEAK" or (ma20 and ma60 and ma20 < ma60):
        pct_from_cost = (cp - mwac) / mwac * 100 if mwac else None
        return {
            "label": "減碼評估",
            "code": "TREND_WEAK",
            "color": "#e65100",
            "bg": "#fff3e0",
            "icon": "📉",
            "summary": (
                f"MA20（{ma20:.1f}）< MA60（{ma60:.1f}）：技術面顯示短期動能弱於中期均線。"
                "此為技術觀察，不等同正式 SELL 訊號，不得視為經驗證的減碼策略。"
            ),
            "favorable": [
                (
                    f"停損 {stop:.2f} 仍有 {(cp - stop) / stop * 100:+.1f}% 距離"
                    if stop
                    else ""
                ),
                f"現價 {cp:.2f} 高於均成本" if mwac and cp >= mwac else "",
            ],
            "risk": [
                (
                    f"MA20 {ma20:.1f} 跌破 MA60 {ma60:.1f}（空頭排列）"
                    if ma20 and ma60
                    else ""
                ),
                (
                    f"現價低於均成本 {(cp - mwac) / mwac * 100:+.1f}%"
                    if mwac and cp < mwac
                    else ""
                ),
            ],
            "next_watch": [
                f"觀察 MA20 是否重新站回 MA60（{ma60:.1f}）" if ma60 else "",
                f"停損 {stop:.2f}（保護線）" if stop else "",
            ],
            "exit_trigger": (
                f"停損條件：現價跌至 {stop:.2f}" if stop else "依原始計畫停損"
            ),
        }

    # ACTIVE: T1/T2 not hit, stop not hit, MA20≥MA60
    pct_from_cost = (cp - mwac) / mwac * 100 if mwac else None
    dist_to_t1 = f"，距 T1 {(t1 - cp) / cp * 100:+.1f}%" if t1 else ""
    dist_to_stop = f"，距停損 {(cp - stop) / stop * 100:+.1f}%" if stop else ""

    if mwac and cp >= mwac:
        return {
            "label": "趨勢維持",
            "code": "TREND_OK",
            "color": "#1565c0",
            "bg": "#e3f2fd",
            "icon": "🟢",
            "summary": (
                f"現價 {cp:.2f} 高於均成本 {mwac:.2f}（+{pct_from_cost:.1f}%）"
                f"{dist_to_t1}{dist_to_stop}。"
                "MA 多頭排列，趨勢結構維持。"
            ),
            "favorable": [
                (
                    f"現價高於均成本 {pct_from_cost:+.1f}%"
                    if pct_from_cost is not None
                    else ""
                ),
                (
                    f"MA20 {ma20:.1f} ≥ MA60 {ma60:.1f}（多頭排列）"
                    if ma20 and ma60
                    else ""
                ),
                f"停損緩衝 {(cp - stop) / stop * 100:.1f}%" if stop else "",
            ],
            "risk": [
                f"距 T1 仍需再漲 {(t1 - cp) / cp * 100:.1f}%" if t1 else "",
            ],
            "next_watch": [
                f"T1 {t1:.2f}{_d(t1)}" if t1 else "",
                f"停損 {stop:.2f}{_d(stop)}" if stop else "",
            ],
            "exit_trigger": (
                f"停損條件：現價跌至 {stop:.2f}" if stop else "依原始計畫停損"
            ),
        }

    return {
        "label": "持有觀察",
        "code": "HOLD_OBSERVE",
        "color": "#6a1b9a",
        "bg": "#f3e5f5",
        "icon": "🔵",
        "summary": (
            f"現價 {cp:.2f} 低於均成本 {mwac:.2f}（{pct_from_cost:+.1f}%）"
            f"{dist_to_stop}。"
            "持有計畫內，停損條件尚未觸發。今日未推薦不等於應賣出。"
        ),
        "favorable": [
            (
                f"停損緩衝 {(cp - stop) / stop * 100:.1f}%（現價仍高於停損）"
                if stop
                else ""
            ),
            (
                f"MA20 {ma20:.1f} ≥ MA60 {ma60:.1f}（多頭排列）"
                if ma20 and ma60 and ma20 >= ma60
                else ""
            ),
        ],
        "risk": [
            (
                f"現價低於均成本 {pct_from_cost:+.1f}%"
                if pct_from_cost is not None
                else ""
            ),
        ],
        "next_watch": [
            f"均成本 {mwac:.2f}（回本線）" if mwac else "",
            f"T1 {t1:.2f}{_d(t1)}" if t1 else "",
            f"停損 {stop:.2f}{_d(stop)}" if stop else "",
        ],
        "exit_trigger": f"停損條件：現價跌至 {stop:.2f}" if stop else "依原始計畫停損",
    }


# ── P3-A Technical Analysis helpers ──────────────────────────────────────────


def _compute_technical_analysis(sid: str) -> dict:
    """Compute TA metrics from price data. Read-only; no DB writes."""

    def _sf(x):
        """Safe float: handles numpy scalars, pd.NA, NaN, None, sentinel values."""
        if x is None:
            return None
        try:
            f = float(x)
            import math

            return None if math.isnan(f) else f
        except Exception:
            return None

    try:
        from dashboard.loaders import load_price_chart_data

        df_full = load_price_chart_data(sid, days=150)
        if df_full.empty or len(df_full) < 10:
            return {"available": False, "df_full": df_full}

        for n in [5, 10, 20, 60]:
            df_full[f"ma{n}"] = df_full["close"].rolling(n).mean()

        close = _sf(df_full["close"].iloc[-1])
        if close is None:
            return {"available": False, "df_full": df_full}

        ma20 = _sf(df_full["ma20"].iloc[-1])
        ma60 = _sf(df_full["ma60"].iloc[-1])

        ma20_gap = round((close - ma20) / ma20 * 100, 2) if ma20 else None
        ma60_gap = round((close - ma60) / ma60 * 100, 2) if ma60 else None

        ma20_slope = None
        if len(df_full) >= 6:
            prev = _sf(df_full["ma20"].iloc[-6])
            if prev is not None and ma20 is not None:
                if ma20 > prev * 1.0005:
                    ma20_slope = "上揚"
                elif ma20 < prev * 0.9995:
                    ma20_slope = "下降"
                else:
                    ma20_slope = "持平"

        ma_alignment = None
        if ma20 and ma60:
            ma_alignment = "多頭排列" if ma20 > ma60 else "空頭排列"

        vol = _sf(df_full["volume"].iloc[-1]) or 0.0
        avg_vol = _sf(df_full["volume"].rolling(20).mean().iloc[-1])
        vol_ratio = round(vol / avg_vol, 2) if avg_vol and avg_vol > 0 else None

        recent = df_full.iloc[-21:-1] if len(df_full) > 20 else df_full.iloc[:-1]
        support = _sf(recent["low"].min()) if len(recent) > 0 else None
        if support is not None:
            support = round(support, 2)
        resistance = _sf(recent["high"].max()) if len(recent) > 0 else None
        if resistance is not None:
            resistance = round(resistance, 2)

        rs_vs_0050 = None
        try:
            df_0050 = load_price_chart_data("0050", days=30)
            if not df_0050.empty and len(df_0050) >= 21 and len(df_full) >= 21:
                prev_close = _sf(df_full["close"].iloc[-21])
                e0050_now = _sf(df_0050["close"].iloc[-1])
                e0050_prev = _sf(df_0050["close"].iloc[-21])
                if prev_close and e0050_now and e0050_prev:
                    stock_ret = (close / prev_close - 1) * 100
                    etf_ret = (e0050_now / e0050_prev - 1) * 100
                    rs_vs_0050 = round(stock_ret - etf_ret, 2)
        except Exception:
            pass

        return {
            "available": True,
            "df_full": df_full,
            "close": close,
            "ma20": ma20,
            "ma60": ma60,
            "ma20_gap": ma20_gap,
            "ma60_gap": ma60_gap,
            "ma20_slope": ma20_slope,
            "ma_alignment": ma_alignment,
            "vol_ratio": vol_ratio,
            "support": support,
            "resistance": resistance,
            "rs_vs_0050": rs_vs_0050,
        }
    except Exception as exc:
        logger.warning("_compute_technical_analysis %s failed: %s", sid, exc)
        return {"available": False, "error": str(exc), "df_full": None}


def _build_position_kline_chart(
    sid: str,
    e: dict,
    df_full,
    window_td: int,
    executions: list,
):
    """
    Build Plotly K-line chart for a held position.
    Taiwan convention: red=rising, green=falling.
    Trade execution markers at real historical prices only — no fabricated K-lines.
    Returns go.Figure or None on failure.
    """
    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots

        if df_full is None or df_full.empty:
            return None

        df = df_full.iloc[-window_td:].reset_index(drop=True)
        if df.empty:
            return None

        fig = make_subplots(
            rows=2,
            cols=1,
            shared_xaxes=True,
            row_heights=[0.72, 0.28],
            vertical_spacing=0.02,
        )

        fig.add_trace(
            go.Candlestick(
                x=df["date"],
                open=df["open"],
                high=df["high"],
                low=df["low"],
                close=df["close"],
                name="K線",
                increasing_line_color="#c62828",
                increasing_fillcolor="#c62828",
                decreasing_line_color="#2e7d32",
                decreasing_fillcolor="#2e7d32",
                line_width=1,
                showlegend=False,
            ),
            row=1,
            col=1,
        )

        _MA_COLORS = {5: "#1565c0", 10: "#7b1fa2", 20: "#e65100", 60: "#00695c"}
        _MA_WIDTHS = {5: 1.0, 10: 1.0, 20: 1.5, 60: 1.5}
        _last_date = str(df["date"].iloc[-1])
        for n, color in _MA_COLORS.items():
            col_key = f"ma{n}"
            if col_key not in df.columns:
                continue
            valid_idx = df[col_key].dropna().index
            if len(valid_idx) > 0:
                ma_last_val = df[col_key].iloc[valid_idx[-1]]
                fig.add_trace(
                    go.Scatter(
                        x=df["date"].iloc[valid_idx],
                        y=df[col_key].iloc[valid_idx],
                        name=f"MA{n} {ma_last_val:.1f}",
                        mode="lines",
                        line=dict(color=color, width=_MA_WIDTHS[n]),
                        showlegend=True,
                    ),
                    row=1,
                    col=1,
                )
                # Right-edge value annotation
                fig.add_annotation(
                    x=_last_date,
                    y=float(ma_last_val),
                    text=f"{ma_last_val:.1f}",
                    xanchor="left",
                    showarrow=False,
                    font=dict(size=8, color=color),
                    xshift=4,
                    row=1,
                    col=1,
                )

        vol_colors = [
            "#c62828" if c >= o else "#2e7d32"
            for c, o in zip(df["close"].tolist(), df["open"].tolist())
        ]
        fig.add_trace(
            go.Bar(
                x=df["date"],
                y=df["volume"],
                name="成交量",
                marker_color=vol_colors,
                opacity=0.6,
                showlegend=False,
            ),
            row=2,
            col=1,
        )

        avg_cost = e.get("avg_cost")
        _eff_stop = e.get("effective_stop")
        _eff_t1 = e.get("effective_t1")
        _eff_t2 = e.get("effective_t2")

        _snap = None
        if e.get("original_plan_snapshot"):
            try:
                _snap = _json.loads(e["original_plan_snapshot"])
            except Exception:
                pass
        entry_low = _snap.get("entry_low") if _snap else None
        entry_high = _snap.get("entry_high") if _snap else None

        _level_defs = [
            (_eff_stop, "停損", "#c62828", "dash"),
            (entry_low, "進場下限", "#f57f17", "dot"),
            (entry_high, "進場上限", "#f57f17", "dot"),
            (_eff_t1, "T1", "#2e7d32", "dash"),
            (_eff_t2, "T2", "#66bb6a", "dashdot"),
            (avg_cost, "均成本", "#1565c0", "dashdot"),
        ]
        for val, lbl, col, dash in _level_defs:
            if val is not None:
                fig.add_hline(
                    y=val,
                    row=1,
                    col=1,
                    line_color=col,
                    line_dash=dash,
                    line_width=1,
                    annotation_text=f"{lbl} {val:.2f}",
                    annotation_font_size=9,
                    annotation_font_color=col,
                    annotation_position="right",
                )

        if entry_low is not None and entry_high is not None:
            fig.add_hrect(
                y0=entry_low,
                y1=entry_high,
                fillcolor="rgba(249,168,37,0.08)",
                line_width=0,
                row=1,
                col=1,
            )

        if executions:
            df_dates = set(df["date"].tolist())
            buy_xs, buy_ys, buy_texts = [], [], []
            sell_xs, sell_ys, sell_texts = [], [], []
            for ex in executions:
                if ex.is_cancelled:
                    continue
                ex_date_str = str(ex.execution_date)
                if ex_date_str not in df_dates:
                    continue
                px = float(ex.execution_price)
                txt = f"{ex.side} {ex.shares:,}@{px:.1f}"
                if ex.side == "BUY":
                    buy_xs.append(ex_date_str)
                    buy_ys.append(px)
                    buy_texts.append(txt)
                else:
                    sell_xs.append(ex_date_str)
                    sell_ys.append(px)
                    sell_texts.append(txt)

            if buy_xs:
                fig.add_trace(
                    go.Scatter(
                        x=buy_xs,
                        y=buy_ys,
                        mode="markers+text",
                        name="買入",
                        marker=dict(
                            symbol="triangle-up",
                            size=12,
                            color="#1565c0",
                            line=dict(color="white", width=1),
                        ),
                        text=buy_texts,
                        textposition="top center",
                        textfont=dict(size=8, color="#1565c0"),
                        showlegend=True,
                    ),
                    row=1,
                    col=1,
                )
            if sell_xs:
                fig.add_trace(
                    go.Scatter(
                        x=sell_xs,
                        y=sell_ys,
                        mode="markers+text",
                        name="賣出",
                        marker=dict(
                            symbol="triangle-down",
                            size=12,
                            color="#e53935",
                            line=dict(color="white", width=1),
                        ),
                        text=sell_texts,
                        textposition="bottom center",
                        textfont=dict(size=8, color="#e53935"),
                        showlegend=True,
                    ),
                    row=1,
                    col=1,
                )

        fig.update_layout(
            height=460,
            margin=dict(l=0, r=10, t=10, b=0),
            legend=dict(orientation="h", y=-0.08, font=dict(size=10)),
            plot_bgcolor="white",
            paper_bgcolor="white",
            xaxis_rangeslider_visible=False,
            hovermode="x unified",
            xaxis=dict(showgrid=False),
            yaxis=dict(gridcolor="#f0f0f0", gridwidth=0.5),
            xaxis2=dict(showgrid=False),
            yaxis2=dict(gridcolor="#f0f0f0"),
        )

        return fig
    except Exception as exc:
        logger.warning("_build_position_kline_chart %s failed: %s", sid, exc)
        return None


def _render_p3a_tech_text(ta: dict) -> None:
    """A2: Technical analysis text. No win-probability claims."""
    if not ta.get("available"):
        return

    close = ta.get("close")
    ma20 = ta.get("ma20")
    ma60 = ta.get("ma60")
    ma20_gap = ta.get("ma20_gap")
    ma60_gap = ta.get("ma60_gap")
    ma20_slope = ta.get("ma20_slope")
    ma_alignment = ta.get("ma_alignment")
    vol_ratio = ta.get("vol_ratio")
    support = ta.get("support")
    resistance = ta.get("resistance")
    rs_vs_0050 = ta.get("rs_vs_0050")

    parts = []

    if ma20 and ma20_gap is not None:
        _pos = "上方" if ma20_gap > 0 else "下方"
        if abs(ma20_gap) < 2:
            _pos = "接近"
        parts.append(
            f"**MA20（{ma20:.1f}）**：現價在 MA20 {_pos}，乖離率 {ma20_gap:+.1f}%"
        )
    if ma60 and ma60_gap is not None:
        _pos = "上方" if ma60_gap > 0 else "下方"
        if abs(ma60_gap) < 3:
            _pos = "接近"
        parts.append(
            f"**MA60（{ma60:.1f}）**：現價在 MA60 {_pos}，乖離率 {ma60_gap:+.1f}%"
        )
    if ma20_slope:
        parts.append(f"**MA20 方向**：近 5 TD {ma20_slope}")
    if ma_alignment:
        parts.append(f"**均線排列**：{ma_alignment}")

    if vol_ratio is not None:
        if vol_ratio >= 1.5:
            vol_desc = f"明顯放量（{vol_ratio:.1f}× 20D均量）"
        elif vol_ratio >= 1.1:
            vol_desc = f"量能略增（{vol_ratio:.1f}× 20D均量）"
        elif vol_ratio <= 0.6:
            vol_desc = f"明顯縮量（{vol_ratio:.1f}× 20D均量）"
        elif vol_ratio <= 0.9:
            vol_desc = f"量能略減（{vol_ratio:.1f}× 20D均量）"
        else:
            vol_desc = f"量能正常（{vol_ratio:.1f}× 20D均量）"
        parts.append(f"**成交量**：{vol_desc}")

    if support and resistance and close:
        _sr_note = ""
        if abs(close - support) / close < 0.03:
            _sr_note = "（現價接近支撐）"
        elif abs(close - resistance) / close < 0.03:
            _sr_note = "（現價接近壓力）"
        parts.append(
            f"**近 20TD 支撐 / 壓力**：{support:.2f} / {resistance:.2f}{_sr_note}"
        )

    if rs_vs_0050 is not None:
        _rs_desc = (
            "較強"
            if rs_vs_0050 > 2
            else "略強" if rs_vs_0050 > 0 else "略弱" if rs_vs_0050 > -2 else "較弱"
        )
        parts.append(f"**相對強弱 vs 0050（20D）**：{rs_vs_0050:+.1f}%（{_rs_desc}）")

    if parts:
        for p in parts:
            st.markdown(p)

    st.caption("⚠️ 以上為技術面描述，不代表買賣建議，不涉及勝率或未來走勢預測。")


def _render_p3a_kline_chart(e: dict, sid: str, ta: dict) -> None:
    """P3-A: Interactive K-line chart + technical analysis text.

    台股 convention: red=up, green=down.
    Trade markers at actual historical execution prices only — no fabricated K-lines.
    """
    if not ta.get("available"):
        st.caption(f"K 線資料不可用（{ta.get('error', '無 DailyPrice 資料')}）。")
        return

    df_full = ta["df_full"]
    max_td = len(df_full)

    _window_opts = [w for w in [20, 60, 120] if w <= max_td]
    if not _window_opts:
        st.caption("資料筆數不足（< 20 TD），無法顯示 K 線圖。")
        return

    _window_labels = [f"{w} TD" for w in _window_opts]
    _default_idx = min(1, len(_window_opts) - 1)  # default 60 TD if available
    _window_key = f"p3a_window_{e['id']}"
    _window_sel = st.radio(
        "顯示區間",
        _window_labels,
        index=_default_idx,
        horizontal=True,
        key=_window_key,
    )
    window_td = int(_window_sel.split()[0])

    executions = []
    try:
        import src.services.trade_service as _svc_ta
        from src.database import get_session as _get_sess_ta

        _s = _get_sess_ta()
        executions = _svc_ta.get_executions(_s, e["id"], include_cancelled=True)
        _s.close()
    except Exception:
        pass

    fig = _build_position_kline_chart(sid, e, df_full, window_td, executions)
    if fig is None:
        st.caption("K 線圖建立失敗。")
        return

    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    _render_p3a_tech_text(ta)


# ── P1: Position decision center rendering ───────────────────────────────────


def _render_position_verdict(e: dict, si: dict) -> None:
    """P1-1: Status badge + white-text judgment summary. Always visible."""
    icon = si.get("icon", "⚪")
    label = si.get("label", "—")
    color = si.get("color", "#888")
    bg = si.get("bg", "#f5f5f5")
    summary = si.get("summary", "")
    cp = e.get("current_price")
    mwac = e.get("avg_cost")
    price_date = e.get("price_date", "")
    price_stale = e.get("price_stale") is True

    badge_html = (
        f'<span style="background:{bg};color:{color};border-radius:16px;'
        f'padding:4px 12px;font-size:0.85rem;font-weight:700;display:inline-block">'
        f"{icon} {label}</span>"
    )
    st.html(
        f'<div style="margin-bottom:4px">{badge_html}</div>'
        f'<div style="font-size:0.9rem;color:#333;line-height:1.5;margin-bottom:8px">'
        f"{summary}</div>"
    )

    # Key metrics inline (more prominent than pure text)
    _c1, _c2, _c3, _c4 = st.columns(4)
    pricetag = f"{cp:.2f}{'⚠️' if price_stale else ''}" if cp else "—"
    _c1.metric("持股數量", f"{e.get('remaining_shares', 0):,} 股")
    _c2.metric(
        "平均成本（MWAC）",
        f"{mwac:.2f}" if mwac else "—",
        help="移動加權平均成本，含手續費",
    )
    _c3.metric(
        "最新股價",
        pricetag,
        help=f"資料日期：{price_date}" if price_date else "無日期",
    )
    _c4.metric(
        "未實現損益",
        (
            _pnl_str(e.get("unrealized_pnl"), e.get("unrealized_pct"))
            if e.get("unrealized_pnl") is not None
            else "—"
        ),
    )


def _render_position_factors(si: dict) -> None:
    """P1-2: Favorable factors / Risk factors / Next observation — always visible."""
    favorable = [f for f in si.get("favorable", []) if f]
    risk = [r for r in si.get("risk", []) if r]
    next_watch = [n for n in si.get("next_watch", []) if n]
    exit_trigger = si.get("exit_trigger", "")

    _fa_col, _ri_col, _nw_col = st.columns(3)
    with _fa_col:
        st.markdown(
            '<div style="font-size:0.78rem;font-weight:700;color:#2e7d32;margin-bottom:4px">'
            "✅ 有利因素</div>",
            unsafe_allow_html=True,
        )
        if favorable:
            for f in favorable:
                st.markdown(
                    f'<div style="font-size:0.82rem">• {f}</div>',
                    unsafe_allow_html=True,
                )
        else:
            st.caption("無明顯有利因素")
    with _ri_col:
        st.markdown(
            '<div style="font-size:0.78rem;font-weight:700;color:#c62828;margin-bottom:4px">'
            "⚠️ 風險因素</div>",
            unsafe_allow_html=True,
        )
        if risk:
            for r in risk:
                st.markdown(
                    f'<div style="font-size:0.82rem">• {r}</div>',
                    unsafe_allow_html=True,
                )
        else:
            st.caption("無明顯風險因素")
    with _nw_col:
        st.markdown(
            '<div style="font-size:0.78rem;font-weight:700;color:#1565c0;margin-bottom:4px">'
            "🔭 下一步觀察</div>",
            unsafe_allow_html=True,
        )
        if next_watch:
            for n in next_watch:
                st.markdown(
                    f'<div style="font-size:0.82rem">• {n}</div>',
                    unsafe_allow_html=True,
                )
        else:
            st.caption("無具體觀察條件")
    if exit_trigger:
        st.caption(f"退場觸發條件：{exit_trigger}")


def _render_position_health_visual(e: dict) -> None:
    """P1-3: Position health — distances to key levels as labelled progress-style display."""
    cp = e.get("current_price")
    mwac = e.get("avg_cost")
    stop = e.get("effective_stop")
    t1 = e.get("effective_t1")
    t2 = e.get("effective_t2")
    holding_td = e.get("holding_td")
    realized = e.get("realized_pnl", 0)

    if not cp:
        return

    rows = []
    if stop:
        pct = (cp - stop) / stop * 100
        status = "🟢" if pct > 10 else "🟡" if pct > 3 else "🔴"
        rows.append(("停損緩衝", stop, pct, status, "距停損"))
    if mwac:
        pct = (cp - mwac) / mwac * 100
        status = "🟢" if pct > 0 else "🔴"
        rows.append(("回本距離", mwac, pct, status, "vs 均成本"))
    if t1:
        pct = (t1 - cp) / cp * 100
        status = "🏆" if pct <= 0 else "🟡" if pct < 5 else "🔵"
        rows.append(("第一停利", t1, pct, status, "距 T1"))
    if t2:
        pct = (t2 - cp) / cp * 100
        status = "🏆" if pct <= 0 else "🔵"
        rows.append(("第二停利", t2, pct, status, "距 T2"))

    if not rows:
        return

    n_cols = min(len(rows) + 1, 5)
    cols = st.columns(n_cols)
    for i, (name, price, pct, icon, label) in enumerate(rows):
        with cols[i]:
            delta_str = f"{pct:+.1f}%" if pct is not None else "—"
            st.markdown(
                f'<div style="font-size:0.72rem;color:#666;margin-bottom:2px">{name}</div>'
                f'<div style="font-size:0.95rem;font-weight:700">{icon} {price:.2f}</div>'
                f'<div style="font-size:0.78rem;color:#555">{label} {delta_str}</div>',
                unsafe_allow_html=True,
            )
    with cols[len(rows)]:
        td_str = f"{holding_td} TD" if holding_td is not None else "—"
        st.markdown(
            f'<div style="font-size:0.72rem;color:#666;margin-bottom:2px">持有時間</div>'
            f'<div style="font-size:0.95rem;font-weight:700">📅 {td_str}</div>'
            f'<div style="font-size:0.78rem;color:#555">已實現 {realized:+,.0f}</div>',
            unsafe_allow_html=True,
        )


def _position_price_chart_html_v2(e: dict, ta: dict) -> "str | None":
    """
    P3: MWAC-centric price position chart for position management.
    Shows all key levels with distances from CURRENT PRICE (not cost).
    MA20 included when available from enriched data.
    Uses precise 2-decimal values to avoid collapsing nearby levels.
    """
    cp = e.get("current_price")
    mwac = e.get("avg_cost")
    stop = e.get("effective_stop")
    t1 = e.get("effective_t1")
    t2 = e.get("effective_t2")
    ma20 = e.get("ma20") or (ta.get("ma20") if ta.get("available") else None)
    price_date = e.get("price_date", "")

    if not cp:
        return None

    # Collect all levels
    all_prices = {v for v in [cp, mwac, stop, t1, t2, ma20] if v is not None}
    if len(all_prices) < 2:
        return None

    lo = min(all_prices) * 0.96
    hi = max(all_prices) * 1.04
    span = hi - lo
    if span < 0.001:
        return None

    def pct_pos(price):
        return max(0.0, min(100.0, (price - lo) / span * 100))

    def dist(price):
        return f"{(price - cp) / cp * 100:+.1f}%"

    def marker(price, label, color, bold=False, is_current=False):
        left = pct_pos(price)
        weight = "font-weight:700;" if bold else ""
        size = "font-size:0.78rem;" if not is_current else "font-size:0.84rem;"
        pin = "▼" if is_current else "▲"
        d_label = "" if is_current else f" {dist(price)}"
        return (
            f'<div style="position:absolute;left:{left:.1f}%;transform:translateX(-50%);'
            f'bottom:0;text-align:center;{weight}{size}color:{color}">'
            f"{pin}<br>{label}<br><span style='font-size:0.72rem'>{price:.2f}{d_label}</span>"
            f"</div>"
        )

    markers_html = ""
    if stop:
        markers_html += marker(stop, "停損", "#c62828")
    if ma20:
        markers_html += marker(ma20, "MA20", "#e65100")
    if mwac:
        markers_html += marker(mwac, "均成本", "#1565c0", bold=True)
    markers_html += marker(cp, "現價", "#333", bold=True, is_current=True)
    if t1:
        markers_html += marker(t1, "T1", "#2e7d32")
    if t2:
        markers_html += marker(t2, "T2", "#66bb6a")

    # Build gradient background bar
    bg = "linear-gradient(to right, #ffebee 0%, #fff3e0 30%, #f1f8e9 70%, #e8f5e9 100%)"
    date_note = f"資料日期：{price_date}" if price_date else ""

    return f"""
<div style="position:relative;margin:16px 4px 60px 4px">
  <div style="height:12px;border-radius:6px;background:{bg};
              border:1px solid #ddd;position:relative">
    <!-- reference line for current price -->
    <div style="position:absolute;left:{pct_pos(cp):.1f}%;top:-2px;bottom:-2px;
                width:2px;background:#333;transform:translateX(-50%)"></div>
  </div>
  <div style="position:relative;height:60px;margin-top:2px">
    {markers_html}
  </div>
</div>
<div style="font-size:0.72rem;color:#888;text-align:right">{date_note}</div>
"""


# ── ACTUAL Section A ──────────────────────────────────────────────────────────


_ACTUAL_TOAST_KEY = "_actual_pending_toast"


def _render_actual_section() -> None:
    # Persistent one-shot notification: set before rerun, consumed here, never repeated.
    _pending_toast = st.session_state.pop(_ACTUAL_TOAST_KEY, None)
    if _pending_toast:
        st.success(_pending_toast)

    st.markdown(
        """
<div style="background:#e8f5e9;border-left:4px solid #43a047;
     border-radius:6px;padding:8px 14px;margin-bottom:12px;font-size:0.78rem;color:#2e7d32">
  💰 <strong>真實持倉 ACTUAL</strong> — 只顯示您親自確認的成交。
  損益以移動加權平均成本計算，與 PAPER 模擬完全隔離。
</div>""",
        unsafe_allow_html=True,
    )

    if st.button("🔄 重新整理持倉", key="refresh_actual"):
        st.rerun()

    enriched = _load_actual_enriched()

    if not enriched:
        st.info(
            "目前無真實持倉。\n\n"
            "請前往「📡 盤中」tab，在正式 BUY 卡片中點擊「📝 記錄實際買進」，"
            "或使用下方「手動新增持倉」按鈕。"
        )
        _render_manual_add_form()
        return

    # ── 彙總摘要 ──
    total_cost = sum(e["total_cost_basis"] for e in enriched)
    total_market_value = sum(
        (e["remaining_shares"] or 0) * e["current_price"]
        for e in enriched
        if e.get("current_price") and e.get("remaining_shares")
    )
    total_unrealized = sum(
        e["unrealized_pnl"] for e in enriched if e["unrealized_pnl"] is not None
    )
    total_realized = sum(e["realized_pnl"] for e in enriched)
    n_pos = len(enriched)
    n_stale = sum(1 for e in enriched if e["price_stale"] is True)
    _alert_codes = {
        "STOP_TRIGGERED",
        "AT_T1",
        "AT_T2",
        "TREND_WEAK",
        "DATA_INSUFFICIENT",
    }
    n_alert = sum(1 for e in enriched if e.get("status_code") in _alert_codes)
    total_ret_pct = (
        (total_market_value - total_cost) / total_cost * 100
        if total_cost > 0 and total_market_value > 0
        else None
    )

    _mv_str = f"NT$ {total_market_value:,.0f}" if total_market_value else "—"
    _ret_str = (
        f"{total_unrealized:+,.0f}（{total_ret_pct:+.1f}%）"
        if total_ret_pct is not None
        else f"{total_unrealized:+,.0f}"
    )

    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric("持倉支數", n_pos)
    c2.metric("總成本", f"NT$ {total_cost:,.0f}")
    c3.metric("總市值", _mv_str)
    c4.metric("未實現損益", _ret_str, help="依最新可取得股價；過期以 ⚠️ 標示")
    c5.metric("已實現損益", f"{total_realized:+,.0f}")
    c6.metric(
        "需注意",
        f"{n_alert} 支" if n_alert else "—",
        help="STOP/T1/T2/趨勢轉弱/資料不足",
    )

    if n_stale > 0:
        st.warning(f"⚠️ {n_stale} 支股票的股價資料超過 5 天，未實現損益僅供參考。")

    # Per-position snapshot freshness summary (shared logic with 盤中觀察 page).
    try:
        from dashboard.freshness import resolve_per_position_freshness as _rpf
        from src.database import get_session as _get_session

        _snap_sess = _get_session()
        try:
            _snap_sum = _rpf(enriched, today=date.today(), session=_snap_sess)
            _upd = _snap_sum["updated"]
            _tot = _snap_sum["total"]
            _exp = _snap_sum.get("expected_date")
            _cap = f"📸 快照：{_upd}/{_tot} 已更新"
            if _exp:
                _cap += f"（截至 {_exp}）"
        finally:
            _snap_sess.close()
        st.caption(_cap)
    except Exception:
        pass  # fail-soft; freshness is non-critical display

    st.divider()

    for e in enriched:
        sid = e["stock_id"]
        name = e["stock_name"]
        status_icon = {"open": "🟢", "partially_closed": "🟡", "closed": "⚪"}.get(
            e["status"], "⚪"
        )
        upnl = e["unrealized_pnl"]
        upct = e["unrealized_pct"]
        stale_tag = "⚠️" if e["price_stale"] is True else ""
        td_label = (
            f"{e.get('holding_td', '?')} TD" if e.get("holding_td") is not None else ""
        )
        price_str = (
            f"{e['current_price']:.1f}{stale_tag}" if e.get("current_price") else "—"
        )
        pnl_str_short = (
            f"{upnl:+,.0f}（{upct:+.1f}%）"
            if upnl is not None and upct is not None
            else ("—" if upnl is None else f"{upnl:+,.0f}")
        )
        _sl = e.get("status_label", "")
        _sl_part = f"  {_sl}" if _sl else ""
        _header = (
            f"{e.get('status_icon', status_icon)} {name}（{sid}）"
            f"  {td_label}  |  現 {price_str}  |  損益 {pnl_str_short}{_sl_part}"
        )
        with st.expander(_header, expanded=False, key=f"actual_pos_{e['id']}"):
            _render_actual_position_detail(e)

    st.divider()
    with st.expander("➕ 手動新增持倉（MANUAL）", expanded=False):
        _render_manual_add_form()


def _state_to_si(state) -> dict:
    """Convert PositionState dataclass to dict compatible with _render_position_verdict / _render_position_factors."""
    return {
        "code": state.code,
        "label": state.label,
        "icon": state.icon,
        "color": state.color,
        "bg": state.bg,
        "summary": state.summary,
        "favorable": state.favorable,
        "risk": state.risk,
        "next_watch": state.next_watch,
        "exit_trigger": state.exit_trigger,
    }


def _render_actual_position_detail(e: dict) -> None:
    """P3 持倉決策中心 v2：A判斷→B因素→C健康→D圖→E每日快照→F歷史→K線→籌碼→比較→試算→明細+計畫→操作"""
    import src.services.trade_service as svc
    from src.database import get_session
    from src.services.position_analysis_engine import compute_position_state
    from src.services.position_snapshot_service import (
        get_latest_snapshot,
        get_snapshots_for_position,
    )

    pos_id = e["id"]
    sid = e["stock_id"]
    name = e["stock_name"]
    today = date.today()

    # TA computed once; shared across all sections
    ta = _compute_technical_analysis(sid)

    # Load previous snapshot for delta (fail-soft: snapshot table may not exist yet)
    prev_snapshot = None
    try:
        _s = get_session()
        prev_snapshot = get_latest_snapshot(_s, pos_id)
        _s.close()
    except Exception as _exc:
        logger.debug("Could not load prev_snapshot for pos_id=%d: %s", pos_id, _exc)

    # P2: use engine for state (8-state machine, calendar-aware freshness)
    state = compute_position_state(
        e,
        ta=ta if ta.get("available") else None,
        today=today,
        prev_snapshot=prev_snapshot,
    )
    si = _state_to_si(state)

    # ── A. 今日判斷與摘要 ─────────────────────────────────────────────────────
    _render_position_verdict(e, si)

    # State-change badge (shown when state changed from previous snapshot)
    if state.state_changed and state.prev_code:
        st.caption(f"📌 狀態變化：{state.prev_code} → {state.code}")

    # ── B. 有利 / 風險 / 下一步觀察 ──────────────────────────────────────────
    _render_position_factors(si)

    st.divider()

    # ── C. 持股健康條件視覺化 ────────────────────────────────────────────────
    _render_position_health_visual(e)

    st.divider()

    # ── D. 持股價格位置圖（MWAC-centric）───────────────────────────────────
    _chart_v2 = _position_price_chart_html_v2(e, ta)
    if _chart_v2:
        st.html(_chart_v2)

    # ── MARKET_DATA_GUARD note: 今日未推薦 ≠ 應賣出 ─────────────────────────
    if not e.get("is_in_today_rec"):
        st.caption(
            "ℹ️ 今日未在推薦名單 — MARKET_DATA_GUARD 阻擋新推薦不影響既有持倉的停損停利條件。"
        )

    # ── E. 每日狀態快照（前一交易日）────────────────────────────────────────
    if prev_snapshot:
        with st.expander(
            f"📅 昨日快照（{prev_snapshot.get('snapshot_date', '—')}）· 狀態：{prev_snapshot.get('status_code', '—')}",
            expanded=False,
        ):
            _render_snapshot_summary(prev_snapshot)

    # Freshness caption: show today's snapshot status (shared resolver — C2).
    _snap_latest_date = None
    if prev_snapshot:
        _sd = prev_snapshot.get("snapshot_date")
        if _sd:
            _snap_latest_date = (
                _sd if isinstance(_sd, date) else date.fromisoformat(str(_sd)[:10])
            )
    try:
        from dashboard.freshness import resolve_snapshot_freshness as _rsf

        _fsession = None
        try:
            _fsession = get_session()
            _fstate, _fcaption = _rsf(
                latest_snapshot_date=_snap_latest_date,
                today=today,
                session=_fsession,
            )
        finally:
            if _fsession is not None:
                _fsession.close()
        st.caption(_fcaption)
    except Exception as _fr_err:  # fail-soft: never break the page on a freshness read
        logger.debug("freshness caption unavailable: %s", _fr_err)

    # ── F. 歷史狀態趨勢（最近 30 筆）────────────────────────────────────────
    _snapshots: list = []
    try:
        _s2 = get_session()
        _snapshots = get_snapshots_for_position(_s2, pos_id, limit=30)
        _s2.close()
    except Exception as _exc2:
        logger.debug("Could not load snapshot history for pos_id=%d: %s", pos_id, _exc2)

    if len(_snapshots) >= 2:
        with st.expander(f"📈 狀態歷史（{len(_snapshots)} 筆快照）", expanded=False):
            _render_snapshot_history(_snapshots)

    # ── Freshness dates ──────────────────────────────────────────────────────
    _chip_date = e.get("chip_latest_date")
    _chip_label = f"籌碼 {_chip_date}" if _chip_date else "籌碼 無資料"

    # ── K線及技術分析 ────────────────────────────────────────────────────────
    with st.expander("📈 K 線圖與技術分析（20/60/120 TD）", expanded=False):
        _render_p3a_kline_chart(e, sid, ta)

    # ── 籌碼與基本面 ────────────────────────────────────────────────────────
    with st.expander(f"📊 籌碼與基本面（{_chip_label}）", expanded=False):
        _render_p3b_chip_fundamental(sid)

    # ── 買進時 vs 現在 ──────────────────────────────────────────────────────
    with st.expander("🔄 買進時 vs 現在比較", expanded=False):
        _render_p3c_then_vs_now(e, sid)

    # ── 成交明細 + 原始 AI 交易計畫 ─────────────────────────────────────────
    with st.expander("🧾 成交明細與原始 AI 交易計畫", expanded=False):
        # Trade executions
        try:
            _s = get_session()
            execs = svc.get_executions(_s, pos_id, include_cancelled=True)
            _s.close()
            if not execs:
                st.caption("尚無成交記錄")
            else:
                for ex in execs:
                    cancel_tag = " ~~（已取消）~~" if ex.is_cancelled else ""
                    st.markdown(
                        f"{'🟢' if ex.side == 'BUY' else '🔴'} "
                        f"**{ex.side}** {ex.shares:,} 股 @ {float(ex.execution_price):.2f}"
                        f"　{ex.execution_date}　手續費 {float(ex.actual_fee):.0f}"
                        f"{cancel_tag}"
                    )
        except Exception as exc:
            st.error(f"讀取成交明細失敗：{exc}")

        # Original AI plan snapshot (read-only)
        _snap = None
        if e.get("original_plan_snapshot"):
            try:
                _snap = _json.loads(e["original_plan_snapshot"])
            except Exception:
                pass
        if _snap:
            st.markdown("---")
            st.markdown("**原始 AI 交易計畫（唯讀快照）**")
            _sc1, _sc2, _sc3 = st.columns(3)
            _sc1.metric("訊號評級", _snap.get("rec_level") or "—")
            _sc2.metric("綜合評分", _snap.get("total_score") or "—")
            _conf = _snap.get("confidence")
            _sc3.metric(
                "模型信心分數",
                f"{_conf:.0f}%" if _conf else "—",
                help="模型信心分數 ≠ 獲利機率",
            )
            _sc4, _sc5, _sc6 = st.columns(3)
            _sc4.metric(
                "原始進場區間",
                (
                    f"{_snap.get('entry_low'):.2f}–{_snap.get('entry_high'):.2f}"
                    if _snap.get("entry_low") and _snap.get("entry_high")
                    else "—"
                ),
            )
            _sc5.metric(
                "原始停損",
                f"{_snap.get('stop_price'):.2f}" if _snap.get("stop_price") else "—",
            )
            _sc6.metric(
                "目標 T1 / T2",
                (
                    f"{_snap.get('target1'):.2f} / {_snap.get('target2'):.2f}"
                    if _snap.get("target1") and _snap.get("target2")
                    else f"{_snap.get('target1'):.2f}" if _snap.get("target1") else "—"
                ),
            )
            if e.get("forward_signal_id"):
                st.caption(
                    f"ForwardSignal id={e['forward_signal_id']}　"
                    "計畫唯讀，不隨每日分析自動覆蓋。"
                )

    # ── 9. 情境損益試算 ──────────────────────────────────────────────────────
    with st.expander("🧮 情境損益試算", expanded=False):
        _render_p4_scenario_calc(e)

    # ── 操作表單 ─────────────────────────────────────────────────────────────
    st.markdown("---")
    op_tabs = st.tabs(["📈 加碼", "📉 部分賣出", "🚪 全部賣出", "✏️ 修改計畫"])

    with op_tabs[0]:
        _render_add_buy_form(pos_id, sid, name)

    with op_tabs[1]:
        _render_partial_sell_form(pos_id, sid, name, e["remaining_shares"])

    with op_tabs[2]:
        _render_full_sell_form(pos_id, sid, name, e["remaining_shares"], e["avg_cost"])

    with op_tabs[3]:
        _render_update_plan_form(pos_id, e["target_price"], e["stop_price"])


def _render_p3c_then_vs_now(e: dict, sid: str) -> None:
    """P3-C: Side-by-side comparison of original snapshot vs latest AnalysisResult.

    Uses frozen snapshot only (never re-derives). If either side is missing
    → show 無法比較. Never modifies AnalysisResult or ForwardSignal.
    """
    snap_raw = e.get("original_plan_snapshot")
    if not snap_raw:
        st.caption("原始計畫快照不存在，無法比較。")
        return
    try:
        snap = _json.loads(snap_raw)
    except Exception:
        st.caption("原始快照解析失敗，無法比較。")
        return

    orig_date = snap.get("trade_date", "未知")

    # Load current AnalysisResult
    _cur = None
    try:
        from sqlalchemy import text as _t

        from src.database import get_session

        s = get_session()
        _cur_row = s.execute(
            _t(
                "SELECT date, total_score, confidence, rec_level, setup_type, "
                "ma20_gap, volume_ratio, trade_signal "
                "FROM analysis_results WHERE stock_id=:sid AND is_valid IS NOT FALSE "
                "ORDER BY date DESC LIMIT 1"
            ),
            {"sid": sid},
        ).fetchone()
        s.close()
        if _cur_row:
            _cur = {
                "date": str(_cur_row[0]),
                "total_score": _cur_row[1],
                "confidence": _cur_row[2],
                "rec_level": _cur_row[3],
                "setup_type": _cur_row[4],
                "ma20_gap": _cur_row[5],
                "volume_ratio": _cur_row[6],
                "trade_signal": _cur_row[7],
            }
    except Exception:
        pass

    if _cur is None:
        st.caption(f"原始快照：{orig_date}；無最新 AnalysisResult，無法比較。")
        _render_snapshot_only(snap)
        return

    _cur_date = _cur["date"]
    st.caption(f"買進時：{orig_date}  →  最新分析：{_cur_date}")

    def _classify(old, new, higher_is_better=True):
        if old is None or new is None:
            return "無法確認", "#888"
        diff = new - old if higher_is_better else old - new
        if diff > 0:
            return "改善 ▲", "#2e7d32"
        if diff < 0:
            return "惡化 ▼", "#c62828"
        return "維持 ─", "#555"

    def _classify_text(old, new):
        if old is None or new is None:
            return "無法確認", "#888"
        if old == new:
            return "維持 ─", "#555"
        return "變化 ~", "#e65100"

    rows = []

    # 1. 訊號等級
    _lv = {"A+": 5, "A": 4, "B": 3, "C": 2, "D": 1}
    _orig_lv = _lv.get(snap.get("rec_level"), 0)
    _cur_lv = _lv.get(_cur["rec_level"], 0)
    _cls, _clr = _classify(_orig_lv, _cur_lv)
    rows.append(
        ("訊號評級", snap.get("rec_level", "—"), _cur["rec_level"] or "—", _cls, _clr)
    )

    # 2. 綜合評分
    _cls, _clr = _classify(snap.get("total_score"), _cur["total_score"])
    rows.append(
        (
            "綜合評分",
            f"{snap.get('total_score', '—'):.1f}" if snap.get("total_score") else "—",
            f"{_cur['total_score']:.1f}" if _cur["total_score"] else "—",
            _cls,
            _clr,
        )
    )

    # 3. 型態
    _cls, _clr = _classify_text(None, None)  # always show, no direction
    _orig_setup = snap.get("setup_type") or "—"
    _cur_setup = _cur["setup_type"] or "—"
    _setup_cls = "維持 ─" if _orig_setup == _cur_setup else "變化 ~"
    _setup_clr = "#555" if _orig_setup == _cur_setup else "#e65100"
    rows.append(("型態", _orig_setup, _cur_setup, _setup_cls, _setup_clr))

    # 4. MA20 乖離率 (lower = closer to MA = less chasing)
    _orig_ma = snap.get("ma20_gap") or snap.get("ma20_gap_pct")
    _cur_ma = _cur["ma20_gap"]
    if _orig_ma is not None and _cur_ma is not None:
        _cls, _clr = _classify(abs(_orig_ma), abs(_cur_ma), higher_is_better=False)
        rows.append(
            (
                "MA20 乖離率",
                f"{_orig_ma:+.1f}%" if _orig_ma is not None else "—",
                f"{_cur_ma:+.1f}%" if _cur_ma is not None else "—",
                _cls,
                _clr,
            )
        )

    # 5. 量比
    _orig_vr = snap.get("vol_ratio") or snap.get("volume_ratio")
    _cur_vr = _cur["volume_ratio"]
    if _orig_vr is not None and _cur_vr is not None:
        _cls, _clr = _classify(_orig_vr, _cur_vr)
        rows.append(
            (
                "量比",
                f"{_orig_vr:.2f}x" if _orig_vr is not None else "—",
                f"{_cur_vr:.2f}x" if _cur_vr is not None else "—",
                _cls,
                _clr,
            )
        )

    if rows:
        import pandas as pd

        df = pd.DataFrame(rows, columns=["指標", "買進時", "現在", "變化", "顏色"])
        # Format as plain text display (no color column)
        display_df = df[["指標", "買進時", "現在", "變化"]]
        st.dataframe(display_df, hide_index=True, use_container_width=True)

    st.caption(
        "⚠️ 此比較使用歷史凍結快照（唯讀）和最新 AnalysisResult（唯讀），"
        "不代表持續有效的進場條件。"
    )


def _render_snapshot_only(snap: dict) -> None:
    s1, s2, s3 = st.columns(3)
    s1.metric("評級", snap.get("rec_level") or "—")
    s2.metric(
        "評分", f"{snap.get('total_score'):.1f}" if snap.get("total_score") else "—"
    )
    s3.metric("型態", snap.get("setup_type") or "—")


def _render_snapshot_summary(snap: dict) -> None:
    """E: Render a single PositionDailySnapshot dict as a compact summary."""
    c1, c2, c3, c4 = st.columns(4)
    cp = snap.get("current_price")
    mwac = snap.get("avg_cost")
    upct = snap.get("unrealized_pct")
    dist_stop = snap.get("dist_stop_pct")
    c1.metric("快照日股價", f"{float(cp):.2f}" if cp else "—")
    c2.metric("均成本", f"{float(mwac):.2f}" if mwac else "—")
    c3.metric(
        "未實現損益",
        f"{float(upct):+.1f}%" if upct is not None else "—",
    )
    c4.metric(
        "距停損",
        f"{float(dist_stop):+.1f}%" if dist_stop is not None else "—",
    )

    summary = snap.get("summary") or ""
    if summary:
        st.caption(summary)

    risk = snap.get("risk_factors") or []
    if risk:
        st.markdown(
            "**⚠️ 當日風險**： " + "；".join(r for r in risk if r),
            unsafe_allow_html=False,
        )

    dq = snap.get("data_quality_status")
    drv = snap.get("decision_rule_version")
    st.caption(
        f"資料品質：{dq or '—'}　規則版本：{drv or '—'}　運算時間：{snap.get('computed_at') or '—'}"
    )


def _render_snapshot_history(snapshots: list) -> None:
    """F: Render a compact table of snapshot history (newest first)."""
    import pandas as pd

    rows = []
    for s in snapshots:
        cp = s.get("current_price")
        upct = s.get("unrealized_pct")
        dist_stop = s.get("dist_stop_pct")
        rows.append(
            {
                "日期": s.get("snapshot_date", "—"),
                "狀態": s.get("status_code", "—"),
                "股價": f"{float(cp):.2f}" if cp else "—",
                "損益%": f"{float(upct):+.1f}%" if upct is not None else "—",
                "距停損%": (
                    f"{float(dist_stop):+.1f}%" if dist_stop is not None else "—"
                ),
                "狀態變": "✓" if s.get("status_changed") else "",
            }
        )

    if rows:
        df = pd.DataFrame(rows)
        st.dataframe(df, hide_index=True, use_container_width=True)


def _render_p3b_chip_fundamental(sid: str) -> None:
    """P3-B: Institutional chip data, monthly revenue, financials, events.

    All data dates explicitly shown. Missing data shown as 無法判斷.
    Read-only. No DB writes.
    """
    try:
        from sqlalchemy import text as _t

        from src.database import get_session

        s = get_session()

        # ── 三大法人（最近 10 TD）──────────────────────────────────────────
        st.markdown("**三大法人買賣超（近 10 TD）**")
        chip_rows = s.execute(
            _t(
                "SELECT date, foreign_net, trust_net, dealer_net, total_net "
                "FROM institutional_data WHERE stock_id=:sid "
                "ORDER BY date DESC LIMIT 10"
            ),
            {"sid": sid},
        ).fetchall()
        if chip_rows:
            import pandas as pd

            chip_df = pd.DataFrame(
                chip_rows, columns=["日期", "外資", "投信", "自營商", "合計"]
            )
            chip_df["外資"] = chip_df["外資"].apply(
                lambda x: f"{x/1000:+.0f}" if x is not None else "—"
            )
            chip_df["投信"] = chip_df["投信"].apply(
                lambda x: f"{x/1000:+.0f}" if x is not None else "—"
            )
            chip_df["自營商"] = chip_df["自營商"].apply(
                lambda x: f"{x/1000:+.0f}" if x is not None else "—"
            )
            chip_df["合計"] = chip_df["合計"].apply(
                lambda x: f"{x/1000:+.0f}" if x is not None else "—"
            )
            st.dataframe(chip_df, hide_index=True, use_container_width=True)
            st.caption("單位：千股。資料來源：institutional_data")
        else:
            st.caption("三大法人資料：無法判斷（無資料）")

        # ── 月營收 ──────────────────────────────────────────────────────────
        st.markdown("**月營收（近 6 月）**")
        rev_rows = s.execute(
            _t(
                "SELECT year, month, revenue, yoy_growth FROM monthly_revenue "
                "WHERE stock_id=:sid ORDER BY year DESC, month DESC LIMIT 6"
            ),
            {"sid": sid},
        ).fetchall()
        if rev_rows:
            import pandas as pd

            rev_df = pd.DataFrame(
                rev_rows, columns=["年", "月", "營收（百萬）", "YoY%"]
            )
            rev_df["YoY%"] = rev_df["YoY%"].apply(
                lambda x: f"{x:+.1f}%" if x is not None else "—"
            )
            st.dataframe(rev_df, hide_index=True, use_container_width=True)
            st.caption("資料來源：monthly_revenue")
        else:
            st.caption("月營收資料：無法判斷（無資料）")

        # ── 最新財務指標 ─────────────────────────────────────────────────────
        st.markdown("**財務指標（最新年報/季報）**")
        fin_row = s.execute(
            _t(
                "SELECT year, quarter, eps, roe, gross_margin, op_margin, net_margin "
                "FROM financial_quarters WHERE stock_id=:sid "
                "ORDER BY year DESC, quarter DESC LIMIT 1"
            ),
            {"sid": sid},
        ).fetchone()
        if fin_row:
            _yr, _q = fin_row[0], fin_row[1]
            _period = f"{_yr} Q{_q}" if _q else f"{_yr}（年）"
            fc1, fc2, fc3, fc4, fc5 = st.columns(5)
            fc1.metric("期間", _period)
            fc2.metric("EPS", f"{fin_row[2]:.2f}" if fin_row[2] else "—")
            fc3.metric("ROE%", f"{fin_row[3]:.1f}%" if fin_row[3] else "—")
            fc4.metric("毛利率%", f"{fin_row[4]:.1f}%" if fin_row[4] else "—")
            fc5.metric("營業利益率%", f"{fin_row[5]:.1f}%" if fin_row[5] else "—")
        else:
            st.caption("財務指標：無法判斷（無資料）")

        # ── 公司事件 ──────────────────────────────────────────────────────────
        event_rows = s.execute(
            _t(
                "SELECT event_type, title, summary, effective_date "
                "FROM company_events WHERE stock_id=:sid "
                "ORDER BY effective_date DESC LIMIT 5"
            ),
            {"sid": sid},
        ).fetchall()
        if event_rows:
            st.markdown("**公司事件（最近 5 筆）**")
            for ev in event_rows:
                st.markdown(f"- **{ev[3]}** [{ev[0]}] {ev[1]}")
                if ev[2]:
                    st.caption(f"  {ev[2][:200]}")
        else:
            st.caption("公司事件：無最近記錄")

        s.close()
    except Exception as exc:
        st.caption(f"籌碼/基本面資料載入失敗：{exc}")


def _render_p4_scenario_calc(e: dict) -> None:
    """P4: Offline scenario P&L calculator.

    Uses actual shares + avg_cost (MWAC). Shows gross + estimated net P&L.
    No price predictions, no win-rate claims.
    """
    shares = e.get("remaining_shares") or 0
    avg_cost = e.get("avg_cost")
    _eff_stop = e.get("effective_stop")
    _eff_t1 = e.get("effective_t1")
    _eff_t2 = e.get("effective_t2")
    cp = e.get("current_price")

    if not shares or not avg_cost:
        st.caption("無法計算：持股數量或成本資料不完整。")
        return

    st.caption(
        f"基準：{shares:,} 股，均成本（MWAC）{avg_cost:.2f} 元。"
        "試算為稅前毛損益，扣費參考值（手續費 0.1425%×2 + 交易稅 0.3%）非精確。"
    )

    # Preset scenarios
    _scenarios: list[tuple[str, float | None]] = [
        ("停損", _eff_stop),
        ("第一停利（T1）", _eff_t1),
        ("第二停利（T2）", _eff_t2),
        ("現價", cp),
    ]

    custom_price = st.number_input(
        "自訂價格試算（元）",
        min_value=0.0,
        value=0.0,
        step=0.01,
        format="%.2f",
        key=f"p4_custom_{e['id']}",
    )
    if custom_price > 0:
        _scenarios.append(("自訂價格", custom_price))

    rows = []
    for label, price in _scenarios:
        if price is None or price <= 0:
            continue
        gross = (price - avg_cost) * shares
        # Estimated transaction cost (buy already paid; this is sell side only)
        fee_sell = price * shares * 0.001425
        tax_sell = price * shares * 0.003
        net = gross - fee_sell - tax_sell
        rows.append(
            {
                "情境": label,
                "賣出價": f"{price:.2f}",
                "毛損益（元）": f"{gross:+,.0f}",
                "毛報酬率": f"{gross / (avg_cost * shares) * 100:+.1f}%",
                "估計淨損益": f"{net:+,.0f}",
            }
        )

    if rows:
        import pandas as pd

        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    else:
        st.caption("請設定停損/停利計畫後再使用情境試算。")


def _render_p3d_daily_summary(e: dict, ta: "dict | None" = None) -> None:
    """P3-D: 5-question daily holding assessment using enriched data only.

    Uses only pre-computed enrichment — no extra DB calls, no LLM.
    ta dict (from _compute_technical_analysis) enriches Q2 when available.
    Answers are objective descriptions, never unconditional 'hold/exit' verdicts.
    """
    cp = e.get("current_price")
    avg_cost = e.get("avg_cost")
    _eff_stop = e.get("effective_stop")
    _eff_t1 = e.get("effective_t1")
    _eff_t2 = e.get("effective_t2")
    _sc = e.get("status_code", "ACTIVE")
    ma20 = e.get("ma20")
    ma60 = e.get("ma60")
    ma20_valid = e.get("ma20_valid")
    ma60_valid = e.get("ma60_valid")
    td = e.get("holding_td")
    is_in_rec = e.get("is_in_today_rec")
    stale = e.get("price_stale") is True
    price_date = e.get("price_date")

    # ── Q1: 現在在哪個位置？──────────────────────────────────────────────────
    if cp is None:
        q1 = "⚠️ 無法取得最新股價，位置判斷不可用。"
    elif stale:
        q1 = f"⚠️ 最新股價資料已超過 5 天（{price_date}），位置判斷僅供參考。"
    else:
        _parts = []
        if avg_cost:
            _diff = (cp - avg_cost) / avg_cost * 100
            _parts.append(f"現價 {cp:.2f}（vs 均成本 {avg_cost:.2f}，{_diff:+.1f}%）")
        if _eff_stop:
            _d = (cp - _eff_stop) / _eff_stop * 100
            _parts.append(f"距停損 {_d:+.1f}%（停損 {_eff_stop:.2f}）")
        if _eff_t1:
            _d = (_eff_t1 - cp) / cp * 100
            _parts.append(f"距第一停利 {_d:+.1f}%（T1 {_eff_t1:.2f}）")
        if _eff_t2:
            _d = (_eff_t2 - cp) / cp * 100
            _parts.append(f"距第二停利 {_d:+.1f}%（T2 {_eff_t2:.2f}）")
        q1 = "　".join(_parts) if _parts else f"現價 {cp:.2f}，尚未設定完整計畫。"

    # ── Q2: 技術面怎麼說？（uses ta dict when available for richer context）────
    if ta and ta.get("available"):
        _ta_parts = []
        _ma_align = ta.get("ma_alignment")
        _ma20_gap = ta.get("ma20_gap")
        _ma20_slope = ta.get("ma20_slope")
        _vol_ratio = ta.get("vol_ratio")
        _rs = ta.get("rs_vs_0050")
        if _ma_align:
            _ta_parts.append(_ma_align)
        if _ma20_gap is not None:
            _ta_parts.append(f"MA20 乖離 {_ma20_gap:+.1f}%")
        if _ma20_slope:
            _ta_parts.append(f"MA20 {_ma20_slope}")
        if _vol_ratio is not None:
            _ta_parts.append(f"量比 {_vol_ratio:.1f}×")
        if _rs is not None:
            _rs_desc = (
                "較強"
                if _rs > 2
                else "略強" if _rs > 0 else "略弱" if _rs > -2 else "較弱"
            )
            _ta_parts.append(f"相對強弱 vs 0050: {_rs:+.1f}%（{_rs_desc}）")
        q2 = "　".join(_ta_parts) if _ta_parts else "技術面資料無法判斷。"
    elif not ma20_valid and not ma60_valid:
        q2 = "歷史資料不足（< 60 TD），MA 指標不可用。"
    elif not ma20_valid:
        q2 = "MA20 資料不足（< 20 TD），僅有 MA60 可參考。"
    else:
        _ma_parts = []
        if ma20 and ma60 and ma60_valid:
            _dir = (
                "多頭排列（MA20 > MA60）" if ma20 > ma60 else "空頭排列（MA20 < MA60）"
            )
            _ma_parts.append(_dir)
            if cp and ma20:
                _gap = (cp - ma20) / ma20 * 100
                _ma_parts.append(f"現價 vs MA20 乖離 {_gap:+.1f}%")
        elif ma20:
            if cp:
                _gap = (cp - ma20) / ma20 * 100
                _ma_parts.append(f"現價 vs MA20 乖離 {_gap:+.1f}%（MA60 資料不足）")
        q2 = "　".join(_ma_parts) if _ma_parts else "MA 狀態無法判斷。"

    # ── Q3: 今日是否在推薦名單？──────────────────────────────────────────────
    if is_in_rec:
        q3 = "✅ 今日仍在正式推薦名單（tier=recommend）。"
    elif is_in_rec is False:
        q3 = "今日不在正式推薦名單。這不等同 SELL 訊號，僅表示今日未被選出。"
    else:
        q3 = "今日推薦狀態無法確認。"

    # ── Q4: 有沒有需要立刻處理的事？────────────────────────────────────────────
    if _sc == "STOP_TRIGGERED":
        q4 = (
            f"🔴 停損條件已觸發（現價 {cp:.2f} ≤ 停損 {_eff_stop:.2f}）。"
            "達到停損價格不等於已實際成交，需您自行決定是否下單出場。"
        )
    elif _sc == "AT_T1":
        q4 = (
            f"🎯 現價已觸及第一停利（{_eff_t1:.2f}）。"
            "達到目標價格不等於已實際成交，需您自行決定是否減碼。"
        )
    elif _sc == "AT_T2":
        q4 = (
            f"🎯 現價已觸及第二停利（{_eff_t2:.2f}）。"
            "達到目標價格不等於已實際成交，需您自行決定是否出場。"
        )
    elif not _eff_stop and not _eff_t1:
        q4 = "尚未設定停損或停利計畫，無法判斷需要處理的事項。"
    else:
        q4 = "目前無即時觸發條件。"

    # ── Q5: 明天要觀察什麼？──────────────────────────────────────────────────
    _watch_parts = []
    if _eff_stop and cp:
        _d = (cp - _eff_stop) / _eff_stop * 100
        if _d < 3:
            _watch_parts.append(
                f"停損接近（{_d:+.1f}%），明日注意收盤是否跌破 {_eff_stop:.2f}。"
            )
    if _eff_t1 and cp:
        _d = (_eff_t1 - cp) / cp * 100
        if 0 < _d < 3:
            _watch_parts.append(
                f"第一停利接近（{_d:+.1f}%），明日注意量能是否配合突破 {_eff_t1:.2f}。"
            )
    if ma20 and ma60 and ma20_valid and ma60_valid:
        _gap = abs(ma20 - ma60) / ma60 * 100
        if _gap < 1.5:
            _watch_parts.append(
                "MA20 與 MA60 接近（< 1.5% 差距），注意多空排列是否反轉。"
            )
    if not _watch_parts:
        _watch_parts.append("持續觀察股價與計畫的相對位置，無特定即時觸發。")
    q5 = "　".join(_watch_parts)

    st.markdown(f"**Q1 位置**　{q1}")
    st.markdown(f"**Q2 技術面**　{q2}")
    st.markdown(f"**Q3 推薦名單**　{q3}")
    st.markdown(f"**Q4 即時狀態**　{q4}")
    st.markdown(f"**Q5 觀察重點**　{q5}")
    if td is not None:
        st.caption(f"已持有 {td} 個交易日（open_date: {e.get('open_date', '—')}）")


def _render_add_buy_form(pos_id: int, sid: str, name: str) -> None:
    import uuid

    import src.services.trade_service as svc
    from src.database import get_session

    idem_key_name = f"idem_buy_{pos_id}"
    if idem_key_name not in st.session_state:
        st.session_state[idem_key_name] = str(uuid.uuid4())

    with st.form(key=f"add_buy_{pos_id}", clear_on_submit=True):
        c1, c2 = st.columns(2)
        exec_date = c1.date_input("成交日期", value=date.today())
        exec_price = c2.number_input(
            "成交價格", min_value=0.01, step=0.01, format="%.2f"
        )
        c3, c4 = st.columns(2)
        shares = c3.number_input("股數", min_value=1, step=1)
        fee = c4.number_input("手續費", min_value=0.0, step=1.0, format="%.0f")
        notes = st.text_input("備註（選填）")
        if st.form_submit_button("✅ 確認加碼", type="primary"):
            try:
                s = get_session()
                svc.add_execution(
                    s,
                    pos_id,
                    "BUY",
                    exec_date,
                    execution_price=Decimal(str(exec_price)),
                    shares=int(shares),
                    actual_fee=Decimal(str(fee)),
                    transaction_tax=Decimal("0"),
                    notes=notes,
                    idempotency_key=st.session_state[idem_key_name],
                )
                s.commit()
                s.close()
                st.session_state[idem_key_name] = str(uuid.uuid4())
                st.session_state[_ACTUAL_TOAST_KEY] = (
                    f"✅ 加碼記錄完成：{int(shares)} 股 @ {exec_price:.2f}"
                )
                st.rerun()
            except svc.TradeSvcError as e:
                st.error(f"加碼失敗：{e}")
            except Exception as e:
                st.error(f"系統錯誤：{e}")


def _render_partial_sell_form(pos_id: int, sid: str, name: str, remaining: int) -> None:
    import uuid

    import src.services.trade_service as svc
    from src.database import get_session

    idem_key_name = f"idem_sell_{pos_id}"
    if idem_key_name not in st.session_state:
        st.session_state[idem_key_name] = str(uuid.uuid4())

    st.caption(f"目前剩餘 {remaining:,} 股，賣出後自動計算已實現損益。")
    with st.form(key=f"partial_sell_{pos_id}", clear_on_submit=True):
        c1, c2 = st.columns(2)
        exec_date = c1.date_input("成交日期", value=date.today())
        exec_price = c2.number_input(
            "成交價格", min_value=0.01, step=0.01, format="%.2f"
        )
        c3, c4 = st.columns(2)
        shares = c3.number_input("賣出股數", min_value=1, max_value=remaining, step=1)
        fee = c4.number_input("手續費＋交易稅", min_value=0.0, step=1.0, format="%.0f")
        notes = st.text_input("備註（選填）")
        if st.form_submit_button("✅ 確認賣出", type="primary"):
            try:
                s = get_session()
                from src.database import ActualPosition as _AP

                _pos = s.query(_AP).filter_by(id=pos_id).first()
                _prev_realized = float(_pos.realized_pnl) if _pos else 0.0
                svc.add_execution(
                    s,
                    pos_id,
                    "SELL",
                    exec_date,
                    execution_price=Decimal(str(exec_price)),
                    shares=int(shares),
                    actual_fee=Decimal(str(fee)),
                    transaction_tax=Decimal("0"),
                    notes=notes,
                    idempotency_key=st.session_state[idem_key_name],
                )
                s.commit()
                _this_pnl = float(_pos.realized_pnl) - _prev_realized
                s.close()
                st.session_state[idem_key_name] = str(uuid.uuid4())
                st.session_state[_ACTUAL_TOAST_KEY] = (
                    f"✅ 賣出 {int(shares)} 股 @ {exec_price:.2f}　"
                    f"本次已實現淨損益 {_this_pnl:+,.0f}"
                )
                st.rerun()
            except svc.TradeSvcError as e:
                st.error(f"賣出失敗：{e}")
            except Exception as e:
                st.error(f"系統錯誤：{e}")


def _render_full_sell_form(
    pos_id: int, sid: str, name: str, remaining: int, avg_cost: float
) -> None:
    import uuid

    import src.services.trade_service as svc
    from src.database import get_session

    if remaining == 0:
        st.caption("持倉已為零。")
        return

    idem_key_name = f"idem_full_sell_{pos_id}"
    if idem_key_name not in st.session_state:
        st.session_state[idem_key_name] = str(uuid.uuid4())

    st.caption(
        f"全數賣出 {remaining:,} 股（均價 {avg_cost:.2f}）。確認後持倉將標記為 closed。"
    )
    with st.form(key=f"full_sell_{pos_id}", clear_on_submit=True):
        c1, c2 = st.columns(2)
        exec_date = c1.date_input("成交日期", value=date.today())
        exec_price = c2.number_input(
            "成交價格", min_value=0.01, step=0.01, format="%.2f"
        )
        fee = st.number_input("手續費＋交易稅", min_value=0.0, step=1.0, format="%.0f")
        notes = st.text_input("備註（選填）")
        if st.form_submit_button("🚪 確認全部賣出", type="primary"):
            try:
                s = get_session()
                svc.add_execution(
                    s,
                    pos_id,
                    "SELL",
                    exec_date,
                    execution_price=Decimal(str(exec_price)),
                    shares=remaining,
                    actual_fee=Decimal(str(fee)),
                    transaction_tax=Decimal("0"),
                    notes=notes,
                    idempotency_key=st.session_state[idem_key_name],
                )
                s.commit()
                from src.database import ActualPosition as _AP

                _pos = s.query(_AP).filter_by(id=pos_id).first()
                _cum_pnl = float(_pos.realized_pnl) if _pos else None
                s.close()
                st.session_state[idem_key_name] = str(uuid.uuid4())
                _pnl_part = (
                    f"　累計已實現淨損益 {_cum_pnl:+,.0f}"
                    if _cum_pnl is not None
                    else ""
                )
                st.session_state[_ACTUAL_TOAST_KEY] = (
                    f"✅ 全數出場 {remaining:,} 股 @ {exec_price:.2f}{_pnl_part}"
                )
                st.rerun()
            except svc.TradeSvcError as e:
                st.error(f"賣出失敗：{e}")
            except Exception as e:
                st.error(f"系統錯誤：{e}")


def _render_update_plan_form(
    pos_id: int, current_target: float, current_stop: float
) -> None:
    import src.services.trade_service as svc
    from src.database import get_session

    st.caption("修改目標價或停損價，原始 AI 計畫快照不受影響，本次修改會保留稽核記錄。")
    with st.form(key=f"update_plan_{pos_id}", clear_on_submit=True):
        field = st.selectbox(
            "修改欄位",
            ["target_price", "stop_price"],
            format_func=lambda x: "目標價" if x == "target_price" else "停損價",
        )
        default_val = current_target if field == "target_price" else current_stop
        new_val = st.number_input(
            "新價格",
            min_value=0.01,
            value=float(default_val) if default_val else 0.01,
            step=0.01,
            format="%.2f",
        )
        reason = st.text_input("修改原因（必填）")
        if st.form_submit_button("✅ 確認修改"):
            if not reason.strip():
                st.error("請填寫修改原因")
            else:
                try:
                    s = get_session()
                    svc.update_plan(s, pos_id, field, Decimal(str(new_val)), reason)
                    s.commit()
                    s.close()
                    label = "目標價" if field == "target_price" else "停損價"
                    st.session_state[_ACTUAL_TOAST_KEY] = (
                        f"✅ {label} 已修改為 {new_val:.2f}"
                    )
                    st.rerun()
                except svc.TradeSvcError as e:
                    st.error(f"修改失敗：{e}")


def _render_manual_add_form() -> None:
    """手動新增 MANUAL 持倉（不連結 ForwardSignal）。"""
    import uuid

    import src.services.trade_service as svc
    from src.database import get_session

    if "idem_manual_add" not in st.session_state:
        st.session_state["idem_manual_add"] = str(uuid.uuid4())

    with st.form(key="manual_add_position", clear_on_submit=True):
        c1, c2 = st.columns(2)
        stock_id = c1.text_input("股票代號（如 2330）")
        stock_name = c2.text_input("股票名稱")
        c3, c4 = st.columns(2)
        exec_date = c3.date_input("成交日期", value=date.today())
        exec_price = c4.number_input(
            "成交價格", min_value=0.01, step=0.01, format="%.2f"
        )
        c5, c6 = st.columns(2)
        shares = c5.number_input("股數", min_value=1, step=1)
        fee = c6.number_input("手續費", min_value=0.0, step=1.0, format="%.0f")
        c7, c8 = st.columns(2)
        target_price = c7.number_input(
            "目標價（選填）", min_value=0.0, step=0.01, format="%.2f"
        )
        stop_price = c8.number_input(
            "停損價（選填）", min_value=0.0, step=0.01, format="%.2f"
        )
        notes = st.text_input("備註（選填）")

        if st.form_submit_button("✅ 建立持倉並記錄買進", type="primary"):
            if not stock_id.strip():
                st.error("請填寫股票代號")
            elif exec_price <= 0:
                st.error("請填寫成交價格")
            else:
                try:
                    s = get_session()
                    pos = svc.create_position(
                        s,
                        stock_id.strip(),
                        stock_name.strip() or stock_id.strip(),
                        "MANUAL",
                        exec_date,
                        target_price=(
                            Decimal(str(target_price)) if target_price > 0 else None
                        ),
                        stop_price=Decimal(str(stop_price)) if stop_price > 0 else None,
                        notes=notes,
                    )
                    svc.add_execution(
                        s,
                        pos.id,
                        "BUY",
                        exec_date,
                        execution_price=Decimal(str(exec_price)),
                        shares=int(shares),
                        actual_fee=Decimal(str(fee)),
                        transaction_tax=Decimal("0"),
                        idempotency_key=st.session_state["idem_manual_add"],
                    )
                    s.commit()
                    s.close()
                    st.session_state["idem_manual_add"] = str(uuid.uuid4())
                    st.session_state[_ACTUAL_TOAST_KEY] = (
                        f"✅ 已建立持倉：{stock_name or stock_id}（{stock_id}）"
                        f"買進 {int(shares)} 股 @ {exec_price:.2f}"
                    )
                    st.rerun()
                except svc.TradeSvcError as e:
                    st.error(f"建立失敗：{e}")
                except Exception as e:
                    st.error(f"系統錯誤：{e}")


# ── PAPER Section B ───────────────────────────────────────────────────────────

_PAPER_TOAST_KEY = "_paper_pending_toast"

import plotly.graph_objects as go  # noqa: E402


def _monte_carlo_chart(pos: dict) -> None:
    mc = pos.get("mc_result")
    if not mc:
        st.caption("蒙地卡羅資料尚未計算，待下次每日更新後顯示。")
        return

    fig = go.Figure()
    days = mc["days"]
    sample_paths = mc["sample_paths"]
    target_price = mc.get("target_price") or pos.get("target_price")
    stop_loss_price = mc.get("stop_loss_price") or pos.get("stop_loss_price")
    entry_price = mc.get("entry_price") or pos.get("entry_price")

    for path in sample_paths:
        fig.add_trace(
            go.Scatter(
                x=days,
                y=path,
                mode="lines",
                line=dict(color="rgba(150,150,150,0.15)", width=1),
                showlegend=False,
                hoverinfo="skip",
            )
        )
    fig.add_hline(
        y=target_price,
        line=dict(color="#2ecc71", dash="dash", width=2),
        annotation_text=f"目標 {target_price:.1f}",
        annotation_position="right",
    )
    fig.add_hline(
        y=stop_loss_price,
        line=dict(color="#e74c3c", dash="dash", width=2),
        annotation_text=f"停損 {stop_loss_price:.1f}",
        annotation_position="right",
    )
    fig.add_hline(
        y=entry_price,
        line=dict(color="#3498db", width=1.5),
        annotation_text=f"進場 {entry_price:.1f}",
        annotation_position="right",
    )
    fig.update_layout(
        height=300,
        margin=dict(l=10, r=80, t=10, b=30),
        yaxis_title="價格",
        xaxis_title="交易日",
        plot_bgcolor="white",
    )
    st.plotly_chart(fig, use_container_width=True)
    col1, col2, col3 = st.columns(3)
    col1.metric("達標機率", f"{mc['prob_target']:.1f}%")
    col2.metric("停損機率", f"{mc['prob_stop_loss']:.1f}%")
    col3.metric("期望報酬", f"{mc['expected_pnl_pct']:+.1f}%")


def _render_paper_section() -> None:
    _pending_paper_toast = st.session_state.pop(_PAPER_TOAST_KEY, None)
    if _pending_paper_toast:
        st.success(_pending_paper_toast)

    st.markdown(
        """
<div style="background:#e3f2fd;border-left:4px solid #1565c0;
     border-radius:6px;padding:8px 14px;margin-bottom:12px;font-size:0.78rem;color:#1565c0">
  📊 <strong>系統模擬持倉 PAPER</strong> — 模型自動追蹤，<strong>不代表使用者實際下單</strong>。
  損益與 ACTUAL 完全隔離。
</div>""",
        unsafe_allow_html=True,
    )

    tab_active, tab_closed = st.tabs(["🟢 模擬持倉中", "📋 模擬歷史"])

    with tab_active:
        if not (os.getenv("NEON_URL") or os.getenv("DATABASE_URL")):
            st.error("請設定 NEON_URL 環境變數")
            return
        positions = load_positions("active")
        if not positions:
            st.info("目前無模擬持倉。每次推薦時系統會自動建立追蹤記錄。")
        else:
            total_alloc = sum(p["position_pct"] or 0 for p in positions)
            n_pos = len(positions)

            def _w(p):
                return (
                    (p["position_pct"] or 0) / total_alloc
                    if total_alloc > 0
                    else 1 / n_pos
                )

            weighted_cur = sum(_w(p) * (p["pnl_pct"] or 0) for p in positions)

            def _exp(p):
                mc = (p["mc_result"] or {}).get("expected_pnl_pct")
                if mc is not None:
                    return mc
                ep = p.get("entry_price") or 0
                tp = p.get("target_price") or 0
                return ((tp - ep) / ep * 100) if ep > 0 and tp > ep else 0.0

            weighted_exp = sum(_w(p) * _exp(p) for p in positions)
            cash_pct = max(0.0, 100.0 - total_alloc)

            if total_alloc > 100:
                st.warning(f"⚠️ 建議倉位合計 {total_alloc:.0f}%，超過 100%。")

            st.markdown("#### 模擬組合總覽")
            r1c1, r1c2 = st.columns(2)
            r1c1.metric("模擬持倉支數", f"{n_pos} 支")
            r1c2.metric(
                "剩餘現金比例",
                f"{cash_pct:.0f}%",
                delta=f"已配置 {min(total_alloc, 100):.0f}%",
                delta_color="off",
            )
            r2c1, r2c2 = st.columns(2)
            r2c1.metric("整體預期報酬", f"{weighted_exp:+.2f}%")
            r2c2.metric("整體目前損益", f"{weighted_cur:+.2f}%")

            try:
                from src.services.portfolio_risk_service import (
                    compute_portfolio_exposure,
                )

                exposure = compute_portfolio_exposure(positions)
                if exposure and exposure.get("industry_weights"):
                    level_map = {
                        "high": ("🔴", "#ffebee", "#c62828"),
                        "medium": ("🟡", "#fff8e1", "#f57f17"),
                        "low": ("🟢", "#e8f5e9", "#2e7d32"),
                    }
                    c_icon, c_bg, c_color = level_map.get(
                        exposure["concentration_level"], ("🟢", "#e8f5e9", "#2e7d32")
                    )
                    sorted_ind = sorted(
                        exposure["industry_weights"].items(), key=lambda x: -x[1]
                    )
                    ind_bars = "".join(
                        f'<div style="display:flex;align-items:center;gap:8px;margin-bottom:3px">'
                        f'<div style="width:90px;font-size:0.72rem;color:#555;'
                        f'white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{ind}</div>'
                        f'<div style="flex:1;background:#e0e0e0;border-radius:3px;height:10px">'
                        f'<div style="width:{min(pct, 100):.0f}%;'
                        f"background:"
                        f'{"#e53935" if pct >= 50 else "#f57f17" if pct >= 35 else "#43a047"};'
                        f'height:10px;border-radius:3px"></div></div>'
                        f'<div style="font-size:0.72rem;color:#555;width:35px;text-align:right">'
                        f"{pct:.0f}%</div></div>"
                        for ind, pct in sorted_ind
                    )
                    st.markdown(
                        f'<div style="background:{c_bg};border:1px solid {c_color}44;'
                        f'border-radius:8px;padding:10px 14px;margin:10px 0">'
                        f'<div style="font-size:0.78rem;font-weight:700;color:{c_color};margin-bottom:8px">'
                        f"{c_icon} 組合產業集中度</div>{ind_bars}</div>",
                        unsafe_allow_html=True,
                    )
            except Exception as _pe:
                logger.debug(f"portfolio risk panel: {_pe}")

            st.divider()
            prices_now = load_stock_prices()
            for pos in positions:
                sid = pos["stock_id"]
                name = pos["name"]
                curr = prices_now.get(sid)
                level = pos["rec_level"] or "B"
                card = _POSITION_PRESENTER.present(pos, curr)
                with st.expander(
                    f"{card.pnl_icon} {name}（{sid}）  "
                    f"{card.pnl_str}  ｜  {level}級  ｜  建倉 {pos['date_entered']}",
                    expanded=False,
                    key=f"paper_pos_{pos['id']}",
                ):
                    st.html(card.price_html)
                    st.html(card.progress_html)
                    st.caption(card.summary_caption)
                    if pos["rationale"]:
                        st.caption(f"📌 {pos['rationale']}")
                    if curr:
                        col_close, _ = st.columns([1, 3])
                        if col_close.button("手動關倉", key=f"close_{sid}_{pos['id']}"):
                            try:
                                from src.database import PositionMonitor, get_session

                                s2 = get_session()
                                p = s2.query(PositionMonitor).get(pos["id"])
                                if p:
                                    p.status = "closed_manual"
                                    p.exit_date = date.today()
                                    p.exit_price = curr
                                    p.exit_reason = "MANUAL"
                                    p.pnl_pct = (
                                        round(card.pnl, 2)
                                        if card.pnl is not None
                                        else None
                                    )
                                    s2.commit()
                                s2.close()
                                st.cache_data.clear()
                                st.session_state[_PAPER_TOAST_KEY] = (
                                    f"已關倉 {name}（{card.pnl_str}）"
                                )
                                st.rerun()
                            except Exception as e:
                                st.error(f"關倉失敗：{e}")
                    with st.expander("🎲 歷史波動情境模擬", expanded=False):
                        st.caption("此模擬依歷史波動產生可能路徑，不代表未來價格預測。")
                        _monte_carlo_chart(pos)
                    with st.expander("📋 交易計劃", expanded=False):
                        c1, c2, c3, c4 = st.columns(4)
                        c1.metric("進場價", f"{pos['entry_price']:.2f}")
                        c2.metric(
                            "目標價",
                            (
                                f"{pos['target_price']:.2f}"
                                if pos["target_price"]
                                else "—"
                            ),
                            delta=(
                                f"+{pos['target_pct']:.1f}%"
                                if pos["target_pct"]
                                else None
                            ),
                        )
                        c3.metric(
                            "停損價",
                            (
                                f"{pos['stop_loss_price']:.2f}"
                                if pos["stop_loss_price"]
                                else "—"
                            ),
                            delta=(
                                f"{pos['stop_loss_pct']:.1f}%"
                                if pos["stop_loss_pct"]
                                else None
                            ),
                            delta_color="inverse",
                        )
                        c4.metric(
                            "建議倉位",
                            (
                                f"{pos['position_pct']:.0f}%"
                                if pos["position_pct"]
                                else "—"
                            ),
                        )

    with tab_closed:
        for status in [
            "closed_profit",
            "closed_loss",
            "closed_signal",
            "closed_manual",
        ]:
            rows = load_positions(status)
            for pos in rows:
                icon = {
                    "closed_profit": "✅",
                    "closed_loss": "❌",
                    "closed_signal": "⚠️",
                    "closed_manual": "🔷",
                }.get(status, "—")
                pnl = pos["pnl_pct"] or 0
                color = "#2ecc71" if pnl >= 0 else "#e74c3c"
                st.markdown(
                    f"{icon} **{pos['name']}**（{pos['stock_id']}）"
                    f"  {pos['date_entered']} → {pos['exit_date'] or '—'}"
                    f"  ｜ 損益 <span style='color:{color};font-weight:700'>{pnl:+.1f}%</span>"
                    f"  ｜ {pos['exit_reason'] or '—'}",
                    unsafe_allow_html=True,
                )
        if not any(
            load_positions(s)
            for s in ["closed_profit", "closed_loss", "closed_signal", "closed_manual"]
        ):
            st.info("尚無模擬歷史紀錄。")


# ── History Section C ──────────────────────────────────────────────────────────


def _render_history_section() -> None:
    st.markdown(
        """
<div style="background:#f3e5f5;border-left:4px solid #7b1fa2;
     border-radius:6px;padding:8px 14px;margin-bottom:12px;font-size:0.78rem;color:#4a148c">
  📋 <strong>歷史交易紀錄</strong> — 舊版 user_trades 唯讀歷史 ＋ 已出場的 ACTUAL 持倉。
</div>""",
        unsafe_allow_html=True,
    )

    hist_tabs = st.tabs(["💰 ACTUAL 已出場", "🗂 舊版 user_trades"])

    with hist_tabs[0]:
        closed = _load_actual_enriched(include_closed=True)
        closed_pos = [e for e in closed if e["status"] == "closed"]
        if not closed_pos:
            st.info("尚無已出場的 ACTUAL 持倉。")
        else:
            for e in closed_pos:
                realized = e["realized_pnl"]
                color = _pnl_color(realized)
                st.markdown(
                    f"**{e['stock_name']}**（{e['stock_id']}）"
                    f"  {e['open_date']} → {e['close_date'] or '—'}"
                    f"  ｜ 已實現 <span style='color:{color};font-weight:700'>"
                    f"{realized:+,.0f}</span>"
                    f"  ｜ 均價 {e['avg_cost']:.2f}"
                    f"  ｜ {e['signal_source']}",
                    unsafe_allow_html=True,
                )

    with hist_tabs[1]:
        try:
            from dashboard._pages.my_trades import page_my_trades

            page_my_trades()
        except Exception as e:
            st.error(f"舊版交易記錄載入失敗：{e}")


# ── Main entry ────────────────────────────────────────────────────────────────


def page_positions() -> None:
    st.markdown(
        '<div class="section-title">💼 持倉管理</div>',
        unsafe_allow_html=True,
    )

    tab_actual, tab_paper, tab_hist = st.tabs(
        ["💰 真實持倉 ACTUAL", "📊 系統模擬 PAPER", "📋 歷史紀錄"]
    )

    with tab_actual:
        _render_actual_section()

    with tab_paper:
        _render_paper_section()

    with tab_hist:
        _render_history_section()
