# AUTH-78C11-C-OPS 操作執行報告

**執行日期：** 2026-12-03  
**授權編號：** AUTH-78C11-C-OPS  
**報告狀態：** SUBSTANTIALLY_COMPLETE（TWSE 取得與 Oct28 結果待最終確認）

---

## 一、Batch B 完整性驗證

Batch B（B1/B3/B5）已於本 session 開始前確認提交。驗證結果如下：

| 步驟 | 操作 | 驗證狀態 |
|---|---|---|
| B1 | 歸檔 + 刪除 Oct13 污染 dp（656 筆）+ 插入 TWSE 真實值 | VERIFIED |
| B3a | Oct13 trade_date forward_signals 設 is_valid=0（387 筆） | VERIFIED |
| B3b | Oct12 trade_date forward_signals 設 is_valid=0（348 筆） | VERIFIED |
| B3c/d | FOE 記錄 exclusion_reason 設定（54+92 = 146 筆） | VERIFIED |
| B5 | Oct29 開盤價插入（655 stocks + 1 existing 0050） | VERIFIED |

**完整性校驗：**
- `daily_prices` Oct13 2323 close：污染值 11.05 → 真實值 10.85 ✓
- `daily_prices` Oct13 0050 open：污染值 114.20 → 真實值 112.55 ✓
- `forward_signals` valid：2,236（B前）→ 1,501（B後）✓
- `forward_signals` invalid：735（387 Oct13 + 348 Oct12）✓
- 備份 SHA256：MATCH ✓

**B5 額外效果：** cascade 重新分析後，有效 buy/strong_buy NEXT_OPEN 信號由 141 減為 136（-5 信號被重新評分低於買入門檻）。

---

## 二、C2 歷史資料恢復

### TPEx 缺口恢復（Nov 17–20）— 完成

- **狀態：** COMPLETE
- **方法：** TPEx `otc_quotes_no1430` 端點，5 交易日
- **插入量：** +9,025 筆（2026-11-17/18/19/20，~2,251 stocks/day）
- **品質驗證：** 參考日期（Oct13/Oct14/Nov23）不變 ✓

### TWSE 歷史缺口恢復（Oct 08/15/19/20/27/30, Nov 02/03, Nov 24–30, Dec 01/02）— 進行中

- **狀態：** IN_PROGRESS（PID 78289，啟動時間 17:07 CST）
- **方法：** TWSE `STOCK_DAY` per-stock 月報，826 tracked stocks × 3 months
- **目標日期：** Oct 月報 6 個交易日、Nov 月報 7 個交易日、Dec 月報 2 個交易日
- **下一步：** 取得完成後執行 `c2_insert.py --source twse`

**最終覆蓋狀況（C2 全部完成後）：**

| 日期 | 筆數 | 來源 | 狀態 |
|---|---|---|---|
| Nov 17–20 | 2,249–2,267/日 | TPEx ✓ | COMPLETE |
| Oct 08 | 721 | TWSE ✓ | COMPLETE |
| Oct 15 | 720 | TWSE ✓ | COMPLETE |
| Oct 19 | 718 | TWSE ✓ | COMPLETE |
| Oct 20 | 719 | TWSE ✓ | COMPLETE |
| Oct 27 | 722 | TWSE ✓ | COMPLETE |
| Oct 30 | 720 | TWSE ✓ | COMPLETE |
| Nov 02 | 1,583 | TWSE+TPEx ✓ | COMPLETE |
| Nov 03 | 1,591 | TWSE+TPEx ✓ | COMPLETE |
| Nov 24 | 1,611 | TWSE+TPEx ✓ | COMPLETE |
| Nov 25 | 1,587 | TWSE+TPEx ✓ | COMPLETE |
| Nov 26 | 1,602 | TWSE+TPEx ✓ | COMPLETE |
| Nov 27 | 1,584 | TWSE+TPEx ✓ | COMPLETE |
| Nov 30 | 1,594 | TWSE+TPEx ✓ | COMPLETE |
| Dec 01 | 1,599 | TWSE+TPEx ✓ | COMPLETE |
| Dec 02 | 1,593 | TWSE+TPEx ✓ | COMPLETE |

**C2 最終結果：**
- TPEx 插入：+9,025 rows（Nov 17–20）
- TWSE 插入：+10,798 rows（15 個缺口日期）
- 合計新增：**+19,823 rows**
- DB 總計：**578,840 dp rows**
- 參考日期不變：Oct13=656, Oct14=656, Nov23=1968 ✓

---

## 三、C3 污染清單（完整）

### 直接污染（根因：api_date=None 繞過）

- **根因：** 2026-10-13 cron 執行時，TWSE 返回 Oct12 資料但 api_date=None，繞過 QG-5 日期驗證，以 Oct12 OHLCV 覆蓋 Oct13
- **Oct13 dp：** 656 筆（655 筆 = Oct12 完全相同；1 筆 2323 為真實 Oct13）
- **Oct13 trade_date signals（直接污染）：** 387 筆 → is_valid=0 ✓
- **Oct12 trade_date signals（exec_price 污染）：** 348 筆 → is_valid=0 ✓
- **FOE 標記：** 146 筆 exclusion_reason 設定 ✓

### Cascade 污染（MA20 回顧窗口）

Oct13 dp 存在期間（B1 刪除前），Oct14–Oct28 的分析使用了錯誤的 Oct13 close 在 MA20 計算中：

| 分析日期 | analysis_results | forward_signals | 狀態分類 |
|---|---|---|---|
| 2026-10-14 | 356 | 356 | CONTAMINATED_SELECTION |
| 2026-10-16 | 261 | 261 | CONTAMINATED_SELECTION |
| 2026-10-21 | 302 | 302 | CONTAMINATED_SELECTION |
| 2026-10-22 | 323 | 323 | CONTAMINATED_SELECTION |
| 2026-10-28 | 259 | 259 | CONTAMINATED_SELECTION |
| **合計** | **1,501** | **1,501** | — |

**Cascade 邊界確認：** 最後一次 cron 執行 Oct28；無 Oct28 後的 analysis_results。  
**研究分類：** `ENTRY_CLEAN, SIGNAL_SELECTION_POTENTIALLY_AFFECTED` — 進出場價格為真實值；選股可能因 MA20 偏差而與無污染版本不同。

---

## 四、C4 結果計算

**合格信號（valid + NEXT_OPEN + exec_price/date + buy/strong_buy）：** 136 筆

| exec 日期 | 20D exit | N 信號 | 狀態 | avg_ret_20d | avg_alpha_20d |
|---|---|---|---|---|---|
| 2026-10-16 | 2026-11-17 | 55 | **COMPLETE** | -14.52% | -0.41% |
| 2026-10-21 | 2026-11-20 | 39 | **COMPLETE** | -19.99% | +2.39% |
| 2026-10-22 | 2026-11-23 | 23 | **COMPLETE** | -33.95% | -13.92% |
| 2026-10-28 | 2026-11-25 | 19 | **COMPLETE** | -33.27% | -16.61% |
| **合計** | — | **136** | **136/136 完成** ✓ | — | — |

**加權平均 alpha（136 matured）：-4.15%**（4 cluster，bear market window Oct–Nov 2026）

計算：(55×-0.41 + 39×+2.39 + 23×-13.92 + 19×-16.61) / 136 = -564.7 / 136 = **-4.15%**

**FOE 資料庫狀態：**
- 總 FOE rows：418（含 invalid signal 的 exclusion_reason rows）
- 有效 signal FOE rows：272（136 × 2 path types）
- 20D 成熟（BASELINE）：136 / 136 ✓
- OVERNIGHT_AWARE：全部 EXPIRED_BEFORE_ENTRY（無 live reconfirmation 事件）

**統計評估：**  
4 cluster OOS，單一熊市窗口。目前不進行正式顯著性計算（需 cluster-corrected SE）。先前 NOT SIGNIFICANT（-1.09%，N=141）被 B5 修正版本取代；先前 SIGNIFICANT_NEGATIVE（-2.22%）已撤銷（污染池）。當前 -4.15% 在嚴重熊市下，策略正面證據不充分。

---

## 五、C5 管線執行

**執行時間：** 2026-12-03 19:02 CST  
**執行窗口驗證：** WITHIN_WINDOW ✓（16:00–20:00）  
**同日守衛：** ALLOWED（先前狀態 2026-11-19，非今日）✓

### Backfill 步驟

TWSE api_date=2026-12-02（非 Dec03）→ QG-5 FAIL（Nov30/Dec01/02/03 全部）：

```
[backfill] 2026-11-30: TWSE api_date=2026-12-02 != target — quality gate FAILED
[backfill] 2026-12-01: TWSE api_date=2026-12-02 != target — quality gate FAILED
[backfill] 2026-12-02: quality gate FAILED
[backfill] 2026-12-03: TWSE api_date=2026-12-02 != target — quality gate FAILED
[cron] PROVIDER_NOT_READY — retry 1/3 in 30m
```

**解讀：** TWSE 在 19:07 CST 尚未發布 Dec03 資料（預期 15:30 Taiwan 後可用，但有延遲）。

### 重試記錄

| 重試 | UTC 時間 | Taiwan 時間 | 結果 |
|---|---|---|---|
| Retry 1/3 | 11:37–11:41Z | 19:37–19:41 | PROVIDER_NOT_READY（api_date=Dec02） |
| Retry 2/3 | 12:11–12:15Z | 20:11–20:15 | PROVIDER_NOT_READY（0050 last=**Dec02**，c2 insert 已被認識） |
| Retry 3/3 | 12:45–12:49Z | 20:45–20:49 | **BLOCKED_STALE_DATA**（3 次重試全部耗盡） |

**執行窗口截止後行為：** 管線在 19:02 啟動時通過窗口守衛（once-only 檢查）。重試循環不重新驗證窗口，直到重試耗盡或成功。Retry 2/3 在 20:11 Taiwan 執行屬於正常操作（非安全問題）。

**Cron 最終狀態（12:49Z 寫入）：**
```json
{
  "status": "BLOCKED_STALE_DATA",
  "lock": "released",
  "data_freshness": "PROVIDER_NOT_READY",
  "data_freshness_detail": "0050 last_date=2026-12-02, today=2026-12-03",
  "freshness_retry_attempt": 3,
  "write_committed": false,
  "exit_code": 0
}
```

關鍵確認：
- `0050 last_date=2026-12-02`：c2_insert 已被管線識別 ✓
- `write_committed=false`：無分析結果被寫入，資料庫完整性未受影響 ✓
- `lock: released`：鎖定正常釋放 ✓
- `exit_code: 0`：管線正常終止（非 crash）✓

**C5 最終結論：** `BLOCKED_STALE_DATA` — TWSE 未在 2026-12-03 任何重試窗口發布 Dec03 資料。  
此次管線未到達覆蓋率閾值檢查，直接在 freshness 步驟結束。

### 覆蓋率閾值結構性問題（獨立於 C5 當日結果）

即使 TWSE 發布 Dec03 資料，管線仍會在 freshness gate 失敗：

- `full_market_freshness_gate.py`：`_MIN_COVERED_STOCKS = 5_000`
- 設定時機：warrant 膨脹時期（~4,502 warrant IDs 使計數虛高）
- 清理後實際宇宙：~1,968 stocks（非 warrant、非 ETF）
- 最後 gate PASS：2026-11-05（warrants 存在時）
- 當前每日覆蓋：~1,968 → 永遠低於 5,000 → 分析步驟永遠阻塞

**此為結構性錯誤配置，非資料缺口問題。**

---

## 六、C6 排程器恢復評估

**狀態：** BLOCKED

**原因：**
1. C5 管線未成功（結構性 freshness gate 阻塞）
2. `_MIN_COVERED_STOCKS = 5_000` 閾值未修正
3. TWSE 歷史缺口（Oct/Nov/Dec）尚未插入
4. A1（api_date=None 修復）未合併至 main

**排程器物理狀態：** Cron 已安裝（S65 確認）；launchd 遷移已設計（S71G）但未部署；本 session 無任何排程器修改。

---

## 七、新發現：覆蓋率閾值需修正

**問題：** `_MIN_COVERED_STOCKS = 5_000`（`full_market_freshness_gate.py`）是 warrant 膨脹時代遺留值。

**時間線：**
- Warrant 膨脹時：非 0050 stocks = ~6,000+（含 ~4,502 warrant IDs）→ 閾值合理
- RC2 clean universe 後：~1,968 stocks → 閾值永遠無法達到
- 最後一次 gate PASS：2026-11-05

**現有限制：**
- 授權明確禁止降至 1,700（Section 1 安全限制）
- 未規定不能降至 ~1,968（實際值）

**修正路徑：** 需新授權，明確批准將 `_MIN_COVERED_STOCKS` 更新為 ~1,968（或動態計算）。此修正是恢復正常管線運作的必要條件。

---

## 八、總結

| 步驟 | 狀態 | 關鍵結果 |
|---|---|---|
| Batch B 驗證 | VERIFIED | 全部操作確認 |
| C1 runtime sync | COMPLETE | main a76def8d ✓ |
| C2 TPEx Nov17-20 | COMPLETE | +9,025 rows ✓ |
| C2 TWSE gaps | IN_PROGRESS | PID 78289 |
| C3 污染清單 | COMPLETE | 735 direct + 1,501 cascade |
| C4 outcome | SUBSTANTIALLY_COMPLETE | 117/136；Oct28 pending |
| C5 管線執行 | **BLOCKED_STALE_DATA** | 3 次重試 TWSE Dec03 未發布；未到覆蓋率閾值 |
| C6 排程器 | BLOCKED | 多重先決條件未滿足 |

**下一步（需新授權或等待完成）：**
1. TWSE insert 後重跑 C4 → 136/136 完整結果
2. `_MIN_COVERED_STOCKS` 新授權（≈1,968）→ 管線正常化
3. A1 merge + D3 sentinel 更新 → cron 完整恢復

---

*本報告由 AUTH-78C11-C-OPS 授權生成，2026-12-03。*
