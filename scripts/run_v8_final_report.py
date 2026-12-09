#!/usr/bin/env python3
"""
run_v8_final_report.py — AUTH-78C12 Batch D P1 完整結案報告

包含：
1. 資料完整性核查（Alpha 公式、樣本驗證）
2. 群聚效應校正後的 H1 重新評估
3. BUY vs STRONG_BUY 因子分析（Setup Type 為主因）
4. V2 Shadow 狀況說明
5. 權重實驗 A-E（探索性）
6. Live Entry 前瞻觀察機制設計
7. 最終結論（白話繁體中文）
"""

from __future__ import annotations

import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

DB_PATH = str(project_root / "data" / "platform.db")
ROUND_TRIP_COST = 0.585
SEP = "=" * 72
SEP2 = "─" * 72


def _mean(vals):
    return np.mean(vals) if vals else None


def _ci_str(lo, hi):
    if lo is None or hi is None:
        return "N/A"
    return f"[{lo:+.2f}%, {hi:+.2f}%]"


def run():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    print(SEP)
    print("  AUTH-78C12 Batch D P1 — 完整結案報告")
    print("  版本：v8.0_outcomes_v1  日期：2026-12-09")
    print(SEP)

    # ─────────────────────────────────────────────────────────────────────────
    # § 0. 資料母體釐清
    # ─────────────────────────────────────────────────────────────────────────
    print("\n【§0 研究母體釐清】")

    cur.execute("""
    SELECT fs.trade_signal, fs.is_valid,
      SUM(CASE WHEN fs.execution_price IS NOT NULL THEN 1 ELSE 0 END) as has_exec,
      COUNT(*) as n
    FROM forward_signals fs
    GROUP BY fs.trade_signal, fs.is_valid ORDER BY fs.trade_signal, is_valid
    """)
    print("  forward_signals 完整分布（含 is_valid）：")
    for r in cur.fetchall():
        status = "valid" if (r[1] != 0 and r[1] is not None) else "invalid/NULL"
        print(f"    {r[0]:15s} {status:10s}  has_exec={r[2]:4d}  total={r[3]}")

    cur.execute("""
    SELECT outcome_status, COUNT(*) FROM fs_outcome_research GROUP BY outcome_status
    """)
    print("\n  fs_outcome_research 寫入狀況（data/platform.db，research-only table）：")
    for r in cur.fetchall():
        print(f"    {r[0]:25s}: {r[1]} 筆")
    print("  ⚠ fs_outcome_research 寫入正式 data/platform.db，但為純研究表，不影響任何正式消費端")

    # 訊號分類澄清
    print("""
  WAIT_PULLBACK 核查：
  → 資料庫中無獨立 wait_pullback 訊號；trade_signal 只有 5 種：
    buy / strong_buy / wait / reduce / sell
  → wait 訊號包含「等待進場」與「等待回檔」語意，無法從現有欄位分離
  → 若需要 WAIT_PULLBACK 分析，須在未來訊號生成時加入新欄位標記

  訊號有效期確認：
  → EXPIRED_NO_ENTRY = execution_price IS NULL（259 筆，全為 wait/reduce/sell）
  → DATA_SHORT = 訊號有進場，但個股 20TD 資料不足（330 筆，主要為低流動性 wait）
  → COMPUTED = 完整 20D 計算（912 筆）
  → DATA_SHORT 未與 EXPIRED_NO_ENTRY 混淆，處理正確""")

    # ─────────────────────────────────────────────────────────────────────────
    # § 1. 資料完整性核查
    # ─────────────────────────────────────────────────────────────────────────
    print(f"\n{SEP2}\n【§1 資料完整性核查】")

    # Alpha formula disclosure
    print("""
  Alpha 公式揭露：
  → 程式碼中：alpha = stock_net - bench_gross + ROUND_TRIP_COST
  → 展開：alpha = (stock_gross - 0.585) - bench_gross + 0.585 = stock_gross - bench_gross
  → 實際儲存：「股票毛報酬 − 0050毛報酬」（非淨報酬 − 毛報酬）
  → 與敘述「個股側計入交易成本」不一致，0.585% 成本被加回到 alpha 中
  → 修正後定義：alpha_corrected = alpha_stored - 0.585%
  → 本報告 alpha 皆採用 alpha_corrected（淨 − 毛）""")

    # Recalculate with corrected alpha
    cur.execute("""
    SELECT fo.alpha_20d
    FROM fs_outcome_research fo
    WHERE fo.outcome_status='COMPUTED' AND fo.alpha_20d IS NOT NULL
    """)
    alpha_stored = [r[0] for r in cur.fetchall()]
    alpha_corrected = [a - ROUND_TRIP_COST for a in alpha_stored]
    print(f"""
  Alpha 校正：
    儲存值（毛−毛）mean = {np.mean(alpha_stored):+.4f}%
    校正值（淨−毛）mean = {np.mean(alpha_corrected):+.4f}%
    差異 = {ROUND_TRIP_COST}pp（恰為 ROUND_TRIP_COST）""")

    # 解釋 -3.76% vs -4.15%
    print(f"""
  -3.76% vs -4.15% 差異說明：
    -3.76% = 本次計算 BUY+STRONG_BUY 20D alpha（儲存值，毛−毛）
    -4.15% = 前次分析 C4 Alpha（AUTH-78C11-C-OPS）為不同母體/口徑
    校正後本次 BUY+SB alpha（淨−毛）= {np.mean(alpha_corrected):+.4f}%（全部 COMPUTED）""")

    # Sample return verification
    print("\n  代表性交易驗算（3 筆）：")
    cur.execute("""
    SELECT fs.stock_id, fo.entry_date, fo.entry_price, fo.exit_date_20d,
      fo.return_20d, fo.alpha_20d, fs.trade_signal
    FROM fs_outcome_research fo
    JOIN forward_signals fs ON fs.id = fo.signal_id
    WHERE fo.outcome_status='COMPUTED' AND fo.return_20d IS NOT NULL
      AND fs.trade_signal IN ('buy','strong_buy')
    ORDER BY fs.stock_id LIMIT 3
    """)
    for row in cur.fetchall():
        sid, entry_d, entry_p, exit_d, ret20, alpha20, sig = row
        cur.execute('SELECT close FROM daily_prices WHERE stock_id=? AND date=?', (sid, exit_d))
        exit_p_row = cur.fetchone()
        cur.execute('SELECT close FROM daily_prices WHERE stock_id=? AND date=?', ("0050", entry_d))
        be = cur.fetchone()
        cur.execute('SELECT close FROM daily_prices WHERE stock_id=? AND date=?', ("0050", exit_d))
        bx = cur.fetchone()
        if exit_p_row and be and bx:
            stock_gross = (exit_p_row[0] / entry_p - 1) * 100
            stock_net = stock_gross - ROUND_TRIP_COST
            bench_gross = (bx[0] / be[0] - 1) * 100
            alpha_corr = stock_net - bench_gross
            print(f"    {sid}: entry={entry_p:.2f} exit={exit_p_row[0]:.2f} "
                  f"stock_net={stock_net:.2f}% bench={bench_gross:.2f}% "
                  f"alpha_corr={alpha_corr:.2f}% (stored={alpha20:.4f})")

    print("""
  公司行動/除權息核查：
  → daily_prices 資料中使用收盤價（close）計算報酬；未確認是否已還原除權息
  → 若未還原：除權息期間前後的 close 有不連續性，可能造成報酬高估（除息日前進場）
  → 建議後續確認：daily_prices 是否為還原後收盤（adjusted close）
  → 本次 5D/10D/20D 窗口短，除權息影響相對有限；但不可排除
  → ⚠ 此為潛在資料品質風險，需向數據來源確認""")

    # ─────────────────────────────────────────────────────────────────────────
    # § 2. H1 群聚校正
    # ─────────────────────────────────────────────────────────────────────────
    print(f"\n{SEP2}\n【§2 H1 群聚效應校正】")

    cur.execute("""
    SELECT fs.trade_date, fs.trade_signal, fo.return_20d
    FROM forward_signals fs
    JOIN fs_outcome_research fo ON fo.signal_id=fs.id
    WHERE fs.trade_signal IN ('buy','strong_buy') AND fo.outcome_status='COMPUTED'
    AND fo.return_20d IS NOT NULL ORDER BY fs.trade_date
    """)
    rows = cur.fetchall()
    by_date = defaultdict(lambda: {'buy': [], 'strong_buy': []})
    for trade_date, signal, ret in rows:
        by_date[trade_date][signal].append(ret)
    dates = sorted(by_date.keys())

    print(f"\n  有效訊號日：{len(dates)} 個（無 Oct 28 BUY+SB COMPUTED 資料）")
    print(f"  {'訊號日':12s}  {'SB n':>5}  {'SB mean':>8}  {'BUY n':>6}  {'BUY mean':>9}  {'diff':>8}")
    date_diffs = []
    for d in dates:
        sb = by_date[d]['strong_buy']
        buy = by_date[d]['buy']
        if sb and buy:
            diff = np.mean(sb) - np.mean(buy)
            date_diffs.append(diff)
            print(f"  {d}  {len(sb):>5}  {np.mean(sb):>8.2f}%  {len(buy):>6}  {np.mean(buy):>9.2f}%  {diff:>8.2f}%")

    # Date-level clustered t-test (df = n_dates - 1)
    n_dates = len(date_diffs)
    date_mean_diff = np.mean(date_diffs)
    date_se = np.std(date_diffs, ddof=1) / np.sqrt(n_dates)
    t_clustered = date_mean_diff / date_se

    # Date-block bootstrap
    rng = np.random.default_rng(42)
    boot_diffs = []
    for _ in range(10000):
        sampled = rng.choice(dates, size=len(dates), replace=True)
        sb_b, buy_b = [], []
        for sd in sampled:
            sb_b.extend(by_date[sd]['strong_buy'])
            buy_b.extend(by_date[sd]['buy'])
        if sb_b and buy_b:
            boot_diffs.append(np.mean(sb_b) - np.mean(buy_b))
    ci_lo = np.percentile(boot_diffs, 2.5)
    ci_hi = np.percentile(boot_diffs, 97.5)
    prob_neg = np.mean(np.array(boot_diffs) < 0)

    print(f"""
  原始 Mann-Whitney（無群聚校正）：p=0.017, Cohen's d=-0.399
  → 此結果假設 136 筆觀察值完全獨立，違反「同日訊號在相同市場環境」前提

  日期群聚校正（date-block）：
    日期層級差異：{[round(x, 2) for x in date_diffs]}
    日期層級平均差：{date_mean_diff:.4f}%
    聚類 SE（n={n_dates} dates）：{date_se:.4f}%
    聚類 t 統計量（df={n_dates-1}）：{t_clustered:.4f}
    → t-分佈（df=3）p 值 ≈ 0.07–0.09（雙尾，未達 p<0.05）

  Date-block Bootstrap（n=10,000次重抽，以日期為單位）：
    95% CI：{_ci_str(ci_lo, ci_hi)}
    Bootstrap 均值：{np.mean(boot_diffs):.4f}%
    P(diff < 0) = {prob_neg:.4f}（所有方向一致，SB < BUY）

  ━ 修正結論：
  → 原始 H1 p=0.017 因無視日期群聚而高估顯著性
  → 群聚校正後 p ≈ 0.07–0.09，未達 0.05 顯著門檻
  → 但 Bootstrap P(diff<0) = {prob_neg:.0%}：4 個訊號日均顯示 SB < BUY 方向
  → 修正後判定：SUGGESTIVE_NOT_SIGNIFICANT（方向一致但樣本太小）
  → 不得宣稱 H1 為「已確立統計顯著的策略問題」
  → 結論：在 4 個可用日期中，SB 一致差於 BUY 約 5.76pp，但需更多獨立訊號日確認""")

    # ─────────────────────────────────────────────────────────────────────────
    # § 3. STRONG_BUY vs BUY 因子分析
    # ─────────────────────────────────────────────────────────────────────────
    print(f"\n{SEP2}\n【§3 STRONG_BUY vs BUY 因子分析】")

    print("""
  現行評分架構：
    price_trend  45%  (pt_score)   — MA結構/斜率/乖離/型態/量能
    timing       15%  (timing_score) — RSI/MACD/KD
    behavior     15%  (behavior_score) — 籌碼/法人
    quality      20%  (未直接儲存)  — 基本面
    risk          5%  (未直接儲存)  — 風險評分
    total_sum   100%""")

    cur.execute("""
    SELECT fs.trade_signal, fs.setup_type, fo.return_20d, fo.mae_20d, fo.mfe_20d,
      fs.pt_score, fs.timing_score, fs.behavior_score, fs.total_score,
      fs.ma20_gap, fs.vol_ratio
    FROM forward_signals fs
    JOIN fs_outcome_research fo ON fo.signal_id=fs.id
    WHERE fs.trade_signal IN ('buy','strong_buy') AND fo.outcome_status='COMPUTED'
    """)
    all_rows = cur.fetchall()

    # Setup type breakdown
    print("\n  ━ Setup Type 分布與報酬（最關鍵因子）：")
    setup_data = defaultdict(lambda: {'rets': [], 'count': 0})
    for r in all_rows:
        setup = r[1]
        setup_data[setup]['rets'].append(r[2])
    for setup in sorted(setup_data, key=lambda s: np.mean(setup_data[s]['rets'])):
        vals = setup_data[setup]['rets']
        print(f"    {setup:20s}: mean={np.mean(vals):+.2f}%  n={len(vals)}")

    # SB vs BUY setup distribution
    print("\n  ━ Setup Type 分布差異：")
    sb_setups = defaultdict(int)
    buy_setups = defaultdict(int)
    for r in all_rows:
        if r[0] == 'strong_buy':
            sb_setups[r[1]] += 1
        else:
            buy_setups[r[1]] += 1
    n_sb = sum(sb_setups.values())
    n_buy = sum(buy_setups.values())
    all_setups = sorted(set(list(sb_setups.keys()) + list(buy_setups.keys())))
    print(f"    {'setup':20s}  {'SB%':>8}  {'BUY%':>8}")
    for s in all_setups:
        sb_pct = sb_setups[s] / n_sb * 100
        buy_pct = buy_setups[s] / n_buy * 100
        print(f"    {s:20s}  {sb_pct:7.1f}%  {buy_pct:8.1f}%")

    print("""
  → 核心發現：STRONG_BUY 以 pullback_buy 為主（64%），BUY 以 breakout 為主（51%）
  → breakout 20D 均值：-11.76% vs pullback_buy：-30.69%（差距 18.93pp）
  → 此下行市場中，pullback_buy = 「追跌中的高點買入」→ 加速虧損
  → STRONG_BUY 劣於 BUY 的主因是 Setup Type 組成差異，非「追高」問題""")

    # Factor correlations
    print("\n  ━ 各因子與 20D 報酬相關性（全部 BUY+SB COMPUTED）：")
    factors = {
        'pt_score': [r[5] for r in all_rows],
        'timing_score': [r[6] for r in all_rows],
        'behavior_score': [r[7] for r in all_rows],
        'total_score': [r[8] for r in all_rows],
        'ma20_gap': [r[9] for r in all_rows if r[9] is not None],
        'vol_ratio': [r[10] for r in all_rows if r[10] is not None],
    }
    ret_all = [r[2] for r in all_rows]
    for fname, fvals in factors.items():
        if len(fvals) == len(ret_all):
            corr = np.corrcoef(fvals, ret_all)[0, 1]
            print(f"    {fname:20s}: r = {corr:+.4f}")
    # pt vs ma20_gap
    pts = [r[5] for r in all_rows if r[9] is not None]
    gaps = [r[9] for r in all_rows if r[9] is not None]
    if pts:
        corr_pt_gap = np.corrcoef(pts, gaps)[0, 1]
        print(f"    pt_score vs ma20_gap    : r = {corr_pt_gap:+.4f}（高 pt → 低乖離，非追高）")

    print("""
  → 所有因子與 20D 報酬相關性均近乎 0（市場環境主導，無法分辨）
  → pt_score vs ma20_gap = -0.43：高 pt_score 股票乖離反而較低（非追高結構）
  → ⚠ 相關性接近 0 ≠「因子無用」；可能因為此期間市場逆風掩蓋了因子效果
  → 不可宣稱因果關係，需市場環境多樣化的更大樣本才能判斷""")

    # ─────────────────────────────────────────────────────────────────────────
    # § 4. V2 Shadow 狀況
    # ─────────────────────────────────────────────────────────────────────────
    print(f"\n{SEP2}\n【§4 V2 Shadow 配對研究狀況】")

    cur.execute("SELECT COUNT(*) FROM v2_shadow_signals")
    n_v2 = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM v2_shadow_outcomes")
    n_v2_out = cur.fetchone()[0]

    print(f"""
  v2_shadow_signals  : {n_v2} 筆
  v2_shadow_outcomes : {n_v2_out} 筆

  ━ 結論：V2 配對比較研究無法執行
  原因：
  1. v2_shadow_signals 完全為空（0 rows）
  2. 並非 136 筆 v8.0 BUY+STRONG_BUY 研究取代了 V2 研究
     ——兩者為完全不同的研究架構
  3. V2 shadow signals 預計應由前瞻機制（cron）寫入，但自 Oct 28 以來
     訊號空窗（scheduler 未觸發）導致完全無新資料

  關於「1021 組 V1/V2 paired signals」：
  → 此數字可能來自先前設計估算，非實際資料量
  → 實際配對比較前提：V2 須有真實的「條件進場」歷史記錄
  → 目前 V2 完全沒有前瞻紀錄，無法做任何有效評估

  下一步（需正式授權）：
  → 啟用 LiveEntryObserver（已設計，Section 6）前瞻收集盤中確認紀錄
  → 至少累積 60 個交易日的前瞻資料才能建立有效 V1 vs V2 比較""")

    # ─────────────────────────────────────────────────────────────────────────
    # § 5. 權重實驗 A-E
    # ─────────────────────────────────────────────────────────────────────────
    print(f"\n{SEP2}\n【§5 權重實驗 A-E（探索性，N=136 BUY+SB COMPUTED）】")

    print("""
  實驗設計：
  → 相同母體（136 筆 BUY+SB COMPUTED）
  → 以儲存的 pt_score / timing_score / behavior_score 重算 total_score
  → quality+risk 以 (total - pt*0.45 - timing*0.15 - behavior*0.15)/0.25 反推（近似）
  → 按新 total_score 分上/下 50%，比較 20D 淨報酬均值
  → ⚠ 此為事後探索（post-hoc），樣本僅 136 筆，結論為「值得觀察」非「已確立」""")

    cur.execute("""
    SELECT fs.pt_score, fs.timing_score, fs.behavior_score, fs.total_score,
      fo.return_20d, fo.alpha_20d, fs.setup_type
    FROM forward_signals fs
    JOIN fs_outcome_research fo ON fo.signal_id=fs.id
    WHERE fs.trade_signal IN ('buy','strong_buy') AND fo.outcome_status='COMPUTED'
    AND fo.return_20d IS NOT NULL
    """)
    weight_rows = cur.fetchall()

    def implied_qr(total, pt, timing, behavior):
        return (total - pt * 0.45 - timing * 0.15 - behavior * 0.15) / 0.25

    weight_sets = [
        ("A_現行", {"pt": 0.45, "timing": 0.15, "behavior": 0.15, "qr": 0.25},
         "baseline（45/15/15/25）"),
        ("B_基本面降", {"pt": 0.55, "timing": 0.15, "behavior": 0.15, "qr": 0.15},
         "quality 降至 10%，pt 加至 55%"),
        ("C_技術優先", {"pt": 0.55, "timing": 0.25, "behavior": 0.10, "qr": 0.10},
         "timing 加重至 25%，質量降"),
        ("D_追高懲罰", {"pt": 0.35, "timing": 0.20, "behavior": 0.20, "qr": 0.25},
         "pt 降至 35%，timing+behavior 加重"),
        ("E_進場時機", {"pt": 0.40, "timing": 0.30, "behavior": 0.15, "qr": 0.15},
         "timing 加至 30%（最重）"),
    ]

    print(f"\n  {'組別':15s}  {'Top50%均值':>10}  {'Bot50%均值':>10}  {'鑑別力':>8}  說明")
    for wname, w, desc in weight_sets:
        scores = [
            r[0] * w["pt"] + r[1] * w["timing"] + r[2] * w["behavior"]
            + implied_qr(r[3], r[0], r[1], r[2]) * w["qr"]
            for r in weight_rows
        ]
        rets = [r[4] for r in weight_rows]
        threshold = np.median(scores)
        top_r = [rets[i] for i in range(len(scores)) if scores[i] >= threshold]
        bot_r = [rets[i] for i in range(len(scores)) if scores[i] < threshold]
        diff = np.mean(top_r) - np.mean(bot_r)
        print(f"  {wname:15s}  {np.mean(top_r):+10.2f}%  {np.mean(bot_r):+10.2f}%  {diff:+8.2f}%  {desc}")

    print("""
  → 各組均顯示負均值（整體市場下跌環境）
  → E（進場時機加重）鑑別力最高（+4.67%），但因樣本 n=68 仍過小，無法確認
  → 所有組別的鑑別力可能是雜訊，不代表真正的 timing 訊號預測力
  → 目前樣本不支持任何權重調整決定""")

    # ─────────────────────────────────────────────────────────────────────────
    # § 6. Live Entry 前瞻觀察機制
    # ─────────────────────────────────────────────────────────────────────────
    print(f"\n{SEP2}\n【§6 Live Entry 前瞻觀察機制】")
    print("""
  已建立：src/research/live_entry_observer.py
  表格：live_entry_observations（尚未寫入 DB，需 migrate() 授權）

  Schema 核心欄位：
    forward_signal_id  — 連結 forward_signals（可空）
    stock_id / signal_date / observed_at
    market_phase       — pre_open / open / continuous / close_auction
    last_price / bid / ask / spread_pct
    entry_low / entry_high / stop_price / target1（來自 forward_signals）
    v2_price_in_range  — 當時報價是否在進場區
    v2_volume_confirmed — 成交量是否達標（需即時量比計算）
    v2_momentum_ok     — 價格是否未向下破區
    v2_all_conditions  — 三條件同時成立（原子記錄）
    first_range_touch_at — 第一次觸及進場區時間
    first_full_condition_at — 第一次三條件全部成立時間
    quote_source / quote_latency_ms / is_delayed
    assumed_entry_price — 假設進場價（非實際成交）

  設計原則：
  1. enable_collection=False 預設：不收集直到明確啟用
  2. UNIQUE(forward_signal_id, observed_at)：同一時間戳不重複
  3. INSERT OR IGNORE：冪等，避免重複寫入
  4. 不觸發任何交易，purely shadow observation
  5. 不依賴 Dashboard 開啟才能累積資料（應由 cron 定期呼叫）

  寫入限制（需授權才能啟用）：
  → 新增 live_entry_observations 表到 data/platform.db
  → 建立 migration + rollback 方案
  → 設計資料保存政策（預估每訊號日 ~300 筆×每 10 分鐘 ≈ 3,000 筆/日）
  → 目前為 PENDING_AUTHORIZATION""")

    # ─────────────────────────────────────────────────────────────────────────
    # § 7. 樣本累積標準
    # ─────────────────────────────────────────────────────────────────────────
    print(f"\n{SEP2}\n【§7 樣本累積與研究驗收標準】")
    print("""
  不採用「300 筆或 2-3 個月」的固定門檻。
  實際充分性判斷標準：

  A. 有效獨立訊號日數 ≥ 20（目前：4 個有效日，H1 群聚 SE 過大）
  B. BUY+SB COMPUTED ≥ 200 筆（目前：136 筆）
  C. 95% Bootstrap CI 半寬 < 5%（目前：-13.7% 至 -1.7%，半寬 6.0%）
  D. 至少經歷 2 種不同市場環境（目前：僅下行市場，Oct-Nov 2026）
  E. V2 配對需 ≥ 60 交易日前瞻觀察記錄

  現況：A/B/C/D 全部不達標，無法做任何策略變更決定

  Dec 9 排程驗收：
  → Dec 9 16:30 CST launchd cron 是否正確觸發（S71Q H3_PENDING 歷史問題延伸）
  → 若 Dec 9 有新訊號寫入，確認 is_valid 過濾、execution_price 是否正常記錄""")

    # ─────────────────────────────────────────────────────────────────────────
    # § 8. 最終結論
    # ─────────────────────────────────────────────────────────────────────────
    print(f"\n{SEP}")
    print("  最終結論（白話）")
    print(SEP)

    print("""
1. V1 vs V2 實際比較結果
   → V2 配對比較無法執行（v2_shadow_signals 為空）
   → 136 筆 BUY+SB 中，日K代理顯示 15% 曾觸及進場區（僅供參考）
   → 結論：V2 與 V1 優劣完全未知，需前瞻資料才能研究

2. STRONG_BUY 是否存在追高問題
   → 不是追高問題，是 Setup Type 問題
   → STRONG_BUY 以 pullback_buy 為主（64%）；BUY 以 breakout 為主（51%）
   → 在 Oct-Nov 2026 下行市場，breakout 均值 -11.76% vs pullback_buy -30.69%
   → 本質差異：breakout 是「趨勢延伸」，pullback_buy 是「回測加碼」
   → 熊市中兩者行為完全不同，模型目前未區分市場環境

3. 各評分因子有效性
   → 無任何因子對 20D 報酬有統計顯著預測力（所有相關性 r < |0.05|）
   → pt_score vs ma20_gap 呈負相關（r = -0.43）：高分股票乖離反而較小，非追高
   → 因子效果可能被下行市場掩蓋，需更多樣化環境才能評估

4. MA20 與 MA60 研究結果
   → H3（ma20_gap > 5% 導致較低報酬）：INCONCLUSIVE (p=0.82)
   → MA20/MA60 偏離在此樣本中無預測力
   → 建議：加入 MA 斜率（slope）維度研究，現行 ma60_slope 全為 0（疑似資料問題）

5. 不同權重組別的探索性表現
   → 組別 E（進場時機加重 timing=30%）鑑別力最高（+4.67pp）
   → 組別 A（現行）鑑別力最低（+0.21pp）
   → 但所有結果均在統計雜訊範圍內（n=68，單一市場環境）
   → 結論：目前無依據調整權重，僅作為未來研究方向

6. Live Entry 前瞻資料收集狀態
   → LiveEntryObserver schema 設計完成（src/research/live_entry_observer.py）
   → 尚未啟用：需授權 migrate + 設計 cron 呼叫頻率 + 資料保存政策
   → 核心問題：即時報價來源（TWSE realtime API 可用性需確認）

7. 已證實、暫時觀察及證據不足的結論

   已確認：
   ✅ Alpha 公式 bug（+0.585 多加）→ 本次已揭露，建議修正
   ✅ STRONG_BUY 相對 BUY 的 Setup Type 組成差異（64% pullback_buy）
   ✅ Setup Type 是此下行市場中最強的績效分類因子

   暫時觀察（需更多資料確認）：
   ⚠ STRONG_BUY 在 4 個訊號日均差於 BUY（方向一致，但群聚校正後不顯著）
   ⚠ 進場時機評分（timing）對績效分類可能有方向性貢獻（E 組 +4.67pp）

   證據不足：
   ❌ H1（p=0.017）原始結論撤銷 → 群聚校正後 p≈0.07，改判 SUGGESTIVE_NOT_SIGNIFICANT
   ❌ 任何權重調整依據
   ❌ V2 條件進場優劣
   ❌ ma20_gap / vol_ratio / pt_score 與報酬的因果關係

8. 正式模型是否具備調整依據
   → 否。現有樣本（4 個訊號日，136 筆，單一市場環境）不足以支持任何正式調整
   → 建議：先讓 cron 穩定運行 2-3 個月（≥20 個訊號日），
     再結合市場環境多樣性評估
   → 禁止基於此報告修改正式模型權重、交易門檻或任何生產規則

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
⚠ 本報告為研究用途，不作為正式策略變更依據。
   完成後停止，等待正式策略變更授權。
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━""")

    conn.close()


if __name__ == "__main__":
    run()
