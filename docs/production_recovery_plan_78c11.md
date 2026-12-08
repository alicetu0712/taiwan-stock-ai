# Production Recovery Plan — AUTH-78C11

**Prepared:** 2026-12-03  
**Branch:** `fix/ci-test-infrastructure-78c5`  
**HEAD:** `9f8b156` (final release candidate)  
**Tree:** `90cf595`  
**Status:** `RELEASE_CANDIDATE_READY`

> **Note on previous revision:** An earlier draft of this document (HEAD e19a0ba) incorrectly identified Oct 12 as the contaminated daily_prices date and Oct 22 as a second contaminated date. TWSE-verified authoritative prices (Section 3 web verification) confirmed the actual contaminated date is **Oct 13** (Oct 12 OHLCV stored under Oct 13 by the api_date=None bypass). Oct 12 and Oct 22 dp are genuine. All populations, SQL, and research results have been corrected accordingly.

---

## Batch A — Release

**Status:** `MERGED` — main `a76def8d9abeec4d3314816ba33e36206f9fae05` (2026-12-03)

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

**Requires Batch A merged first.**

**Execution date:** 2026-12-03  
**Script:** `recovery_78c11b.py` (staging area)  
**Backup:** `data/backups/platform_pre_78c11b_20261203_140248.db` (SHA256: `d6b3ba562dfd692ba6ff1f45a8f9f51e91c1c753b1b040c703baa73fae472a97`)  
**TWSE acquisition:** 656/656 stocks, 0 errors, 0 missing Oct13, 0 missing Oct29

### B1 — Delete Contaminated Oct 13 dp (656 rows)

- **Status:** `COMPLETED` (2026-12-03)
- **Root cause:** api_date=None bypass — cron ran Oct 13, TWSE returned Oct 12 data, bypass stored Oct 12 OHLCV under Oct 13. 655/656 Oct 13 rows are identical to Oct 12 (confirmed by DB cross-join). Note: stock 2323 "IPO claim" in earlier draft was incorrect — TWSE confirms 2323 had Oct 12 data (open=11.50); DB simply lacked Oct 12 row. 2323 Oct 13 contamination confirmed (archived close=11.05 ≠ genuine Oct 13 close=10.85).
- **Result:** 656 rows archived to `daily_prices_oct13_archive`, 656 deleted, 656 genuine re-inserted from TWSE. `total_dp` 556,032 → 556,032 (B1 net-zero; B5 added 655).
- **Oct12 preserved:** 655 ✓ | **Oct22 preserved:** 655 ✓
- **Archive table:** `daily_prices_oct13_archive` (656 rows, `archive_reason=OCT13_CONTAMINATION_B1_78C11`)

### B2 — Invalidate Directly Contaminated Signals (trade_date=Oct 13, 387 rows)

- **Status:** `COMPLETED` as part of B3 (AUTH-78C11-B naming: B3a)
- **Result:** 387 signals marked `is_valid=0, invalid_reason='CONTAMINATED_ANALYSIS_DATE_OCT13'`

### B3 — Invalidate Indirectly Contaminated Signals (trade_date=Oct 12, 348 rows)

- **Status:** `COMPLETED` as part of B3 (AUTH-78C11-B naming: B3b)
- **Result:** 348 signals marked `is_valid=0, invalid_reason='CONTAMINATED_EXEC_PRICE_OCT12_EXEC_ON_OCT13'`
- **Remaining valid signals:** 1,501 (from pre-B3 total of 2,236)

### B4 — Invalidate FOE Records (146 rows total)

- **Status:** `COMPLETED` as part of B3 (AUTH-78C11-B naming: B3c/B3d)
- **Result:** 54 Oct13 FOE rows marked `exclusion_reason='CONTAMINATED_ANALYSIS_DATE_OCT13'`; 92 Oct12 FOE rows marked `exclusion_reason='CONTAMINATED_EXEC_PRICE_OCT12_EXEC_ON_OCT13'`

### B5 — Re-run Analysis for Cascade-Contaminated Stocks

- **Status:** `DEFERRED_TO_BATCH_C` — `analysis_results` has no `is_valid` column; schema migration not authorized
- **Scope:** 383 stocks with analysis_results for dates Oct 14–Oct 28 whose MA lookback included the contaminated Oct 13 dp
- **Resolution path:** Re-run `compute_analysis_results()` after cron re-activation (C6)

---

## Batch C — Operational

**Requires Batch B complete. All items NOT_AUTHORIZED.**

### C1 — Source Oct 29 Execution Prices (259 pending signals)

- **Status:** `PARTIAL_COMPLETE` — Oct 29 open prices inserted for 655 stocks (256 of 259 pending signals now have price data; signal `execution_date` update NOT yet run — scheduled separately after outcome computation authorized)
- **B5 execution (AUTH-78C11-B naming):** `daily_prices` Oct 29: 1 row → 656 rows (655 newly inserted, 1 existing 0050 preserved)
- **Remaining action:** `UPDATE forward_signals SET execution_date='2026-10-29', execution_price=open FROM daily_prices WHERE ...` — requires C2 authorization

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

**Item 7 resolved:** TWSE monthly STOCK_DAY data acquired 2026-12-03: 656/656 stocks, 0 errors, 0 missing Oct13, 0 missing Oct29, 0 invalid OHLCV. All pre-conditions PASS.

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

## Section 10: Batch B Execution Summary

**Executed:** 2026-12-03 by AUTH-78C11-B  
**DB state before:** `total_dp=556,032`, `forward_signals valid=2,236`  
**DB state after:** `total_dp=556,687`, `forward_signals valid=1,501`

### Recovery Journal (COMMIT record)

| Field | Value |
|---|---|
| `total_dp` | 556,687 |
| `oct13_genuine` | 656 |
| `oct12_preserved` | 655 |
| `oct22_preserved` | 655 |
| `total_valid` | 1,501 |
| `fs_oct13_marked` | 387 |
| `fs_oct12_marked` | 348 |
| `foe_oct13_marked` | 54 |
| `foe_oct12_marked` | 92 |
| `oct29_inserted` | 655 (1 already_exists) |

### Section 9 Post-Recovery Verification

| Check | Result |
|---|---|
| `PRAGMA integrity_check` | OK |
| Duplicate key scan `daily_prices(stock_id,date)` | 0 duplicates |
| Oct 13 genuine prices (0050) | open=112.55, close=112.40 ≠ archived (open=114.20) ✓ |
| Stock 2323 contamination | archived close=11.05 ≠ genuine close=10.85 ✓ |
| Oct 12 unchanged | 655 rows ✓ |
| Oct 22 unchanged | 655 rows ✓ |
| B3 metadata | 387+348 signals marked; 54+92 FOE records marked ✓ |
| Oct 29 count | 656 rows (from 1) ✓ |
| Backup SHA256 | `d6b3ba562dfd...` MATCH ✓ |
| RC2 sentinel | MISMATCH — pre-existing (local main at f659a92 experimental). **Not a Batch B issue.** |

**RC2 mismatch explanation:** Local `main` worktree is at unpushed experimental commit `f659a92` (`_MIN_COVERED_STOCKS=1700`), changing `backfill_daily_prices.py` hash to `5eb4674c...`. The approved sentinel `982fa83a...` is in `origin/main` (`a76def8`). No change to the backfill script occurred during Batch B. This is the documented Batch C blocker.

### Newly Discovered Partial Oct/Nov Dates

During pre-execution DB audit, the following trading days were found with only 0050 (1 row):

| Date | Stock in DB | Note |
|---|---|---|
| 2026-10-08 | 0050 | Partial coverage — cron ran but individual stocks missing |
| 2026-10-15 | 0050 | Partial coverage |
| 2026-10-19 | 0050 | Partial coverage |
| 2026-10-20 | 0050 | Partial coverage |
| 2026-10-27 | 0050 | Partial coverage |
| 2026-10-29 | 0050 | **Fixed by B5** — now 656 rows |
| 2026-10-30 | 0050 | Partial coverage |
| 2026-11-02 | 0050 | Partial coverage |
| 2026-11-03 | 0050 | Partial coverage |

**Status:** Oct 29 fixed by B5. The remaining 8 dates (Oct 08/15/19/20/27/30, Nov 02/03) are **outside current authorized scope**. TWSE Oct 2026 monthly data for all 656 stocks was acquired and can supply Oct 08/15/19/20/27/30 without re-fetching. Nov 02/03 would require a separate Nov 2026 monthly fetch. All 8 deferred to Batch C authorization.

**Impact assessment:** These partial dates affect `analysis_results` lookback windows but do not introduce contamination (no spurious data, only missing data). The existing clean 141-signal OOS cohort (exec=Oct16/Oct21/Oct22) is not affected — their execution prices and exit prices have been verified from genuine OHLCV rows.

---

## Section 11: Batch C Preparation

### Runtime Code Gap (Blocker for C6 — Cron Re-activation)

The local main worktree (`/Users/alicetu/Desktop/Antigravity/stock_platform`) is at `f659a92` (unpushed experimental commit). To run cron with the approved RC2-guarded backfill:

1. `git pull origin main` in the production worktree (pulls `a76def8` with approved `_MIN_COVERED_STOCKS=5000`)
2. RC2 Guard will then accept the hash `982fa83a...`
3. No other changes needed

**Do NOT merge or push `f659a92` without separate authorization.** Experimental threshold change requires coverage feasibility study.

### Remaining Batch C Items

| Item | Blocker | Status |
|---|---|---|
| C1: Set execution_date/price for 259 pending signals | Requires C2 authorization | PENDING |
| C2: Run calendar-aligned outcome computation | Requires explicit authorization | NOT_AUTHORIZED |
| C3: Overnight context data source | Source not identified | BLOCKED |
| C4: Re-run FOE outcomes | C3 prerequisite | BLOCKED |
| C5: 00662 split adjustment | Minor; rec=D only | NOT_AUTHORIZED |
| C6: Scheduler cron re-activation | Pull origin/main first; then explicit auth | NOT_AUTHORIZED |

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
