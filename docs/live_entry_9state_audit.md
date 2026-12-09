# Live Entry 九態狀態機稽核（C2）

**模組：** `src/services/live_entry_service.py`
**狀態：** SHADOW（觀察用途，非正式訊號）
**日期：** 2026-12-09

## 判斷優先順序（短路，由上至下）

`compute_live_entry_assessment()` 依下列順序判定，**先命中者勝**：

| # | 守衛 | 條件 | 結果狀態 |
|---|------|------|----------|
| 1 | 訊號過期 | `today - signal_date > max_signal_days`（預設 20TD） | `SIGNAL_EXPIRED` |
| 2 | 無即時報價 | `live_price is None` 或 `quote_quality == "stale"` | `MONITORING` |
| 3 | 官方 SELL/REDUCE | `official_trade_signal in {sell, reduce}` | `CONDITIONS_NOT_MET` |
| 4 | 無進場區間 | `entry_low is None` 或 `entry_high is None` | `CONDITIONS_NOT_MET` |
| 5 | 超漲 | `(live-close)/close > 5%` | `OVERBOUGHT_WARNING` |
| 6 | 突破失敗 | `live_price < entry_low * 0.98` | `FAILED_BREAKOUT` |
| 7 | 突破確認 | `live_price > entry_high` 且量能足 | `BREAKOUT_CONFIRMED` |
| 8 | 突破無量 | `live_price > entry_high` 且 VOLUME 未達 | `WAITING_PULLBACK` |
| 9 | 區間內 | `entry_low ≤ live ≤ entry_high` | `PULLBACK_ENTRY`（pullback/near_breakout setup）或 `WAITING_BREAKOUT` |
| 10 | 預設 | 其餘（通常 `live < entry_low`） | `WAITING_BREAKOUT` |

## 關鍵稽核點（用戶 C2 指定）

### WAIT → 突破確認
- 僅當 `live_price > entry_high` **且** 量能條件未列入 unmet（估算量比 ≥ 0.8）時 → `BREAKOUT_CONFIRMED`。
- 量能不足 → `WAITING_PULLBACK`，不給突破確認。
- **保護：** 單一即時價格 > entry_high 不足以確認；需同時通過量能。測試 `LE11`、`LE20`。

### WAIT FOR PULLBACK → 回測買點
- `WAITING_PULLBACK`：突破後量能不足，等待回測 entry_high 附近。
- `PULLBACK_ENTRY`：價格回到區間內 **且** setup 為 `pullback_buy`/`near_breakout`。
- **區分價格觸及 vs 策略確認：** 回測買點需 setup 型態支持，不只價格落在區間。測試 `LE15`。

### BUY → 超漲警戒
- 即時價較昨收 > 5% → `OVERBOUGHT_WARNING`（優先於突破確認，守衛 #5 在 #7 之前）。
- **保護：** 即使突破 entry_high，若追高幅度過大，先警戒不給 buy。測試 `LE14`。

### 突破確認 → 突破失敗
- `live_price < entry_low * 0.98` → `FAILED_BREAKOUT`（守衛 #6）。
- **不可逆（單次評估內）：** 一旦跌破，不以後續單一價格「靜默恢復」為突破確認。測試 `LE13`、`LE29`。

### 原計畫失效後不得被錯誤恢復
- `FAILED_BREAKOUT` / `SIGNAL_EXPIRED` / `CONDITIONS_NOT_MET` 皆列為 **non-actionable**。
- 本函式為 **無狀態（stateless）單次評估**：每次以當下輸入重算，不持久化「曾突破」旗標，故不會以單一即時價推定歷史路徑。
- **限制（誠實標示）：** 因 stateless，無法確認「曾經突破後回測」的完整歷史路徑；僅以當下價格與區間關係 + setup 型態近似。真正路徑確認需逐 tick 歷史，目前未實作 → 全部標示 SHADOW、未驗證。

### SELL / REDUCE 不得轉為盤中買點
- 守衛 #3 在所有突破判斷之前 → `CONDITIONS_NOT_MET`。
- **保護：** 測試 `LE18`、`LE27`（含 reduce）。

### 污染 / 過期訊號拒絕
- 過期：守衛 #1 → `SIGNAL_EXPIRED`。測試 `LE17`、`LE28`。
- 污染：上游已將 Dec 8 等污染 `forward_signals`/`recommendations` 標為 `is_valid=False`，不進入 Decision Center 查詢（A2），故不會產生盤中卡片。
- stale 報價：守衛 #2 → `MONITORING`，永不 actionable。測試 `LE30`。

## Actionable 定義

僅 `BREAKOUT_CONFIRMED`、`PULLBACK_ENTRY`、`WAITING_BREAKOUT`、`WAITING_PULLBACK` 為「計畫有效」狀態（主卡顯示「計畫有效」）。
`SIGNAL_EXPIRED`、`FAILED_BREAKOUT`、`CONDITIONS_NOT_MET`、`OVERBOUGHT_WARNING`、`MONITORING` → 「計畫失效/過期」或純觀察，**不產生可執行買進提示**。

## Shadow 不變量

`LiveEntryAssessment.is_shadow` 永遠為 `True`；設為 `False` 會 raise `ValueError`（測試 `LE04`、`LE24`）。所有盤中衍生狀態標示為 SHADOW，不修改正式模型、權重或門檻。
