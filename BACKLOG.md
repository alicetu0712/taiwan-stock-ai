# DQ Guard 策略觀察期 — BACKLOG（2026-12-16）

> 以下事項記錄為待確認或未來觀察期間可選擇性跟進，**不立即展開**。
> 觀察期規則：不重新回填、不補算、不修改 V8 / RC2、不啟用 V9。

---

## BL-01：220 檔 INELIGIBLE 實際原因

**現象**：DQ Guard 判定 220/724 (30.4%) 股票為 INELIGIBLE（< 60 trading days 有效收盤價）。  
**待確認**：
- 其中有多少是新掛牌（listing_date 近期）？
- 有多少是 TWSE/TPEx 分類矛盾（官方 TPEx 卻被納入 TWSE 池）？
- 有多少因 SQLite 成交量異常而在歷史回填時缺漏部分資料？
**不展開原因**：修正需要重新審視 universe 來源與 stock pool 定義，屬於下一版策略前置作業。

---

## BL-02：SQLite 成交量單位異常及未來非例行同步覆蓋風險

**現象**：本地 SQLite 存在成交量單位不一致（S58 確認 warrant + field mismatch），P3 backfill 刻意跳過 SQLite 寫入。  
**待確認**：
- 若未來執行非例行同步（非 `--days 2`），是否可能覆蓋 Neon 的正確資料？
- 是否需要在 `sync_to_neon.py` 加入「不覆蓋 Oct12–Nov20 gap 資料」的 guard？
**目前安全邊界**：cron `--days 2` 窗口 ≥ Dec 14，物理上無法觸及 Oct-Nov gap。  
**觸發條件**：僅在有人手動執行 `sync_to_neon.py --all-prices --days 90+` 時才有風險。

---

## BL-03：P5A 新增 12 筆 FOE 與 P5B 範圍擴展的稽核限制

**P5A 限制**：
- 原授權描述 "4 BUY signals blocked by gap data"，實際調查發現 Neon 中無 exec_date 在 9-10 月的 BUY 信號。
- compute_foe_outcomes 實際建立 12 筆 FOE（ids 373-384）為 Dec 9/10 信號，非 gap 解封所致。
- **無法完全重現「4 signal」的確切來源**（原 Nov 24 session context 不可重現）。

**P5B 限制**：
- 原授權範圍 1,327 non-BUY 信號，實際執行時 scope 擴展至含 Nov 16 以前 trade_date（4,363 → 4,487）。
- 範圍擴展因為 Dec 16 執行時比 Nov 24 多 3 週信號自然成熟，非人為操作。
- 擴展範圍內無 locked_at / original_signal 修改確認。

**建議後續**：若需精確稽核，保留 P5A/P5B 執行 log 並與 Neon DB 快照比對。

---

## BL-04：Rollback 執行前須核對資料 Hash（571 PK 描述 vs 7,822 筆 manifest）

**現象**：Manifest 已記錄 7,822 個 PK（範圍 545618 起），manifest JSON hash `33d6ac021ef2ad86`，staging checksum `3638ac016dd8990a`。
**勘誤**：前次封關報告誤寫「571 PK」，正確為 **7,822 個 PK**。571 為無關數字，應以 manifest 實際 `inserted=7822` 為準。  
**待確認**：
- 執行 rollback 前，須先核對 manifest JSON hash 與 staging checksum，確認 manifest 未被竄改。
- Rollback SQL：`DELETE FROM daily_prices WHERE id IN (...)` — 使用 PK 列表，NOT date-range。
- **不可單獨依賴 PK 刪除**：若 Neon 曾執行 VACUUM 或 sequence reset，PK 可能失效。
- 執行 rollback 前先驗證：  
  ```sql
  SELECT COUNT(*) FROM daily_prices WHERE id IN (<manifest_ids>) AND date BETWEEN '2026-10-12' AND '2026-11-20';
  -- 預期結果：7822
  ```

---

## BL-05：55 筆核心推薦績效統計的結構性限制

**BL-05-A：20TD 持有期間一致性**
- 55 筆樣本一律以「execution_date + 20 TD」為出場日，定義一致。
- **待確認**：stock 2491（Oct30 進場，Nov16 出場）exit date 為 Nov 16，distance from Oct 30 = 17 calendar days。若以 trading days 計算（排除週末及台灣假日），需驗證實際 TD 數是否確為 20TD 而非不足。**若不足 20TD，該筆應從績效樣本排除。**

**BL-05-B：2471 +77.4% 報酬的企業行動驗證**
- stock 2471（exec Nov 06→Dec 04）stock_ret=+77.4%，遠超正常市場波動。
- **待確認**：Nov–Dec 是否有現金增資、股票股利、減資或除權息（需 dividend-adjusted 收盤價）？若出場價包含企業行動，原始報酬數字不可信。應以 adjusted close 重新計算。

**BL-05-C：Alpha CI 的群聚與重疊持有期間修正**
- 55 筆信號日期集中在 Oct 29–Nov 16，出場集中在 Nov 25–Dec 10；多筆信號同期持有，存在截面相關性。
- 95% CI `[-1.61%, +7.65%]` 使用 i.i.d. 假設計算 SE，**未修正群聚或重疊期間**，可能低估 SE、高估統計強度。
- **待修正**：若 N 足夠，可用 Newey-West SE 或 block bootstrap 計算修正後 CI。

**BL-05-D：is_valid=TRUE 不等同來源可信度已驗證**
- `is_valid=TRUE` 只代表 pipeline 執行時未被標記為 `DATA_NOT_READY`，不代表：
  - 入場價（execution_price）已透過 TWSE API 核實（可能來自 SQLite 快取）。
  - 出場價（signal_close at exit date）使用調整後收盤價。
  - 信號生成時 MA60 資料完整（gap 期間 MA60 可能使用不完整窗口）。
- **待釐清**：55 筆信號生成時，各股 MA60 是否使用完整 60TD？若在 gap 期間（< 60TD 可用），MA60 為近似值，entry timing score 可能有偏。

## BL-06：100 萬虛擬資金帳戶與 0050 總報酬比較

**待設計**：
- 虛擬帳戶假設：1,000,000 TWD 初始資金，每筆 BUY/STRONG_BUY 信號等額投入。
- Benchmark：0050 同期間含股息總報酬（需 dividend-adjusted 收盤價）。
- 樣本 N=55（formal recs with outcomes）期間 Oct 30–Nov 17 → Dec 1–Dec 10。
**目前阻礙**：
- 目前 0050 資料為 unadjusted close（無股息調整），無法計算 total return。
- 虛擬帳戶模擬需確認倉位大小規則（等權 or 信心加權）。
- 在 BL-05-A/B 的持有期間與企業行動問題確認前，虛擬帳戶數字亦不可信。
**不展開原因**：需要 dividend data 或 total return index，且依賴 BL-05-A/B 修正，屬於研究擴充。

---

---

## BL-07：DQ Guard 狀態未持久化至 ExecutionLog（設計缺口）

**現象**：Step 6b DQ Guard 失敗時（qualified_stocks=[]），`data_unavailable_mode` 不變，
`ExecutionLog.status` 寫為 `"success"`，非 `"data_unavailable"`。
結果：
1. 盤中觀察的 `_lm_guard_active` 只讀 MARKET_DATA_GUARD（Step 8）狀態，DQ Guard（Step 6b）失敗時不顯示紅色警告。
2. 今日選股的 overview 頁面，DQ Guard 失敗後會落入 `analysis_fallback_recs` 路徑，顯示「分析宇宙（N 檔，未達推薦門檻）」，明確標示「僅供參考、請勿據此做出交易決策」，不屬於正式推薦但仍可見。

**今日（Dec 16）過渡期行為**：
- Dec 16 盤中觀察使用 `signal_date = Dec 15`（前一交易日）→ 顯示 Dec 15 的推薦（2412 中華電），該推薦產生於 DQ Guard 生效（Dec 16）前，未經 DQ 篩選。
- Dec 15 的 2412 經獨立查詢確認為 FULL_INDICATORS，在 DQ Guard 下亦會通過，故本次過渡期實際無差異。
- Dec 17 起盤中觀察將使用 `signal_date = Dec 16`（DQ 篩選後）→ 完全生效。

**待改善**（非封關必要，列為技術債）：
- Step 6b 失敗時，應在 ExecutionLog 中加入 `dq_guard_blocked=True` 欄位或在 `errors` 中記錄，使 live_monitor 能正確顯示 DQ Guard 警告。
- 目前依賴 `top_recs=[]` 的隱性結果，不如顯式狀態更可稽核。

**PENDING 驗證**：今日 16:30 cron 執行後確認 Step 6b 日誌，Dec 17 確認盤中觀察使用 Dec 16 DQ 篩選後的訊號。

---

> 最後更新：2026-12-16 — DQ Guard 策略觀察期起點（待 16:30 CST cron 確認）
