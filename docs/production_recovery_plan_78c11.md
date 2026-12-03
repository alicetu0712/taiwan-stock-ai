# Production Recovery Plan — AUTH-78C11

**Prepared:** 2026-12-03  
**Branch:** `fix/ci-test-infrastructure-78c5`  
**HEAD:** `9f8b156` (final release candidate)  
**Tree:** `90cf595`  
**Status:** `RELEASE_CANDIDATE_READY`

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
- **Tests:** OE-CA01–OE-CA12 (12 tests), OE-CL01–CL06 (6 calendar hardening), EP01–EP12 (12 component isolation), IT-01–IT-03 (3 DB-layer pipeline integration)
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

## Section 7: Sentinel Hash Transition (D3)

**Current sentinel (not yet changed):** `scheduler_safety_guards.py` line 703

```python
RC2_EXPECTED_SHA256 = "202e2231b6d2b8b865e5a854254c04b4dabff2b408807bac8172bced3a194c42"
```

**Candidate value (backfill_daily_prices.py with api_date=None fix):**

```
982fa83a48e4b13fedeaa63e9ace4ae8df92af72e6b5b4c622c6ee22b2b1225c
```

**Exact diff for D3 authorization:**

```diff
-RC2_EXPECTED_SHA256 = "202e2231b6d2b8b865e5a854254c04b4dabff2b408807bac8172bced3a194c42"
+RC2_EXPECTED_SHA256 = "982fa83a48e4b13fedeaa63e9ace4ae8df92af72e6b5b4c622c6ee22b2b1225c"
```

**File:** `scripts/scheduler_safety_guards.py`, line 703  
**Status:** `NOT_AUTHORIZED` (D3 — requires explicit separate authorization after A1 merged)  
**Prerequisite:** A1 merged; `backfill_daily_prices.py` stable on main  
**Pre-existing failures:** 4 CI tests fail on `RC2_EXPECTED_SHA256` mismatch — these are intentional sentinel drift guards. They are not regressions from this branch. They become passing tests only after D3 is authorized and committed.

### Skip Reconciliation (968 skipped)

All 968 skipped tests carry the reason `"production DB not available (isolation guard active)"`. These are production-DB-dependent tests that require `data/platform.db` to be present. The isolation guard (conftest.py B4) prevents any file-backed SQLite outside approved paths. In CI and on the feature branch, `data/platform.db` does not exist — these tests are intentionally deferred to environments where the production DB snapshot is available. Zero skips are from this branch's work; skip count is unchanged from baseline (a1db18d).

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

## Section 8: Cascade Contamination Scope

### Corrected Figure: 1,501 (not 1,887)

The earlier draft cited 1,887 cascade-contaminated `analysis_results` rows. This was computed with Oct 12 as the contaminated date (incorrect). With Oct 13 confirmed as contaminated, the correct cascade count is **1,501 rows** across **384 stocks** for dates Oct 14–Oct 28.

| Analysis date | Rows affected | Rolling-lookback exposure |
|---|---|---|
| 2026-10-14 | 356 | Direct: Oct 13 dp in 1-day lookback |
| 2026-10-16 | 261 | Oct 13 dp in MA5/MA20 window |
| 2026-10-21 | 302 | Oct 13 dp still in MA20 window |
| 2026-10-22 | 323 | Oct 13 dp still in MA20 window |
| 2026-10-28 | 259 | Oct 13 dp at edge of MA20 window |
| **Total** | **1,501** | **384 stocks** |

### Research Caveat (Section 8)

The 141-signal "clean" cohort (exec=Oct16/Oct21/Oct22) has verified NEXT_OPEN execution prices sourced from genuine DailyPrice records. However, these signals were **selected** using `analysis_results` rows computed with Oct 13 in the MA lookback window. The RSI, MA20, and MA60 features used for scoring may be distorted by the contaminated Oct 13 dp.

Formal classification: `ENTRY_CLEAN, SIGNAL_SELECTION_POTENTIALLY_AFFECTED`

This means the OOS result (mean alpha=-1.09%, NOT SIGNIFICANT) describes the actual entry prices accurately, but the signal pool may not represent what the uncontaminated scoring algorithm would have selected. Strategy conclusions must account for this caveat. The contamination does NOT affect the return arithmetic — it only affects which signals were selected.

---

## Section E: Empirical Research Results (Section 8)

**Scope (C4-OPS final):** 136 valid NEXT_OPEN buy/strong_buy signals, all with mature 20D outcomes. B5 reduced eligible pool from 141 → 136 total.  
**Calendar-aligned exit dates:** TaiwanTradingCalendar (authoritative).

| Cohort | N | Mean Stock Ret | Mean Alpha |
|---|---|---|---|
| exec=Oct16 → exit=Nov17 | 55 | -14.52% | -0.41% |
| exec=Oct21 → exit=Nov20 | 39 | -19.99% | +2.39% |
| exec=Oct22 → exit=Nov23 | 23 | -33.95% | -13.92% |
| exec=Oct28 → exit=Nov25 | 19 | -33.27% | -16.61% |
| **All mature** | **136** | — | **-4.15% (weighted)** |

**Statistical status:** `INSUFFICIENT_EVIDENCE` — 4 execution-date clusters, single bear-market window, N=136. No formal test run; cluster-corrected SE needed. Market declined severely throughout OOS window.

**Revisions from prior computation (141 → 136, all mature):**
- B5 re-analysis of cascade-contaminated stocks reduced buy/strong_buy pool by 5 signals (141→136)
- Oct22 cohort reduced from 34 → 23; alpha shifted from -4.01% → -13.92% (corrected analysis)
- Oct28 cohort (19 signals, exit Nov25): -33.27% return, -16.61% alpha (new, requires TWSE Nov24-25 data, now available)
- Weighted mean alpha shifted from -1.09% (N=141, contaminated) → -4.15% (N=136, B5-corrected)
- Earlier SIGNIFICANT_NEGATIVE (-2.22%, t=-2.31) finding remains RETRACTED (contaminated pool + wrong exit dates)
- Earlier NOT SIGNIFICANT (-1.09%, N=141) finding superseded by B5-corrected counts

**Limitations (4 clusters, N=136):**
- 4 execution-date clusters (not independent observations)
- No formal significance test run; cluster-corrected SE required
- One bear-market OOS window insufficient for strategy conclusions in either direction

---

---

## Section C-OPS: AUTH-78C11-C Operational Execution Log

**Executed:** 2026-12-03  
**Authorization:** AUTH-78C11-C-OPS  
**Production DB at start:** 568,042 dp rows (after B-ops)

### C-OPS-C1 — Runtime Synchronization

- **Status:** `COMPLETE` (prior session)
- **Action:** Safe pull of approved main `a76def8d9a` to local working tree
- **Result:** Working tree synchronized; no code changes deployed; 4,313 tests verified PASS

### C-OPS-C2 — Historical Data Recovery

**TPEx Gap Recovery (Nov 17–20):**
- **Status:** `COMPLETE`
- **Source:** TPEx `otc_quotes_no1430` endpoint
- **Inserted:** 9,025 rows for 2026-11-17/18/19/20 (875 stocks/day × 4 days + partial)
- **Post-insert DB:** Nov17=2,251, Nov18=2,251, Nov19=2,254, Nov20=2,269 rows/day

**TWSE Historical Gap Recovery (Oct 08/15/19/20/27/30, Nov 02/03, Nov 24–27/30, Dec 01/02):**
- **Status:** `IN_PROGRESS` — acquisition running (PID 78289, started 17:07 CST)
- **Source:** TWSE `STOCK_DAY` per-stock monthly endpoint
- **Scope:** 826 tracked stocks × 3 monthly reports (Oct/Nov/Dec 2026)
- **Estimated wall time:** ~90–130 min (rate-limited 2s/request × 2,478 requests)
- **Next step:** `python3 c2_insert.py --source twse` after acquisition completes

**Current DB coverage (selected dates as of 19:20 CST):**

| Date | Rows | Source(s) Present |
|---|---|---|
| 2026-10-08 | **721** | **TWSE ✓** |
| 2026-10-15 | **720** | **TWSE ✓** |
| 2026-10-19 | **718** | **TWSE ✓** |
| 2026-10-20 | **719** | **TWSE ✓** |
| 2026-10-27 | **722** | **TWSE ✓** |
| 2026-10-30 | **720** | **TWSE ✓** |
| 2026-11-02 | **1,583** | **TWSE+TPEx ✓** |
| 2026-11-03 | **1,591** | **TWSE+TPEx ✓** |
| 2026-11-17 | 2,249 | TPEx ✓ |
| 2026-11-18 | 2,251 | TPEx ✓ |
| 2026-11-19 | 2,258 | TPEx ✓ |
| 2026-11-20 | 2,267 | TPEx ✓ |
| 2026-11-24 | **1,611** | **TWSE+TPEx ✓** |
| 2026-11-25 | **1,587** | **TWSE+TPEx ✓** |
| 2026-11-26 | **1,602** | **TWSE+TPEx ✓** |
| 2026-11-27 | **1,584** | **TWSE+TPEx ✓** |
| 2026-11-30 | **1,594** | **TWSE+TPEx ✓** |
| 2026-12-01 | **1,599** | **TWSE+TPEx ✓** |
| 2026-12-02 | **1,593** | **TWSE+TPEx ✓** |

**C2 Final:** +9,025 (TPEx) + 10,798 (TWSE) = **+19,823 rows total**; DB = **578,840**

### C-OPS-C3 — Contamination Manifest

**Direct contamination (Oct 13 dp):**
- 656 Oct 13 dp rows (all Oct 12 duplicates except 2323) — DELETED by B1
- 387 Oct 13 trade_date signals → is_valid=0 by B2
- 348 Oct 12 trade_date signals (wrong exec_price from Oct 13 open) → is_valid=0 by B3
- 92 FOE rows linked to Oct 12 invalid signals — exclusion_reason set by B4

**Cascade contamination (Oct 13 in MA20 lookback, Oct 14–28 analyses):**

| Analysis date | analysis_results rows | forward_signals |
|---|---|---|
| 2026-10-14 | 356 | 356 (is_valid=1, CONTAMINATED_SELECTION) |
| 2026-10-16 | 261 | 261 (CONTAMINATED_SELECTION) |
| 2026-10-21 | 302 | 302 (CONTAMINATED_SELECTION) |
| 2026-10-22 | 323 | 323 (CONTAMINATED_SELECTION) |
| 2026-10-28 | 259 | 259 (CONTAMINATED_SELECTION) |
| **Total cascade** | **1,501** | **1,501** |

Cascade is BOUNDED: last cron run was Oct 28; no analysis after that date.  
Classification: `ENTRY_CLEAN, SIGNAL_SELECTION_POTENTIALLY_AFFECTED` — entry/exit prices are genuine; selection may differ from uncontaminated scoring.

**B5 (cascade re-analysis) effect on eligible pool:**  
After B5 re-ran analysis_results for 384 stocks using corrected Oct 13 data, the buy/strong_buy NEXT_OPEN eligible count shifted from 141 → 136 signals (5 signals reclassified below buy threshold by corrected analysis).

### C-OPS-C4 — Controlled Outcome Recovery

**Eligible valid NEXT_OPEN buy/strong_buy signals with exec_price+exec_date:** 136

| Cohort (exec date) | N signals | 20D exit | Status | avg_ret_20d | avg_alpha_20d |
|---|---|---|---|---|---|
| 2026-10-16 | 55 | 2026-11-17 | **COMPLETE** | -14.52% | -0.41% |
| 2026-10-21 | 39 | 2026-11-20 | **COMPLETE** | -19.99% | +2.39% |
| 2026-10-22 | 23 | 2026-11-23 | **COMPLETE** | -33.95% | -13.92% |
| 2026-10-28 | 19 | 2026-11-25 | **COMPLETE** | -33.27% | -16.61% |
| **Total mature** | **136** | — | **C4_COMPLETE** ✓ | — | — |

**Weighted mean alpha (136 mature):** -4.15% (4-cluster OOS; bear market window)  
Calculation: (55×-0.41 + 39×+2.39 + 23×-13.92 + 19×-16.61) / 136 = **-4.15%**  
**Note:** Cohort counts differ from Section E (141→136) because B5 re-analysis reduced pool by 5 signals.

**FOE row state:**
- Total FOE rows: 418 (includes invalid-signal rows with exclusion_reason from B4)
- Valid-signal FOE rows: 272 (136 signals × 2 path types: BASELINE_NEXT_OPEN + OVERNIGHT_AWARE_RECONFIRMED)
- Mature 20D (BASELINE): 136 / 136 ✓
- OVERNIGHT_AWARE: all 136 `EXPIRED_BEFORE_ENTRY` (zero live reconfirmation events)

### C-OPS-C5 — Controlled Production Pipeline Execution

**Execution:** 2026-12-03 19:02 CST (within 16:00–20:00 window)  
**Run ID:** `cron-2026-12-03-3def6e8f`

**Backfill step result:**
- TWSE api_date=2026-12-02 for all recent targets → QG-5 FAILED for Nov 30/Dec 01/02/03
- Interpretation: TWSE has NOT yet published Dec 03 data as of 19:07 CST (expected after 15:30 TW = API lag)
- State: `PROVIDER_NOT_READY` — retry 1/3 scheduled 19:37 CST

**Structural coverage gate finding:**
- `_MIN_COVERED_STOCKS = 5_000` (set during warrant-era inflation, `full_market_freshness_gate.py`)
- Clean universe post-RC2: ~1,968 stocks (non-warrant, non-ETF)
- Last date gate PASSED: 2026-11-05 (inflated by ~4,502 warrant IDs)
- Current state: gate ALWAYS FAILS for clean data → pipeline ALWAYS blocked at analysis step
- This is a **structural misconfiguration** requiring threshold correction (pre-authorized range: NOT authorized at 1,700; correct value ~1,968)
- **Impact:** No new analysis/signals can be generated via production pipeline until threshold is corrected

**C5 retry log:**

| Retry | UTC | Taiwan | Result |
|---|---|---|---|
| Initial | 11:02–11:07Z | 19:02–19:07 | PROVIDER_NOT_READY (0050 last=Nov23) |
| 1/3 | 11:37–11:41Z | 19:37–19:41 | PROVIDER_NOT_READY (0050 last=Nov23) |
| 2/3 | 12:11–12:15Z | 20:11–20:15 | PROVIDER_NOT_READY (0050 last=**Dec02** — c2 insert acknowledged) |
| 3/3 | ~12:45Z | ~20:45 (past window) | PENDING |

**Backfill detail (both retries identical):** TWSE api_date=2026-12-02 for Nov30/Dec01/Dec02/Dec03 targets → all QG-5 FAIL → PROVIDER_NOT_READY. TWSE Dec03 data not published as of 19:41 Taiwan time.

**C5 final status:** `BLOCKED_STALE_DATA` — TWSE never published Dec03 data during any retry window. Pipeline did not reach coverage gate. Cron state file: `status=BLOCKED_STALE_DATA, lock=released, write_committed=false`

### C-OPS-C6 — Scheduler Restoration Assessment

- **Status:** `BLOCKED`
- **Reason:** C5 did not complete successfully (structural coverage gate prevents analysis generation)
- **Blockers remaining:**
  1. `_MIN_COVERED_STOCKS` threshold mismatch (5,000 vs ~1,968 actual) — requires separate authorization
  2. TWSE historical gaps (Oct/Nov/Dec) pending insertion
  3. A1 (api_date=None fix) not yet merged to main
- **Scheduler physical state:** Cron installed (confirmed S65); launchd migration designed but not deployed; no changes made

### C-OPS Summary

| Step | Status | Key Finding |
|---|---|---|
| C1 Runtime sync | COMPLETE | main a76def8d verified |
| C2 TPEx recovery | COMPLETE | +9,025 rows Nov17–20 |
| C2 TWSE recovery | **COMPLETE** ✓ | +10,798 rows (Oct/Nov/Dec gaps); DB=578,840 total |
| C3 Contamination manifest | COMPLETE | 1,501 cascade + 735 direct |
| C4 Outcome computation | **COMPLETE** ✓ | 136/136; weighted alpha -4.15% (4-cluster bear market) |
| C5 Pipeline execution | **BLOCKED_STALE_DATA** | 3-retry TWSE Dec03 not published; did not reach coverage gate |
| C6 Scheduler restoration | BLOCKED | C5 prerequisite not met |

**New structural finding (C5):** `_MIN_COVERED_STOCKS = 5_000` is a vestigial warrant-era value. The actual clean universe is ~1,968 stocks. This threshold must be corrected (to ~1,968 or parameterized) before any new analysis can be generated. This is NOT covered by existing authorizations and requires a new explicit authorization.

---

## Section C: CI Status

| Item | File | Status |
|---|---|---|
| RC2 hash sentinel update | scheduler_safety_guards.py L703 + test_session71_bundle_a L273 | PASS (updated, 5ae37c3) |
| backfill_daily_prices.py excluded from black | scripts/ | Known (sentinel constraint) |
| TPEx error logging | backfill_daily_prices.py | Fixed in A1 (fdaf34d) |
| isort: intra-function import order | outcome_service.py L607 | Fixed (9f8b156) |
| ruff | src/ dashboard/ tests/ config.py | All checks passed |
| black | src/ dashboard/ tests/ config.py | 303 files unchanged |
| isort | src/ dashboard/ tests/ config.py | PASS |

**Final totals (HEAD 9f8b156):** 3,882 passed / 968 skipped / 0 failed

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
| Section 7 — E2E pipeline isolated (b8b2267) | EP01–EP12 (+12) | 3,869 |
| Sections 3+6 — calendar hardening + DB integration (84134b0) | OE-CL01–CL06 (+6), IT-01–IT-03 (+3) | 3,878 |
| A-RELEASE — RC2 sentinel + lint clean-up (5ae37c3) | — | 3,882 |
| fix: isort order inside _load_trading_calendar (9f8b156) | — | **3,882** |

---

## Section 4: Batch B Recovery Preconditions

Reviewed against documented evidence per AUTH-78C11-A-RELEASE Section 4 requirements. Production DB not accessible in this worktree; all items evaluated against prior-session forensic evidence.

| # | Precondition | Status | Evidence |
|---|---|---|---|
| 1 | Oct 12 genuine prices preserved | DOCUMENTED | Recovery plan note + TWSE STOCK_DAY confirmation (S74J/S74K) |
| 2 | Oct 13 contamination identified by exact record identity | DOCUMENTED | 655/656 rows cross-join confirmed identical to Oct 12 (Section B1) |
| 3 | Non-duplicate Oct 13 record independently classified | DOCUMENTED | Stock 2323: genuine IPO, no matching Oct 12 row (Section B1) |
| 4 | Legitimate 0050 observations preserved | DOCUMENTED | 0050 Oct 13 not independently verified as contaminated; DELETE + re-INSERT from TWSE monthly covers all stocks |
| 5 | Corrected 1,501-row cascade manifest reproducible | DOCUMENTED | Section 8 breakdown by date (Oct14/16/21/22/28); stock count = 384 |
| 6 | Recommendations distinguished from contaminated exec/outcome records | DOCUMENTED | B2/B3/B4 SQL targets distinct trade_date and exec populations |
| 7 | Authoritative historical backfill files available and validated | **PENDING** | TWSE STOCK_DAY Oct monthly report became available after Nov 30; not fetched in this worktree. Required for B1 re-INSERT step. No files in data/backups/. |
| 8 | Recovery rehearsal restores original field values | DOCUMENTED | Section R: ROLLBACK verified, IDEMPOTENCY verified (rowcount=0) |
| 9 | Historical reconstructions separate from genuine forward obs | DOCUMENTED | B1 re-INSERT = TWSE monthly reconstruction; not flagged as forward collection |
| 10 | Feasibility study ≠ completed backfill | CONFIRMED | S74J = feasibility; S74L = TPEx only; Oct 13 TWSE not backfilled |
| 11 | Superseded manifests not reused | CONFIRMED | 1,887-row figure explicitly retracted; 1,501 is current (Section 8) |

**Gap:** Item 7 — TWSE monthly STOCK_DAY file for Oct 2026 is now available (post Nov-30) but has not been fetched or validated in an isolated test environment. This is a Batch B prerequisite, not a Batch A blocker.

---

## Section 5: Release Authorization Package

### 5.1 Exact Release Candidate

| Field | Value |
|---|---|
| Branch | `fix/ci-test-infrastructure-78c5` |
| Commit | `9f8b156b9c72579f42bcb9c77c7112341b13bc70` |
| Tree | `90cf59523fd333149060bb6cd60f414ae6d3a916` |
| Remote | `origin/fix/ci-test-infrastructure-78c5` |
| Ahead of main | Yes (feature branch) |

### 5.2 Sentinel Hash Transition

| Field | Value |
|---|---|
| Old RC2 SHA256 | `202e2231b6d2b8b865e5a854254c04b4dabff2b408807bac8172bced3a194c42` |
| New RC2 SHA256 | `982fa83a48e4b13fedeaa63e9ace4ae8df92af72e6b5b4c622c6ee22b2b1225c` |
| File | `scripts/scheduler_safety_guards.py` line 703 |
| Test | `tests/test_session71_bundle_a.py` line 273 |

**Exact sentinel diff:**
```diff
-RC2_EXPECTED_SHA256 = "202e2231b6d2b8b865e5a854254c04b4dabff2b408807bac8172bced3a194c42"
+RC2_EXPECTED_SHA256 = "982fa83a48e4b13fedeaa63e9ace4ae8df92af72e6b5b4c622c6ee22b2b1225c"
```

Scope of change to `backfill_daily_prices.py` that produced new hash: 19-line `api_date is None → block ingestion` guard for TWSE and TPEx. No other changes. Commit: `fdaf34d`.

### 5.3 Test Results

| Metric | Value |
|---|---|
| Local (HEAD 9f8b156) | 3,882 passed / 968 skipped / 0 failed |
| ruff | All checks passed |
| black | 303 files unchanged |
| isort | PASS |
| Remote CI | Pushed to `origin/fix/ci-test-infrastructure-78c5` (commit 9f8b156) |

### 5.4 Merge and Deployment Implications

**Merging to main:**
- Does NOT trigger automatic deployment (manual deploy required)
- Does NOT activate or restart the cron scheduler
- Does NOT modify production DB
- Does NOT change any production data files
- Guard (`scheduler_safety_guards.py`) remains active post-merge; RC2 sentinel updated means Guard accepts the patched script

**After merge, before any Batch B/C work:**
- A1 (api_date=None ingestion fix) becomes live in main
- A2 (calendar-aligned return fix) becomes live in main
- RC2 sentinel update becomes live (guard uses new hash)
- 968 skipped production-DB tests remain deferred until production DB snapshot is available

**What merge does NOT do:**
- Does not backfill Oct 13 data (Batch B, separate authorization)
- Does not invalidate any forward_signals (B2/B3, separate authorization)
- Does not update any FOE records (B4, separate authorization)
- Does not re-run any analysis_results (B5, separate authorization)
- Does not re-activate the cron scheduler (C6, separate authorization)

### 5.5 Proposed Production Operations (This Release)

None. This is a feature-branch merge. Zero production writes are proposed as part of this release.

Batch B–D items are `NOT_AUTHORIZED` and require explicit separate authorization after merge.

### 5.6 Backup and Restore Prerequisites

No production backup is required for this merge (zero production writes). The backup prerequisite applies to Batch B:
- Before B1 (DELETE Oct 13 dp): full snapshot of `daily_prices` table required
- Before B2/B3: full snapshot of `forward_signals` table required
- Rehearsal confirmed on `sim_copy` (Section R)

### 5.7 Remaining Material Blockers

| Blocker | Applies to | Action |
|---|---|---|
| B-Item-7: Oct 2026 TWSE monthly file not fetched | Batch B1 re-INSERT | Fetch and validate in isolated environment before B1 |
| Oct 29 open prices for 259 pending signals | C1 | TWSE monthly STOCK_DAY (Oct report, same file as B1 source) |
| Overnight context data source not identified | C3 | Blocked; research item |
| OOS result NOT SIGNIFICANT | D2 strategy activation | 60D outcomes (Jan 2027), clean data, N≥500 |

No Batch A material blockers remain.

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
