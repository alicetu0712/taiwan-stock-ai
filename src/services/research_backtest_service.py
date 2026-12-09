"""
research_backtest_service.py — Research Backtest 服務層

資料來源：
  In-Sample  : analysis_results WHERE date < RESEARCH_CUTOFF_DATE
  Out-of-Sample: forward_signals WHERE trade_date >= RESEARCH_CUTOFF_DATE

嚴格 no look-ahead bias 原則：
  - features 取自 analysis date（當日已知）
  - MA60 / MA60 slope 由 daily_prices 到 analysis date 為止計算
  - forward return：execution_date（signal_date 次日）開盤進場，往後 N 個交易日收盤出場
  - benchmark 0050：同一 execution_date 開盤進場，N 個交易日後收盤出場

兩個資料集嚴格隔離，禁止混用。
"""

import logging
from collections import defaultdict
from datetime import date
from typing import Optional

import numpy as np
import pandas as pd
from scipy import stats as sp_stats

from src.utils.dedup_utils import dedup_by_trading_days

logger = logging.getLogger(__name__)


def _get_cutoff():
    from src.database import RESEARCH_CUTOFF_DATE

    return RESEARCH_CUTOFF_DATE


ROUND_TRIP_COST = 0.585  # conservative assumed round-trip cost (%)
# Derivation: standard broker fee (buy+sell) ~0.285% + securities transaction tax 0.3%
# Actual costs vary by broker discount, instrument type (ETF vs stock), lot size,
# and intraday/swing distinction. Do NOT treat as precise per-trade cost.

# ── 排序順序 ──────────────────────────────────────────────────
PT_BUCKET_ORDER = ["<40", "40-50", "50-60", "60-70", "70-80", "80+"]
MA20_BRACKET_ORDER = [
    "< -10%",
    "-10% to -5%",
    "-5% to 0%",
    "0% to 5%",
    "5% to 10%",
    "> 10%",
]
MA60_BRACKET_ORDER = ["< -5%", "-5% to 0%", "0% to 3%", "3% to 5%", "> 5%"]


# ── 分組輔助函數（模組層級，供 tests 直接呼叫）──────────────────


def pt_bucket(score) -> str:
    if score is None or (isinstance(score, float) and np.isnan(score)):
        return "N/A"
    s = float(score)
    if s < 40:
        return "<40"
    if s < 50:
        return "40-50"
    if s < 60:
        return "50-60"
    if s < 70:
        return "60-70"
    if s < 80:
        return "70-80"
    return "80+"


def ma20_bracket(gap) -> str:
    if gap is None or (isinstance(gap, float) and np.isnan(gap)):
        return "N/A"
    g = float(gap)
    if g <= -10:
        return "< -10%"
    if g <= -5:
        return "-10% to -5%"
    if g <= 0:
        return "-5% to 0%"
    if g <= 5:
        return "0% to 5%"
    if g <= 10:
        return "5% to 10%"
    return "> 10%"


def ma60_bracket(gap) -> str:
    if gap is None or (isinstance(gap, float) and np.isnan(gap)):
        return "N/A"
    g = float(gap)
    if g <= -5:
        return "< -5%"
    if g < 0:
        return "-5% to 0%"
    if g < 3:
        return "0% to 3%"
    if g < 5:
        return "3% to 5%"
    return "> 5%"


def dedup_observations(
    df: pd.DataFrame, n_days: int, sorted_dates: dict, market_calendar: list = None
) -> pd.DataFrame:
    """
    同股票在 n_days 個「交易日」內只保留第一筆 signal，消除前向報酬重疊。

    委派至 dedup_by_trading_days()（src/utils/dedup_utils.py）。
    計數邏輯優先順序：個股自身價格日 → 市場交易日曆(0050)。
    若兩者均無資料，訊號以 fail-closed 方式排除（不猜日曆天數）。
    """
    if df.empty:
        return df.copy()
    df_sorted = df.sort_values(["stock_id", "date"]).reset_index(drop=True)
    signals = list(zip(df_sorted["stock_id"].tolist(), df_sorted["date"].tolist()))
    kept = dedup_by_trading_days(
        signals, n_days, sorted_dates_map=sorted_dates, market_calendar=market_calendar
    )
    # kept is a subsequence of signals; recover row indices via pointer scan
    keep_mask = [False] * len(signals)
    ki = 0
    for i, sig in enumerate(signals):
        if ki < len(kept) and sig == kept[ki]:
            keep_mask[i] = True
            ki += 1
    return df_sorted[keep_mask].reset_index(drop=True)


def compute_stats(alpha_list: list) -> dict:
    """
    One-sample t-test H0: mean alpha = 0，加 Cohen's d 效應量與 bootstrap 95% CI。

    bootstrap CI 是 t-test CI 的 sanity check：
    股票 Alpha 分布通常右偏、有厚尾，t-test 假設未必成立。
    若兩者 CI 大幅分歧，以 bootstrap 為準。
    """
    arr = np.array(
        [x for x in alpha_list if x is not None and not np.isnan(float(x))],
        dtype=float,
    )
    n = len(arr)
    empty = {
        "n": n,
        "mean": None,
        "median": None,
        "std": None,
        "ci_low": None,
        "ci_high": None,
        "p_value": None,
        "win_rate": None,
        "cohens_d": None,
        "boot_ci_low": None,
        "boot_ci_high": None,
    }
    if n < 2:
        return empty
    mean = float(np.mean(arr))
    median = float(np.median(arr))
    std = float(np.std(arr, ddof=1))
    se = std / np.sqrt(n)
    _, p_val = sp_stats.ttest_1samp(arr, 0)
    ci = sp_stats.t.interval(0.95, df=n - 1, loc=mean, scale=se)
    win_rate = float(np.mean(arr > 0) * 100)

    # Effect size: Cohen's d (one-sample, H0: μ=0)
    # 0.2 = small, 0.5 = medium, 0.8 = large
    cohens_d = round(mean / std, 3) if std > 0 else 0.0

    # Bootstrap 95% CI (2 000 resamples, percentile method, seeded for reproducibility)
    rng = np.random.default_rng(42)
    boot_means = np.fromiter(
        (np.mean(rng.choice(arr, size=n, replace=True)) for _ in range(2000)),
        dtype=float,
        count=2000,
    )
    boot_ci_low = round(float(np.percentile(boot_means, 2.5)), 2)
    boot_ci_high = round(float(np.percentile(boot_means, 97.5)), 2)

    return {
        "n": n,
        "mean": round(mean, 2),
        "median": round(median, 2),
        "std": round(std, 2),
        "ci_low": round(float(ci[0]), 2),
        "ci_high": round(float(ci[1]), 2),
        "p_value": round(float(p_val), 3),
        "win_rate": round(win_rate, 1),
        "cohens_d": cohens_d,
        "boot_ci_low": boot_ci_low,
        "boot_ci_high": boot_ci_high,
    }


# ── 主服務 ────────────────────────────────────────────────────


class ResearchBacktestService:
    """
    In-sample 回測服務，資料源為 analysis_results（cutoff 前）。
    使用 compute() 取得所有分組統計結果。
    """

    def compute(self) -> dict:
        """
        Returns dict:
          raw_df              — 有 alpha_20d 的完整資料列
          by_pt_bucket        — PT score 分組統計
          by_setup            — setup type 分組統計
          by_ma20             — MA20 偏離分組統計
          by_ma60             — MA60 距離分組統計
          by_month            — 月份分組統計
          by_regime           — market regime 分組統計
          cutoff              — RESEARCH_CUTOFF_DATE
          n_total_candidates  — cutoff 前 analysis_results 總筆數
          n_usable            — 有 20D forward return 的筆數
        """
        raw_df, n_total, sorted_dates = self._build_raw_df()

        if raw_df.empty:
            return {
                "raw_df": raw_df,
                "cutoff": _get_cutoff(),
                "n_total_candidates": n_total,
                "n_usable": 0,
            }

        usable = raw_df[raw_df["alpha_20d"].notna()].copy()

        # PT coverage — NULL 保持 NULL，不估算、不填 0
        n_with_pt = int(usable["pt_score"].notna().sum())
        n_without_pt = int(usable["pt_score"].isna().sum())
        pt_coverage = (
            round(n_with_pt / len(usable) * 100, 1) if len(usable) > 0 else 0.0
        )

        # PT bucket 統計只含有真實 pt_score 的列，N/A 不得納入績效比較
        pt_usable = usable[usable["pt_bucket"] != "N/A"]  # noqa: F841

        # ── Dedup cohorts ──────────────────────────────────────
        # All grouped statistics use their respective dedup cohort.
        # Raw N is preserved in sample_independence for diagnostics only.
        market_cal = sorted_dates.get("0050", [])
        dedup_20 = dedup_observations(usable, 20, sorted_dates, market_cal)
        dedup_60 = dedup_observations(usable, 60, sorted_dates, market_cal)

        pt_dedup_20 = dedup_20[dedup_20["pt_bucket"] != "N/A"]
        pt_dedup_60 = dedup_60[dedup_60["pt_bucket"] != "N/A"]

        def _si_stats(df):
            return {
                "stats_20d": compute_stats(df["alpha_20d"].tolist()),
                "stats_60d": compute_stats(df["alpha_60d"].tolist()),
            }

        sample_independence = {
            "raw": {"n": len(usable), **_si_stats(usable)},
            "dedup_20": {"n": len(dedup_20), **_si_stats(dedup_20)},
            "dedup_60": {"n": len(dedup_60), **_si_stats(dedup_60)},
        }

        return {
            "raw_df": usable,
            "by_pt_bucket": self._group_stats(
                pt_dedup_20, "pt_bucket", PT_BUCKET_ORDER, df_60=pt_dedup_60
            ),
            "by_setup": self._group_stats(dedup_20, "setup_type", None, df_60=dedup_60),
            "by_ma20": self._group_stats(
                dedup_20, "ma20_bracket", MA20_BRACKET_ORDER, df_60=dedup_60
            ),
            "by_ma60": self._group_stats(
                dedup_20, "ma60_bracket", MA60_BRACKET_ORDER, df_60=dedup_60
            ),
            "by_month": self._group_stats(dedup_20, "ym", None, df_60=dedup_60),
            "by_regime": self._group_stats(
                dedup_20, "regime", ["bull", "neutral", "bear"], df_60=dedup_60
            ),
            "cutoff": _get_cutoff(),
            "n_total_candidates": n_total,
            "n_usable": len(usable),
            "n_dedup_20": len(dedup_20),
            "n_dedup_60": len(dedup_60),
            "n_with_pt": n_with_pt,
            "n_without_pt": n_without_pt,
            "pt_coverage_pct": pt_coverage,
            "sample_independence": sample_independence,
        }

    # ── 內部：建構原始 DataFrame ──────────────────────────────

    def _build_raw_df(self):
        import bisect

        from src.database import AnalysisResult, DailyPrice, get_session

        cutoff = _get_cutoff()
        s = get_session()
        ar_rows = (
            s.query(
                AnalysisResult.stock_id,
                AnalysisResult.date,
                AnalysisResult.price_trend_score,
                AnalysisResult.setup_type,
                AnalysisResult.trade_signal,
                AnalysisResult.ma20_gap,
                AnalysisResult.volume_ratio,
                AnalysisResult.total_score,
                AnalysisResult.timing_score,
                AnalysisResult.behavior_score,
                AnalysisResult.rec_level,
            )
            .filter(AnalysisResult.date < cutoff)
            .all()
        )
        n_total = len(ar_rows)

        stock_ids = {r.stock_id for r in ar_rows} | {"0050"}
        prices_q = (
            s.query(DailyPrice)
            .filter(DailyPrice.stock_id.in_(stock_ids))
            .order_by(DailyPrice.stock_id, DailyPrice.date)
            .all()
        )
        s.close()

        # ── 建 price 索引 ──────────────────────────────────────
        # sorted_dates[sid]  = sorted list of dates
        # price_dict[sid][d] = close
        # open_dict[sid][d]  = open
        sorted_dates: dict = defaultdict(list)
        price_dict: dict = defaultdict(dict)
        open_dict: dict = defaultdict(dict)
        for p in prices_q:
            if p.close and p.close > 0:
                price_dict[p.stock_id][p.date] = p.close
            if p.open and p.open > 0:
                open_dict[p.stock_id][p.date] = p.open
        for sid in price_dict:
            sorted_dates[sid] = sorted(price_dict[sid].keys())

        # ── 預計算 MA60 與 MA60 slope ──────────────────────────
        # ma60_map[sid][d]       = (close, ma60_val_or_None)
        # ma60_slope_map[sid][d] = "up"/"down"/"flat"
        ma60_map: dict = {}
        ma60_slope_map: dict = {}
        for sid, dates in sorted_dates.items():
            closes = [price_dict[sid][d] for d in dates]
            n = len(closes)  # noqa: F841
            d2ma60 = {}
            d2slope = {}
            for i, d in enumerate(dates):
                if i >= 59:
                    ma60_now = float(np.mean(closes[i - 59 : i + 1]))
                    d2ma60[d] = (closes[i], ma60_now)
                    if i >= 64:
                        ma60_5ago = float(np.mean(closes[i - 64 : i - 4]))
                        if ma60_now > ma60_5ago * 1.005:
                            d2slope[d] = "up"
                        elif ma60_now < ma60_5ago * 0.995:
                            d2slope[d] = "down"
                        else:
                            d2slope[d] = "flat"
                    else:
                        d2slope[d] = "flat"
                else:
                    d2ma60[d] = (closes[i], None)
                    d2slope[d] = "flat"
            ma60_map[sid] = d2ma60
            ma60_slope_map[sid] = d2slope

        # ── 0050 regime（當日 0050 close + MA60 slope）────────────
        # Bull    : close > MA60 且 slope up   → 趨勢確認多頭
        # Bear    : close < MA60 且 slope down → 趨勢確認空頭
        # Neutral : 其他（slope flat、或位置與趨勢方向不一致的過渡期）
        regime_map: dict = {}
        _0050_slope = ma60_slope_map.get("0050", {})
        for d, (close, ma60) in ma60_map.get("0050", {}).items():
            if ma60 is not None:
                slope = _0050_slope.get(d, "flat")
                if close > ma60 and slope == "up":
                    regime_map[d] = "bull"
                elif close < ma60 and slope == "down":
                    regime_map[d] = "bear"
                else:
                    regime_map[d] = "neutral"

        # ── 前向報酬（NEXT_OPEN：次日開盤進場，n_days 後收盤出場）──
        # signal_date 必須有收盤資料（確保 pipeline 有在開盤日執行）。
        # entry = execution_date open（= signal_date 後第一個交易日的開盤）
        # exit  = execution_date + n_days 後的收盤（共持有 n_days 個交易日）
        def _fwd(sid: str, signal_date: date, n_days: int):
            sdates = sorted_dates.get(sid, [])
            if not sdates:
                return None, None
            idx = bisect.bisect_left(sdates, signal_date)
            if idx >= len(sdates) or sdates[idx] != signal_date:
                return None, None
            exec_idx = idx + 1  # next trading day
            if exec_idx >= len(sdates):
                return None, None
            open_price = open_dict.get(sid, {}).get(sdates[exec_idx])
            if not open_price or open_price <= 0:
                return None, None
            exit_idx = exec_idx + n_days
            if exit_idx >= len(sdates):
                return None, None
            exit_c = price_dict[sid].get(sdates[exit_idx])
            if not exit_c:
                return None, None
            # Return raw % change; caller applies ROUND_TRIP_COST to stock side only
            return round((exit_c - open_price) / open_price * 100, 2), open_price

        # ── 組裝資料列 ──────────────────────────────────────────
        rows = []
        for ar in ar_rows:
            d = ar.date if isinstance(ar.date, date) else ar.date

            # Skip rows whose analysis date has no price record — indicates the
            # pipeline ran on a non-trading day and produced invalid analysis.
            if d not in price_dict.get(ar.stock_id, {}):
                continue

            ret20_raw, _ = _fwd(ar.stock_id, d, 20)
            ret60_raw, _ = _fwd(ar.stock_id, d, 60)
            b20, _ = _fwd("0050", d, 20)  # benchmark: no cost
            b60, _ = _fwd("0050", d, 60)  # benchmark: no cost
            # Alpha = (stock_net - cost) - benchmark_raw  (foe_v1 consistent)
            ret20 = (
                round(ret20_raw - ROUND_TRIP_COST, 2) if ret20_raw is not None else None
            )
            ret60 = (
                round(ret60_raw - ROUND_TRIP_COST, 2) if ret60_raw is not None else None
            )

            # MA60 gap（no look-ahead: 使用到 d 為止的 MA60）
            m60_info = ma60_map.get(ar.stock_id, {}).get(d)
            if m60_info:
                close_val, ma60_val = m60_info
                ma60_gap_v = (
                    round((close_val - ma60_val) / ma60_val * 100, 2)
                    if ma60_val
                    else None
                )
            else:
                ma60_gap_v = None

            slope_v = ma60_slope_map.get(ar.stock_id, {}).get(d, "flat")

            a20 = (
                round(ret20 - b20, 2)
                if (ret20 is not None and b20 is not None)
                else None
            )
            a60 = (
                round(ret60 - b60, 2)
                if (ret60 is not None and b60 is not None)
                else None
            )

            ym = d.strftime("%Y-%m") if hasattr(d, "strftime") else str(d)[:7]

            rows.append(
                {
                    "date": d,
                    "stock_id": ar.stock_id,
                    "pt_score": ar.price_trend_score,
                    "setup_type": ar.setup_type or "none",
                    "trade_signal": ar.trade_signal or "",
                    "ma20_gap": ar.ma20_gap,
                    "ma60_gap": ma60_gap_v,
                    "ma60_slope": slope_v,
                    "vol_ratio": ar.volume_ratio,
                    "total_score": ar.total_score,
                    "timing_score": ar.timing_score,
                    "behavior_score": ar.behavior_score,
                    "rec_level": ar.rec_level,
                    "ret_20d": ret20,
                    "ret_60d": ret60,
                    "b0050_20": b20,
                    "b0050_60": b60,
                    "alpha_20d": a20,
                    "alpha_60d": a60,
                    "pt_bucket": pt_bucket(ar.price_trend_score),
                    "ma20_bracket": ma20_bracket(ar.ma20_gap),
                    "ma60_bracket": ma60_bracket(ma60_gap_v),
                    "regime": regime_map.get(d, "unknown"),
                    "ym": ym,
                }
            )

        return pd.DataFrame(rows), n_total, sorted_dates

    # ── 分組統計 ──────────────────────────────────────────────

    @staticmethod
    def _group_stats(
        df_20: pd.DataFrame,
        group_col: str,
        order: Optional[list],
        df_60: Optional[pd.DataFrame] = None,
    ) -> pd.DataFrame:
        """
        Compute grouped statistics with cohort isolation.

        df_20: 20D dedup cohort — used for all 20D stats and for the 'n' column.
        df_60: 60D dedup cohort — used for all 60D stats.
               If None, falls back to df_20 (backward compat).
        """
        if group_col not in df_20.columns or df_20.empty:
            return pd.DataFrame()

        if df_60 is None:
            df_60 = df_20

        _empty_s20 = {
            k: None
            for k in (
                "n",
                "mean",
                "median",
                "std",
                "ci_low",
                "ci_high",
                "p_value",
                "win_rate",
                "cohens_d",
                "boot_ci_low",
                "boot_ci_high",
            )
        }
        _empty_s60 = {
            k: None
            for k in (
                "mean",
                "median",
                "std",
                "ci_low",
                "ci_high",
                "p_value",
                "win_rate",
                "cohens_d",
                "boot_ci_low",
                "boot_ci_high",
            )
        }
        _empty_s20["n"] = 0

        # Per-group stats from each dedup cohort
        grp20 = {
            k: compute_stats(g["alpha_20d"].tolist())
            for k, g in df_20.groupby(group_col, sort=False)
        }
        grp60 = (
            {
                k: compute_stats(g["alpha_60d"].tolist())
                for k, g in df_60.groupby(group_col, sort=False)
                if group_col in df_60.columns
            }
            if not df_60.empty
            else {}
        )

        all_keys = list(dict.fromkeys(list(grp20.keys()) + list(grp60.keys())))

        rows = []
        for k in all_keys:
            s20 = grp20.get(k, _empty_s20)
            s60 = grp60.get(k, _empty_s60)
            rows.append(
                {
                    group_col: k,
                    "n": s20["n"],
                    "20D均Alpha%": s20["mean"],
                    "20D中位Alpha%": s20["median"],
                    "20D Std": s20["std"],
                    "20D CI低": s20["ci_low"],
                    "20D CI高": s20["ci_high"],
                    "20D p值": s20["p_value"],
                    "20D勝率%": s20["win_rate"],
                    "20D Cohen'd": s20["cohens_d"],
                    "20D Boot CI低": s20["boot_ci_low"],
                    "20D Boot CI高": s20["boot_ci_high"],
                    "60D均Alpha%": s60["mean"],
                    "60D中位Alpha%": s60["median"],
                    "60D Std": s60["std"],
                    "60D CI低": s60["ci_low"],
                    "60D CI高": s60["ci_high"],
                    "60D p值": s60["p_value"],
                    "60D勝率%": s60["win_rate"],
                    "60D Cohen'd": s60["cohens_d"],
                    "60D Boot CI低": s60["boot_ci_low"],
                    "60D Boot CI高": s60["boot_ci_high"],
                }
            )

        out = pd.DataFrame(rows)
        if order and not out.empty:
            in_order = [x for x in order if x in out[group_col].values]
            remainder = [x for x in out[group_col].values if x not in order]
            out = out.set_index(group_col).reindex(in_order + remainder).reset_index()
        return out


# ── Forward Signal 工具函數（供 main.py 呼叫）────────────────

# Populated by write_forward_signals on every call.
# main.py reads this after the call to determine the outcome state and
# store a structured note in execution_log.errors.
# Keys: status (str), inserted (int), n_ars (int), gate_rejected_by (str|None),
#       gate_detail (str|None), n_existing (int), l4_skipped (int)
_last_fs_diagnosis: dict = {}


def write_forward_signals(session, trade_date: date, today_ars: list) -> int:
    """
    凍結當日 analysis_results 為 forward_signals。

    Append-only：(trade_date, stock_id) 已存在則 skip，永不 UPDATE。
    Returns: 實際插入筆數（個別訊號缺價格者 skip，不計入）

    Validity gate（5 層，fail-closed）:
    L1 Trading Calendar   : trade_date 必須是交易日（TaiwanTradingCalendar）
    L2 Market Coverage    : 當日 DailyPrice 筆數滿足 config.FORWARD_MARKET_COVERAGE
                            L2a 絕對下限（min_count）：低於此數視為 API 抓取失敗
                            L2b 覆蓋率（min_ratio）  ：actual/expected_universe；
                                                      None = 停用，確認宇宙大小後啟用
    L3 Benchmark Exact    : 0050 必須有 trade_date 當日的 close
                            Alpha 計算要求股票與基準同日進場
    L4 Per-Signal Price   : 每筆 AR 的 stock_id 必須有 trade_date 的 DailyPrice
                            若缺失則 skip 該筆訊號（不中止整批）
    L5 Analysis Date      : 由 L1 Trading Calendar 覆蓋（非交易日不會有正常分析）
    """
    from datetime import timedelta

    from sqlalchemy import func

    from config import FORWARD_MARKET_COVERAGE
    from src.core.trading_calendar import TaiwanTradingCalendar
    from src.database import (
        MODEL_VERSION,
        DailyPrice,
        ForwardSignal,
        Recommendation,
        Stock,
    )

    global _last_fs_diagnosis
    _last_fs_diagnosis = {}

    _min_count = FORWARD_MARKET_COVERAGE["min_count"]
    _min_ratio = FORWARD_MARKET_COVERAGE.get("min_ratio")  # None = disabled

    n_ars = len(today_ars)
    if not today_ars:
        _last_fs_diagnosis = {
            "status": "no_ars",
            "inserted": 0,
            "n_ars": 0,
            "gate_rejected_by": None,
            "gate_detail": None,
            "n_existing": 0,
            "l4_skipped": 0,
        }
        return 0

    # ── L1: Trading Calendar ─────────────────────────────────────────
    cal = TaiwanTradingCalendar()
    if not cal.is_trading_day(trade_date):
        detail = f"{trade_date} 非交易日"
        logger.warning(f"[write_forward_signals] REJECTED L1: {detail}")
        _last_fs_diagnosis = {
            "status": "gate_rejected",
            "inserted": 0,
            "n_ars": n_ars,
            "gate_rejected_by": "L1",
            "gate_detail": detail,
            "n_existing": 0,
            "l4_skipped": 0,
        }
        return 0

    # ── L2: Market Coverage ──────────────────────────────────────────
    # Count DISTINCT analysis-universe stocks (is_excluded=False) with valid price.
    # Must join to Stock table — DailyPrice may contain market-wide data (all TWSE+TPEx
    # stocks, ETFs, etc.) that would inflate the raw row count far beyond the 826-stock
    # analysis universe, producing ratios > 100% if not scoped correctly.
    expected_universe = (
        session.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    ) or 1
    market_count = (
        session.query(func.count(func.distinct(DailyPrice.stock_id)))
        .join(Stock, Stock.stock_id == DailyPrice.stock_id)
        .filter(
            DailyPrice.date == trade_date,
            DailyPrice.close.isnot(None),
            Stock.is_excluded.isnot(True),
        )
        .scalar()
    ) or 0

    # L2a: absolute floor
    if market_count < _min_count:
        detail = f"市場資料不足 ({market_count} 檔 < 絕對下限 {_min_count}，分析宇宙 {expected_universe} 檔)"
        logger.warning(
            f"[write_forward_signals] REJECTED L2a: {trade_date} {detail}，"
            f"疑似資料抓取失敗，不寫入 Forward signals"
        )
        _last_fs_diagnosis = {
            "status": "gate_rejected",
            "inserted": 0,
            "n_ars": n_ars,
            "gate_rejected_by": "L2a",
            "gate_detail": detail,
            "n_existing": 0,
            "l4_skipped": 0,
        }
        return 0

    # L2b: coverage ratio (disabled when min_ratio is None)
    if _min_ratio is not None:
        actual_ratio = market_count / expected_universe
        if actual_ratio < _min_ratio:
            detail = (
                f"市場覆蓋率不足 "
                f"({market_count}/{expected_universe} = {actual_ratio:.1%} "
                f"< 門檻 {_min_ratio:.0%})"
            )
            logger.warning(
                f"[write_forward_signals] REJECTED L2b: {trade_date} {detail}，"
                f"不寫入 Forward signals"
            )
            _last_fs_diagnosis = {
                "status": "gate_rejected",
                "inserted": 0,
                "n_ars": n_ars,
                "gate_rejected_by": "L2b",
                "gate_detail": detail,
                "n_existing": 0,
                "l4_skipped": 0,
            }
            return 0

    # ── L3: Benchmark (0050) Exact Date ─────────────────────────────
    has_0050 = (
        session.query(DailyPrice.close)
        .filter(
            DailyPrice.stock_id == "0050",
            DailyPrice.date == trade_date,
            DailyPrice.close.isnot(None),
        )
        .first()
    )
    if not has_0050:
        detail = f"{trade_date} 無 0050 收盤價，Alpha 計算基準缺失"
        logger.warning(
            f"[write_forward_signals] REJECTED L3: {detail}，不寫入 Forward signals"
        )
        _last_fs_diagnosis = {
            "status": "gate_rejected",
            "inserted": 0,
            "n_ars": n_ars,
            "gate_rejected_by": "L3",
            "gate_detail": detail,
            "n_existing": 0,
            "l4_skipped": 0,
        }
        return 0
    # ── End Global Gates ─────────────────────────────────────────────

    stock_ids = [ar.stock_id for ar in today_ars]

    # 批次查詢：最近 100 天歷史價格（含 0050 供 regime 計算）
    lookback = trade_date - timedelta(days=100)
    hist_rows = (
        session.query(DailyPrice.stock_id, DailyPrice.date, DailyPrice.close)
        .filter(
            DailyPrice.stock_id.in_(stock_ids + ["0050"]),
            DailyPrice.date >= lookback,
            DailyPrice.date <= trade_date,
            DailyPrice.close.isnot(None),
        )
        .order_by(DailyPrice.stock_id, DailyPrice.date)
        .all()
    )
    hist_map: dict = defaultdict(list)
    close_on_day: dict = {}  # close_at_signal: 當日收盤
    for sid, d, c in hist_rows:
        if c and c > 0:
            hist_map[sid].append(c)
            if d == trade_date:
                close_on_day[sid] = c

    def _ma60_features(sid: str):
        closes = hist_map.get(sid, [])
        if len(closes) < 60:
            return None, "flat"
        ma60_now = float(np.mean(closes[-60:]))
        gap = round((closes[-1] - ma60_now) / ma60_now * 100, 2)
        if len(closes) >= 65:
            ma60_5ago = float(np.mean(closes[-65:-5]))
            slope = (
                "up"
                if ma60_now > ma60_5ago * 1.005
                else "down" if ma60_now < ma60_5ago * 0.995 else "flat"
            )
        else:
            slope = "flat"
        return gap, slope

    # market_regime_at_signal: 0050 close + MA60 slope（三狀態，與 Research 分析一致）
    def _regime_0050() -> str:
        closes = hist_map.get("0050", [])
        if len(closes) < 60:
            return "unknown"
        ma60_now = float(np.mean(closes[-60:]))
        close_now = closes[-1]
        slope = "flat"
        if len(closes) >= 65:
            ma60_5ago = float(np.mean(closes[-65:-5]))
            slope = (
                "up"
                if ma60_now > ma60_5ago * 1.005
                else "down" if ma60_now < ma60_5ago * 0.995 else "flat"
            )
        if close_now > ma60_now and slope == "up":
            return "bull"
        if close_now < ma60_now and slope == "down":
            return "bear"
        return "neutral"

    regime_today = _regime_0050()

    # 取股票名稱與產業
    stock_rows = (
        session.query(Stock.stock_id, Stock.name, Stock.industry)
        .filter(Stock.stock_id.in_(stock_ids))
        .all()
    )
    name_map = {r.stock_id: r.name for r in stock_rows}
    industry_map = {r.stock_id: r.industry for r in stock_rows}

    # candidate_rank: 當日所有 candidates 按 total_score 排名
    sorted_ars = sorted(today_ars, key=lambda x: (x.total_score or 0.0), reverse=True)
    rank_map = {ar.stock_id: i + 1 for i, ar in enumerate(sorted_ars)}

    # Recommendation 快照：Audit Trail 用（_save_recommendations 已先執行）
    rec_snap: dict = {
        r.stock_id: r
        for r in session.query(Recommendation)
        .filter(
            Recommendation.date == trade_date,
            Recommendation.stock_id.in_(stock_ids),
        )
        .all()
    }

    def _decision_label_for(ar) -> str | None:
        try:
            from src.engines.decision import decision_label as _dl

            label_result = _dl(
                {
                    "trade_signal": ar.trade_signal,
                    "setup_type": ar.setup_type,
                    "ma20_gap": ar.ma20_gap,
                }
            )
            return label_result.get("code")  # store stable code, not display string
        except Exception:
            return None

    # 查已存在的 (trade_date, stock_id, model_version) 以避免衝突
    existing = {
        r.stock_id
        for r in session.query(ForwardSignal.stock_id)
        .filter(
            ForwardSignal.trade_date == trade_date,
            ForwardSignal.model_version == MODEL_VERSION,
        )
        .all()
    }

    inserted = 0
    skipped_no_price = 0
    for ar in today_ars:
        if ar.stock_id in existing:
            continue  # append-only: 永不覆寫

        # ── L4: Per-Signal Price Gate ────────────────────────────────
        if ar.stock_id not in close_on_day:
            skipped_no_price += 1
            logger.debug(
                f"[write_forward_signals] SKIP L4: {ar.stock_id} 在 {trade_date} 無 DailyPrice，略過此訊號"
            )
            continue

        ma60_gap_v, ma60_slope_v = _ma60_features(ar.stock_id)
        rec = rec_snap.get(ar.stock_id)

        _sig_close = close_on_day.get(ar.stock_id)
        session.add(
            ForwardSignal(
                trade_date=trade_date,
                stock_id=ar.stock_id,
                stock_name=name_map.get(ar.stock_id, ""),
                pt_score=ar.price_trend_score,
                setup_type=ar.setup_type,
                trade_signal=ar.trade_signal,
                ma20_gap=ar.ma20_gap,
                ma60_gap=ma60_gap_v,
                ma60_slope=ma60_slope_v,
                vol_ratio=ar.volume_ratio,
                total_score=ar.total_score,
                timing_score=ar.timing_score,
                behavior_score=ar.behavior_score,
                rec_level=ar.rec_level,
                model_version=MODEL_VERSION,
                confidence=ar.confidence,
                industry=industry_map.get(ar.stock_id),
                market_regime_at_signal=regime_today,
                close_at_signal=_sig_close,
                signal_close=_sig_close,
                execution_price_type="NEXT_OPEN",
                # execution_date / execution_price filled later by fill_execution_prices()
                candidate_rank=rank_map.get(ar.stock_id),
                # ── 決策快照 ─────────────────────────────────────────
                entry_low=rec.entry_low if rec else None,
                entry_high=rec.entry_high if rec else None,
                stop_price=rec.stop_price if rec else None,
                target1=rec.target1 if rec else None,
                target2=rec.target2 if rec else None,
                decision_label=_decision_label_for(ar),
            )
        )
        inserted += 1

    if inserted:
        session.commit()
    if skipped_no_price:
        logger.warning(
            f"[write_forward_signals] {trade_date}: {skipped_no_price} 筆訊號因缺當日 DailyPrice 而略過（L4 gate）"
        )

    n_existing = n_ars - inserted - skipped_no_price
    if inserted > 0:
        fs_status = "ok"
    elif n_existing == n_ars:
        fs_status = "all_dedup"
    elif skipped_no_price == n_ars:
        fs_status = "all_l4_skipped"
    else:
        fs_status = "zero_inserted"

    _last_fs_diagnosis = {
        "status": fs_status,
        "inserted": inserted,
        "n_ars": n_ars,
        "gate_rejected_by": None,
        "gate_detail": None,
        "n_existing": n_existing,
        "l4_skipped": skipped_no_price,
    }
    return inserted


def fill_execution_prices(session, as_of_date: date) -> int:
    """
    後填 ForwardSignal 的 execution_date + execution_price（NEXT_OPEN 記錄）。

    execution_date  = signal_date 後首個 0050 有收盤價的交易日
    execution_price = 該日 DailyPrice.open（開盤進場價）
    僅處理 execution_price_type == "NEXT_OPEN" 且 execution_price IS NULL 的記錄。
    Returns: 更新筆數
    """
    import bisect
    from datetime import timedelta

    from src.database import MODEL_VERSION, DailyPrice, ForwardSignal

    pending = (
        session.query(ForwardSignal)
        .filter(
            ForwardSignal.model_version == MODEL_VERSION,
            ForwardSignal.execution_price_type == "NEXT_OPEN",
            ForwardSignal.execution_price.is_(None),
            ForwardSignal.trade_date < as_of_date,
            ForwardSignal.is_valid.isnot(False),  # A2: exclude isolated signals
        )
        .all()
    )
    if not pending:
        return 0

    min_date = min(fs.trade_date for fs in pending)
    max_date = max(fs.trade_date for fs in pending) + timedelta(days=10)
    stock_ids = {fs.stock_id for fs in pending}

    cal_rows = (
        session.query(DailyPrice.date)
        .filter(
            DailyPrice.stock_id == "0050",
            DailyPrice.date >= min_date,
            DailyPrice.date <= max_date,
            DailyPrice.close.isnot(None),
        )
        .order_by(DailyPrice.date)
        .all()
    )
    market_cal = [r.date for r in cal_rows]

    open_rows = (
        session.query(DailyPrice.stock_id, DailyPrice.date, DailyPrice.open)
        .filter(
            DailyPrice.stock_id.in_(stock_ids),
            DailyPrice.date >= min_date,
            DailyPrice.date <= max_date,
            DailyPrice.open.isnot(None),
        )
        .all()
    )
    open_map: dict = {}
    for row in open_rows:
        if row.stock_id not in open_map:
            open_map[row.stock_id] = {}
        open_map[row.stock_id][row.date] = row.open

    updated = 0
    for fs in pending:
        idx = bisect.bisect_right(market_cal, fs.trade_date)
        if idx >= len(market_cal):
            logger.warning(
                "[fill_execution_prices] %s %s: no 0050 trading day after trade_date",
                fs.stock_id,
                fs.trade_date,
            )
            continue
        exec_date = market_cal[idx]
        open_price = open_map.get(fs.stock_id, {}).get(exec_date)
        if not open_price or open_price <= 0:
            logger.debug(
                "[fill_execution_prices] %s %s: no open price on execution_date %s",
                fs.stock_id,
                fs.trade_date,
                exec_date,
            )
            continue
        fs.execution_date = exec_date
        fs.execution_price = open_price
        updated += 1

    if updated:
        session.commit()
    return updated


def compute_signal_outcomes(session, as_of_date: date) -> int:
    """
    回填已成熟 ForwardSignal 的績效結果。

    成熟條件：trade_date + 30 calendar days <= as_of_date（約等於 20 trading days）
    僅處理 outcomes_computed_at IS NULL 的記錄。
    只計算有 decision_label（有進入推薦流程）的信號。
    Returns: 更新筆數
    """
    from datetime import datetime, timedelta

    from src.database import MODEL_VERSION, DailyPrice, ForwardSignal

    cutoff = as_of_date - timedelta(days=30)

    pending = (
        session.query(ForwardSignal)
        .filter(
            ForwardSignal.model_version == MODEL_VERSION,
            ForwardSignal.trade_date <= cutoff,
            ForwardSignal.outcomes_computed_at.is_(None),
            ForwardSignal.decision_label.isnot(None),
            ForwardSignal.is_valid.isnot(False),
        )
        .all()
    )
    if not pending:
        return 0

    stock_ids = list({r.stock_id for r in pending})
    min_date = min(r.trade_date for r in pending)
    max_date = max(r.trade_date for r in pending) + timedelta(days=150)

    price_rows = (
        session.query(
            DailyPrice.stock_id,
            DailyPrice.date,
            DailyPrice.close,
            DailyPrice.low,
            DailyPrice.high,
            DailyPrice.open,
        )
        .filter(
            DailyPrice.stock_id.in_(stock_ids + ["0050"]),
            DailyPrice.date >= min_date,
            DailyPrice.date <= max_date,
            DailyPrice.close.isnot(None),
        )
        .order_by(DailyPrice.stock_id, DailyPrice.date)
        .all()
    )

    price_map: dict = {}  # close prices (for return calc and 0050)
    low_map: dict = {}  # intraday low  (for stop detection)
    high_map: dict = {}  # intraday high (for T1 detection)
    open_map: dict = {}  # open prices (for NEXT_OPEN execution price & 0050 benchmark)
    for sid, d, c, lo, hi, op in price_rows:
        if sid not in price_map:
            price_map[sid] = {}
            low_map[sid] = {}
            high_map[sid] = {}
            open_map[sid] = {}
        price_map[sid][d] = c
        if lo is not None:
            low_map[sid][d] = lo
        if hi is not None:
            high_map[sid][d] = hi
        if op is not None:
            open_map[sid][d] = op
    sorted_dates_map = {sid: sorted(dm.keys()) for sid, dm in price_map.items()}
    p0050 = price_map.get("0050", {})
    open_0050 = open_map.get("0050", {})
    sorted_0050 = sorted(p0050.keys())

    import bisect

    updated = 0
    for fs in pending:
        sdates = sorted_dates_map.get(fs.stock_id, [])

        use_next_open = (
            fs.execution_price_type == "NEXT_OPEN"
            and fs.execution_price is not None
            and fs.execution_date is not None
        )

        if use_next_open:
            exec_date = fs.execution_date
            idx_s = bisect.bisect_left(sdates, exec_date)
            if idx_s >= len(sdates) or sdates[idx_s] != exec_date:
                continue
            idx_exec_0050 = bisect.bisect_left(sorted_0050, exec_date)
            if (
                idx_exec_0050 >= len(sorted_0050)
                or sorted_0050[idx_exec_0050] != exec_date
            ):
                continue
            p0_entry = open_0050.get(exec_date)
            if not p0_entry:
                continue
            entry = fs.execution_price

            def _return_at(
                n_days, _idx_s=idx_s, _idx_b=idx_exec_0050, _entry=entry, _p0=p0_entry
            ):
                target_idx = _idx_s + n_days  # exit n_days AFTER execution_date
                if target_idx >= len(sdates):
                    return None, None
                fwd_close = price_map.get(fs.stock_id, {}).get(sdates[target_idx])
                if not fwd_close:
                    return None, None
                t0050_idx = _idx_b + n_days
                if t0050_idx >= len(sorted_0050):
                    return None, None
                fwd_0050 = p0050.get(sorted_0050[t0050_idx])
                if not fwd_0050:
                    return None, None
                ret = round((fwd_close - _entry) / _entry * 100 - ROUND_TRIP_COST, 2)
                b_ret = round((fwd_0050 - _p0) / _p0 * 100, 2)  # benchmark: no cost
                return ret, round(ret - b_ret, 2)

        else:
            # NEXT_OPEN records must never fall back to signal_close execution.
            # If execution_price is not yet filled, skip — will retry on next pipeline run.
            if fs.execution_price_type == "NEXT_OPEN":
                continue
            if not fs.close_at_signal:
                continue
            idx_s = bisect.bisect_right(sdates, fs.trade_date)
            if idx_s == 0:
                continue
            idx_0050 = bisect.bisect_right(sorted_0050, fs.trade_date)
            if idx_0050 == 0:
                continue
            benchmark_entry_date = sorted_0050[idx_0050 - 1]
            if benchmark_entry_date != fs.trade_date:
                continue
            p0_entry = p0050.get(benchmark_entry_date)
            if not p0_entry:
                continue
            entry = fs.close_at_signal

            def _return_at(
                n_days, _idx_s=idx_s, _idx_b=idx_0050, _entry=entry, _p0=p0_entry
            ):
                target_idx = (
                    _idx_s + n_days - 1
                )  # legacy: exit on nth day counting exec as day 1
                if target_idx >= len(sdates):
                    return None, None
                fwd_close = price_map.get(fs.stock_id, {}).get(sdates[target_idx])
                if not fwd_close:
                    return None, None
                t0050_idx = _idx_b + n_days - 1
                if t0050_idx >= len(sorted_0050):
                    return None, None
                fwd_0050 = p0050.get(sorted_0050[t0050_idx])
                if not fwd_0050:
                    return None, None
                ret = round((fwd_close - _entry) / _entry * 100 - ROUND_TRIP_COST, 2)
                b_ret = round((fwd_0050 - _p0) / _p0 * 100, 2)  # benchmark: no cost
                return ret, round(ret - b_ret, 2)

        stop = fs.stop_price
        t1 = fs.target1

        ret_20, alpha_20 = _return_at(20)
        ret_60, alpha_60 = _return_at(60)

        # stop_triggered_day: first trading day (1-indexed) where intraday low <= stop
        # Uses low price so that a stop-limit order placed at `stop` would have
        # triggered intraday, consistent with swing-trade execution semantics.
        # Falls back to close if low is unavailable for that day.
        used_close_fallback = (
            False  # tracks whether any day lacked H/L, lowering outcome reliability
        )

        stop_day = None
        if stop and stop > 0:
            for i in range(idx_s, min(idx_s + 20, len(sdates))):
                d_i = sdates[i]
                lo = low_map.get(fs.stock_id, {}).get(d_i)
                if lo is None:
                    used_close_fallback = True
                chk = lo if lo is not None else price_map.get(fs.stock_id, {}).get(d_i)
                if chk is not None and chk <= stop:
                    stop_day = i - idx_s + 1
                    break

        # t1_hit_day: first trading day (1-indexed) where intraday high >= t1
        # Uses high price so that a limit-sell at T1 would have executed intraday.
        # Falls back to close if high is unavailable for that day.
        t1_day = None
        if t1 and t1 > 0:
            for i in range(idx_s, min(idx_s + 20, len(sdates))):
                d_i = sdates[i]
                hi = high_map.get(fs.stock_id, {}).get(d_i)
                if hi is None:
                    used_close_fallback = True
                chk = hi if hi is not None else price_map.get(fs.stock_id, {}).get(d_i)
                if chk is not None and chk >= t1:
                    t1_day = i - idx_s + 1
                    break

        note = None  # explicit init prevents loop-variable contamination
        if t1_day and stop_day:
            if t1_day < stop_day:
                note = "T1_HIT"
            elif stop_day < t1_day:
                note = "STOP_TRIGGERED"
            else:
                # Same trading day: daily OHLC cannot determine intraday order.
                # Marking as ambiguous rather than silently assuming stop-first,
                # so the scorecard win-rate is not artificially inflated or deflated.
                note = "SAME_DAY_AMBIGUOUS"
        elif t1_day:
            note = "T1_HIT"
        elif stop_day:
            note = "STOP_TRIGGERED"
        elif ret_20 is not None and ret_60 is not None:
            note = "EXPIRED"  # Both 20D and 60D computed — safe to finalize
        elif ret_20 is not None:
            pass  # 60D not yet mature — note=None (set above), do NOT lock → retry next run
        # else: neither 20D nor 60D ready — note remains None

        fs.fwd_return_20d = ret_20
        fs.alpha_20d = alpha_20
        fs.fwd_return_60d = ret_60
        fs.alpha_60d = alpha_60
        fs.stop_triggered_day = stop_day
        fs.t1_hit_day = t1_day
        fs.outcome_note = note
        fs.outcome_price_quality = "CLOSE_ONLY" if used_close_fallback else "OHLC"
        if note:  # only mark computed when we got a result
            fs.outcomes_computed_at = datetime.utcnow()
        updated += 1

    if updated:
        session.commit()
    return updated
