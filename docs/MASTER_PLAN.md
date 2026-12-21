# MASTER_PLAN — taiwan-stock-ai 定版總指令

> 本文件為定版總指令，取代先前的總指令 v1、v2 與各次修正案。
> 建議存放位置：`docs/MASTER_PLAN.md`。專案規範檔（AGENTS.md 或 Antigravity Rules）只需寫：
> 「依 docs/MASTER_PLAN.md 執行；目前進行中的任務以使用者最新指示為準。」
> 之後每次只貼當前要做的那一個任務編號給 Antigravity。

---

## 啟動指令（第一次貼給 Antigravity 的內容）

```
請閱讀 docs/MASTER_PLAN.md 全文，遵守「第 0 部分」的所有規則。
先執行 0.5（開發工具包盤點與規範寫入），完成後停止回報。
之後依我的指示逐一執行任務，一次只做一個任務，不提前開始後續任務。
```

---

## 第 0 部分：共通規則

### 0-1 平台宗旨

台股短期波段交易，透過量化選股、技術分析、盤中進場觀察、持倉管理與績效驗證，找出能超越 0050 的交易機會。

### 0-2 開發順序

1. 第 1 部分：Position Decision Center V2 修正與條件式發布（最優先；完成前不開始其他部分）。
2. 第 1 部分發布後，以下兩條線可並行，各用獨立 branch：
   - 第 2 部分：績效驗證（成交模型、還原權值、虛擬帳戶、風控、基準比較、首頁整合）。
     任務編號不變，實際執行順序為：2-1 → 2-2 → 2-3 → 2-5 → 2-4 → 2-6 → 2-7 → 2-8
     （先完成風控模組，再整合 Virtual Account）。
   - 第 4 部分：5 分K與盤中進場輔助（平台核心功能）。
3. 第 3 部分：只授權研究設計與 shadow 驗證，不授權修改正式策略。
4. 第 5 部分：研究模組清理，延後，不阻擋任何發布。
5. 不新增本文件以外的 Phase。各任務依編號逐一執行，不要求一次完成全部功能。

### 0-3 Hard Constraints

1. 不修改 V8、RC2、V9、FOE、frozen ForwardSignals、歷史 outcomes。V8 選股版本保持不變。
2. 不修改使用者原始 ACTUAL 成交與交易計畫（ActualPosition、AI_SIGNAL snapshot、position_plan_changes）。
3. 不修改既有 PositionMonitor 的歷史成交與出場紀錄。
4. 不修改、覆蓋、刪除 Neon / SQLite 原始 daily_prices；不執行 backfill / sync；不手動重跑歷史選股；不回填虛構快照。
5. 不因 DQ 通過數量偏低而放寬資料品質門檻。
6. 不新增付費 API、不自動下單、不偽造或補畫 OHLCV。
7. 不擅自安裝工具或啟用付費服務。
8. 不新增 src/research/*_sNN.py。
9. 不重複已完成的稽核，不任意擴大測試範圍，不擅自啟用新策略。
10. 任何判斷規則（成交、出場、盤中觀察）必須是可重現的固定規則，不得由 AI 模型決定數字或結論。

**適用範圍說明（避免誤解上述限制）：**
- 第 2 條禁止的是開發、研究、測試、遷移流程擅自修改 ACTUAL 原始紀錄。使用者透過正式 UI
  主動記錄真實買賣、取消或修正成交、授權調整交易計畫的既有功能必須保留，且每次變更都要有
  audit trail（誰、何時、改了什麼、原值與新值）。
- 第 4 條禁止的是手動或一次性的 backfill / sync 操作。既有正式每日資料收集與已授權的正常排程
  （例如每日 cron pipeline）照常運作，不受此限制。
- 新的固定規則（ATR 交易計畫、exec_v2 等）只套用在新建立的帳本紀錄，不得追溯修改 V8 既有的
  AI 交易計畫、frozen signals 或任何歷史紀錄。

### 0-4 四種帳本分離

不得互相讀寫或混合統計：

| 帳本 | 內容 | 狀態 |
|---|---|---|
| ACTUAL | 使用者真實成交（ActualPosition） | 開發、研究、測試流程只讀；使用者經正式 UI 的記錄與修正照常保留並留 audit trail（見 0-3 適用範圍說明） |
| PositionMonitor | 系統既有虛擬持倉 | 維持 exec_v1，不改歷史與行為 |
| FOE | 前向執行結果評估 | 凍結 |
| Virtual Account | 第 2 部分新建的交易帳本、現金帳本、每日淨值 | 新建 |

### 0-5 版本管理與指紋

每筆績效相關紀錄都帶以下版本欄位：
`scoring_version`（目前 V8）、`execution_model_version`、`trade_plan_version`、`position_rule_version`、
`risk_model_version`、`backtest_version`、`price_basis`（RAW / ADJ_TOTAL_RETURN / ADJ_PARTIAL）。

另外保存三種識別，分開使用：

- **`strategy_fingerprint`（策略指紋）**：對 canonical configuration snapshot 做雜湊，只包含會影響策略行為的內容：
  完整策略參數、風控與資金配置、成本與成交假設、委託生命週期設定、股票池定義版本、
  以及各核心邏輯的版本欄位（上列七個 version）。
  績效一律以 strategy_fingerprint 分組統計，不同指紋的結果不得合併。
- **`data_fingerprint`（資料指紋）**：資料截止時間、資料來源、交易日曆版本、Corporate Actions 資料版本、
  股票池當日成員。每日淨值逐日記錄當天的 data_fingerprint；資料更新不中斷同一策略的連續統計，
  但可追溯每一天用的是哪一版資料。
- **`build_sha`**：實際執行的 Git commit SHA，逐筆記錄供追溯，**不納入** strategy_fingerprint。

指紋更新規則：
- 純 UI、文件、測試、重構等不影響策略行為的修改：只有 build_sha 改變，strategy_fingerprint 不變，
  績效持續累積。
- 任何會改變選股、交易計畫、成交、出場、風控或帳務結果的修改：必須更新對應的 version 欄位，
  strategy_fingerprint 隨之改變，從新指紋重新起算。
- 判斷是否影響行為有疑問時，視為影響行為並先回報。

snapshot 原文存入資料表，版本定義登記在 `src/research/strategy_version_registry.py`（含生效日與變更說明）。

### 0-6 測試與驗收

- 小型修改：先跑 targeted tests。
- 核心邏輯、schema 變更、發布前：完整 pytest 並確認遠端 CI。
- UI 修改：實際瀏覽器驗收並附截圖。
- schema 變更：additive、可重複執行、可回滾，通過 tests/test_migration_safety.py。

### 0-7 回報

每個任務完成後回報：改了哪些檔案（含行號）、前後行為差異、測試結果、版本欄位、不確定之處。
有疑問先停下來問，不擴大範圍。完成後 STOP。

---

## 0.5：開發工具包盤點與規範寫入

```
1. 盤點專案現有 Skills、Plugins、MCP、CLAUDE.md、AGENTS.md、Antigravity Rules、Browser Automation，
   列表：名稱、用途、是否可用。
2. 優先使用現有工具，不安裝新工具；缺少必要工具時列出來給我決定。
3. 將本文件存為 docs/MASTER_PLAN.md，並在專案規範檔（依專案現有慣例擇一）寫入：
   第 0 部分的 Hard Constraints、四帳本分離、版本與指紋規則，以及「依 MASTER_PLAN 執行」。
4. 回報寫入的檔案與內容差異，然後停止。
```

---

# 第 1 部分：Position Decision Center V2（最優先）

### 1-A：複核 2412 交易計畫（前次已判定 PASS，只複核）

```
唯讀複核下列數值在 position.py、live_monitor.py、enrich_positions_full()、position_analysis_engine
讀到的是同一份有效計畫：
remaining_shares = 60、avg_cost = 174.4667、stop_loss = 164.07、target1 = 183.03、target2 = 193.57。
只比對與截圖，不修改計畫。任一 caller 數值不同 → 回報差異並停止。
```

### 1-B：Dec 17 DQ 異常聚焦稽核（唯讀）

```
現象：Dec 16 FULL pass = 128；Dec 17 FULL pass = 1、excluded = 288；漏斗 648→648→1→0→0。
不得直接用空頭模式解釋。

背景：main.py Step 6b 依序檢查 STALE（當天收盤不在 daily_prices）→ INELIGIBLE_LT60 →
NO_VALID_MA（近 20 TD 缺口）→ MA20_ONLY_NO_MA60（近 60 TD 缺口）。
兩天的 60 日窗口只差一天且都涵蓋 10–11 月缺口，所以優先驗證：
Dec 17 當天收盤價在 Step 6b 執行時是否尚未寫入 daily_prices（Step 1b 存檔失敗、日期型別不一致、寫到不同資料庫）。

請依序唯讀確認：
1. 兩天 log 中 "DQ Guard excluded ... : <原因>" 各原因數量並列。
2. 兩天 FULL pass 是否同一口徑；Hard Filter（Step 6）在前、DQ Guard（Step 6b）在後。
3. 648、289、288、1 的關係；漏斗第二格為何是 648（檢查 _save_pipeline_funnel 口徑）。
4. Step 1b 日誌（新增/更新筆數、或「今日股價存入 DB 失敗」）。
5. Dec 17 daily_prices：筆數、有效 OHLCV、date 欄位型別、與 Dec 16 比較、交易日連續性。
6. 2330、2412、0050 當日資料是否有效。
7. Step 1 的 source_price_date 是否等於 trade_date。
8. ExecutionLog strategy_version=v6.0 與實際 V8 scoring version 的關係。

觀察期資格：
- 在 FULL pass 128 → 1 的原因確認以前，Dec 17 一律標示為「待確認觀察日」。
- 不得因 pipeline status = success、0050 MARKET_DATA_GUARD 通過或當日零推薦，就判定當日整體資料有效。
- 不重跑、不修改原始結果、不放寬 DQ 門檻。

結論二選一：
- 正常篩選：附可重現 SQL 與輸出，確認 Dec 17 為有效觀察起點。
- 資料異常：保留 Dec 17 原始結果，不重跑、不改 frozen signals，提出最小修復方案後停止等授權。
```

### 1-C：持倉決策驗收（ActualPosition）

```
用實際成交紀錄與 plan stage 驗證，不只檢查 UI 文字：
T1 未完成／T1 部分賣出／T1 完成後再次觸價／T2 觸發／剩餘股數正確／
無既定分批比例時不自行假設應賣股數。

另外確認：
1. 「原始買進理由是否仍成立」必須有實際條件證據，不能只因 snapshot 存在就判定成立。
2. 每日快照失敗時，UI 顯示「當日分析尚未更新」或「失敗」。
3. Step 9j 在零推薦、Guard block、主 pipeline 提前 return 三種路徑是否可執行。
4. exception rollback、session recovery 正常，Step 10 / 11 不受影響。
每項附測試或實際查詢證據。
```

### 1-D：Browser UX 最終驗收

```
1. 實際 7 張截圖，含使用者第一眼畫面。
2. 2412 的有效停損停利、今日判斷、白話原因、下一步、資料時間在各頁一致。
3. feature commit SHA、遠端 CI 結果、實際使用的開發工具。
```

### 1-E：條件式正式發布（1-A～1-D 全部通過才執行）

```
依序執行，任一步不通過就停止回報：
1. 確認 production pipeline 未在執行。
2. main 與 feature branch 狀態乾淨。
3. 備份相關 schema 與既有持倉資料。
4. 單一受控 transaction 執行已審查的 additive Neon migration。
5. 驗證兩張新表、constraints、indexes、舊版本相容性。
6. 前後比對，確認 ACTUAL 原始成交與計畫未變動。
7. Merge feature branch 到 main。
8. Push main，確認遠端 CI 全部通過。
9. 驗收正式 Dashboard。
10. 等下一個自然交易日排程建立第一筆正式持倉快照；不回填虛構快照、不手動重跑歷史選股。
完成後提供簡短報告、實際畫面、正式版本號、剩餘限制，然後停止。
```

---

# 第 2 部分：績效驗證（第 1 部分發布後，可與第 4 部分並行）

> 原則：原始市場價格用於成交模擬；Corporate Actions 用於調整股數、現金、股息與必要的交易計畫價格；
> 還原價格只用於報酬比較，不當成交價。新成交模型只用在 Virtual Account。

### 2-1：成交與出場模型 exec_v2（先寫規則文件，經確認後實作）

```
新增 src/engines/execution_model.py（純函式、無 DB 寫入），execution_model_version = exec_v2。
先撰寫 docs/execution_model_exec_v2.md 預先登記以下規則，經我確認後才實作。

【三段紀錄分開】每筆交易分別記錄：觸發事件（trigger）、委託成立（order）、模擬成交（fill），
各自有時間、價格、狀態；任何一段無法確認時標記 UNCERTAIN，不推定成交。

【委託數量】
1. 委託上限只能用決策時點可知的資料：T 日收盤時已知的 20 日平均成交量 × 5%（參數可調）。
2. 不得使用執行日當天的總成交量決定開盤委託股數。
3. 日線成交量只可作為「事後成交可行性檢查」，超過時標記 LIQUIDITY_FLAG，並明確標示為事後模擬假設。

【進場（限價模型；entry_high 為限價上限）】
4. 開盤 <= 停損價 → 不委託（CANCELLED_GAP_BELOW_STOP）。
5. 開盤 <= entry_high → 以開盤價加滑價成交，但成交價不得超過 entry_high。
6. 開盤 > entry_high 且最低價 <= entry_high → 以 entry_high 成交（限價單不加計超過限價的滑價）。
7. 最低價 > entry_high → NOT_FILLED。
8. 漲停鎖死（開高低收皆等於漲停價）→ NOT_FILLED。

【出場】
9. 開盤即觸價的事件優先處理：開盤 <= 停損 → 以開盤價出場（GAP_OPEN）；開盤 >= 目標 → 以開盤價出場。
10. 盤中觸價：最低價 <= 停損 → 以停損價減滑價出場；最高價 >= 目標 → 以目標價出場。
11. 只有在盤中先後順序未知（同一根日K同時碰到停損與目標，且開盤未觸價）時，才採保守假設判定停損。
12. 進場當天：以開盤價成交者照 9–11 判定；以 entry_high 限價成交者，當天只檢查停損，不認列目標。
13. 跌停鎖死 → 當天無法出場，標記 LIMIT_LOCKED，持倉進入 EXIT_PENDING（依規則 21 處理）。
14. 缺價格 → 當天無法判定，標記 MISSING_PRICE；若出場條件已觸發則進入 EXIT_PENDING；
    連續缺 3 個交易日標記 UNCERTAIN。

【分批出場】
15. T1 / T2 分批比例是 trade_plan_version 中明確宣告的參數（例如「T1 賣 50%、餘量移動停損」或
    「T1 全數出場」），不同比例視為不同版本、分開統計。未宣告比例的版本不得執行分批，只能全數出場。
    此規則只適用 Virtual Account；ACTUAL 帳本永遠不替使用者假設賣出股數。

【委託生命週期】（初版候選設定，屬於 execution_model_version 的一部分）
16. 委託成立時間：T 日 pipeline 完成、正式推薦寫入後建立委託，記錄 order_created_at；
    委託適用於 T+1 交易時段。
17. 有效期限：DAY（只在 T+1 一個交易日有效）。延長有效期限（例如 GTC 或 N 日有效）
    必須另訂規則並使用新的 execution_model_version。
18. 開盤前取消條件（狀態 CANCELLED，記錄原因）：
    - 原始推薦失效：Recommendation.is_valid = False，或 lifecycle_status 不是 active。
    - T+1 開盤 <= 停損價（CANCELLED_GAP_BELOW_STOP）。
    - T+1 停牌、無交易，或為該股除權息日（計畫價格基準改變，初版採保守取消）。
19. 未成交：T+1 收盤仍未成交 → EXPIRED_UNFILLED，不順延。
20. 部分成交：計畫股數超過委託上限（規則 1）時，只成交上限內股數，剩餘部分於當日收盤取消
    （PARTIAL_FILLED_REMAINDER_CANCELLED），不順延。
21. 停損或出場觸發但無法成交（跌停鎖死、停牌、缺價、流動性上限）：持倉進入 EXIT_PENDING，
    之後每個交易日以開盤價嘗試出場，直到全部成交；部分成交時剩餘股數維持 EXIT_PENDING。
    EXIT_PENDING 期間每日記錄當天狀態，風險依 2-5 的 Current Equity Risk 計算並標示。
22. 日K觸及限價只能視為「模擬成交假設」，所有成交紀錄標記 fill_basis = DAILY_BAR_SIMULATED，
    報告與 UI 不得宣稱為確定成交。

【成本】（config.py 的 EXECUTION_COST）
23. 滑價：買進加 1 個升降單位、賣出減 1 個升降單位（依台股 tick size 表）。
24. 手續費 0.1425%（買賣各一）、最低 20 元；證交稅個股 0.3%、ETF 0.1%。

【成交價格的處理優先順序】
每一筆模擬成交價格依下列順序計算，不得調換：
  (1) 依規則 4–14 決定基準價（開盤價、限價、停損價或目標價）。
  (2) 加計滑價（買進往上、賣出往下）。
  (3) 對齊合法 tick size（買進無條件進位、賣出無條件捨去）。
  (4) 限制在當日漲跌停價範圍內。
  (5) 限價買單：價格不得超過委託限價；超過時以「不超過限價的最高合法 tick」成交。
  (6) 最終價格必須落在當日 [最低價, 最高價] 範圍內；買進超過最高價時以最高價、
      賣出低於最低價時以最低價成交；若限價買單在此步驟仍無法落在範圍內，判定 NOT_FILLED。

測試：每條規則至少一個案例（含跳空、漲跌停鎖死、開盤觸價、同 K 棒雙觸價、進場當天觸價、
限價加滑價不超限、缺價、委託上限使用歷史均量、分批比例未宣告時不分批、DAY 委託到期、
推薦失效取消、部分成交剩餘取消、EXIT_PENDING 跨日出場、價格處理六步驟的邊界）。

既有 PositionMonitor 漏查停損的問題（main.py Step 9b 的 price_map 只來自通過篩選的候選股）
只寫成問題紀錄，不修改；是否升級到 exec_v2 另行授權。
```

### 2-2：儀表板回測口徑修正

```
src/services/backtest_service.py 的 _ret_at() 用訊號當天收盤價進場（實際買不到）。
1. 新增 backtest_version = bt_v2：進場 = 訊號次日開盤，出場 = 第 N 個交易日收盤；0050 用相同日期與價格類型。
2. 舊算法保留為 bt_v1，頁面可切換並標示版本；兩版結果不得合併統計。
3. 成本改用 EXECUTION_COST。
測試：已知價格序列驗證；個股與 0050 進出場日期一致。
```

### 2-3：Corporate Actions 與還原權值

```
1. 新增資料表 corporate_actions：stock_id, event_type（cash_dividend / stock_dividend / split /
   capital_reduction）, ex_date, record_date, pay_date, effective_trading_date, cash_per_share,
   share_ratio, official_source_url, fetched_at, data_version。只寫入此表，不動 daily_prices。
2. 新增 collector 抓 TWSE、TPEx 官方資料；0050 分割的日期與比例對照官方公告並寫入測試。
3. src/core/adjusted_prices.py：
   - get_adjusted_series()：即時計算向前還原價，只供報酬比較，不寫回 DB、不當成交價。
   - 回傳資料完整度：期間內 corporate_actions 完整 → ADJ_TOTAL_RETURN；不完整 → ADJ_PARTIAL，
     不得標示為完整總報酬。
4. Virtual Account 帳務：
   - 現金股息：除息日確認權利並記為「應收股息」；pay_date 才轉為可用現金；不得提前使用。
   - 配股、分割、減資：依官方生效日調整股數，依實際可交易日期（effective_trading_date）才可賣出新股。
   - 同一筆股息不得同時反映在還原價與現金入帳（禁止重複計算），寫測試驗證。
5. 持倉期間發生除權息時，交易計畫價格（停損、目標）依官方參考價比例調整並留紀錄；規則寫入 trade_plan_version。
6. 針對 BACKLOG BL-05 的 55 筆樣本輸出 RAW vs ADJ 對照報表（只輸出，不改原紀錄）。
測試：分割前後連續；應收與實收股息時點正確；不重複計算；資料缺漏時標 ADJ_PARTIAL。
```

### 2-4：虛擬帳戶

```
（執行順序：在 2-5 風控模組完成後才開始。）

新增 src/services/virtual_account_service.py。

【帳戶隔離】
- 新增 va_accounts：account_id, run_id, mode（FORWARD / REPLAY / SHADOW）, start_date,
  initial_capital, strategy_fingerprint, created_at, status。
  同一 account_id 只能對應一個 strategy_fingerprint 與一個 mode。
- run_id 規則：FORWARD 帳戶的每日例行更新沿用同一個 run_id 持續累積，不因每天執行而換新；
  只有「重算」（整段重新計算）才產生新的 run_id，並標記哪一個 run_id 為目前有效版本，舊 run_id 保留不刪。
  REPLAY、SHADOW 每次完整執行各產生一個 run_id。
  重算只能在同一 account_id 內進行，不得刪改或覆蓋其他 account_id 的任何資料。
- 以下各表都以 account_id + run_id 為隔離鍵，不同帳戶的交易、現金、持倉、應收股息、淨值完全獨立：
  - va_trade_ledger：trigger / order / fill 三段紀錄、委託生命週期狀態、成本、fill_basis、版本欄位、build_sha
  - va_cash_ledger：每筆現金變動（買賣、成本、應收股息、實收股息）
  - va_positions：每日持倉快照（股數、成本、目前停損、狀態含 EXIT_PENDING）
  - va_daily_nav：date, equity, cash, receivable_dividend, exposure_pct, n_positions, unrealized_pnl,
    initial_capital_risk_pct, current_equity_risk_pct, data_quality_flag, data_fingerprint,
    computed_at, recompute_count
- FORWARD、REPLAY、SHADOW 的結果不得混合統計或顯示在同一條淨值曲線上。

規則：
1. 初始資金 1,000,000；成交依 2-1 exec_v2；帳務依 2-3；部位依 2-5 風控模組。
2. 不使用未來資訊：T 日訊號只能在 T+1 以後委託；每個決策只讀取決策時點以前的資料，寫測試驗證。
3. 同時持倉共用現金；現金或風險額度不足時依當日推薦排序（總分高者優先）分配，不足一單位則放棄並記錄。
4. 同一檔已持有又被推薦 → 不加碼，記錄 DUPLICATE_SIGNAL（加碼規則另行授權）。
5. 允許零股（可關閉）。
6. 三種模式，不得合併：
   - FORWARD：從生效日起每日在 pipeline 最後更新（失敗不影響主流程，寫入 ExecutionLog.errors）。
   - REPLAY：用歷史 Recommendation 重播，一律標示「回顧性模擬，非 forward 績效」。
   - SHADOW：第 3 部分候選規則的前向影子帳戶，只供研究比較，不代表正式策略。
7. 每日淨值記錄 data_quality_flag 與重算紀錄。
測試：手算 3 筆交易驗證淨值、成本、股息；全空手時淨值不變；資金不足分配；重複推薦；未來資訊防護；重算兩次相同。
```

### 2-5：投資組合風控模組（risk_model_version）

```
新增 src/engines/portfolio_risk_model.py（純函式），參數為待驗證的候選預設值，全部版本化：
- 單筆最大初始風險：淨值 1%
- 全部持倉合計風險：淨值 3%
- 單檔資金上限：20%
- 同產業資金上限：30%（產業未知者歸為 UNKNOWN 同一組）
- 最大持倉檔數：5
- 不使用槓桿

部位計算同時考慮：目前淨值、可用現金、進場價與停損距離、交易成本、單筆風險、整體持倉風險、
產業集中度、流動性（2-1 的委託上限）；取所有限制中最小的股數。

（執行順序：在 2-3 之後、2-4 之前完成。）

風險定義（兩者分開記錄，皆以每股計算後乘以股數，並納入預估出場成本：賣出手續費、證交稅、一個 tick 滑價）：
1. **Initial Capital Risk（初始資金風險）** = max(0, (買進平均成本 − 目前停損價) × 股數 + 預估出場成本)。
   用途：衡量「相對於投入成本」最多可能虧多少；新倉的單筆 1% 限制以此計算
   （新倉時以預計進場價代替買進成本）。
2. **Current Equity Risk（目前淨值風險）** = max(0, (目前市價 − 目前停損價) × 股數 + 預估出場成本)。
   用途：衡量「從現在的淨值」到停損最多會回吐多少。
3. 全部持倉合計 3% 限制以 **Current Equity Risk 加總**為準。
4. 停損價高於成本只代表 Initial Capital Risk 可能為 0，不代表 Current Equity Risk 為 0；
   不得因停損已移到成本以上而把持倉風險計為 0。
5. 缺少有效停損價或有效報價時，不得假設風險為 0：該持倉的 Current Equity Risk 以
   「目前市值全額」計算（保守上限；缺當日報價時以最近一筆有效收盤價計算市值，並註明日期），
   並標記 RISK_DATA_MISSING；在此狀態下不得開新倉。
6. EXIT_PENDING 狀態的持倉同樣以 Current Equity Risk 計算並標示。
7. 理論風險是假設能在停損價成交。報告與 UI 必須明確標示：跳空、跌停鎖死、流動性不足
   都可能造成實際損失超過理論風險；並統計實際出場損失超過理論風險的筆數與幅度。
8. 每筆部位決定要記錄是哪一項限制生效（binding constraint）。

研究報告必須列出：平均持股比例、各限制生效的次數、實際損失超過理論風險的筆數與幅度。
只用於 Virtual Account 研究與模擬，不修改 ACTUAL 或正式策略。
測試：各限制分別生效的案例；停損上移後 Initial Capital Risk 歸零但 Current Equity Risk 仍為正；
兩種風險皆不為負；含出場成本；缺停損或缺報價時以市值全額計算並禁止開新倉；
EXIT_PENDING 持倉納入合計風險；產業上限。
```

### 2-6：績效比較與可信度

```
基準（相同起始資金、相同期間、一致的成本口徑）：
1. 主要基準：全倉 0050 Buy & Hold。起始日開盤買進；股息於 pay_date 入帳，下一個交易日開盤再投入，
   允許零股，扣買進成本。
2. 輔助：相同曝險 0050。每日以「前一交易日收盤時已知的策略持股比例」調整 0050 持有比例，
   只用當時可知資料，調整時計入成本。
3. 輔助：全現金基準（不計利息）。

指標：總報酬、超額報酬（對三個基準）、年化報酬、最大回撤、Sharpe、勝率、平均持有交易日、
平均持股比例、交易次數、未成交率。

可信度：
- UNCERTAIN、MISSING_PRICE、ADJ_PARTIAL 不得直接刪除後宣稱獲利；報告要並列「含全部」、
  「排除不確定」與「不確定筆數以最差情境計算」三種結果，並給出可信度等級。
- 交易少於 30 筆顯示「證據不足」警示；30 筆只是初步警示門檻，不代表統計證據充分，
  頁面需註明需要的統計檢定（群聚修正後的 CI）。

儀表板「策略 vs 0050」獨立主要頁面：淨值曲線疊三個基準、回撤圖、指標卡、交易明細、版本與資料品質說明。
逐筆 alpha 保留在次要分頁作為輔助指標。UI 需瀏覽器驗收與截圖。
```

### 2-7：首頁資訊架構整合（整合既有 UI，不全面重構）

```
在第 1 部分正式發布後才開始，避免重開已驗收的畫面。
首頁第一眼要回答：
1. 今天有沒有正式推薦？
2. 大盤是否適合交易？（含 MARKET_DATA_GUARD / DQ Guard 狀態）
3. 我的持股是否需要注意？（ACTUAL）
4. 是否有退出條件觸發？
5. 下一步應觀察什麼？
6. 資料是否已更新？（最後資料時間、pipeline 狀態）
技術細節與研究統計移到次層頁面。「策略 vs 0050」維持獨立主要頁面。
UI 需瀏覽器驗收與截圖。
```

### 2-8：README 對齊

```
更新 README.md：實際評分權重（PriceTrend 45% / Momentum 15% / 籌碼 15% / 基本面 20% / 風險 5%）、
平台宗旨、主指標為「虛擬帳戶 vs 全倉 0050」、四帳本分離、版本與指紋、5 分K的角色。
```

---

# 第 3 部分：下一版策略研究（只授權研究設計與 shadow 驗證）

> 所有規則只在 shadow / research 模式運作，不得改變正式推薦、PositionMonitor 或 ACTUAL。
> 2 ATR、3 ATR、5 ATR、15 TD、25 TD 等數字只是起始假設，不是最佳參數。正式 V8 維持不變，
> 任何新策略上線須另行授權。

### 3-0：研究設計文件（先做，經確認後才實作）

```
撰寫 docs/strategy_research_plan.md，預先登記：
1. 比較組：V8 baseline、每一項單一變更、多項變更組合。
2. 驗證方式：
   - 以第 2 部分的 Virtual Account（exec_v2、還原權值、風控模組）跑 replay。
   - 時序切分與 Walk-Forward Validation（滾動訓練/驗證窗口）。
   - Purge / Embargo：訓練與驗證之間移除持有期間重疊的樣本，並加 embargo 間隔（至少等於最長持有期間）。
   - 保留一段不參與任何調參的最終測試期間，在看結果前寫死起訖日，只在最後跑一次。
   - 多重比較修正（說明使用的方法，例如 Bonferroni 或 FDR，或 Deflated Sharpe）。
   - 不同市場環境（多頭、謹慎、空頭）分組的穩健性分析。
3. 指標：相對全倉 0050 與相同曝險 0050 的超額報酬、最大回撤、交易次數、平均持股比例、未成交率、
   成本與滑價敏感度（成本 ×1、×1.5、×2）。
4. 參數掃描範圍（例如停損 1.5–3 ATR、目標 2–4 ATR、時間停損 8–20 TD）。
5. 通過標準：最終測試期間超額報酬為正，且群聚修正後 CI 不跨 0；最大回撤不高於 V8 baseline；
   成本 ×1.5 下仍為正。
6. 所有候選組合與失敗結果都要保留並列入報告，不得只回報表現最好的組合。
```

### 3-1～3-7：候選變更（只在 shadow 模式實作）

```
3-1 產業分散：main.py Step 7 呼叫 decision.evaluate() 沒傳 industry，目前全部歸為「其他」，每日最多只能選 2 檔。
    研究版傳入 industry；先從 TWSE / TPEx 上市櫃基本資料補齊產業，仍未知者歸為 UNKNOWN 同一組，每日最多 1 檔。
3-2 只接受 BUY 訊號：只收 trade_signal in (buy, strong_buy)，排除 breakdown / overextended / failed_breakout。
    先用唯讀腳本統計歷史正式推薦中非 BUY 訊號的筆數、比例與相對 0050 表現。
3-3 流動性與均量改用 20 日平均：先確認 DailyPrice.amount / volume 單位與 TWSE / TPEx 一致性（BACKLOG BL-02），
    不一致就回報，不換算寫回 DB。
3-4 交易計畫固定規則（trade_plan_version）：停損、目標以 ATR 計算，取代 AI 產生的價格；AI 只寫說明文字。
    倍數與分批比例依 3-0 掃描決定。
3-5 進場模型：明確定義 entry_low 與 entry_high 的用途，分成兩種模型，不得混用：
    - 限價成交模型：entry_high 為限價上限（即 exec_v2）。
    - 區間確認模型：價格回到 [entry_low, entry_high] 且符合預先定義的確認條件後，於下一根 K 棒開盤進場。
    兩者各自一個 execution_model_version，分開統計。
3-6 短期波段出場規則（position_rule_version）：時間停損以交易日計算、ATR 追蹤停損只上移；
    參數依 3-0 掃描；新增 5 日、10 日評估 horizon。
3-7 相對 0050 強度：rs_20、rs_60 與全市場百分位只寫入研究欄位，不進 SCORE_WEIGHTS。

每項都要有單元測試，並確認正式推薦結果完全不變。
完成後提交研究報告（含全部比較組與失敗組合），然後停止，等我授權。
```

---

# 第 4 部分：5 分K與盤中進場輔助（核心功能，第 1 部分發布後可與第 2 部分並行）

### 4-1：合法免費低延遲資料來源調查（先做）

```
調查 Shioaji（永豐）、富邦 Neo API、元大、群益等合法券商 API，以及 TWSE MIS：
是否免費、是否需要開戶與簽署 API 權限、延遲、分K粒度、歷史分K長度、使用條款（是否允許個人系統使用）、
連線數與頻率限制。輸出比較表並附官方文件連結。
只做調查，不申請帳戶、不輸入任何帳密、不啟用付費服務。完成後停止，由我決定資料源。
```

### 4-2：分K顯示

```
在獨立 feature branch 實作：
1. 5 分K（預設）、15 分K、60 分K、日K；資料源依 4-1 結論，Yahoo Finance 只作 display-only fallback。
2. 整合成交量、建議買進區間、停損停利。
3. 每根 K 棒顯示實際 bar timestamp 與 timezone；標示資料來源、實際延遲（依取得資料計算，
   不得固定假設 15 分鐘）、未完成 K 棒、資料缺口。
4. TWSE MIS 最新可用報價與分K時間分開標示，不合成同一根 K 棒。
5. 資料過期、延遲、缺口或 K 棒未完成時，只顯示趨勢觀察文字，不產生確定的即時進場結論。
6. 不偽造或補畫 OHLCV、不自動下單。
UI 需瀏覽器驗收與截圖（含延遲標示、缺口、未完成 K 棒三種狀態）。
```

### 4-3：盤中進場分析（4-2 完成後；先寫規則文件，經確認後實作）

```
撰寫 docs/intraday_entry_rules_v1.md，把每一項判斷定義成固定規則（條件、門檻、需要的 K 棒數、
資料不足時的輸出），不得由 AI 模型判斷：
1. 日K原始選股條件（直接讀取當日正式推薦的 setup_type、trade_signal、計畫價格）。
2. 目前價格是否符合進場區間（價格符合）。
3. 60 分K方向。
4. 15 分K盤中趨勢。
5. 5 分K止跌、突破、回踩跡象。
6. 成交量與盤中支撐壓力。
7. 追高風險。
8. 觀察結論、原因、下一步（由以上規則組合產生）。

輸出要明確區分「價格符合」與「盤中走勢符合」兩個獨立結果。

分K資料有效性規則：
- 固定規則一律使用「最近已完成的有效 K 棒」。未完成 K 棒可以顯示在圖上，但不參與任何正式確認條件。
- 不得因最新一根 K 棒正在形成，就把所有已完成的歷史 K 棒判定為不可用。
- 5、15、60 分K分別判斷資料完整度、延遲、缺口與可用性，分別輸出狀態；
  某一週期不可用時，只有依賴該週期的規則輸出「資料不足」，其他週期照常判斷。
- 開盤初期 K 棒數不足時，明確列出缺少哪一個週期的確認（例如「60 分K尚無已完成 K 棒」），
  不補畫或偽造 K 棒，也不輸出未經確認的即時進場結論。
- 某週期資料延遲超過規則文件定義的上限、或出現缺口時，該週期判定為不可用並標示原因。

Shadow 紀錄：每次判斷存入 intraday_entry_shadow（判斷時間、使用的最後一根 K 棒時間與來源、延遲、
各項規則結果、結論、rules_version），供事後與實際走勢比對。
只做可解釋的技術觀察與 shadow 紀錄，不改變 V8 正式推薦、交易規則或任何帳本。
UI 需瀏覽器驗收與截圖。
```

---

# 第 5 部分：研究模組清理（延後，不阻擋發布）

```
1. 列出 src/research/ 每個模組被正式流程（main.py、scheduler、services、dashboard、scripts）引用的情況。
2. 未被引用的 _sNN 模組與對應測試、docs/ 下的 session 報告，先列清單給我確認，確認後才搬到 archive/。
```

---

## 待辦紀錄（不是開發 Phase，不阻擋發布）

- **背景監控**：關閉 Dashboard 後的持倉監控與通知尚未完成。只保留設計與成本評估文件，
  不得宣稱 Streamlit 自動刷新等同背景監控。實作需另行授權。
- **PositionMonitor 升級 exec_v2**：需另行授權。

---

## 每個部分結束時的回報格式

```
1. 各任務完成狀態、commit hash、測試數（通過/失敗）、遠端 CI 結果。
2. 實際畫面截圖（有 UI 變更時）。
3. 版本欄位、strategy_fingerprint、生效日。
4. 第 2 部分另附：Virtual Account 結果，FORWARD、REPLAY、SHADOW 分開列出（各附 account_id 與 strategy_fingerprint）；對三個基準的比較；
   price_basis 與資料品質；不確定筆數的三種情境結果。
5. 剩餘限制（樣本數、存活偏差、資料缺口、UNCERTAIN 筆數等）。
然後 STOP，等我指示。