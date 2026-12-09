"""
signal_effectiveness_v8.py — Pre-registered hypothesis tests for v8.0 ForwardSignals.

Hypotheses (pre-registered, not data-driven):
  H1: strong_buy 20D net return > buy 20D net return
  H2: buy+strong_buy 20D return > wait 20D return
  H3: ma20_gap > 5% leads to lower 20D return (buy+strong_buy only)
  H4: vol_ratio > 1.0 leads to better 20D outcomes for buy+strong_buy
  H5: bull market_regime leads to better 20D returns vs non-bull
  H6: pt_score top quartile predicts better 20D return
  H7: top pt_score + low ma20_gap = better MAE/MFE ratio

STATISTICAL CONSTRAINTS
-----------------------
- Cluster correction: same stock on multiple dates is NOT independent
  → report n_obs AND n_unique_stocks; flag if n_unique < 30
- Effect sizes: Cohen's d for group comparisons
- Significance: Mann-Whitney U (non-parametric, distribution-free)
- p-value threshold: 0.05 (two-sided)
- Min n per group: 10 (avoid degenerate tests)
- Same-day stop+target: counted as AMBIGUOUS, excluded from directional analysis
- DATA_SHORT / EXPIRED_NO_ENTRY: NEVER treated as zero return
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

try:
    from scipy import stats as scipy_stats

    SCIPY_AVAILABLE = True
except ImportError:
    SCIPY_AVAILABLE = False

logger = logging.getLogger(__name__)

RESEARCH_VERSION = "v8.0_outcomes_v2"
MIN_GROUP_N = 10


@dataclass
class HypothesisResult:
    hypothesis_id: str
    description: str
    n_obs_a: int
    n_unique_stocks_a: int
    n_obs_b: int
    n_unique_stocks_b: int
    mean_a: Optional[float]
    mean_b: Optional[float]
    median_a: Optional[float]
    median_b: Optional[float]
    effect_size_d: Optional[float]
    p_value: Optional[float]
    test_name: str
    verdict: str
    caveat: str


def _cohens_d(a: List[float], b: List[float]) -> Optional[float]:
    if len(a) < 2 or len(b) < 2:
        return None
    na, nb = len(a), len(b)
    pooled_std = np.sqrt(
        ((na - 1) * np.var(a, ddof=1) + (nb - 1) * np.var(b, ddof=1)) / (na + nb - 2)
    )
    if pooled_std == 0:
        return None
    return (np.mean(a) - np.mean(b)) / pooled_std


def _mann_whitney(a: List[float], b: List[float]) -> Tuple[Optional[float], str]:
    if not SCIPY_AVAILABLE:
        return None, "scipy_unavailable"
    if len(a) < MIN_GROUP_N or len(b) < MIN_GROUP_N:
        return None, "insufficient_n"
    try:
        result = scipy_stats.mannwhitneyu(a, b, alternative="two-sided")
        return float(result.pvalue), "mann_whitney_u"
    except Exception as e:
        logger.warning("Mann-Whitney failed: %s", e)
        return None, "test_error"


def _verdict(p: Optional[float], d: Optional[float], direction_correct: bool) -> str:
    if p is None:
        return "INSUFFICIENT_DATA"
    if p < 0.05 and direction_correct:
        if d is not None and abs(d) >= 0.5:
            return "SIGNIFICANT_POSITIVE"
        return "SIGNIFICANT_SMALL_EFFECT"
    if p < 0.05 and not direction_correct:
        return "SIGNIFICANT_NEGATIVE"
    return "SIGNIFICANCE_INCONCLUSIVE"


def _cluster_warning(n_unique: int) -> str:
    if n_unique < 30:
        return f"CLUSTER_WARNING: n_unique_stocks={n_unique} < 30; observations not independent"
    return ""


def _load_computed(cur, signals: Optional[List[str]] = None) -> List[dict]:
    """Load COMPUTED outcomes, optionally filtered by trade_signal."""
    where_sig = ""
    params: List = []
    if signals:
        placeholders = ",".join(["?"] * len(signals))
        where_sig = f" AND trade_signal IN ({placeholders})"
        params = list(signals)

    cur.execute(
        f"""
        SELECT
            signal_id, stock_id, trade_date, trade_signal,
            pt_score, ma20_gap, ma60_gap, ma60_slope, vol_ratio, market_regime,
            return_5d, return_10d, return_20d, alpha_20d,
            mae_20d, mfe_20d,
            stop_hit_date, target1_hit_date, stop_target_ambiguous_date
        FROM fs_outcome_research
        WHERE outcome_status = 'COMPUTED'
        AND research_version = ?
        {where_sig}
        ORDER BY trade_date, stock_id
        """,
        [RESEARCH_VERSION] + params,
    )
    rows = cur.fetchall()
    cols = [
        "signal_id",
        "stock_id",
        "trade_date",
        "trade_signal",
        "pt_score",
        "ma20_gap",
        "ma60_gap",
        "ma60_slope",
        "vol_ratio",
        "market_regime",
        "return_5d",
        "return_10d",
        "return_20d",
        "alpha_20d",
        "mae_20d",
        "mfe_20d",
        "stop_hit_date",
        "target1_hit_date",
        "stop_target_ambiguous_date",
    ]
    return [dict(zip(cols, r)) for r in rows]


def _split_groups(
    rows: List[dict],
    key_fn_a,
    key_fn_b,
    value_fn,
) -> Tuple[List[float], List[str], List[float], List[str]]:
    """Split rows into two groups and extract values."""
    vals_a, stocks_a, vals_b, stocks_b = [], [], [], []
    for r in rows:
        v = value_fn(r)
        if v is None:
            continue
        if key_fn_a(r):
            vals_a.append(v)
            stocks_a.append(r["stock_id"])
        elif key_fn_b(r):
            vals_b.append(v)
            stocks_b.append(r["stock_id"])
    return vals_a, stocks_a, vals_b, stocks_b


def run_all_hypotheses(db_path: str = "data/platform.db") -> List[HypothesisResult]:
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    all_rows = _load_computed(cur)
    buy_sb_rows = [r for r in all_rows if r["trade_signal"] in ("buy", "strong_buy")]

    results = []

    # ── H1: strong_buy 20D return > buy 20D return ───────────────────────────
    vals_sb, stocks_sb, vals_buy, stocks_buy = _split_groups(
        all_rows,
        lambda r: r["trade_signal"] == "strong_buy",
        lambda r: r["trade_signal"] == "buy",
        lambda r: r["return_20d"],
    )
    p_h1, test_h1 = _mann_whitney(vals_sb, vals_buy)
    d_h1 = _cohens_d(vals_sb, vals_buy)
    results.append(
        HypothesisResult(
            hypothesis_id="H1",
            description="strong_buy 20D net return > buy 20D net return",
            n_obs_a=len(vals_sb),
            n_unique_stocks_a=len(set(stocks_sb)),
            n_obs_b=len(vals_buy),
            n_unique_stocks_b=len(set(stocks_buy)),
            mean_a=round(float(np.mean(vals_sb)), 4) if vals_sb else None,
            mean_b=round(float(np.mean(vals_buy)), 4) if vals_buy else None,
            median_a=round(float(np.median(vals_sb)), 4) if vals_sb else None,
            median_b=round(float(np.median(vals_buy)), 4) if vals_buy else None,
            effect_size_d=round(d_h1, 4) if d_h1 is not None else None,
            p_value=round(p_h1, 4) if p_h1 is not None else None,
            test_name=test_h1,
            verdict=_verdict(
                p_h1,
                d_h1,
                (
                    (np.mean(vals_sb) > np.mean(vals_buy))
                    if vals_sb and vals_buy
                    else False
                ),
            ),
            caveat=_cluster_warning(len(set(stocks_sb))),
        )
    )

    # ── H2: buy+strong_buy 20D return > wait 20D return ─────────────────────
    vals_active, stocks_active, vals_wait, stocks_wait = _split_groups(
        all_rows,
        lambda r: r["trade_signal"] in ("buy", "strong_buy"),
        lambda r: r["trade_signal"] == "wait",
        lambda r: r["return_20d"],
    )
    p_h2, test_h2 = _mann_whitney(vals_active, vals_wait)
    d_h2 = _cohens_d(vals_active, vals_wait)
    results.append(
        HypothesisResult(
            hypothesis_id="H2",
            description="buy+strong_buy 20D net return > wait 20D net return",
            n_obs_a=len(vals_active),
            n_unique_stocks_a=len(set(stocks_active)),
            n_obs_b=len(vals_wait),
            n_unique_stocks_b=len(set(stocks_wait)),
            mean_a=round(float(np.mean(vals_active)), 4) if vals_active else None,
            mean_b=round(float(np.mean(vals_wait)), 4) if vals_wait else None,
            median_a=round(float(np.median(vals_active)), 4) if vals_active else None,
            median_b=round(float(np.median(vals_wait)), 4) if vals_wait else None,
            effect_size_d=round(d_h2, 4) if d_h2 is not None else None,
            p_value=round(p_h2, 4) if p_h2 is not None else None,
            test_name=test_h2,
            verdict=_verdict(
                p_h2,
                d_h2,
                (
                    (np.mean(vals_active) > np.mean(vals_wait))
                    if vals_active and vals_wait
                    else False
                ),
            ),
            caveat=_cluster_warning(len(set(stocks_active))),
        )
    )

    # ── H3: high ma20_gap (>5%) → lower 20D return (buy+strong_buy only) ────
    vals_hi_gap, stocks_hi, vals_lo_gap, stocks_lo = _split_groups(
        buy_sb_rows,
        lambda r: r["ma20_gap"] is not None and r["ma20_gap"] > 5.0,
        lambda r: r["ma20_gap"] is not None and r["ma20_gap"] <= 5.0,
        lambda r: r["return_20d"],
    )
    p_h3, test_h3 = _mann_whitney(vals_hi_gap, vals_lo_gap)
    d_h3 = _cohens_d(vals_hi_gap, vals_lo_gap)
    results.append(
        HypothesisResult(
            hypothesis_id="H3",
            description="buy+strong_buy: ma20_gap>5% leads to lower 20D return",
            n_obs_a=len(vals_hi_gap),
            n_unique_stocks_a=len(set(stocks_hi)),
            n_obs_b=len(vals_lo_gap),
            n_unique_stocks_b=len(set(stocks_lo)),
            mean_a=round(float(np.mean(vals_hi_gap)), 4) if vals_hi_gap else None,
            mean_b=round(float(np.mean(vals_lo_gap)), 4) if vals_lo_gap else None,
            median_a=round(float(np.median(vals_hi_gap)), 4) if vals_hi_gap else None,
            median_b=round(float(np.median(vals_lo_gap)), 4) if vals_lo_gap else None,
            effect_size_d=round(d_h3, 4) if d_h3 is not None else None,
            p_value=round(p_h3, 4) if p_h3 is not None else None,
            test_name=test_h3,
            # H3 says high gap leads to LOWER return → mean_a should be < mean_b
            verdict=_verdict(
                p_h3,
                d_h3,
                (
                    (np.mean(vals_hi_gap) < np.mean(vals_lo_gap))
                    if vals_hi_gap and vals_lo_gap
                    else False
                ),
            ),
            caveat=_cluster_warning(len(set(stocks_hi))),
        )
    )

    # ── H4: vol_ratio > 1.0 → better 20D outcomes for buy+strong_buy ────────
    vals_hi_vol, stocks_hv, vals_lo_vol, stocks_lv = _split_groups(
        buy_sb_rows,
        lambda r: r["vol_ratio"] is not None and r["vol_ratio"] > 1.0,
        lambda r: r["vol_ratio"] is not None and r["vol_ratio"] <= 1.0,
        lambda r: r["return_20d"],
    )
    p_h4, test_h4 = _mann_whitney(vals_hi_vol, vals_lo_vol)
    d_h4 = _cohens_d(vals_hi_vol, vals_lo_vol)
    results.append(
        HypothesisResult(
            hypothesis_id="H4",
            description="buy+strong_buy: vol_ratio>1.0 leads to better 20D return",
            n_obs_a=len(vals_hi_vol),
            n_unique_stocks_a=len(set(stocks_hv)),
            n_obs_b=len(vals_lo_vol),
            n_unique_stocks_b=len(set(stocks_lv)),
            mean_a=round(float(np.mean(vals_hi_vol)), 4) if vals_hi_vol else None,
            mean_b=round(float(np.mean(vals_lo_vol)), 4) if vals_lo_vol else None,
            median_a=round(float(np.median(vals_hi_vol)), 4) if vals_hi_vol else None,
            median_b=round(float(np.median(vals_lo_vol)), 4) if vals_lo_vol else None,
            effect_size_d=round(d_h4, 4) if d_h4 is not None else None,
            p_value=round(p_h4, 4) if p_h4 is not None else None,
            test_name=test_h4,
            verdict=_verdict(
                p_h4,
                d_h4,
                (
                    (np.mean(vals_hi_vol) > np.mean(vals_lo_vol))
                    if vals_hi_vol and vals_lo_vol
                    else False
                ),
            ),
            caveat=_cluster_warning(len(set(stocks_hv))),
        )
    )

    # ── H5: bull regime → better 20D returns (all COMPUTED) ─────────────────
    vals_bull, stocks_bull, vals_notbull, stocks_nb = _split_groups(
        all_rows,
        lambda r: r["market_regime"] == "bull",
        lambda r: r["market_regime"] is not None and r["market_regime"] != "bull",
        lambda r: r["return_20d"],
    )
    p_h5, test_h5 = _mann_whitney(vals_bull, vals_notbull)
    d_h5 = _cohens_d(vals_bull, vals_notbull)
    results.append(
        HypothesisResult(
            hypothesis_id="H5",
            description="bull market_regime leads to better 20D returns vs non-bull",
            n_obs_a=len(vals_bull),
            n_unique_stocks_a=len(set(stocks_bull)),
            n_obs_b=len(vals_notbull),
            n_unique_stocks_b=len(set(stocks_nb)),
            mean_a=round(float(np.mean(vals_bull)), 4) if vals_bull else None,
            mean_b=round(float(np.mean(vals_notbull)), 4) if vals_notbull else None,
            median_a=round(float(np.median(vals_bull)), 4) if vals_bull else None,
            median_b=round(float(np.median(vals_notbull)), 4) if vals_notbull else None,
            effect_size_d=round(d_h5, 4) if d_h5 is not None else None,
            p_value=round(p_h5, 4) if p_h5 is not None else None,
            test_name=test_h5,
            verdict=_verdict(
                p_h5,
                d_h5,
                (
                    (np.mean(vals_bull) > np.mean(vals_notbull))
                    if vals_bull and vals_notbull
                    else False
                ),
            ),
            caveat=_cluster_warning(len(set(stocks_bull))),
        )
    )

    # ── H6: top quartile pt_score → better 20D return (buy+strong_buy) ──────
    sb_buy_with_pt = [
        r
        for r in buy_sb_rows
        if r["pt_score"] is not None and r["return_20d"] is not None
    ]
    if sb_buy_with_pt:
        pt_scores = [r["pt_score"] for r in sb_buy_with_pt]
        q75 = float(np.percentile(pt_scores, 75))
        vals_top_pt = [r["return_20d"] for r in sb_buy_with_pt if r["pt_score"] >= q75]
        stocks_top_pt = [r["stock_id"] for r in sb_buy_with_pt if r["pt_score"] >= q75]
        vals_bot_pt = [r["return_20d"] for r in sb_buy_with_pt if r["pt_score"] < q75]
        stocks_bot_pt = [r["stock_id"] for r in sb_buy_with_pt if r["pt_score"] < q75]
    else:
        vals_top_pt, stocks_top_pt, vals_bot_pt, stocks_bot_pt = [], [], [], []
        q75 = None

    p_h6, test_h6 = _mann_whitney(vals_top_pt, vals_bot_pt)
    d_h6 = _cohens_d(vals_top_pt, vals_bot_pt)
    results.append(
        HypothesisResult(
            hypothesis_id="H6",
            description=f"buy+strong_buy: pt_score top quartile (≥{q75:.1f}) predicts better 20D return",
            n_obs_a=len(vals_top_pt),
            n_unique_stocks_a=len(set(stocks_top_pt)),
            n_obs_b=len(vals_bot_pt),
            n_unique_stocks_b=len(set(stocks_bot_pt)),
            mean_a=round(float(np.mean(vals_top_pt)), 4) if vals_top_pt else None,
            mean_b=round(float(np.mean(vals_bot_pt)), 4) if vals_bot_pt else None,
            median_a=round(float(np.median(vals_top_pt)), 4) if vals_top_pt else None,
            median_b=round(float(np.median(vals_bot_pt)), 4) if vals_bot_pt else None,
            effect_size_d=round(d_h6, 4) if d_h6 is not None else None,
            p_value=round(p_h6, 4) if p_h6 is not None else None,
            test_name=test_h6,
            verdict=_verdict(
                p_h6,
                d_h6,
                (
                    (np.mean(vals_top_pt) > np.mean(vals_bot_pt))
                    if vals_top_pt and vals_bot_pt
                    else False
                ),
            ),
            caveat=_cluster_warning(len(set(stocks_top_pt))),
        )
    )

    # ── H7: top pt_score + low ma20_gap = better MAE/MFE ratio ──────────────
    # Composite condition: pt_score top 50% AND ma20_gap ≤ 5% (less chasing)
    good_condition_rows = [
        r
        for r in buy_sb_rows
        if r["pt_score"] is not None
        and r["ma20_gap"] is not None
        and r["mae_20d"] is not None
        and r["mfe_20d"] is not None
    ]
    if good_condition_rows:
        pt_med = float(np.median([r["pt_score"] for r in good_condition_rows]))

        def _rr(r):
            mae = r["mae_20d"]
            mfe = r["mfe_20d"]
            if mae is None or mfe is None or mae < 0.001:
                return None
            return mfe / mae

        vals_good_rr = [
            v
            for r in good_condition_rows
            if r["pt_score"] >= pt_med and r["ma20_gap"] <= 5.0
            if (v := _rr(r)) is not None
        ]
        stocks_good_rr = [
            r["stock_id"]
            for r in good_condition_rows
            if r["pt_score"] >= pt_med and r["ma20_gap"] <= 5.0
            if _rr(r) is not None
        ]
        vals_other_rr = [
            v
            for r in good_condition_rows
            if not (r["pt_score"] >= pt_med and r["ma20_gap"] <= 5.0)
            if (v := _rr(r)) is not None
        ]
        stocks_other_rr = [
            r["stock_id"]
            for r in good_condition_rows
            if not (r["pt_score"] >= pt_med and r["ma20_gap"] <= 5.0)
            if _rr(r) is not None
        ]
    else:
        vals_good_rr, stocks_good_rr, vals_other_rr, stocks_other_rr = [], [], [], []
        pt_med = None

    p_h7, test_h7 = _mann_whitney(vals_good_rr, vals_other_rr)
    d_h7 = _cohens_d(vals_good_rr, vals_other_rr)
    results.append(
        HypothesisResult(
            hypothesis_id="H7",
            description="buy+strong_buy: top pt_score + low ma20_gap (≤5%) = better MFE/MAE ratio",
            n_obs_a=len(vals_good_rr),
            n_unique_stocks_a=len(set(stocks_good_rr)),
            n_obs_b=len(vals_other_rr),
            n_unique_stocks_b=len(set(stocks_other_rr)),
            mean_a=round(float(np.mean(vals_good_rr)), 4) if vals_good_rr else None,
            mean_b=round(float(np.mean(vals_other_rr)), 4) if vals_other_rr else None,
            median_a=round(float(np.median(vals_good_rr)), 4) if vals_good_rr else None,
            median_b=(
                round(float(np.median(vals_other_rr)), 4) if vals_other_rr else None
            ),
            effect_size_d=round(d_h7, 4) if d_h7 is not None else None,
            p_value=round(p_h7, 4) if p_h7 is not None else None,
            test_name=test_h7,
            verdict=_verdict(
                p_h7,
                d_h7,
                (
                    (np.mean(vals_good_rr) > np.mean(vals_other_rr))
                    if vals_good_rr and vals_other_rr
                    else False
                ),
            ),
            caveat=_cluster_warning(len(set(stocks_good_rr))),
        )
    )

    conn.close()
    return results


def compute_summary_stats(db_path: str = "data/platform.db") -> dict:
    """Compute descriptive stats for the research report."""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    all_rows = _load_computed(cur)

    # Overall dataset
    total_computed = len(all_rows)
    buy_sb = [r for r in all_rows if r["trade_signal"] in ("buy", "strong_buy")]
    wait_rows = [r for r in all_rows if r["trade_signal"] == "wait"]

    def _stats(vals: List[float], label: str) -> dict:
        if not vals:
            return {f"{label}_n": 0}
        arr = np.array(vals)
        return {
            f"{label}_n": len(arr),
            f"{label}_mean": round(float(np.mean(arr)), 4),
            f"{label}_median": round(float(np.median(arr)), 4),
            f"{label}_std": round(float(np.std(arr, ddof=1)), 4),
            f"{label}_pct_positive": round(float(np.mean(arr > 0) * 100), 1),
        }

    summary = {
        "total_computed": total_computed,
        "total_data_short": None,
        "total_expired_no_entry": None,
    }

    # Count from DB directly
    cur.execute(
        "SELECT outcome_status, COUNT(*) FROM fs_outcome_research "
        "WHERE research_version=? GROUP BY outcome_status",
        [RESEARCH_VERSION],
    )
    for row in cur.fetchall():
        if row[0] == "DATA_SHORT":
            summary["total_data_short"] = row[1]
        elif row[0] == "EXPIRED_NO_ENTRY":
            summary["total_expired_no_entry"] = row[1]

    # Return distributions
    ret_20d_buy_sb = [r["return_20d"] for r in buy_sb if r["return_20d"] is not None]
    ret_20d_wait = [r["return_20d"] for r in wait_rows if r["return_20d"] is not None]
    ret_5d_buy_sb = [r["return_5d"] for r in buy_sb if r["return_5d"] is not None]
    ret_10d_buy_sb = [r["return_10d"] for r in buy_sb if r["return_10d"] is not None]
    alpha_20d_buy_sb = [r["alpha_20d"] for r in buy_sb if r["alpha_20d"] is not None]

    summary.update(_stats(ret_5d_buy_sb, "buy_sb_5d"))
    summary.update(_stats(ret_10d_buy_sb, "buy_sb_10d"))
    summary.update(_stats(ret_20d_buy_sb, "buy_sb_20d"))
    summary.update(_stats(ret_20d_wait, "wait_20d"))
    summary.update(_stats(alpha_20d_buy_sb, "buy_sb_alpha_20d"))

    # By signal type
    for sig in ("strong_buy", "buy", "wait", "reduce", "sell"):
        rows = [r for r in all_rows if r["trade_signal"] == sig]
        vals = [r["return_20d"] for r in rows if r["return_20d"] is not None]
        summary[f"n_computed_{sig}"] = len(vals)
        if vals:
            summary[f"mean_20d_{sig}"] = round(float(np.mean(vals)), 4)
            summary[f"median_20d_{sig}"] = round(float(np.median(vals)), 4)
            summary[f"pct_positive_{sig}"] = round(
                float(np.mean(np.array(vals) > 0) * 100), 1
            )

    # MAE/MFE for buy+strong_buy
    mae_vals = [r["mae_20d"] for r in buy_sb if r["mae_20d"] is not None]
    mfe_vals = [r["mfe_20d"] for r in buy_sb if r["mfe_20d"] is not None]
    if mae_vals:
        summary["buy_sb_mae_mean"] = round(float(np.mean(mae_vals)), 4)
        summary["buy_sb_mfe_mean"] = round(float(np.mean(mfe_vals)), 4)
        summary["buy_sb_mfe_mae_ratio"] = round(
            float(np.mean(mfe_vals)) / float(np.mean(mae_vals)), 3
        )

    # Stop/target hit rates (buy+strong_buy only)
    n_bs = len(buy_sb)
    n_stop = sum(
        1
        for r in buy_sb
        if r["stop_hit_date"] is not None and r["stop_target_ambiguous_date"] is None
    )
    n_t1 = sum(
        1
        for r in buy_sb
        if r["target1_hit_date"] is not None and r["stop_target_ambiguous_date"] is None
    )
    n_ambig = sum(1 for r in buy_sb if r["stop_target_ambiguous_date"] is not None)
    if n_bs > 0:
        summary["buy_sb_stop_hit_rate"] = round(n_stop / n_bs * 100, 1)
        summary["buy_sb_t1_hit_rate"] = round(n_t1 / n_bs * 100, 1)
        summary["buy_sb_ambiguous_rate"] = round(n_ambig / n_bs * 100, 1)

    # V2 approximation summary
    cur.execute(
        """SELECT v2_approx_outcome_status, COUNT(*) FROM fs_outcome_research
           WHERE outcome_status='COMPUTED' AND research_version=?
           AND trade_signal IN ('buy','strong_buy')
           GROUP BY v2_approx_outcome_status""",
        [RESEARCH_VERSION],
    )
    v2_distribution = dict(cur.fetchall())
    summary["v2_distribution"] = v2_distribution

    # Unique stocks
    unique_stocks_all = len(
        {r["stock_id"] for r in all_rows if r["return_20d"] is not None}
    )
    unique_stocks_buy_sb = len(
        {r["stock_id"] for r in buy_sb if r["return_20d"] is not None}
    )
    summary["unique_stocks_total_computed"] = unique_stocks_all
    summary["unique_stocks_buy_sb"] = unique_stocks_buy_sb

    # Cluster analysis: how many stocks appear on multiple dates?
    cur.execute(
        """SELECT stock_id, COUNT(DISTINCT trade_date) as n_dates
           FROM fs_outcome_research
           WHERE outcome_status='COMPUTED' AND research_version=?
           AND trade_signal IN ('buy','strong_buy')
           GROUP BY stock_id HAVING n_dates > 1""",
        [RESEARCH_VERSION],
    )
    multi_date_stocks = cur.fetchall()
    summary["buy_sb_stocks_multiple_dates"] = len(multi_date_stocks)

    conn.close()
    return summary
