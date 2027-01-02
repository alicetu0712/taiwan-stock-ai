# Data Incidents

Append-only log. Each incident has a canonical entry in `docs/incidents.yaml`.
(Note: `data/` is gitignored; incidents registry lives in `docs/`.)

## INC-2026-12-28-01 — Dec 23 Volume/Amount Unit Error

**Status**: DATA_CONTAMINATED / EXCLUDE_FROM_PERFORMANCE  
**Run date**: 2026-12-28  
**Fixed**: 2026-12-28 20:57 CST  

### Summary

`recovery_dec23.py` wrote Dec 23 daily_prices with raw TWSE units (volume in shares, amount in NT$)
instead of pipeline standard (volume in 千股, amount in 百萬元). The 20-day vol_ma20 window for
Dec 28 included one inflated row (~1,000×), suppressing vol_ratio to ~0.01 for all stocks.

### Affected Records

| Table | DB | Count | ID Range |
|-------|----|-------|----------|
| `daily_prices` | SQLite + Neon | 1,980 | manifested rows from Dec 23 recovery |
| `analysis_results` | Neon | 1 | id=30599 (stock=0050, vol_ratio=0.01) |
| `forward_signals` | Neon | 1 | id=8047 (stock=0050, vol_ratio=0.01, model=v8.0) |

**Note**: qualified_stocks=1 (only 0050 passed through) vs typical ~600+. All other stocks
were excluded earlier in the pipeline before reaching analysis_results.

### Performance Statistics

**NOT YET INTEGRATED**: The performance calculation pipeline does not currently read
`data/incidents.yaml`. Dec 28 results are recorded as EXCLUDE_FROM_PERFORMANCE but
this exclusion is not enforced programmatically. See backlog item in incidents.yaml.

### Root Cause

`recovery_dec23.py._load_artifacts()` lines 150–151 read raw CSV values without applying
pipeline normalization (`÷1,000` for volume, `÷1,000,000` for amount).
Fixed in commit 355f924 (`fix/dec23-unit-normalization`).

### Evidence

- Fix script: `fix/dec23-unit-normalization` branch, `scripts/fix_dec23_units.py`
- Pre-fix snapshots: `artifacts/dec23_recovery/pre_fix_snapshot_sqlite_20261228T125714Z.csv`
  SHA256: `e496a6616fb6ffe8d6392ad55d5e8e263fd006dda1cdd800045db30b5695ff58`
- Pre-fix snapshots: `artifacts/dec23_recovery/pre_fix_snapshot_neon_20261228T125714Z.csv`
  SHA256: `ac0f272d5030ecd5474a6ea02cd42003fc8d989d7f504e6dde48cf06568450c9`
- Post-fix idempotency: dry-run `to_fix=0, already_correct=1980` both DBs

### What Was NOT Contaminated

- `hybrid_forward_decision` Dec 28 (158 rows): MA-based only, no vol_ratio
- `position_daily_snapshots` Dec 28, 2412: price-based only, data_quality_status=COMPLETE
- Dec 28 `daily_prices` backfill (1,960 rows): normal pipeline, correct units

### Authorization

Authorized by: user via chat 2026-12-28 21:11 CST

---

## INC-2026-10-08-01 — Oct 8 Contaminated Daily Prices (Trading Day Mislabel)

**Status**: DATA_CONTAMINATED / FIX_AUTHORIZED / PENDING_EXECUTION
**Detected**: 2027-01-01 (fix/oct9-data-recovery session)
**Fix**: Delete 7,723 rows + insert 721 official rows via single Neon transaction (recovery_oct9.py)

### Summary

`daily_prices` rows for 2026-10-08 (7,723 rows) contain 2026-10-06 data (the last completed
trading session before Oct 7–8). The cron labeled the rows with `trade_date=2026-10-08` even
though the TWSE `STOCK_DAY_ALL` endpoint returned Oct 6 data. The 7,723 count (vs pool ~720)
confirms the write used code without `_is_excluded()` filter, including warrants.

### Affected Data

- `daily_prices`: 7,723 rows labeled 2026-10-08, id range 12,342–20,064 (contain Oct 6 data)
- True Oct 8 data (official TWSE): 721 pool-only rows, available in oct8_insert_manifest.csv
- Oct 6 true data: also in Neon labeled as Oct 8 (will be re-inserted correctly as Oct 6 via gap backfill)

### MA60 Impact on Forward Signals / Outcomes

All `forward_signals` generated from 2026-10-29 onward include Oct 8 in their MA60 window
(need ≥ 60 trading days; there are only 56 trading days between Oct 8 and Oct 29 in Neon).
**All 8,050 `forward_signals` (Oct 29–Dec 31) have MA60 computed with wrong Oct 8 prices.**
All 470 `forward_outcome_evaluations` are also affected.

Error sample (Oct 8 DB vs official TWSE):

| Stock | DB Oct 8 | Official Oct 8 | Diff |
|-------|----------|----------------|------|
| 0050  | 116.50   | 114.95         | -1.33% |
| 2330  | 2585.00  | 2550.00        | -1.35% |
| 2454  | 4920.00  | 4690.00        | -4.67% |
| 1301  | 68.60    | 81.30          | +18.51% |
| 6505  | 101.50   | 110.50         | +8.87%  |

Frozen signals/outcomes are NOT modified by this fix; errors are logged here only.

### Root Cause

Same as INC-2026-10-09-01: `price_collector.py::fetch_twse_daily` labels rows with `trade_date`
(caller-supplied date) instead of `_api_date` (actual date in API response). `STOCK_DAY_ALL`
always returns the most recent completed session, ignoring the `date=` parameter.

### Manifests

- oct8_delete_manifest.csv: 7,723 rows, SHA256 `3c3355482484b8b06fb44727614e7a64704a10765f0896225734a1df0d03e031`
- oct8_insert_manifest.csv: 721 rows, SHA256 `3f0ccfed4d4ae3b60f8be5015f1180db43eaadd3d510058c13bb74d82a053a57`

---

## INC-2026-10-09-01 — Oct 9 Holiday Contamination + Spurious analysis_results

**Status**: DATA_CONTAMINATED / FIX_AUTHORIZED / PENDING_EXECUTION
**Detected**: 2027-01-01 (fix/oct9-data-recovery session)
**Fix**: Delete 7,101 rows via single Neon transaction (recovery_oct9.py)

### Summary

2026-10-09 is a National Day holiday (國慶日補假). The cron ran on Oct 9 and wrote 7,101 rows
to `daily_prices` labeled 2026-10-09, but the TWSE API returned 2026-10-07 data (the last
completed trading session). The pipeline also produced 349 `analysis_results` rows for Oct 9.

### Affected Data

- `daily_prices`: 7,101 rows labeled 2026-10-09, id range 20,066–27,650 (contain Oct 7 data)
- `analysis_results`: 349 rows for 2026-10-09 (holiday date, should not exist)
- True Oct 7 data: also in Neon labeled as Oct 9 (will be re-inserted correctly as Oct 7 via gap backfill)
- True Oct 9 data: permanently unavailable (holiday, no official TWSE data)

### Frozen Data Note

The 349 `analysis_results` rows for Oct 9 are NOT deleted by this fix (they are frozen).
They represent a research artifact (holiday-date analysis) and should be excluded from
any performance evaluation that uses Oct 9 as a trading date.

### Manifests

- delete_manifest.csv (Oct9): 7,101 rows, SHA256 `dfabbac8f0ebd89c6fd4f3981da2484c2e82d2818b332a4e4fd6541b2ca318d9`

---

## INC-2026-09-11-01 — Sep 11 Mislabeled Trading Day Data (DEFERRED)

**Status**: DATA_CONTAMINATED / RESEARCH_EXCLUSION_PENDING / NOT_FIXED_THIS_ROUND
**Detected**: 2027-01-01 (fix/oct9-data-recovery session)
**Scheduled fix**: Phase 2 (outside current 60D window)

### Summary

`daily_prices` rows for 2026-09-11 (6,214 rows) contain Sep 10, 2026 data (previous trading
day). Sep 11 is a genuine trading day; this is a date-mislabel error, not a holiday contamination.
The TWSE `STOCK_DAY_ALL` endpoint ignores the `date=` parameter and returns the latest available
data; the cron labeled it as Sep 11 regardless.

The root cause is the same as the Oct 8 and Oct 9 contaminations (see INC-2026-10-08-01).

### Affected Data

- `daily_prices`: 6,214 rows labeled 2026-09-11 (contain Sep 10 data, id range 499,327–505,540)
- True Sep 11 data: **permanently missing** from production DB (cannot recover via STOCK_DAY_ALL)
- 4,268 rows are warrant-like securities (not in analysis pool); 1,946 rows are 4-digit stocks

### Research Exclusion

**Sep 10 and Sep 11 data must NOT be used for research:**
- Sep 11 in DB contains Sep 10 data (double-counted)
- True Sep 11 data is missing
- Any MA20/MA60 computed using Sep 11 prices carries this contamination
- `forward_signals` start Oct 29 — Sep 11 falls in MA60 window (60 TD before ~Dec 10)
  → 7,093 of 8,050 `forward_signals` have MA60 affected by Sep 11 contamination

### Why Not Fixed This Round

Sep 11 is outside the currently authorized 60-day fix window. True Sep 11 data cannot be
recovered via the same TWSE source (STOCK_DAY_ALL only returns current day). Recovery requires
per-stock historical API (TWSE STOCK_DAY endpoint), which is feasible but not authorized here.

### Next Steps

Phase 2: Use `TWSE STOCK_DAY` per-stock endpoint to recover true Sep 11 prices for pool stocks,
and delete the 1,946 contaminated 4-digit rows. Estimated scope: ~720 pool stocks × 1 API call.

### Recorded By

fix/oct9-data-recovery session, 2027-01-01
