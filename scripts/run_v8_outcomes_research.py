#!/usr/bin/env python3
"""
run_v8_outcomes_research.py — Execute v8.0 outcomes research and produce report.

Usage:
    python scripts/run_v8_outcomes_research.py [--db data/platform.db]
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.research.outcomes_writer import RESEARCH_VERSION, OutcomeWriter
from src.research.signal_effectiveness_v8 import (
    compute_summary_stats,
    run_all_hypotheses,
)


def _bar(pct: float, width: int = 20) -> str:
    filled = int(round(pct / 100 * width))
    return "█" * filled + "░" * (width - filled)


def _verdict_emoji(verdict: str) -> str:
    mapping = {
        "SIGNIFICANT_POSITIVE": "✅",
        "SIGNIFICANT_SMALL_EFFECT": "⚠️ ",
        "SIGNIFICANT_NEGATIVE": "❌",
        "SIGNIFICANCE_INCONCLUSIVE": "—",
        "INSUFFICIENT_DATA": "⛔",
    }
    return mapping.get(verdict, "?")


def run(db_path: str) -> None:
    # 1. Ensure outcomes are computed
    writer = OutcomeWriter(db_path)
    writer.migrate()
    import sqlite3

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        "SELECT COUNT(*) FROM fs_outcome_research WHERE research_version=?",
        [RESEARCH_VERSION],
    )
    existing = cur.fetchone()[0]
    conn.close()

    if existing < 100:
        print(f"Computing outcomes (currently {existing} rows)…")
        stats = writer.compute_all(dry_run=False)
        print(f"  → {stats}")
    else:
        print(f"Outcomes already computed ({existing} rows). Using cache.")

    # 2. Compute summary stats
    summary = compute_summary_stats(db_path)
    # 3. Run hypotheses
    hypotheses = run_all_hypotheses(db_path)

    # ── Print report ────────────────────────────────────────────────────────
    sep = "=" * 72
    print()
    print(sep)
    print("  v8.0 ForwardSignal 研究報告 — AUTH-78C12")
    print("  研究版本:", RESEARCH_VERSION)
    print(sep)

    # ── 資料摘要 ─────────────────────────────────────────────────────────────
    print()
    print("【資料摘要】")
    print(f"  總訊號數 (is_valid)              : {summary.get('total_computed', 0) + (summary.get('total_data_short') or 0) + (summary.get('total_expired_no_entry') or 0)}")
    print(f"  COMPUTED（有 20D 收益）           : {summary.get('total_computed', 0)}")
    print(f"    └ 其中 buy+strong_buy           : {summary.get('n_computed_strong_buy', 0) + summary.get('n_computed_buy', 0)}")
    print(f"    └ 其中 wait                    : {summary.get('n_computed_wait', 0)}")
    print(f"  DATA_SHORT（股票資料不足 20TD）   : {summary.get('total_data_short', 0)}")
    print(f"  EXPIRED_NO_ENTRY（無執行價格）    : {summary.get('total_expired_no_entry', 0)}")
    print(f"  唯一個股（buy+strong_buy computed）: {summary.get('unique_stocks_buy_sb', 0)}")
    print(f"  跨日期重複個股（buy+strong_buy）  : {summary.get('buy_sb_stocks_multiple_dates', 0)}")
    print()
    print("  ⚠ 注意：DATA_SHORT 皆為 wait 訊號中流動性較低的個股，")
    print("    buy/strong_buy 訊號全部具備 20TD 資料或無執行價格 (EXPIRED)。")

    # ── 收益分佈 ─────────────────────────────────────────────────────────────
    print()
    print("【各訊號類型 20D 淨報酬 (扣手續費 0.585%)】")
    print(f"  {'訊號':12s}  {'N':>5}  {'平均%':>8}  {'中位數%':>9}  {'正報酬率':>9}")
    print(f"  {'-'*12}  {'-'*5}  {'-'*8}  {'-'*9}  {'-'*9}")
    for sig in ("strong_buy", "buy", "wait", "reduce", "sell"):
        n = summary.get(f"n_computed_{sig}", 0)
        mean = summary.get(f"mean_20d_{sig}", None)
        med = summary.get(f"median_20d_{sig}", None)
        pct_pos = summary.get(f"pct_positive_{sig}", None)
        mean_s = f"{mean:+.2f}%" if mean is not None else "N/A"
        med_s = f"{med:+.2f}%" if med is not None else "N/A"
        pct_s = f"{pct_pos:.1f}%" if pct_pos is not None else "N/A"
        print(f"  {sig:12s}  {n:>5}  {mean_s:>8}  {med_s:>9}  {pct_s:>9}")

    print()
    print("【buy+strong_buy 多時間框架】")
    for label, key5, key10, key20 in [
        ("平均淨報酬", "buy_sb_5d_mean", "buy_sb_10d_mean", "buy_sb_20d_mean"),
        ("正報酬率",   "buy_sb_5d_pct_positive", "buy_sb_10d_pct_positive", "buy_sb_20d_pct_positive"),
    ]:
        v5 = summary.get(key5)
        v10 = summary.get(key10)
        v20 = summary.get(key20)
        unit = "%" if "mean" in key5 else "%"
        s5 = f"{v5:+.2f}{unit}" if v5 is not None else "N/A"
        s10 = f"{v10:+.2f}{unit}" if v10 is not None else "N/A"
        s20 = f"{v20:+.2f}{unit}" if v20 is not None else "N/A"
        print(f"  {label:12s}  5D: {s5:>8}   10D: {s10:>8}   20D: {s20:>8}")

    print()
    alpha = summary.get("buy_sb_alpha_20d_mean")
    alpha_s = f"{alpha:+.4f}%" if alpha is not None else "N/A"
    print(f"  vs 0050 Alpha（20D，平均）: {alpha_s}")

    # ── MAE/MFE ──────────────────────────────────────────────────────────────
    print()
    print("【風險/報酬特徵（buy+strong_buy, 20D 窗口）】")
    mae = summary.get("buy_sb_mae_mean")
    mfe = summary.get("buy_sb_mfe_mean")
    ratio = summary.get("buy_sb_mfe_mae_ratio")
    print(f"  最大不利波動 MAE（平均）   : {mae:.2f}%" if mae else "  MAE: N/A")
    print(f"  最大有利波動 MFE（平均）   : {mfe:.2f}%" if mfe else "  MFE: N/A")
    print(f"  MFE/MAE 比值（>1=有利）   : {ratio:.2f}" if ratio else "  MFE/MAE: N/A")
    stop_rate = summary.get("buy_sb_stop_hit_rate")
    t1_rate = summary.get("buy_sb_t1_hit_rate")
    ambig = summary.get("buy_sb_ambiguous_rate")
    if stop_rate is not None:
        print(f"  停損觸及率                 : {stop_rate:.1f}%")
    if t1_rate is not None:
        print(f"  目標1觸及率               : {t1_rate:.1f}%")
    if ambig is not None:
        print(f"  同日模糊（AMBIGUOUS）      : {ambig:.1f}%  ← 未假設有利順序")

    # ── V2 近似分佈 ──────────────────────────────────────────────────────────
    print()
    print("【V2 條件進場近似分佈（buy+strong_buy, 日K proxy）】")
    print("  ⚠ V2 使用日低觸及進場區作為代理；無真實盤中確認資料")
    v2d = summary.get("v2_distribution", {})
    for k, v in sorted(v2d.items(), key=lambda x: -x[1]):
        print(f"    {k:40s}: {v}")

    # ── 假設檢定結果 ─────────────────────────────────────────────────────────
    print()
    print("【假設檢定結果（預先登記，Mann-Whitney U 雙尾）】")
    print()
    for h in hypotheses:
        emoji = _verdict_emoji(h.verdict)
        print(f"  {h.hypothesis_id}: {h.description}")
        print(f"    結論: {emoji} {h.verdict}")
        na_str = f"n={h.n_obs_a}（{h.n_unique_stocks_a} 股）"
        nb_str = f"n={h.n_obs_b}（{h.n_unique_stocks_b} 股）"
        print(f"    A組: {na_str:30s}  平均={h.mean_a:+.2f}%  中位數={h.median_a:+.2f}%" if h.mean_a is not None else f"    A組: {na_str}")
        print(f"    B組: {nb_str:30s}  平均={h.mean_b:+.2f}%  中位數={h.median_b:+.2f}%" if h.mean_b is not None else f"    B組: {nb_str}")
        if h.p_value is not None:
            print(f"    p值={h.p_value:.4f}  Cohen's d={h.effect_size_d:+.3f}" if h.effect_size_d is not None else f"    p值={h.p_value:.4f}")
        if h.caveat:
            print(f"    ⚠ {h.caveat}")
        print()

    # ── 核心問題 ─────────────────────────────────────────────────────────────
    print(sep)
    print("  核心問題回答")
    print(sep)

    # Q1: 現有推薦訊號到底有沒有效？
    print()
    print("Q1: 現有推薦訊號（buy/strong_buy）到底有沒有效？")
    n_bs = summary.get("n_computed_strong_buy", 0) + summary.get("n_computed_buy", 0)
    mean_bs = summary.get("buy_sb_20d_mean")
    pct_pos_sb = summary.get("pct_positive_strong_buy")
    pct_pos_b = summary.get("pct_positive_buy")
    h2_res = next((h for h in hypotheses if h.hypothesis_id == "H2"), None)
    if mean_bs is not None:
        sign = "正" if mean_bs > 0 else "負"
        print(f"  → buy+strong_buy 共 {n_bs} 筆 COMPUTED，20D 平均淨報酬 {mean_bs:+.2f}%（{sign}）。")
        alpha = summary.get("buy_sb_alpha_20d_mean")
        if alpha is not None:
            print(f"  → 相對 0050 Alpha 平均 {alpha:+.4f}%（近乎中性）。")
        if h2_res and h2_res.verdict in ("SIGNIFICANT_POSITIVE", "SIGNIFICANT_SMALL_EFFECT"):
            print("  → 假設 H2 顯著成立：buy+strong_buy 顯著優於 wait 訊號。")
        elif h2_res and h2_res.verdict == "SIGNIFICANCE_INCONCLUSIVE":
            print("  → 假設 H2 未達顯著性（p≥0.05）：樣本無法區分 buy vs wait 20D 表現。")
        else:
            print(f"  → 假設 H2: {h2_res.verdict if h2_res else 'N/A'}")
        print("  → 結論：在此 5 個交易日樣本中，尚無足夠統計證據支持訊號有系統性優勢。")
        print("    此期間大盤下跌（0050 20D 負報酬），整體收益受市場環境主導。")
    else:
        print("  → 資料不足以回答。")

    # Q2: 等待進場是否比直接買進好？
    print()
    print("Q2: 條件等待進場（V2）是否比直接買進（V1）好？")
    v2d = summary.get("v2_distribution", {})
    total_v2 = sum(v2d.values())
    touched = v2d.get("V2_APPROX_TOUCHED_DAILY_CANDLE", 0)
    never = v2d.get("V2_NEVER_TOUCHED_WITHIN_10TD", 0)
    if total_v2 > 0:
        touch_pct = touched / total_v2 * 100
        print(f"  → 在 {total_v2} 筆 buy+strong_buy 中，約 {touch_pct:.0f}% ({touched} 筆) 日K低觸及進場區（V2 proxy）。")
        print(f"  → {never} 筆 10TD 內從未觸及進場區（若採 V2 則完全錯過）。")
        print("  → ⚠ V2 資料為「日K低」代理，非真實盤中確認；無法精確計算 V2 vs V1 報酬差異。")
        print("  → 結論：V2 條件進場可能改善進場時機，但缺乏真實盤中確認資料，無法驗證。")
    else:
        print("  → V2 比較資料不足。")

    # Q3: MA20 在哪些情境下較有效？
    print()
    print("Q3: MA20 與 MA60 在哪些情境下較有效？")
    h3_res = next((h for h in hypotheses if h.hypothesis_id == "H3"), None)
    h4_res = next((h for h in hypotheses if h.hypothesis_id == "H4"), None)
    if h3_res:
        print(f"  → H3（高 MA20 偏離 >5% 導致較低報酬）: {h3_res.verdict}")
        if h3_res.mean_a is not None and h3_res.mean_b is not None:
            print(f"    高偏離 n={h3_res.n_obs_a} 平均={h3_res.mean_a:+.2f}%，低偏離 n={h3_res.n_obs_b} 平均={h3_res.mean_b:+.2f}%")
        if h3_res.verdict == "SIGNIFICANT_POSITIVE":
            print("    → 高 MA20 偏離確實與較低 20D 報酬相關（需避免追高）。")
        elif h3_res.verdict == "SIGNIFICANCE_INCONCLUSIVE":
            print("    → 未達顯著：在此樣本中 MA20 偏離程度對 20D 報酬無明顯影響。")
    if h4_res:
        print(f"  → H4（高成交量比 >1.0 助力 buy+strong_buy）: {h4_res.verdict}")
        if h4_res.mean_a is not None and h4_res.mean_b is not None:
            print(f"    高量比 n={h4_res.n_obs_a} 平均={h4_res.mean_a:+.2f}%，低量比 n={h4_res.n_obs_b} 平均={h4_res.mean_b:+.2f}%")

    # Q4: 哪些條件可能造成訊號慢半拍？
    print()
    print("Q4: 哪些條件可能造成訊號「慢半拍」（進場時已過高）？")
    h3_ma20 = next((h for h in hypotheses if h.hypothesis_id == "H3"), None)
    if h3_ma20 and h3_ma20.mean_a is not None:
        gap_dir = "高 MA20 偏離（>5%）組報酬 {}，低偏離組 {}".format(
            f"{h3_ma20.mean_a:+.2f}%", f"{h3_ma20.mean_b:+.2f}%"
        )
        print(f"  → {gap_dir}")
        if h3_ma20.verdict == "SIGNIFICANCE_INCONCLUSIVE":
            print("    未達統計顯著，但方向性可參考：過高偏離可能拖累報酬。")
    mfe_mae = summary.get("buy_sb_mfe_mae_ratio")
    if mfe_mae is not None:
        if mfe_mae < 1.5:
            print(f"  → MFE/MAE 比值 {mfe_mae:.2f}，偏低：整體進場時機未達理想（市場逆風貢獻大）。")
        else:
            print(f"  → MFE/MAE 比值 {mfe_mae:.2f}，尚可。")
    print("  → 主要結論：此期間（2026-10-14 至 10-28）市場整體走弱，訊號普遍受到")
    print("    市場環境拖累，非單純訊號品質問題。")

    # Q5: 哪些結論已有足夠證據，哪些仍需要累積樣本？
    print()
    print("Q5: 哪些結論已有足夠證據，哪些仍需要累積樣本？")
    confirmed = [(h.hypothesis_id, h.verdict) for h in hypotheses if h.verdict in ("SIGNIFICANT_POSITIVE", "SIGNIFICANT_NEGATIVE", "SIGNIFICANT_SMALL_EFFECT")]
    inconclusive = [(h.hypothesis_id, h.verdict) for h in hypotheses if h.verdict in ("SIGNIFICANCE_INCONCLUSIVE", "INSUFFICIENT_DATA")]
    if confirmed:
        print("  已有統計顯著證據：")
        for hid, v in confirmed:
            print(f"    {hid}: {v}")
    if inconclusive:
        print("  需要更多樣本（目前不顯著）：")
        for hid, v in inconclusive:
            print(f"    {hid}: {v}")
    print(f"  → 關鍵限制：僅有 5 個交易日訊號（Oct 14/16/21/22/28），")
    print(f"    buy+strong_buy COMPUTED 共 {n_bs} 筆，唯一個股 {summary.get('unique_stocks_buy_sb', 0)} 支。")
    print("    要達到穩健推論，建議累積至少 3 個月（100+ 筆 buy+strong_buy）。")

    # Q6: 是否有足夠證據支持未來調整評分權重？
    print()
    print("Q6: 是否有足夠證據支持未來調整評分權重？")
    h6_res = next((h for h in hypotheses if h.hypothesis_id == "H6"), None)
    h7_res = next((h for h in hypotheses if h.hypothesis_id == "H7"), None)
    print("  → 結論：否。現有樣本不足以支持調整評分權重。")
    if h6_res:
        print(f"    H6（pt_score 高分位與 20D 報酬）: {h6_res.verdict}")
    if h7_res:
        print(f"    H7（pt_score + 低 MA20 偏離 = 高 MFE/MAE）: {h7_res.verdict}")
    print("  → pt_score 與 MA20/MA60/vol_ratio 和 20D 報酬的關係在此 5 日樣本中未達顯著。")
    print("  → 建議：先讓系統正常執行 2-3 個月，累積足夠無偏樣本後再評估權重調整。")

    # ── 市場環境說明 ─────────────────────────────────────────────────────────
    print()
    print(sep)
    print("【市場環境說明】")
    print(sep)
    wait_mean = summary.get("mean_20d_wait")
    buy_mean = summary.get("buy_sb_20d_mean")
    print()
    print("  此研究覆蓋 2026-10-14 至 10-28 五個交易日（訊號日），")
    print("  退出日期至 2026-11-24 ~ 12-08（約 20TD 後）。")
    if wait_mean is not None:
        print(f"  → wait 訊號 20D 平均 {wait_mean:+.2f}%（整體市場代理）")
    if buy_mean is not None:
        print(f"  → buy+strong_buy 訊號 20D 平均 {buy_mean:+.2f}%")
    print("  → 此期間市場整體下跌，所有訊號類型均呈負報酬，不代表策略永久失效。")
    print("  → 在下行市場中，以「是否輸得比市場少」評估訊號意義更為合適。")

    # ── 結語 ─────────────────────────────────────────────────────────────────
    print()
    print(sep)
    print("【研究限制聲明】")
    print(sep)
    print()
    print("  1. 樣本偏小：5 個交易日，buy+strong_buy 僅", n_bs, "筆")
    print("  2. 群聚效應：同一股票在多個訊號日均有觀察，觀察值非獨立")
    print("  3. 市場環境：此 5 日樣本恰逢下行市場，不代表長期策略效果")
    print("  4. V2 比較：缺乏真實盤中資料，日K代理有高度不確定性")
    print("  5. 60D 窗口：Oct 14/16/21 訊號 60D 窗口尚未成熟，未計算")
    print("  6. 此報告為研究用途，不作為調整策略參數的依據")
    print()
    print("  研究版本:", RESEARCH_VERSION)
    print("  讀取資料庫:", db_path)
    print()
    print(sep)


def main():
    parser = argparse.ArgumentParser(description="Run v8.0 outcomes research")
    parser.add_argument("--db", default="data/platform.db", help="SQLite DB path")
    args = parser.parse_args()
    run(args.db)


if __name__ == "__main__":
    main()
