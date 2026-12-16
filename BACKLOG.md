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

## BL-04：Rollback 執行前須核對資料 Hash（不能只依 PK 刪除）

**現象**：Manifest 已記錄 7,822 個 PK（545618–553439 範圍），但 manifest 本身的 JSON hash 為 `33d6ac021ef2ad86`，staging checksum 為 `3638ac016dd8990a`。  
**待確認**：
- 執行 rollback 前，必須先核對 manifest JSON hash 與 staging checksum，確認 manifest 未被竄改。
- Rollback SQL：`DELETE FROM daily_prices WHERE id IN (...)` — 使用 PK 列表，NOT date-range。
- **不可單獨依賴 PK 刪除**：若 Neon 曾執行 VACUUM 或 sequence reset，PK 可能失效。
**建議**：執行 rollback 前先執行以下驗證：  
  ```sql
  SELECT COUNT(*) FROM daily_prices WHERE id IN (<manifest_ids>) AND date BETWEEN '2026-10-12' AND '2026-11-20';
  -- 預期結果：7822
  ```

---

## BL-05：100 萬虛擬資金帳戶與 0050 總報酬比較

**待設計**：
- 虛擬帳戶假設：1,000,000 TWD 初始資金，每筆 BUY/STRONG_BUY 信號等額投入。
- Benchmark：0050 同期間含股息總報酬（需 dividend-adjusted 收盤價）。
- 樣本 N=55（formal recs with outcomes）期間 Oct 30–Nov 17 → Dec 1–Dec 10。
**目前阻礙**：
- 目前 0050 資料為 unadjusted close（無股息調整），無法計算 total return。
- 虛擬帳戶模擬需確認倉位大小規則（等權 or 信心加權）。
**不展開原因**：需要 dividend data 或 total return index，屬於研究擴充，非封關必要項目。

---

> 最後更新：2026-12-16 — DQ Guard 策略觀察期起點（待 16:30 CST cron 確認）
