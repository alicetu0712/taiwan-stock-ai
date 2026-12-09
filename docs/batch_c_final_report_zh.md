# AUTH-78C11-C-FINAL 收尾報告

**日期：** 2026-12-08  
**分支：** `main`（Batch C）/ `feature/decision-center-v2`（Batch D P0）  
**報告版本：** v1.0

---

## 1. Dec 8 訊號污染隔離

**根因確認：** 2026-12-08 11:08 CST 直接呼叫 `main.py`，繞過 DATA_READY guard（15:30 CST），以盤中不完整的 OHLCV 寫入 Neon。

**隔離結果（`--apply-neon` 已執行）：**
- 257 筆 `forward_signals`：`is_valid = False`
- 12 筆 `recommendations`：`is_valid = False`
- `invalid_reason`：`"DATA_NOT_READY_DEC8: locked 11:14-14:47CST < 15:30 cutoff"` (57 chars ≤ 60 limit)
- **原始 OHLCV 值保留不動**（非污染欄位未修改）

**時間戳根據：** `locked_at` 為 naive UTC，正確換算：`locked_at + INTERVAL '8 hours'` → 11:14-14:47 CST，全部早於 15:30 閾值。

---

## 2. Dec 8 Neon 價格修復

**根因：** neon_sync 使用 `INSERT OR IGNORE`（first-write-wins）→ 16:30 官方收盤資料被 11:08 盤中值鎖住無法覆蓋。

**修復結果（`repair_dec8_prices.py --apply-neon` 已執行）：**
- 修正筆數：551/1950（OHLCV 有差異）
- 已正確：1399 筆
- Neon-only 57 筆 ETF：超出標準宇宙，不修復
- 關鍵股票驗證：2548=99.10 ✓, 3443=6390 ✓, 1476=401.5 ✓, 1519=509.0 ✓, 2395=654.0 ✓, 0050=91.30 ✓

---

## 3. UPSERT 標準修正

**根因：** `change_pct IS NOT NULL` 作為「官方資料」判斷依據過嚴；TWSE 官方收盤有時不回傳 `change_pct`（如 2548 close=99.10 但 change_pct=None），導致官方值未能覆蓋盤中值。

**修正（`main.py` 已更新）：**
- 舊邏輯：`if row.get("change_pct") is not None: UPDATE`
- 新邏輯：`if row.get("close") is not None: UPDATE`（通過 DATA_READY guard = 官方資料）
- 增加 `existing.open = row.get("open")` 以完整更新 OHLC

---

## 4. CI 測試修復

| 測試 | 問題根因 | 修正方式 |
|------|----------|----------|
| N11 `test_no_neon_url` | `config.py load_dotenv(override=True)` 在 import 時注入 `NEON_URL` | `monkeypatch.delenv("NEON_URL")` 後再 assert |
| N12 `test_no_anthropic_api_key` | 同上機制（`ANTHROPIC_API_KEY`） | `monkeypatch.delenv("ANTHROPIC_API_KEY")` |
| TC10 `test_cron_state_json` | 依賴 `data/.cron_state.json` 實體檔案（環境相依） | 改用 historical fixture dict，不讀本機檔案 |

---

## 5. Recommendation 重複防護

**調查結論：** `(date, stock_id)` 重複為假陽性。股票 2395、3443 各有 2 筆不同 tier（`opportunity` + `watch`），業務合法。

**實際重複：** `(date, stock_id, tier)` 層級 → 0 筆真正重複。

**防護措施：**
- Neon：已新增 `UNIQUE (date, stock_id, tier)` constraint（`recommendations_date_stock_id_tier_unique`）
- SQLite ORM（`src/database.py`）：已新增 `UniqueConstraint("date", "stock_id", "tier", name="uq_rec_date_stock_tier")`
- 兩端 schema 一致，新建 DB 自動防護

---

## 6. Dec 8 已知未解項目

| 項目 | 狀態 | 說明 |
|------|------|------|
| `analysis_results` Dec 8 | 未隔離 | 無 `is_valid` 欄位，無法標記；257 筆為衍生分析，非原始訊號 |
| 57 Neon-only ETF 股票 | 未修復 | 超出標準宇宙（DailyPrice 不追蹤 ETF），盤中殘留 |
| SQLite Dec 8 | 完整正確 | 1950 筆均為 16:30 官方收盤資料 |
| GitHub Actions CI | Pending | 本機 4962 tests pass；CI pipeline 等 push 後驗證 |

---

## 7. Batch D P0：盤中進場評估（Signal Latency 根因及修正）

### 訊號延遲根因診斷

| 延遲層 | 根因 | 說明 |
|--------|------|------|
| **資料來源** | Dashboard 顯示 DB close price（`DailyPrice`，16:30 更新），非即時 | `load_stock_prices()` TTL=300s；資料每日 16:30 更新一次 |
| **快取 TTL** | 大多數 loader TTL=1800s（30 分鐘） | 分析結果、評分快照最多 30 分過期 |
| **進場區失效** | `_sanitize_trading_plan()` 只在 stop ≥ price 或 entry_low > 1.5× price 時重算 | 正常 ±3% 波動不觸發重算；昨日進場區對今日開盤毫無意義 |
| **盤中脈絡缺失** | `intraday_collector.py`（TWSE MIS API, ~5s delay）存在但 dashboard 未接入 | 突破/回測狀態無法在盤中評估 |

### Batch D P0 實作完成項目

**新增 `src/services/live_entry_service.py`**
- `LiveEntryState`（9態）：等待突破 / 突破確認 / 等待回測 / 回測買點 / 突破失敗 / 超漲警戒 / 條件未達 / 訊號過期 / 觀察中
- `compute_live_entry_assessment()`：官方訊號 + 即時報價 → 狀態判定
- `compute_relative_volume()`：盤中時間調整相對量（不以盤中原始量直接代替日量）
- `is_shadow` 不可變量：`False` → `ValueError`（shadow 約束強制）

**新增 `dashboard/loaders.py`**
- `load_live_prices(stock_ids, ttl=30s)`：TWSE MIS API 批次查詢，TTL=30s
- `load_avg_volumes(stock_ids, ttl=1800s)`：過去 20TD SQLite 日均量

**更新 `dashboard/_pages/overview.py`**
- `render_rec_card()` 加入 `live_prices` / `avg_volumes` 參數
- 新增 "📡 盤中進場狀態（Shadow）" expander：
  - 狀態徽章（顏色標示） + 即時價 + 與昨收漲跌%
  - 相對成交量（x 20D 均量）
  - 下一關鍵價位 + 標籤
  - 即時 R/R（由即時價計算，非昨收）
  - 尚未滿足的進場條件清單

**測試：** 33 tests（LE01-LE25）全部通過

**執行限制（嚴格遵守）：**
> 正式策略驗證完成前，盤中衍生訊號僅作觀察或 Shadow 使用。  
> 禁止覆寫正式歷史訊號、污染正式收盤資料、擅自修改策略權重或啟用 V3。

---

## Git 狀態

| 分支 | 最新 commit | 內容 |
|------|-------------|------|
| `main` | `2ca86ca` | SQLite UniqueConstraint |
| `feature/decision-center-v2` | `36f87e9` | Batch D P0 Live Entry Assessment |

**測試數：** 4962 collected；上一已知通過數：full suite exit code 0 ✓

**生產環境（Neon + SQLite）：**
- Dec 8 signal 隔離完成 ✓
- Dec 8 price 修復完成 ✓
- DATA_READY guard 保留 ✓
- production runtime SHA 不變 ✓
