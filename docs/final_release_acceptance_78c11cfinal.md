# AUTH-78C11-C-FINAL — Final Release & Live Entry Acceptance

**日期：** 2026-12-09
**分支：** `feature/decision-center-v2`（未合併、未部署）
**狀態摘要：** 工程修正全部完成並本機驗證；**CI 實跑與線上網站驗收需 push 後才能產生**（本環境無法啟動瀏覽器或觸發 GitHub Actions）。

---

## A. Batch C 最終發布驗收

| # | 項目 | 狀態 | 證據 |
|---|------|------|------|
| A1 | 551 修正逐筆正確 + 1399 未受影響 | ✅ 驗證 | 1950 overlap 全部 SQLite(官方)=Neon，**0 mismatch** |
| A2 | 隔離訊號被所有查詢排除 | ✅ 修正+驗證 | **發現 5 筆未隔離 rec**（21:00 CST run 新建 4 + 2548 不一致狀態）→ 全隔離；加 `is_valid` 過濾至 evidence/outcome/entry_timing/backtest_full/backtest_comparison/research_backtest |
| A3 | analysis_results 消費端隔離 | ✅ 修正 | AnalysisResult ORM+migration 加 `is_valid`；Neon 257 筆隔離；candidate_pool/backtest_service/dashboard ranking 加過濾 |
| A4 | 57 Neon-only ETF 消費影響 | ✅ 稽核 | benchmark 僅 0050/0056（在 overlap，已修復 91.3/46.5）；57 檔非 benchmark、非可分析宇宙（不在 `stocks`）；**未刪除**，記錄待官方 ETF 回補 |
| A5 | 實體 SQLite UNIQUE(date,stock_id,tier) | ✅ 修正+套用 | 原 ORM-only；新增 `_migrate_recommendations_unique_constraint`；實體 DB `CREATE UNIQUE INDEX uq_rec_date_stock_tier`（0 現有重複）|
| A6 | UNIQUE conflict 重複執行/並行行為 | ✅ 驗證 | 重複 (date,stock_id,tier) → IntegrityError；不同 tier → allowed；INSERT OR IGNORE 冪等；check-then-insert 單進程安全，約束為並行競態安全網 |
| A7 | UPSERT 安全性（不只 close IS NOT NULL）| ✅ 強化 | Step 1b 新增 **OHLC 完整性** + **反降級**（close-only 不覆蓋完整列）+ 欄位級 coalesce；provenance/date 由 PRICE_DATE_MISMATCH gate、coverage 由 validate_price_data 上游確保 |
| A8 | N11/N12 真正隔離（非先刪再斷言）| ✅ 修正+驗證 | 移除測試內自刪；隔離移至 conftest dotenv sanitizer（robust against import timing）；新增 neon.tech/sk-ant 掃描；**證明非空洞**（注入真 secret 會 FAIL）|
| A9 | 4962 完整統計 + 實際指令 | ⏳ 進行中 | 指令：`python3 -m pytest tests/ -p no:cacheprovider`；結果見下方「測試統計」 |
| A10 | GitHub Actions 3.11/3.13 + lint | ⚠️ 本機預驗證 | **本機** black/isort/ruff/flake8 全過（CI scope: src/dashboard/tests/config.py）；**實際 GitHub Actions 需 push 後才有結果**（本環境無法觸發）|
| A11 | RC2 hash / origin SHA / runtime SHA | ✅ 核對 | 見下方「版本核對」 |

### 版本核對（A11）
- **部署中 production main.py** = `origin/main:main.py` SHA `970afc49f42696...`（**未變動**；我的 A7 改動在 feature branch，未部署）
- `origin/main` = `9b40f4fb...`
- local `main` = `2ca86ca`（SQLite UniqueConstraint，未 push）
- `feature/decision-center-v2` HEAD = 見 git log（Batch C 強化 + Batch D P0）
- **RC-2 保護檔** = `scripts/backfill_daily_prices.py`（**非** research_backtest_service）；hash `18590acad30cce...` **未變**；`test_session63_rc2_authorization` 24 passed ✓（我未觸及該檔）

---

## B. Batch D P0 原始需求（M1-M10）— Live Entry 為「附加」非「取代」

| 需求 | 狀態 | 說明 |
|------|------|------|
| 歷史訊號回顧 / 目前操作評估分離 | ✅ | 主卡：昨日正式訊號（交易計畫）vs SHADOW 盤中觀察，明確標示分離 |
| 價格日期 / 訊號日期 / 分析日期 / 行情時間 | ✅ | 主卡 price_date 標籤 + 盤中細節顯示訊號日期、行情時間、報價品質 |
| Price Position / Strategy Confirmation / Plan Validity | ✅ | MA20 乖離（位置）、setup_type/decision_label（策略確認）、主卡「計畫有效/失效」 |
| 阻力位 / 支撐位 | ✅（既有）| decision.py triggers：前高、MA20/MA10 支撐、壓力 |
| **毛／淨 R/R 共用函式** | ✅ 補齊 | **原為缺口**（多處 inline 僅毛）→ 新增 `src/services/rr_calculator.py`；main/live_entry 統一使用；主卡顯示「毛 X.Xx / 淨 X.Xx」 |
| 互動進場價格試算 | ⚠️ 部分 | 「部位試算」expander（張數/金額/風險）存在；**互動式自訂進場價 what-if 未實作**（誠實標示，未重新設計）|
| 價格位置圖 | ⚠️ 部分 | 進場區間以文字/數值呈現；**視覺化位置圖未實作**（誠實標示）|
| 原始計畫 + 技術分析摺疊區 | ✅ | 「🧪 專業數據」expander（tech_metrics）+「📡 盤中觀察細節」expander |
| 訊號信心正確定義 | ✅（既有）| confidence（分析品質）顯示於模型資訊列 |
| 污染/失效/過期訊號禁止 buy 提示 | ✅ | 9 態守衛（見 C2）：expired/failed/stale/sell → non-actionable |

**未完成（誠實）：** 互動進場試算、價格位置圖為部分（文字層完成，視覺化未做）。其餘 M1-M10 全部具備。

---

## C. Live Entry Assessment 實際驗收

### C1 真正自動更新
- ✅ `_live_autorefresh_and_meta()` 以原生 `st.fragment(run_every=30)` 在**交易時段**（09:00–13:30 CST, Mon–Fri）每 ~30 秒 rerun；非交易時段不輪詢（避免全市場高頻輪詢）
- ✅ 顯示：行情來源（TWSE MIS ~5s 延遲）、原始 timestamp（quote.update_time）、報價品質 tag（盤中即時/昨日收盤·非即時/休市）
- ✅ API 失敗 → `intraday_collector` 回 None → 評估轉 MONITORING，**不以昨收冒充即時**
- ⚠️ **線上實際刷新行為需真實網站驗證**（本環境無法啟動 Streamlit；`st.fragment(run_every)` 行為以程式碼保證 + graceful degradation）

### C2 九態狀態機稽核
- ✅ 完整稽核文件：`docs/live_entry_9state_audit.md`（優先順序、轉換規則、守衛）
- ✅ 關鍵保護（測試覆蓋）：
  - WAIT→突破確認需量能（非單一價格）— LE11/LE20
  - BUY→超漲警戒優先於突破確認 — LE14
  - 突破→失敗後不被單一價格靜默恢復 — LE13/LE29
  - SELL/REDUCE 不轉盤中買點 — LE18/LE27
  - 過期/污染/stale 拒絕 actionable — LE17/LE28/LE30
- ✅ 誠實限制：stateless 單次評估，無法確認完整歷史路徑（逐 tick）；全部標示 SHADOW

### C3 盤中相對成交量
- ✅ **誠實標示為「時間比例估算量比」**（`RELATIVE_VOLUME_LABEL` + `RELATIVE_VOLUME_CAVEAT`）；明確聲明**非**真正同時段歷史盤中量曲線比較
- ✅ 20TD 均量由 SQLite `load_avg_volumes`（排除 volume IS NULL）
- ⚠️ 真正同時段相對量需歷史盤中量曲線（intraday volume profile），平台尚未蒐集 → 誠實標示為估算
- ⚠️ 線上 Dashboard 取 SQLite 均量：部署環境資料來源須確認（Neon vs SQLite）；見「已知限制」

### C4 Decision Center 主要畫面
- ✅ 盤中評估移至**主卡**（非僅 expander）：狀態徽章、即時價+時間、% vs 昨收、報價新鮮度、下一關鍵價、毛/淨即時 R/R、估算量比、計畫有效性、未達條件
- ✅ 技術細節/歷史計畫/研究 → 摺疊區
- ✅ 明確區分「正式訊號」vs「SHADOW 觀察」

---

## D. 正式交付 — 誠實狀態

| 項目 | 狀態 |
|------|------|
| feature 與最新 main 整合 + 完整 CI | ⏳ 待 push；本機測試+lint 已預驗證 |
| Batch C 通過後合併部署 Batch D P0 | ⏸️ 待 CI green + 用戶確認（未自行部署）|
| 下一交易日自動執行驗證 | ⏸️ 需等實際交易日 cron 執行 |
| **實際線上網站驗證（截圖/華固卡片/刷新/中斷）** | ❌ **本環境無法執行**：無瀏覽器；dashboard 需 live_monitor Provider（HTTP）無法在此啟動（S71C 已知）。需在可連線環境以 Playwright/實機驗證 |
| 部署 SHA + 完整 CI 結果 | ⏳ 待 push |

---

## 測試統計（A9）
見 `docs/` 更新或 session 報告；指令 `python3 -m pytest tests/ -p no:cacheprovider`。
已知 pre-existing flaky：`test_v2_research_audit::test_RA09`（隨機資料，隔離下 PASS）；
`test_migration_postgresql` 3 筆為本機 PostgreSQL 環境/順序問題（有無我的改動皆失敗，非回歸）。

## 安全合規
- 未啟用 V3、未改策略權重/門檻/entry_range 算法、未繞過 Guard
- 未刪除/覆寫/解鎖原始正式 ForwardSignal（僅 is_valid 隔離，原值保留）
- RC-2 保護檔未觸及
- 盤中衍生訊號全程 SHADOW（`is_shadow` 不變量強制）
- production runtime（origin/main main.py 970afc49）未變動
