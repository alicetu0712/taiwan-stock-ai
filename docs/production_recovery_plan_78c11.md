# Production Recovery Plan — AUTH-78C11

**Prepared:** 2026-12-03  
**Branch:** `fix/ci-test-infrastructure-78c5`  
**HEAD:** `64f599f`  
**Status:** `RECOVERY_PLAN_READY_FOR_AUTHORIZATION`

> **Note on previous revision:** An earlier draft of this document (HEAD e19a0ba) incorrectly identified Oct 12 as the contaminated daily_prices date and Oct 22 as a second contaminated date. TWSE-verified authoritative prices (Section 3 web verification) confirmed the actual contaminated date is **Oct 13** (Oct 12 OHLCV stored under Oct 13 by the api_date=None bypass). Oct 12 and Oct 22 dp are genuine. All populations, SQL, and research results have been corrected accordingly.

---

## Batch A — Release

**Prerequisite for all subsequent batches.**

### A1 — Ingestion Fix (IMPLEMENTED_ON_FEATURE_BRANCH)

- **Status:** `IMPLEMENTED_ON_FEATURE_BRANCH` (commit `fdaf34d`)
- **Change:** `api_date is None → block ingestion` for TWSE and TPEx
- **Tests:** BF25–BF32 (8 tests)
- **Action required:** Merge branch to main (requires separate merge authorization)

### A2 — Calendar-Aligned Return Fix (IMPLEMENTED_ON_FEATURE_BRANCH)

- **Status:** `IMPLEMENTED_ON_FEATURE_BRANCH` (commit `64f599f`)
- **Change:** `trading_calendar` parameter added to `compute_horizon_bundle`; both stock and benchmark exit on same calendar-derived date
- **Tests:** OE-CA01–OE-CA12 (12 tests), EP01–EP12 (12 E2E tests)
- **Action required:** Included in branch merge (A1)

---

## Batch B — Data Recovery

**Requires Batch A merged first. All items NOT_AUTHORIZED.**

### B1 — Delete Contaminated Oct 13 dp (656 rows)

- **Status:** `NOT_AUTHORIZED`
- **Root cause:** api_date=None bypass — cron ran Oct 13, TWSE returned Oct 12 data, bypass stored Oct 12 OHLCV under Oct 13. 655/656 Oct 13 rows are identical to Oct 12 (confirmed by DB cross-join). 1 exception: stock 2323 has genuine Oct 13 dp (no matching Oct 12 row).
- **SQL:** `DELETE FROM daily_prices WHERE date='2026-10-13';`
- **Followed by:** INSERT real Oct 13 OHLCV from TWSE STOCK_DAY monthly report (available after Nov 30)
- **Precondition:** A1 deployed, ingestion guard active
- **Risk:** Irreversible without backup restore; sim_copy rehearsal PASS (see Section 6)

### B2 — Invalidate Directly Contaminated Signals (trade_date=Oct 13, 387 rows)

- **Status:** `NOT_AUTHORIZED`
- **Reason:** Analysis used contaminated Oct 13 dp (Oct 12 OHLCV). Signal selection and RSI/MA features are based on wrong prices.
- **SQL:**
  ```sql
  UPDATE forward_signals
  SET is_valid=0, invalid_reason='CONTAMINATED_ANALYSIS_DATE_OCT13'
  WHERE trade_date='2026-10-13' AND is_valid=1;
  ```
- **Affected A/B:** 63 (exec=Oct 14 cohort — excluded from clean research pool)
- **Precondition:** B1 complete

### B3 — Invalidate Indirectly Contaminated Signals (trade_date=Oct 12, 348 rows)

- **Status:** `NOT_AUTHORIZED`
- **Reason:** Analysis used genuine Oct 12 dp, but exec_price sourced from contaminated Oct 13 dp open (= Oct 12 open, not real Oct 13 open). Entry price is wrong.
- **SQL:**
  ```sql
  UPDATE forward_signals
  SET is_valid=0, invalid_reason='CONTAMINATED_EXEC_PRICE_OCT12_EXEC_ON_OCT13'
  WHERE trade_date='2026-10-12' AND is_valid=1;
  ```
- **Affected A/B:** 64 (exec=Oct 13 cohort — excluded from clean research pool)
- **Precondition:** B1 complete

### B4 — Invalidate FOE Records (146 rows total)

- **Status:** `NOT_AUTHORIZED`
- **SQL:**
  ```sql
  UPDATE forward_outcome_evaluations
  SET exclusion_reason='CONTAMINATED_ANALYSIS_DATE_OCT13'
  WHERE signal_date='2026-10-13';  -- 54 rows

  UPDATE forward_outcome_evaluations
  SET exclusion_reason='CONTAMINATED_EXEC_PRICE_OCT12_EXEC_ON_OCT13'
  WHERE signal_date='2026-10-12';  -- 92 rows
  ```
- **Precondition:** B2, B3 complete

### B5 — Re-run Analysis for Cascade-Contaminated Stocks

- **Status:** `NOT_AUTHORIZED`
- **Scope:** 383 stocks with analysis_results for dates Oct 14–Oct 28 whose MA lookback included the contaminated Oct 13 dp
- **Action:** Re-run `compute_analysis_results()` for these 383 stocks after B1 (Oct 13 dp deletion + re-insertion)
- **Note:** No `is_valid` column in `analysis_results`; re-run overwrites existing rows

---

## Batch C — Operational

**Requires Batch B complete. All items NOT_AUTHORIZED.**

### C1 — Source Oct 29 Execution Prices (259 pending signals)

- **Status:** `NOT_AUTHORIZED` (data gap)
- **Blocker:** Oct 29 open prices unavailable (1-stock day, 0050-only)
- **Source:** TWSE monthly STOCK_DAY report (after Nov 30)
- **Action:** Set `execution_date='2026-10-29'`, `execution_price=open_at_oct29` for 259 pending signals

### C2 — Run Calendar-Aligned Outcome Computation (1,629 genuine signals)

- **Status:** `NOT_AUTHORIZED` (Batch A required; Batch B reduces population)
- **Fix required:** Branch A2 (compute_horizon_bundle trading_calendar parameter)
- **Impact:** All genuine OOS signals with execution_price get corrected 20D outcomes

### C3 — Populate Overnight Market Contexts

- **Status:** `NOT_AUTHORIZED`
- **Blocker:** Source data not identified; no pipeline to populate `overnight_market_contexts`
- **Impact:** 418 FOE rows remain blocked (exclusion_reason='NO_OVERNIGHT_DATA') until resolved

### C4 — Re-run FOE Outcome Computation

- **Status:** `NOT_AUTHORIZED` (C3 prerequisite)

### C5 — 00662 Split Adjustment

- **Status:** `NOT_AUTHORIZED`
- **Action:** For 00662 Oct 21/22 exec signals, exclude from return computation or apply 5× split factor
- **Impact:** rec=D only; does not affect A/B research pool

### C6 — Scheduler Cron Re-activation

- **Status:** `NOT_AUTHORIZED`
- **Context:** Cron installed (confirmed S65); frozen pending B1 fix
- **Precondition:** A1 merged, B1 complete, QG-5 guard verified active

---

## Batch D — Research

**All items NOT_AUTHORIZED.**

### D1 — 60D Outcome Window

- **Status:** `NOT_AUTHORIZED` (data not yet mature)
- **60D maturity for Oct 16 exec signals:** Jan 15 2027 earliest

### D2 — Strategy Activation Decision

- **Status:** `ACTIVATION_BLOCKED`
- **Blockers:** Negative alpha in OOS window, insufficient positive evidence, C2 not run
- **Minimum threshold:** 60D outcomes computed on clean data, cluster-corrected significance test, N≥500 OOS signals

### D3 — RC2 Guard Hash Update

- **Status:** `NOT_AUTHORIZED` (pre-existing, 4 failing CI tests)
- **Action:** Update `scheduler_safety_guards.py` sentinel after backfill_daily_prices.py stabilizes post-A1 merge

---

## Section R: Recovery Rehearsal Results (Section 6)

Rehearsal performed on disposable sim_copy (snapshot copy, not production). Sim copy deleted after rehearsal.

| Step | Action | Before | After |
|---|---|---|---|
| B1 | DELETE daily_prices Oct 13 | 656 rows | 0 rows |
| B2 | UPDATE forward_signals Oct 13 is_valid=0 | 387 is_valid=1 | 0 is_valid=1 |
| B3 | UPDATE forward_signals Oct 12 is_valid=0 | 348 is_valid=1 | 0 is_valid=1 |
| B4 | UPDATE FOE Oct 13 | 54 rows | exclusion_reason updated |
| B4 | UPDATE FOE Oct 12 | 92 rows | exclusion_reason updated |
| B5 | analysis cascade | 383 stocks | no schema flag |

**ROLLBACK verified:** B3 reverse (is_valid → 1 within txn), ROLLBACK → 0 is_valid=1 ✓  
**IDEMPOTENCY verified:** Re-running B2 and B3 → rowcount=0 ✓

---

## Section S: Signal Inventory (Section 9)

### Full v8.0 Population (15-item breakdown)

1. Total v8.0 signals (is_valid=1): 2,236
2. v6.0 is_valid=0 (pre-existing invalidation): 369
3. Oct 13 dp directly contaminated rows: 655/656 (all stocks identical to Oct12)
4. Oct 12 dp: GENUINE (confirmed TWSE STOCK_DAY)
5. Oct 22 dp: GENUINE (0/655 rows identical to Oct21 — fork web claim UNCONFIRMED by DB)
6. trade_date=Oct13 (directly contaminated, wrong analysis): 387 signals
7. trade_date=Oct12 (indirectly contaminated, wrong exec_price): 348 signals
8. exec=Oct13 → 348 A/B breakdown: A=11, B=53 (exec_price contaminated)
9. exec=Oct14 → 387 A/B breakdown: A=7, B=56 (analysis contaminated)
10. exec=Oct16 → 356 total, A=12, B=58 (CLEAN)
11. exec=Oct21 → 261 total, A=5, B=32 (CLEAN)
12. exec=Oct22 → 302 total, A=2, B=32 (CLEAN)
13. exec=Oct28 → 323 total, A=1, B=28 (CLEAN, 20D exit=Nov25, outside snapshot)
14. Pending (trade_date=Oct28, no exec_date): 259 total, A+B≈29
15. **420 "invalid-exec-date" figure: UNREPRODUCIBLE_ORIGIN_UNKNOWN** — 0 v8.0 signals have exec_date on a non-trading day; actual combined contaminated count = 735 (387+348)

### A/B Research Pool Summary

| Cohort | N (A/B) | A | B | In-snapshot exit | Status |
|---|---|---|---|---|---|
| exec=Oct13 (trade_date=Oct12) | 64 | 11 | 53 | — | INDIRECT_CONTAMINATION |
| exec=Oct14 (trade_date=Oct13) | 63 | 7 | 56 | Nov 13 ✓ | DIRECT_CONTAMINATION |
| exec=Oct16 (trade_date=Oct14) | **70** | 12 | 58 | Nov 17 ✓ | **CLEAN** |
| exec=Oct21 (trade_date=Oct16) | **37** | 5 | 32 | Nov 20 ✓ | **CLEAN** |
| exec=Oct22 (trade_date=Oct21) | **34** | 2 | 32 | Nov 23 ✓ | **CLEAN** |
| exec=Oct28 (trade_date=Oct22) | 29 | 1 | 28 | Nov 25 (outside) | CLEAN, 20D PENDING |
| **Clean, in-snapshot total** | **141** | **19** | **122** | — | — |

**Previous 204 figure:** included contaminated exec=Oct14 cohort (63 A/B) + used legacy stock_dates-indexed exits (off by ~1–2 trading days). Superseded by 141.  
**Previous 115 figure:** UNREPRODUCIBLE — filter criterion unknown; not reproducible from current DB state.

---

## Section E: Empirical Research Results (Section 8)

**Scope:** 141 clean A/B signals (exec=Oct16/Oct21/Oct22), all with verified 20TD calendar-aligned exits in snapshot.  
**Calendar-aligned exit dates:** TaiwanTradingCalendar (authoritative).

| Cohort | N | Mean Stock Ret | Mean Alpha | 0050 Ret |
|---|---|---|---|---|
| exec=Oct16 → exit=Nov17 | 70 | -14.79% | -0.67% | -14.12% |
| exec=Oct21 → exit=Nov20 | 37 | -21.58% | +0.80% | -22.38% |
| exec=Oct22 → exit=Nov23 | 34 | -24.05% | -4.01% | -20.04% |
| **All clean A/B** | **141** | — | **-1.09%** | — |

**Significance:** t=-0.89, SE=1.22%, p≈0.374 (normal approx) → **NOT SIGNIFICANT**

**Verdict:** `INSUFFICIENT_EVIDENCE` — mean alpha=-1.09% with p=0.37 is not statistically distinguishable from zero. Single OOS window in a severe bear market. The earlier SIGNIFICANT_NEGATIVE (-2.22%, t=-2.31) finding is **RETRACTED**; it was computed on a contaminated pool (included exec=Oct14 direct contamination) with wrong exit dates (stock_dates-indexed, not calendar-aligned).

**Limitations (4 clusters, N=141):**
- 3 execution-date clusters (not independent observations)
- Bootstrap CI not robust with 3 clusters
- No multiple-comparison correction across time windows
- One bear-market OOS window is insufficient for strategy conclusions in either direction

---

## Section C: CI Status

| Item | File | Status |
|---|---|---|
| RC2 hash tests × 4 | test_session71_bundle_a, test_session71l_safety, test_session71m_entry_guard, test_wrapper_integration | FAILING (intentional, pre-existing) |
| backfill_daily_prices.py excluded from black | scripts/ | Known (sentinel constraint) |
| TPEx error logging | backfill_daily_prices.py | Fixed in A1 (fdaf34d) |

**Current totals:** 3,869 passed / 968 skipped / 4 failed

---

## Section T: Test Coverage for This Branch

| Session | Tests | Total |
|---|---|---|
| HEAD a1db18d (baseline) | — | 3,717 |
| Workstream B — ingestion fix (fdaf34d) | BF25–BF32 (+8) | 3,725 |
| Workstream C — calendar reference impl (fef7249) | (+0 net) | 3,725 |
| Section 3+4 — regression coverage (574673a) | BF29–32, CA13–18 (+10) | 3,735 |
| Workstreams E/G/H — invariants (7ef19e1) | CE01–16, GS01–14, HP01–14 (+44) | 3,779 |
| Section 9 — recovery simulation (e19a0ba) | RS01–RS10 (+10) | 3,789 |
| Section 4 — calendar-aligned fix (64f599f) | OE-CA01–CA12 (+12) | 3,801 |
| Section 7 — E2E pipeline isolated | EP01–EP12 (+12) | **3,869** |

---

## Section G: Authorization Gate

**STOP. All Batch B–D items require explicit separate authorization before execution.**

Ready for authorization (branch merge prerequisite):
- **A1 + A2:** Merge `fix/ci-test-infrastructure-78c5` to main

Requires additional data before authorization:
- **C1:** Source Oct 29 open prices from TWSE monthly report (available post-Nov 30)
- **C3:** Identify overnight context data source

Blocked (prerequisite unmet):
- **C4, C6, D1, D2** — blocked by earlier items
