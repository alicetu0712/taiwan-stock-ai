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

## BACKLOG-DB-EFFICIENCY: Neon 流量優化 & DB 查詢效率

**背景**
Dec15 Neon 免費方案 5GB 配額耗盡（根因：P3 Neon 流量 audit）。最高風險：PositionMonitor 全表載入 JSONB，月耗 ~680MB。

**待實作**（P3 audit 已確認優先序）
1. **高優先**：`loaders.py` PositionMonitor 加篩選 `.where(stock_id.in_(rec_ids))` + 只取 4 欄（非 mc_result JSONB）
2. **高優先**：`loaders.py` `load_stock_metadata()` 共用 `@st.cache_data(TTL=86400)`，取代 4 個 loader 各自 `select(Stock)`
3. **中優先**：`sync_to_neon.py` N+1 批次 UPSERT（frozen signals 保護）
4. **中優先**：`load_current_regime()` 加 `@st.cache_data(TTL=3600)` 快取層
5. **中優先**：`load_stock_prices()` TTL 300s → 1800s
6. **低優先**：N+1 DailyPrice in load_db_recommendations/load_opportunity_recs/load_avg_volumes

**進度**
- feature-dev branch `feature/db-efficiency-ai-toolkit` 已完成 Phase A（21 tests）— **待合併至 main**
- 生產主支路（main/stock_platform）：**NOT_IMPLEMENTED**

**驗收條件**
- Neon 月流量 < 2GB（Neon Launch plan 10GB/月 70% 以下）
- 無 PositionMonitor 全表載入事件
- 所有 loader 測試 PASS，RC2 sentinel UNCHANGED

**阻擋因素**：feature-dev 合併條件尚未全部達成（見 Section E Dec15 16:30 pending）

---

> 以上 6 項目在 **生產主支路** 均為 **NOT_IMPLEMENTED**。  
> feature-dev branch 中 DB-EFFICIENCY/AI-TOOLKIT/AI-COST/RESEARCH-QUALITY 有 Phases A-D 實作，待 Section E 驗收後合併。  
> 實作須在個別 session 中明確授權，並通過所有安全 Gates 後才可進行。
> RESTORE_NOT_FULLY_VERIFIED：Neon 備份 CSV checksum ✓ 但 PostgreSQL schema/constraints 還原能力未完整驗證（P1 狀態）。
