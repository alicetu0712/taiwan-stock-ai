# Product Backlog
> 狀態：NOT_IMPLEMENTED — 本文件僅記錄待辦事項，不觸發任何代碼變更。
> 建立：2026-12-15（Session Dec14 UI 收尾後）

---

## BACKLOG-PRICE: OPT-PRICE-01 官方股價優先及缺漏標的 Fallback

**背景**
Dec14 管線超時的根本原因之一是 TWSE/TPEx 官方 API 返回前日資料（過期），導致 yfinance fallback 被啟動（+229s），合計超出 600s 限制。

**待實作**
1. 官方股價載入層應優先判斷返回資料的 `api_date` 是否等於 `target_date`
2. 若 `api_date ≠ target_date`，直接降為 fallback，不等待 API 重試
3. Fallback 策略優先序：TWSE STOCK_DAY 月報 → TPEx 月報 → yfinance（僅最後手段）
4. 缺漏標的（無任何來源能提供當日股價）應在 daily_prices 標記 `source='missing'`，不寫入 NULL
5. 覆蓋率 Gate：daily_prices 覆蓋率 < 85%（≈ 616/724）時中止管線，不繼續分析

**驗收條件**
- 管線執行時間 p50 < 300s（正常日），p95 < 600s（含 fallback）
- 無 yfinance 超過 60s 的情況
- 官方 API 過期資料不再觸發長時間 fallback

**阻擋因素**：PAID_API_DISABLED（yfinance 替代方案），需先評估成本

---

## BACKLOG-CHIP: 三大法人資料品質審計

**背景**
三大法人（institutional_data）Dec10/11/14 TPEx 均缺失（結構性缺口）；已知欄位語意問題如下。

**待調查**
1. `total_net`（法人淨買賣）欄位：
   - 單位確認（股數 vs 仟股 vs 張數）
   - 合計邏輯：外資 + 投信 + 自營商 = total_net？
   - TPEx 和 TWSE 欄位是否一致
2. TPEx 法人資料結構性缺口：
   - 確認是 API 限制還是 FinMind 資料來源缺失
   - 評估補充來源可行性（TWSE OTC 子市場）
3. 資料時間戳記：chip 資料是否有 T+1 延遲（盤後才有法人資料）
4. 資料品質 Gate：覆蓋率 < 80% 時警告 dashboard（已實作），threshold 合理性驗證

**驗收條件**
- 完整的欄位語意文件（單位、來源、合計邏輯）
- TPEx 缺口明確標記（expected vs bug）

---

## BACKLOG-AI-TOOLKIT: Claude Financial Agent 金融分析工具包

**背景**
現有 AI 分析（AnalysisResults / FS）為批次管線輸出，不支援即席查詢與互動式研究。
目標：建立可供即席使用的 Claude-based Financial Agent 工具包。

**核心需求**
1. **工具包架構**
   - Tool 1: `query_stock_fundamentals(sid)` — EPS、ROE、營收趨勢、財務健康
   - Tool 2: `query_technical_signals(sid)` — v8.0 訊號、breakout 型態、K 線關鍵位
   - Tool 3: `query_chip_analysis(sid)` — 三大法人動向、融資融券
   - Tool 4: `query_market_regime()` — 當前市場空/多判斷、指數趨勢
   - Tool 5: `query_portfolio_exposure()` — 持倉風險、產業集中度
   - Tool 6: `run_ad_hoc_screen(filters)` — 自訂篩選（score 範圍、產業、訊號組合）
2. **Provider 設計**
   - 使用 `claude-sonnet-4-6` 為預設模型（可覆寫）
   - 工具回傳 structured JSON，不返回原始 HTML
   - 支援多輪對話上下文（tool use 迴圈）
3. **安全限制**
   - 工具為唯讀（SELECT only），不寫入 DB
   - 不調用 PAID_API（yfinance / paid market feeds）
   - V8.0 FROZEN：工具不得修改訊號邏輯或參數

**未解決問題**
- 成本控制（見 BACKLOG-AI-COST）
- Neon 連線 pooling（即席查詢 vs 管線批次共用 pool）
- 與現有 MockProvider 的整合（測試環境）

---

## BACKLOG-AI-COST: Claude Provider 成本控制及交易決策依賴審計

**背景**
現有 AI 管線（AnalysisResults）每日批次呼叫 Claude API，但：
1. 無明確的 token 使用量追蹤
2. 無 cost ceiling（成本上限保護）
3. 決策系統依賴 Claude 輸出的程度未審計（如果 AI 返回垃圾怎麼辦）

**待實作**
1. **成本追蹤**
   - 每次 API 呼叫記錄 `input_tokens`, `output_tokens`, `model`, `cost_usd`
   - 寫入 `api_cost_log` 表（新建，永久記錄）
   - Dashboard 加入每日 API 成本顯示
2. **成本 Gate**
   - 單次呼叫 > $0.10 USD 時警告
   - 當日累計 > $5.00 USD 時中止（硬上限，可配置）
3. **決策依賴審計**
   - 明確標記 AI 分析結果中的「純 AI 生成」vs「規則計算」欄位
   - trading_reference 中的所有推薦必須有 deterministic rule 支撐（非純 AI 生成）
   - 建立 AI 輸出可靠性評分（confidence score + fallback threshold）

**驗收條件**
- 完整的 token 使用量 × 日期報表
- 至少 1 個成本 Gate 在 CI 中驗證

---

## BACKLOG-RESEARCH: C1/C2/C3/OPP 真實前向績效驗證

**背景**
Dec14 管線執行了 4 個 candidate_strategy_signals（OPP=3, C1/C2/C3=0）。
現有回測指標為 in-sample 或短期 OOS，缺乏真實前向（prospective）績效。

**現狀**
- OPP（機會池）：v8.0 strong_buy 在當前 regime 的機會候選
- C1：RS60 ≤ 5% 的強勢股（Dec14 無觸發，因 strong_buy 在空頭有正 RS60）
- C2：RS60 ≤ 5% + 額外過濾（同上）
- C3：score 68–72 的「邊際強」股（Dec14 scores 74–78，未觸發）

**待驗證**
1. 建立 OPP v1.0 前向績效追蹤（從 Dec14 實際觸發的 1216/2207/2474 開始）
2. C1/C2/C3 trigger 條件驗證（確認 score 範圍與 RS60 閾值合理）
3. 至少 20 個前向訊號後，計算真實 MFE/MAE/hit_rate
4. 與 V2 Hybrid Entry 基線（OOS -1.09%）比較統計顯著性

**阻擋因素**
- 需要 ≥ 20 個前向觸發 → 估計 2-4 個月自然累積
- C1/C2/C3 在目前市場環境（強空頭）幾乎不觸發
- 回測所需的「獨立 OOS 窗口」尚未確立（RESEARCH_NOT_READY）

**驗收條件**
- 至少 20 個 OPP 訊號有完整 outcome（進場→20TD 後收盤）
- 統計顯著性檢驗（p < 0.05, cluster SE）
- 與 V2 基線比較的 effect size 量化

---

---

## BACKLOG-DB-EFFICIENCY: 資料庫傳輸效率、資料保護與架構遷移

**背景**
2026-12 月 Neon 免費方案 5GB 月公網傳輸配額已達 100%（通知日：2026-12-15）。
根因為高頻 dashboard 查詢（`load_stock_prices()` TTL=300s 全量下載）及管線批次寫入，
長期架構風險為歷史研究資料（Oct29–Dec14 AR/FS/Recs）僅存於 Neon，SQLite 研究表停在 Oct28。

**此 Backlog 分四個階段，各須獨立授權：**

### Phase A — Neon 查詢及傳輸效率優化（短期）**MERGED 2026-12-15**
1. ✅ PositionMonitor：加篩選 `.where(stock_id.in_(rec_ids))` + 只取 4 欄（非 mc_result JSONB）
2. ✅ `load_stock_metadata()` 共用 `@st.cache_data(TTL=86400)`，取代 4 loader 各自 `select(Stock)`
3. ✅ `load_current_regime()` 加 `@st.cache_data(TTL=3600)` 快取層
4. ⬜ `load_stock_prices()`：TTL 300s → 1800s（NOT_IMPLEMENTED）
5. ⬜ `sync_to_neon.py` batch UPSERT（frozen signals 保護）（NOT_IMPLEMENTED）
6. ⬜ N+1 DailyPrice in load_db_recommendations（NOT_IMPLEMENTED）

**驗收條件**：月流量降至 2GB 以內（MEASUREMENT_PENDING）；dashboard 歷史日期查詢、K 線、均線、回測、Forward 績效功能不受損。

### Phase B — 歷史資料安全匯出、備份及完整性驗證（中期）
1. 匯出 Neon Oct29–Dec14 研究資料至本地加密備份（AR/FS/Recs/ExecLogs/candidate_strategy_signals）
2. 完整性驗證：保留原始主鍵、唯一鍵、signal_version、locked_at、is_valid、execution_date、outcomes、candidate strategy registration、歷史資料來源及時間戳
3. 建立 checksum 驗證流程，確保備份與 Neon 一致
4. 備份版本控制（每月保留 1 份快照）

**驗收條件**：備份完整性 checksum PASS；匯出不影響 Neon 運作；主鍵/訊號版本無損。

### Phase C — SQLite-first + Neon 增量同步可行性評估（中長期）
1. 評估 SQLite-first 模式：管線寫 SQLite，每日增量同步關鍵表至 Neon
2. 確認哪些表可降回 SQLite（daily_prices、stocks、chip），哪些需保留 Neon（AR/FS/Recs）
3. 評估 Neon 保留範圍最小化方案（僅同步 dashboard 必要欄位）
4. 設計雙寫驗證：Phase B 備份完成後，才可評估此方案

**阻擋因素**：Phase B 未完成前不得執行；不得修改 USE_NEON；需個別 session 明確授權。

### Phase D — 本機與雲端資料一致性、Rollback 及災難復原（長期）
1. 建立 Neon vs SQLite diff 報告（每週自動比對 key tables row count + max date）
2. 設計 rollback 程序：Neon 不可用時，可從 Phase B 備份恢復並以 SQLite 繼續執行
3. 災難復原測試：模擬 Neon 配額耗盡 / 服務中斷場景，驗證最小降級模式
4. 文件化復原 SOP，紀錄各表優先序及授權要件

**驗收條件**：週報 diff PASS；rollback 演練 PASS；SOP 文件完整。

**全域限制（適用四個 Phase）**
- 不升級付費方案；不刪除歷史資料；不重跑歷史 Pipeline
- 不修改 V8、RC2、候選策略；不補造正式訊號
- 不破壞歷史日期查詢、K 線、均線、回測、Forward 績效、金融分析功能
- 不將預估流量節省視為已驗證成果——所有優化效果均需實測後更新本文件
- Claude Financial Agent 工具包整合及金融因子研究計畫不因本 Backlog 取消

---

> Phase A 中項目 1–3 已於 2026-12-15 合併至 main；項目 4–6 仍為 **NOT_IMPLEMENTED**。  
> Phase B/C/D 全部為 **NOT_IMPLEMENTED**。  
> 實作須在個別 session 中明確授權，並通過所有安全 Gates 後才可進行。
> RESTORE_NOT_FULLY_VERIFIED：Neon 備份 CSV checksum ✓ 但 PostgreSQL schema/constraints 還原能力未完整驗證（P1 狀態）。
