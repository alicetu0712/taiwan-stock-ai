# Section 9: Consolidated Production Recovery Package — AUTH-78C11

**Prepared:** 2026-12-02  
**Branch:** `fix/ci-test-infrastructure-78c5`  
**HEAD:** `7ef19e1`  
**Status:** `RECOVERY_PLAN_READY_FOR_AUTHORIZATION`

---

## 9.0 Authoritative Data Summary

### Trading Calendar (Oct 7 – Nov 23 2026)

| Date Range | Type | Stock Coverage | Notes |
|---|---|---|---|
| Oct 7 | SPARSE | ~655 stocks | First OOS cron run |
| Oct 8 | SPARSE_CRITICAL | 1 (0050 only) | Genuine 0050 only |
| Oct 9 | NON_TRADING | 0 | National Day holiday |
| Oct 12 | CONTAMINATED | 655 stocks | OHLCV = Oct 13 exactly |
| Oct 13 | SPARSE | ~656 stocks | Valid; contaminated MA lookback |
| Oct 14 | SPARSE | ~387 stocks | Genuine OOS cron run |
| Oct 15 | SPARSE_CRITICAL | 1 (0050) | — |
| Oct 16 | SPARSE | ~356 stocks | Genuine OOS |
| Oct 19–20 | SPARSE_CRITICAL | 1 (0050) | — |
| Oct 21 | SPARSE | ~261 stocks | Genuine OOS |
| Oct 22 | SPARSE | ~302 stocks | Genuine OOS |
| Oct 23 | NON_TRADING | 0 | Typhoon 薔琵颱風 |
| Oct 26 | NON_TRADING | 0 | 光復節補假 |
| Oct 27–Nov 3 | SPARSE_CRITICAL | 1 (0050) | — |
| Nov 4+ | FULL | ~6,957 stocks | Phase 2 backfill active |

### Oct 12 Contamination Root Cause

**api_date=None bypass bug** in `scripts/backfill_daily_prices.py`:

```python
# BEFORE (vulnerable): when TWSE returns wrong-day data, api_date=None
# This check is bypassed when api_date is None:
if twse_api_date and twse_api_date != target_d:
    # never reached when api_date is None
    ...
# fallback_date = target_d → wrong OHLCV stored under target_d
```

**Result:** 655 stocks received Oct 13 OHLCV stamped as Oct 12. All 655 OHLCV values are identical to Oct 13 (0 mismatches). The fix (`api_date is None` → block ingestion) is deployed on this branch as of commit `fdaf34d`.

---

## 9.1 Exact Contaminated Record Populations

| Table | Column Filter | Count | Action Required |
|---|---|---|---|
| `daily_prices` | `date='2026-10-12'` | 655 | Delete |
| `analysis_results` | `date='2026-10-12'` | 348 | No schema flag; document cascade |
| `forward_signals` | `trade_date='2026-10-12'` | 348 | Set `is_valid=0, invalid_reason='CONTAMINATED_INPUT_DATE_OCT12'` |
| `forward_outcome_evaluations` | `signal_date='2026-10-12'` | 92 | Set `exclusion_reason='CONTAMINATED_SOURCE_SIGNAL'` |

**Cascade-contaminated (secondary)**:
- 1,887 `analysis_results` rows, Oct 13–28, for the 409 stocks that have Oct 12 dp: their 100-day MA lookback includes the duplicated Oct 12 close. No action possible (no `is_valid` column in `analysis_results`; production must re-run analysis after dp deletion).

---

## 9.2 Signal Inventory (Forward Signals)

| Population | Count | State |
|---|---|---|
| Oct 12 contaminated (is_valid=1 in production) | 348 | Must mark invalid |
| Oct 9/10/11 invalid (already marked) | 369 | Already `is_valid=0` |
| Oct 13–22 genuine OOS, with exec_date | 1,629 | Valid |
| Oct 28 pending (no exec_date) | 259 | Valid, pending execution |
| **Total** | **2,605** | — |

**OOS A/B breakdown** (genuine Oct 14–22 exec only):
- exec=Oct 14: 7A + 56B = 63
- exec=Oct 16: 12A + 58B = 70
- exec=Oct 21: 5A + 32B = 37
- exec=Oct 22: 2A + 32B = 34
- **Total A/B with verified exit dp: 204 (100%)**

---

## 9.3 Outcome Storage State

**Legacy system** (`forward_signals.fwd_return_20d`):
- 2,236 valid signals; 0 have outcomes
- `compute_signal_outcomes()` has not run on OOS data

**FOE system** (`forward_outcome_evaluations`):
- 418 total rows; 0 with `return_20d`
- All 418 blocked by `exclusion_reason='NO_OVERNIGHT_DATA'`
- Root cause: `overnight_market_contexts = 0 rows`
- Pairing: 209 unique signal IDs × 2 paths (BASELINE_NEXT_OPEN + OVERNIGHT_AWARE_RECONFIRMED) = 418

---

## 9.4 Oct 28 Pending Signals

**Classification:** `PENDING_EXECUTION_DATA_UNAVAILABLE`
- Correct exec_date: 2026-10-29 (confirmed trading day: 0050 open=108.65)
- Blocker: Oct 29 dp = 1 stock only (0050), no TWSE/TPEx open prices
- Cannot assign execution_price for any of the 259 signals
- 20TD horizon (from Oct 29) needs data through Nov 26; snapshot ends Nov 23 (18/20TD available)
- **Do NOT backdate** (Oct 28 close ≠ Oct 29 open)
- Action: await Nov 26 dp (20TD maturity) and Oct 29 open prices from TWSE monthly data

---

## 9.5 00662 Corporate Action

- **Split:** 1:5 (5 new shares per 1 old)
- **Last pre-split trading:** Nov 10 2026 (close ~118 NT$)
- **Halt:** Nov 11–16 2026
- **Resume:** Nov 17 2026 at NT$23.0 open (expected 118/5 ≈ 23.6, actual 23.0)
- **Impact on OOS signals:** 00662 generated signals on Oct 14/16/21/22/28 (all rec=D)
  - Oct 21/22 exec → Nov 17/20 exit: post-split prices (~23 NT$) vs pre-split entry (~124 NT$)
  - Return computed as ~-82% (split artifact, NOT genuine loss)
  - **Action:** exclude 00662 from return computation for Oct 21+ signals, or apply split-adjustment factor (5×) to exit prices. These are rec=D (not A/B) so do not affect primary research signal pool.

---

## 9.6 Section 8: Empirical Research Results

**Scope:** 204 genuine OOS A/B signals (exec Oct 14–22), all with verified 20TD exit dp

**Market context:** Severe bear market. 0050 benchmark dropped -10.66% to -22.38% depending on exec cohort.

| Cohort | N | Mean Ret | Mean Alpha | 0050 Ret |
|---|---|---|---|---|
| exec=Oct 14 → exit=Nov 12 | 63 | -12.79% | -2.13% | -10.66% |
| exec=Oct 16 → exit=Nov 13 | 70 | -10.35% | -4.00% | -6.35% |
| exec=Oct 21 → exit=Nov 17 | 37 | -12.38% | **+1.23%** | -13.60% |
| exec=Oct 22 → exit=Nov 20 | 34 | -24.85% | -2.47% | -22.38% |
| **All A/B** | **204** | **-13.89%** | **-2.22%** | — |

**Significance:** t=-2.31 (N=204, SE=0.96%), **SIGNIFICANT NEGATIVE at p<0.05** (two-tailed)

**Verdict:** `NEGATIVE_ALPHA` — strategy underperformed the bear-market benchmark by -2.22% on average. Single OOS window is insufficient for strategy conclusions. Result is NOT grounds for model rejection (one bear-market window); it is insufficient positive evidence for activation.

---

## 9.7 Universe Integrity

- `stocks` master: 826 common stocks
- OOS signals generated for 406 distinct stocks + 183 non-master securities
- 183 non-master securities = all ETFs/funds (006XXX, 007XX, 009XXX prefixes)
- **A/B signals from non-master stocks: 0** — primary research pool is clean
- 183 ETF signals are all rec=D; excluded from A/B analysis

---

## 9.8 Production Recovery: 14-Item Checklist

All items are `NOT_AUTHORIZED`. Each requires explicit separate authorization.

### P1 — Ingestion Fix (DEPLOYED on this branch)
- **Status:** `DEPLOYED` (commit `fdaf34d`, branch `fix/ci-test-infrastructure-78c5`)
- **Action:** Merge branch to main (requires separate merge authorization)
- **Change:** `api_date is None` → block ingestion for TWSE and TPEx
- **Tests:** BF25–BF32 (8 tests covering all defect scenarios)

### P2 — Delete Oct 12 dp (655 rows)
- **Status:** `NOT_AUTHORIZED`
- **SQL:** `DELETE FROM daily_prices WHERE date='2026-10-12';`
- **Precondition:** P1 deployed, ingestion guard active
- **Risk:** Irreversible without backup restore; simulate on sim_copy verified

### P3 — Invalidate Oct 12 forward_signals (348 rows)
- **Status:** `NOT_AUTHORIZED`
- **SQL:**
  ```sql
  UPDATE forward_signals
  SET is_valid=0, invalid_reason='CONTAMINATED_INPUT_DATE_OCT12'
  WHERE trade_date='2026-10-12' AND is_valid=1;
  ```
- **Precondition:** P2 complete
- **Risk:** Cascades to downstream queries; reversible (UPDATE back)

### P4 — Invalidate Oct 12 FOE records (92 rows)
- **Status:** `NOT_AUTHORIZED`
- **SQL:**
  ```sql
  UPDATE forward_outcome_evaluations
  SET exclusion_reason='CONTAMINATED_SOURCE_SIGNAL'
  WHERE signal_date='2026-10-12';
  ```
- **Precondition:** P3 complete
- **Risk:** Low; reversible

### P5 — Re-run analysis for Oct 12–22 stocks
- **Status:** `NOT_AUTHORIZED`
- **Action:** After P2, re-run `compute_analysis_results()` for all stocks that had Oct 12 dp, for analysis dates Oct 13–28, to remove cascade contamination from MA lookback
- **Risk:** Overwrites existing analysis_results rows; irreversible without backup
- **Prerequisite:** Pipeline safety verified in isolated environment

### P6 — Assign Oct 28 execution dates/prices
- **Status:** `NOT_AUTHORIZED` (data gap)
- **Blocker:** Oct 29 open prices unavailable (no TWSE/TPEx data for that date)
- **Action:** Source Oct 29 opens from TWSE monthly STOCK_DAY report (available after Nov 30)
- **Target:** Set `execution_date='2026-10-29'`, `execution_price=open_at_oct29` for 259 signals

### P7 — Run legacy outcome computation
- **Status:** `NOT_AUTHORIZED` (calendar mismatch defect unfixed)
- **Blocker:** `compute_signal_outcomes()` uses `sorted_stock_dates[idx + n_days]` (stock calendar) vs `sorted_0050[idx + n_days]` (benchmark) — inconsistent exit dates for sparse stocks
- **Fix required:** Replace stock calendar index with 0050 calendar index for exit date lookup (production repair proposal in `src/research/calendar_aligned_returns.py` docstring)
- **Impact:** All 1,629 genuine OOS signals would get corrected 20D outcomes after fix

### P8 — Populate overnight_market_contexts
- **Status:** `NOT_AUTHORIZED`
- **Blocker:** Source data not identified; no pipeline to populate this table
- **Impact:** 418 FOE rows remain blocked (0 outcomes) until this is resolved

### P9 — Re-run FOE outcome computation
- **Status:** `NOT_AUTHORIZED` (P8 prerequisite)
- **Precondition:** P8 complete, overnight context data verified

### P10 — 00662 split adjustment
- **Status:** `NOT_AUTHORIZED`
- **Action:** For Oct 21/22 exec 00662 signals, apply 5× multiplier to exit prices OR exclude from return computation
- **Impact:** rec=D only; does not affect A/B research pool

### P11 — Scheduler cron re-activation
- **Status:** `NOT_AUTHORIZED`
- **Context:** Cron is currently installed (confirmed in S65). Scheduler was frozen.
- **Precondition:** P1 merged, P2 complete, QG-5 guard verified active

### P12 — Extended outcome window (20D → 60D)
- **Status:** `NOT_AUTHORIZED` (data not yet mature)
- **60D maturity for Oct 14 exec signals:** Jan 14 2027 earliest
- **Action:** No action possible until 60D horizon matures

### P13 — Strategy activation decision
- **Status:** `ACTIVATION_BLOCKED`
- **Blockers:** P7 (calendar mismatch), negative alpha in OOS window, insufficient positive evidence
- **Minimum threshold:** 60D outcomes computed on clean data, cluster-corrected significance test, N≥500 OOS signals

### P14 — RC2 guard hash update
- **Status:** `NOT_AUTHORIZED` (pre-existing, 4 failing CI tests)
- **Action:** Update `scheduler_safety_guards.py` sentinel after backfill_daily_prices.py stabilizes post-P1 merge
- **Tests:** `test_rc2_hash_unchanged` × 4 — intentionally failing, carried forward

---

## 9.9 CI Debt Summary (Carry-Forward)

| Item | File | Status |
|---|---|---|
| RC2 hash tests × 4 | test_session71_bundle_a, test_session71l_safety, test_session71m_entry_guard, test_wrapper_integration | FAILING (intentional) |
| backfill_daily_prices.py excluded from black | scripts/ | Known (sentinel constraint) |
| TPEx error logging (was print-only) | backfill_daily_prices.py | Fixed in P1 (fdaf34d) |

---

## 9.10 Authorization Gate

**STOP — All P2–P14 require explicit separate authorization before execution.**

The following are READY FOR AUTHORIZATION:
- **P1 merge to main** (branch fix/ci-test-infrastructure-78c5 HEAD 7ef19e1)

The following require ADDITIONAL RESEARCH before authorization:
- **P6** (source Oct 29 opens from TWSE monthly report)
- **P7** (calendar mismatch fix needs production code review)
- **P8** (overnight context source not identified)

The following are BLOCKED (prerequisite not met):
- **P9, P11, P12, P13** (blocked by earlier items)

---

## 9.11 Test Suite Totals

| Session | New Tests | Running Total |
|---|---|---|
| Session start (HEAD a1db18d) | — | 3,717 |
| Workstream B (fdaf34d) | BF25–28 × 4 | +4 |
| Workstream C (fef7249) | CA01–12 × 12 | +12 |
| Section 3+4 (574673a) | BF29–32, CA13–18 × 10 | +10 |
| Workstreams E/G/H (7ef19e1) | CE01–16, GS01–14, HP01–14 × 44 | +44 |
| **Total new this session** | | **+70** |
| **Current total** | | **3,835 passed / 968 skipped / 4 failed** |
