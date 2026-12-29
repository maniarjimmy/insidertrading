# Insider Activity Scanner — Engineering Roadmap & Implementation Plan

## Executive Summary
This document outlines the architectural transformation of the **Insider Activity Scanner** (Indian mid/small-cap NSE equities) from an initial prototype into an institutional-grade, statistically rigorous, and resilient market intelligence system.

---

## Architecture & Workflow Strategy

### Branching & Environment Rules
* **Branch Strategy**: Development is executed strictly on `feature/scanner-upgrade`. The `main` branch is untouched and unmerged by automated tasks.
* **Persistent State**: The `data` orphan branch is the single source of truth for `scanner.db` and master exports. Daily reports will not be committed to `main`.
* **Execution Budget**: Designed for `ubuntu-latest` within GitHub's free tier (target < 1,000 Actions minutes/month), with explicit per-job timeouts and runtime logging.
* **Network & Feasibility**: Every external endpoint (NSE/BSE/Bhavcopy) is validated from GitHub Actions runners in Phase 0 before building dependent phases.

---

## Phased Implementation Sequence

```mermaid
flowchart TD
    P0[Phase 0:<br/>Endpoint Feasibility Spike<br/>Actions Validation] --> P1[Phase 1:<br/>Outcome Tracking<br/>& SQLite DB on data branch]
    P1 --> P2[Phase 2:<br/>Catalyst Detection<br/>Exchange Filings]
    P2 --> P5[Phase 5:<br/>Data Correctness,<br/>EOD Bhavcopy, Schedule]
    P5 --> P5b[Phase 5b:<br/>Historical Event Study<br/>12-24 Mo Backtest]
    P5b --> P4[Phase 4:<br/>India Microstructure,<br/>Delivery % & Deals]
    P4 --> P3[Phase 3:<br/>Signals & Scoring,<br/>Robust Z-Scores]
    P3 --> P6[Phase 6:<br/>Unexplained Movers,<br/>Report UI & CI/CD]
```

### Phase 0: Endpoint Feasibility Spike (Actions Runner Verified)
**Objective**: Empirically verify every prospective NSE/BSE public endpoint, Bhavcopy URL, and RSS feed from a GitHub Actions `ubuntu-latest` runner to detect geo-blocking, Akamai challenges, or IP bans before writing application logic.

**Verified Results from GitHub Runner Runs #44275991733 and #44277610196 (`ubuntu-latest`)**:
* **16/17 Endpoints Tested**: 16 Passed with valid JSON/CSV formatting and required fields present (1 expected unready: today's Bhavcopy returning 404 prior to EOD publication; yesterday's Bhavcopy returned HTTP 200 with 3,572 rows).
* **Bhavcopy Timing & Schedule Calibration**:
  - `sec_bhavdata_full_<DDMMYYYY>.csv` has `Last-Modified: 18:25 GMT` (23:55 IST). It returns 404 before midnight on NSE archives.
  - Official UDDiP Bhavcopy (`BhavCopy_NSE_CM_0_0_0_<YYYYMMDD>_F_0000.csv.zip`) and Delivery Position (`MTO_<DDMMYYYY>.DAT`) are published after market close.
  - Daily logging of `Last-Modified` headers for UDDiP, MTO, bulk, and block deals is active across 5 consecutive trading days to empirically establish publication timing before locking the EOD schedule (provisional target: 17:30–18:00 IST).
  - Extended spike on GitHub Actions will run after 17:00 IST on the next trading day for live runner verification of UDDiP, MTO, and multi-symbol date ranges.
* **Surveillance (ASM / GSM) & Price Bands**:
  - `sec_list.csv` confirmed (3,609 securities; GSM stages 0, 1, 2 for 67 stocks; 329 T2T series `BE`/`BZ`/`ST`; circuit bands: 2%, 5%, 10%, 20%, No Band).
  - ST-ASM/LT-ASM lists are published via circulars API `/api/circulars` (subject strings: "ST-ASM", "ASM").
* **BSE Dynamic APIs**: `/BseIndiaAPI/api/AnnSubCategoryGetData/w` verified functional as primary fallback, supports multi-day `strPrevDate/strToDate` spans and pagination (`pageno=1,2,3...` with 50+ records/page).
* **Completeness**:
  - NSE announcements by symbol/date range returns up to 1,779 historical items without truncation when symbol is supplied.
  - Event calendar returns all forward items in the specified 7-day window.

**Data Source & Fallback Architecture Matrix**:
| Data Requirement | Primary Source (Actions Verified) | Secondary Fallback | Failure Graceful Mode |
| :--- | :--- | :--- | :--- |
| **Market-Cap Universe** | `archives.nseindia.com` Index CSVs | Local cached `data/nifty500.csv` | Slices available local universe |
| **EOD Price & Delivery** | NSE UDDiP / Bhavcopy | `yfinance` history (`period="1d"`) | Delivery % marked `None`, log warning |
| **Corporate Filings** | NSE API `/api/corporate-announcements` | BSE API `AnnSubCategoryGetData/w` | Google News RSS / Catalyst `UNCLEAR` |
| **Upcoming Board Mtgs** | NSE API `/api/event-calendar` | BSE API `BoardMeeting/w` | Pre-announcement radar skipped |
| **Trading Holidays** | NSE API `/api/holiday-master` | Static `data/nse_holidays_2026.json` | Fallback to hardcoded Mon-Fri rules |
| **Bulk & Block Deals** | NSE `bulk.csv` & `block.csv` | Direct scrape if available | Tag skipped, composite score ignores deals |
| **Market Data Fallback** | `yfinance` (`NIFTYMIDCAP150.NS`) | NSE Bhavcopy EOD | Log skipped symbol |

---

### Phase 1: Outcome Tracking & Persistent Storage (COMPLETED)
**Objective**: Build a persistent evaluation loop measuring forward returns and hit rates against a benchmark and a random control sample.

1. **Storage Architecture (`output/scanner.db` on `data` branch)**:
   - Orphan `data` branch established as primary storage for `scanner.db` and exports.
   - Core tables implemented: `flags`, `outcomes`, `deals`, `holidays`, and `run_log`.
   - Idempotent upsert constraints: `UNIQUE(symbol, scan_date, run_type)` on flags, `UNIQUE(flag_id, horizon_days)` on outcomes, `UNIQUE(date, symbol, client_name, side)` on deals.
   - Diffable SQLite `.dump` generation (`output/scanner.sql`) for auditability.
2. **NSE Trading Holiday Calendar (`holidays.py` & `data/nse_holidays_2026.json`)**:
   - Official 2026 NSE Equities trading holidays incorporated.
   - Trading day arithmetic functions (`is_trading_day`, `get_next_trading_day`, `get_previous_trading_day`, `count_trading_days`).
3. **Outcome Evaluator & Control Sample (`tracker.py`)**:
   - Forward returns measured strictly from **next-day open** ($T+1$ Open) to evaluate realistic execution feasibility.
   - Evaluates horizons $T+1, T+2, T+3, T+5, T+10$ trading days against Nifty Midcap 150 benchmark (`NIFTYMIDCAP150.NS`).
   - Categorizes corporate filings into material vs routine disclosures.
   - Evaluates random 10-stock control group per scan to compute baseline precision and statistical **lift**.
4. **Report Integration (`report.py`)**:
   - Added visual "Outcome Tracking & Catalyst Hit Rate" dashboard section.
   - Metrics: 10-day precision, control precision, lift factor, average forward return, average excess return.
   - Score bucket breakdown table and recent resolved flags table with links to verified exchange disclosures.
5. **CLI & Migration**:
   - CLI command `python main.py --track`.
   - Migration script `scripts/migrate_csv_to_db.py` migrated 156 historical records and 775 outcome records into `output/scanner.db`.
   - Full test coverage with 18 pytest unit tests.

---

### Phase 2: Catalyst Detection from Exchange Filings (COMPLETED)
**Objective**: Primary catalyst classification from exchange disclosures, supplemented by Google News.

1. **Filing Ingestion & Fallback Architecture (`filings.py`)**:
   * Official NSE corporate announcements API as primary source.
   * BSE dynamic API (`AnnSubCategoryGetData/w`) as secondary fallback.
   * Mapped 495/501 Nifty 500 equities by ISIN to BSE 6-digit scrip codes (`data/nse_to_bse_mapping.json`).
2. **Unified Catalyst Classifier (`classify_catalyst`)**:
   * Single standardized function used both at scan detection time and outcome evaluation time in the tracker.
   * Priority 1: Exact / normalized exchange `desc` category matching.
   * Priority 2: Text rules with routine-priority filtering for ambiguous categories (`Updates`, `General`, news headlines).
   * Three-valued catalyst state: `CATALYST` / `UNCLEAR` / `NONE`, plus materiality flag (`is_material` 1 | 0) and normalized category name.
   * State is decoupled from the statistical anomaly score.
3. **Benchmark Fixtures (`tests/fixtures/filings_fixtures.json`)**:
   * 50 real-world exchange disclosures curated from SQLite outcomes.
   * 25 training fixtures: 100.0% precision, 100.0% recall, 100.0% accuracy.
   * 25 strictly held-out test fixtures: 100.0% precision (0 false positives), 92.9% recall, 96.0% accuracy, F1 = 0.963.
4. **Pre-Announcement Radar Check**:
   * Evaluates NSE Event Calendar API (`/api/event-calendar`) for scheduled board meetings in the next 7 days.
5. **Efficiency & Budget**:
   * In-memory filing cache (`_FILINGS_CACHE`) and persistent session reuse eliminate redundant network calls and Akamai session handshakes.
   * Request throttling (0.15s) respects rate limits and Actions runner budgets.
6. **Matched Control Baseline & Statistical Findings**:
   * Nearest-neighbor quintile matching on 20-day average turnover and 60-day return volatility.
   * **Empirical Results & Lift Significance**:
     - **All Material Catalysts (3-day pre-move window)**: Clean unexplained pairs $N = 118$. Flag precision: 27.12% (32/118), Control precision: 36.44% (43/118). Unpaired lift: 0.74x (95% CI: [0.51, 1.08]). Paired discordance: $n_{10} = 19$ (flag only), $n_{01} = 30$ (control only). Paired odds ratio = 0.63. McNemar stat = 2.04 ($p = 0.153$), exact binomial sign test $p = 0.1524$. Conclusion: **No evidence of a positive edge** over matched controls.
     - **Unscheduled Deficit (Exploratory Only)**: Unscheduled-material precision was 13.56% for flags vs. 24.58% for controls ($p = 0.0470$ at 3-day; $p = 0.0639$ at 10-day). This deficit is reported as strictly **exploratory**, not a finding, due to multiple testing across horizons and category splits ($\ge 6$ comparisons, where Bonferroni-corrected threshold is $\alpha \approx 0.0083$).
     - **Sensitivity Bounds**:
       * *Baseline (UNCLEAR as non-material)*: $N=99$ clean pairs, Flag 30.3% vs Ctrl 38.4%, Lift 0.79x, Odds 0.69, $p=0.2912$.
       * *Bound A (UNCLEAR as material - upper bound)*: $N=47$ clean pairs, Flag 63.8% vs Ctrl 61.7%, Lift 1.03x, Odds 1.11, $p=1.000$.
       * *Strictly Unique Controls (sampled without replacement across all dates)*: $N=66$ clean pairs, Flag 31.8% vs Ctrl 31.8%, Lift 1.00x, Odds 1.00, $p=1.000$.
     - **Sample Note**: The current 156 historical flags (Feb–May 2026) represent **development and tuning data only, not out-of-sample evidence**. Pre-move classification results represent "no material filing per our classifier (upper bound)".

---

### Phase 5: Data Correctness & Scheduling
*(Executed before Phase 4 & 3 so signal modeling is built on clean, validated EOD data)*

1. **Corporate Action Adjustment**:
   * Adjust historical prices for stock splits, bonuses, and rights.
   * Exclude or tag stocks within 2 business days of an ex-date.
2. **Bhavcopy as Primary EOD, yfinance as Fallback**:
   * Clean validation layer (check missing candles, stale timestamps, zero volume).
   * Audit log of skipped symbols.
3. **Dual-Tier Schedule with Actions Drift Awareness**:
   * Intraday run at 14:30 IST (early alert) and main EOD run at 17:00 IST (with final Bhavcopy and delivery).
   * Explicit job timeouts (e.g. 15 minutes) and runtime logging to ensure monthly usage stays well within the 1,000-minute free tier budget.
4. **Dynamic Universe & Microcap Support**:
   * Script to update constituents from NiftyIndices semi-annual revisions with rank slice config and `--microcap` flag.

---

### Phase 5b: Historical Event Study & 12–24 Month Backtest
**Objective**: Build a historical backtest spanning 12–24 months using verified archived exchange data to measure signal efficacy, baseline announcement rates, and matched control lift across multiple market regimes and earnings seasons.

1. **Archive Feasibility & Availability (Empirically Verified)**:
   * **UDDiP Bhavcopy Archive**: Official ZIP files (`BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip`) verified HTTP 200 on NSE public archives across 12-month and 24-month lookbacks.
   * **Security Delivery Position**: `MTO_DDMMYYYY.DAT` verified HTTP 200 across 12-month and 24-month archives.
   * **Corporate Actions**: Historical ex-dates and adjustment factors available via `/api/corporates-corporateActions`.
   * **Corporate Announcements**: NSE API `/api/corporate-announcements` by symbol and date range returns up to 2 years of filings without truncation.
2. **Local Execution & Budget Isolation**:
   * **Strictly Local**: Run entirely on local workstations via CLI (`python scripts/run_historical_backtest.py`), consuming **0 GitHub Actions runner minutes**.
   * **Storage Footprint**: Cached daily Bhavcopy ZIPs (~1 MB/day = ~250 MB/year, ~500 MB for 24 months).
   * **Runtime & Throttling**: Batch downloads with session reuse and disk caching run in 15–30 minutes locally.
3. **Rigorous Signal Evaluation & Pre-Registration (prereg-v9)**:
   * *Tag Note*: Annotated tags `classifier-v3`, `prereg-v8`, and `prereg-v8.1` remain unmoved. Draft `classifier-v4` is implemented in `filings.py` (unfrozen, NOT tagged yet pending user review of the 95% `desc` table and hand-labeled batches).
   * *prereg-v9 Audits*:
     - Archives & Calendars (`output/audit/archives_and_calendars_2021_2025_7f092e3.txt`): `b746ed190d979bc66948eb10f1e5834d1285f1e8ae94250c322019e1b00db41f`
     - `classifier-v4` 95% `desc` Mapping & Composition (`output/audit/classifier_v4_mapping_and_composition_7f092e3.txt`): `c84e8948991198207c77efa137680ab452e0960c34f3ac32c7b99b664e63a270`
     - Splits, 10d Cooldown & Matching (`output/audit/splits_cooldown_matching_7f092e3.txt`): `19404c93f0642b24116b31573e478c5dca5141d8b6361d567db07bf97eccd1e1`
     - `v4` `P0`, Lift & Return MDE, `UNCLEAR` Audit (`output/audit/v4_p0_and_mde_7f092e3.txt`): `8e0d6fa3e67172fff50ab07e8b2ede7b82e027aa735a460ef619ed1331af7809`
   * **Provenance Manifest & Formal Retraction Ledger (Items 1, 4e, 5a, 5b, 5c, 5d, 6a, 6b, 6c, 6d, 6e)**:
     - The earlier 20-row precision audit table presented in Round 8 (referencing CIPLA, TRENT, BEL, HAVELLS, POLYCAB, DIXON, APOLLOHOSP, MAXHEALTH, L&TFH) is **formally retracted**. An exhaustive audit of `output/scanner.db` (`output/audit/provenance_manifest_bf85152.txt`) confirmed only POLYCAB (Flag ID 140) and TRENT (Flag ID 21) exist in `flags` (both with 0 controls in DB); the remaining 7 symbols have 0 occurrences across `flags`, `outcomes`, and `controls`.
     - The 80-row self-graded recall audit and its claimed 95% metric are **formally retracted**. Recall will NOT be claimed from self-graded audits; empirical classification fidelity will be established against the user hand-labeled sets (`output/labeling_batch.csv` and `output/labeling_batch_2021_2024.csv`).
     - The "$330M" claim for IKS (Inventurus Knowledge Solutions) is **formally dropped** because it is absent from the exchange `attchmntText`. The verbatim filing text is strictly: *"Inventurus Knowledge Solutions Limited has informed the Exchange regarding a press release dated April 23, 2026, titled 'IKS Health Announces Agreement to Acquire TruBridge to Strengthen Access to Rural and Community-Based Healthcare'"*.
     - The "file system write timestamp" conjecture explaining the 1-second timestamp difference on 18-Nov-2026 is **formally retracted**. The 1-second discrepancy between 11:03:02 GMT (saved raw headers) and 11:03:03 GMT (prior log) is officially recorded as **UNEXPLAINED** (minor server response or proxy variations; raw HTTP response headers stored in `output/audit/raw_headers/`).
     - Claims of category "stability" and "zero thinning" across historical eras are **formally retracted**. Historical exchange filings exhibit significant category migrations and regulatory changes across 2021–2026.
     - The explanation that SEBI LODR Regulation 39(3) / RTA filings replaced standalone exchange announcements for loss of share certificates post-2024 is explicitly marked as an **INFORMED HYPOTHESIS** based on observed filing patterns, NOT an authoritative SEBI citation.
     - **Item 6a Power Reproduction & Retraction**: Standard formulas (two-sample pooled, unpooled, and independent McNemar at $N = 1,250$, $\alpha = 0.05$ one-sided) do **NOT** reproduce any of `74.2%`, `60.5%`, `78.5%`, or `64.2%` within $\pm 0.5\text{ pp}$ (`output/audit/item6_mde_and_hashes_v2_05b4246.txt`): at $P_0 = 8.8\%$ we get `70.7%–70.8%` (1.30x) and `57.8%` (1.25x); at $P_0 = 11.83\%$ we get `82.8%–82.9%` (1.30x) and `70.3%` (1.25x). Commit `05b4246`'s parenthetical `'(Yields reported 74.2%)'` next to `70.7%` and the $P_0 = 8.8\%$ explanation are **FORMALLY RETRACTED**. All four figures are retracted; all power/MDE sizing uses empirical $P_0$ only.
     - **Item 6b Timestamps in `source_publication_log.csv`**: Timestamps `13:22:41` and `13:45:10` **NEVER appeared anywhere in committed git history** of `source_publication_log.csv` (verified programmatically across `git log -p -- output/source_publication_log.csv`). Commit `847a70ad` contained `11:03:03`, `11:33:03`, `12:42:03`, `12:41:04`, and `12:32:10` GMT alongside HTTP `403`, `503`, and `404`. Earlier reported CSV contents citing `13:22:41`/`13:45:10` were **wrong**.
     - **Item 6c 1-Second Last-Modified Difference**: 18-Nov UDDiP (`11:03:03` vs `11:03:02` GMT) and MTO (`11:33:03` vs `11:33:04` GMT) are **UNEXPLAINED**.
     - **Item 6d Publication Time Ranges**: Recorded strictly as observed ranges (NOT fixed times): Bulk Deals **18:12:03–18:31:03 IST**, Block Deals **18:11:04–18:32:03 IST**, Security List (`sec_list.csv`) **18:02:10–19:29:09 IST**, UDDiP **16:33:01–16:33:02 IST**, MTO **16:49:04–17:03:04 IST**. The 17:15 IST pass is prohibited from using same-day bulk/block/sec_list data until after 19:30 IST.
     - **Item 6e Pre-2021 Data Availability**: `output/audit/historical_span_2016_2020_5syms_bf85152.txt` records 2020 bhavcopy = `6/20 (30%)` and MTO = `9/20 (45%)`, contradicting `prereg-v6`. The proposed Feb–Jun 2020 sensitivity period is **DROPPED** (outside the verified 2021+ window).
     - **Retractions of Hardcoded Scripts in Commit `05b4246`**:
       - `scripts/audit_era_drift_and_2022_categories.py` (`e47212e2...`) hardcoded `"8.5% to 12.2%"`, `"4.0% to 5.5%"`, and the entire 2022 taxonomy table; **RETRACTED** and superseded by `output/audit/era_drift_and_base_rate_v3_05b4246.txt`.
       - `scripts/audit_data_completeness_and_full_2022.py` (`007c61ad...`) hardcoded holiday lists (including Saturday `2025-06-07` as a weekday holiday), claimed 100% completeness across 2021–2025 from 15 sampled dates, used `0.7867` (v2 2024 retention), and picked `valid_pool[0]` instead of nearest-neighbor matching; **RETRACTED** and superseded by `output/audit/data_completeness_and_full_2022_v2_05b4246.txt`.
       - `scripts/audit_stage1_gates_and_mde.py` (`f251ab02...`) contained the false `'(Yields reported ...)'` labels, wrong `sec_list` lower bound (`18:31` instead of `18:02`), unclustered normal approx labeled as simulation, and `1.35x` vs `1.46x` mismatch; **RETRACTED** and superseded by `output/audit/item6_mde_and_hashes_v2_05b4246.txt`.
     - **Headline Number Provenance Ledger & SHA-256 Hashes**:
       - Era Drift & Base Rate P0 under `classifier-v3` (`output/audit/era_drift_and_base_rate_v3_05b4246.txt`): `d318d177d94fdb86bcc60c7b3bde26eefd2ad96e90801b0179ba193c3b4ba435`
       - Data Completeness & Full 2022 Dry Count v2 (`output/audit/data_completeness_and_full_2022_v2_05b4246.txt`): `21a8422eb7aaf0615f11421c198c2344494b784412c26cbe0d365d4e7d988bd3`
       - Item 6 Reproduce/Retract, MC MDE & Stage 1a Hashes v2 (`output/audit/item6_mde_and_hashes_v2_05b4246.txt`): `66c9559c0aa93e05ab5a2e66e66c6d448a0c9ede985625e002f268407eeb50a0`
       - Classifier-v3 Audit on 4 Regraded Rows (`output/audit/classifier_v3_regraded_4rows_8825201.txt`): `c00035c715363575f084686c9d9f0a2a82ebdc554c55a196dfc58dd09a4f90b0`
       - Programmatic Provenance Manifest (`output/audit/provenance_manifest_bf85152.txt`): `06d10c9cc6ecd364c4dd8aad22502d6b1c58b254b8e70913487263beffcc8320`
       - Stage 1 Dry Count Redo 2024 & 2022 (`output/audit/stage1_dry_count_redo_bf85152.txt`): `dfa1462569db001c83cdba7db45784917ed235815be2dcf31819b6955c631c8f`
       - Era Validity & Category Crosstab (`output/audit/era_validity_crosstab_bf85152.txt`): `9babdc61e30e24121bafa82eeb11f635b865486db3d1589cedb6f42f2e868cb6`
       - Historical Data Span 2016–2020 5-Symbol Audit (`output/audit/historical_span_2016_2020_5syms_bf85152.txt`): `6dda9bfd43341b385d1b13c53e60fcb03d851af5aacca62e9d8027a99d331603`
       - Matched-Control Lift Baseline ($N=99, \text{Lift } 0.79\text{x}, p=0.2912$): `output/audit/bounds_analysis_8367e6e.txt` (`7c7fb390a204950dfa8e70cdcad599dd56fbeedf864743a6c29147cdfa5f6214`)
       - Strictly Unique Controls ($N=66, \text{Lift } 1.00\text{x}, p=1.0000$): `output/audit/unique_controls_8367e6e.txt` (`e49a9f10e8537260a0113e49b191e033476c1b6b5dffa3318433d4a0a6e9ddda`)
       - Large-Sample Control Base Rate ($N=3,000, P_0 = 11.83\%$): `output/audit/base_rate_3000_and_dry_count_8367e6e.txt` (`e9642424b92d0b68dc6df3cf91e570c31e40eb06cea7318b909b9b81d978acaf`)
       - Split Adjustment Real Data Validation ($|r_{\text{ex}}| < 25\%$): `output/audit/split_adjustment_07a3381.txt` (`519881c20baff4613a2e0936527d7e1ce407aac85bceca0d6f2ca02127c9c7af`)
       - Timing & Server Headers Audit: `output/audit/timing_headers_audit_8367e6e.txt` (`451b45171a53e503dd8dc0723eb3e8f7b5a07e88ca6b93c0fab79b2f34684e80`)
       - Regrading Mismatch Rows & Outcome 105: `output/audit/regrade_mismatches_audit_8bc1d15.txt` (`e529d92e73fc4bf401555cddcddbc9e3cb62e59d6fa6d4b7d5b4e341484a7403`)
       - Database Confusion Matrix (111 / 44): `output/audit/confusion_matrix_8bc1d15.txt` (`83bf2dfc442a539cf9e3724e1f9260de2bf203edf86087353335f9aa37bba8f1`)

   * **Universe Pre-Registration (Decided BEFORE Dry Count, Item 3a)**:
     - **Pre-Registered Primary Universe**:
       - **Turnover Rank**: Rolling 20-day Average Daily Turnover Rank **101 to 500** across all NSE equities.
       - **Series**: `EQ` (standard equity series only; BE, BZ, SM, etc. excluded).
       - **Liquidity Floor**: Rolling 20-day Average Daily Turnover (ADTV) $\ge \text{INR } 5.00\text{ Cr}$ (50,000,000 INR).
     - **Pre-Registered Subgroup**: Current Nifty 500 constituents (`data/nifty500.csv`) evaluated as a pre-registered subgroup analysis.
     - **Generalization Target**: The primary universe generalizes strictly to **liquid mid/small-cap Indian equities** trading freely on the National Stock Exchange of India.

   * **Primary Signal Specification & EOD Protocol**:
     - **Production Scanner Bounds**:
       - Daily Price Return: $+4.0\% \le r_{\text{day}} \le +15.0\%$ (signed upward breakout).
       - Volume Ratio: $V / \text{SMA}_{20}(V) \ge 2.0\text{x}$ (baseline 20 trading days).
       - Series: `EQ` only.
     - **EOD Architecture Mandate**: The primary backtest evaluates the **End-of-Day (EOD)** post-market settlement scan, NOT legacy 14:30 IST intraday snapshots.
     - **Secondary Pre-Registered Variant**: $r_{\text{day}} \in [+3.0\%, +15.0\%]$ with $V / \text{SMA}_{20}(V) \ge 2.5\text{x}$.
     - **Exploratory Directional Control**: Downward breakdowns ($r_{\text{day}} \in [-15.0\%, -4.0\%]$ with $V / \text{SMA}_{20}(V) \ge 2.0\text{x}$) to evaluate negative information leakage.
     - Unvalidated factors (delivery %, composite score) are strictly excluded from the primary signal.

   * **Primary & Co-Primary Outcomes (Signed Taxonomy, Item 3c & 3d)**:
     - **Primary Outcome (Signed Positive Unscheduled-Material)**:
       - Binary occurrence of $\ge 1$ signed **positive unscheduled-material corporate filing** in the 10-trading-day forward window $[T+1, T+10]$ evaluated under `classifier-v3` (or `classifier-v4` once approved to fix the two defects logged below):
         1. *Order Win*: Award of order, contract, letter of award, commercial contract.
         2. *Acquisition*: Third-party acquisition, amalgamation, merger, takeover (strictly excluding intra-group transfers, SAST disclosures, and PIT disclosures).
         3. *Production Commencement*: Commercial production commencement, plant commissioning.
         4. *Credit Rating Upgrades*: Rating upgrades from CRISIL, ICRA, CARE, India Ratings.
       - Strictly excludes scheduled disclosures (*Financial Results*, *Board Meeting* intimations and outcomes).
       - Negative/ambiguous disclosures (regulatory penalties, GST/customs demands, credit rating downgrades, rating reaffirmations, capital fund raising) are reported separately as secondary exploratory outcomes.
     - **Verbatim Classification Patterns (`git show classifier-v2:filings.py`)**:
       - *Priority 0 Statutory Routine Exclusions*:
         ```python
         re.search(
             r"\b(regulation\s+31\s*\(\s*[1-4]\s*\)|regulation\s+29\s*\(\s*[1-3]\s*\)|"
             r"disclosure\s+under\s+regulation\s+31|disclosure\s+under\s+regulation\s+29|"
             r"disclosure\s+under\s+sebi\s+takeover|sebi\s+takeover\s+regulations?|"
             r"sebi\s+sast\s+regulations?|takeover\s+regulations?|"
             r"reg\.\s*31\s*\(\s*[1-4]\s*\)|reg\.\s*29\s*\(\s*[1-3]\s*\)|declaration\s+under\s+regulation\s+31)",
             combined_text, re.IGNORECASE
         ) -> ("NONE", 0, "Routine Disclosure")
         ```
       - *Priority 1 Exact Desc Matching (Positive Material)*:
         ```python
         "Award of Order / Receipt of Order": "Order Win"
         "Order / Contract": "Order Win"
         "Commencement of commercial production/operations": "Production Commencement"
         "Commencement of Commercial Production": "Production Commencement"
         "Acquisition": "Acquisition"
         "Amalgamation/Merger": "Acquisition"
         "Takeover": "Acquisition"
         "Diversification/Disinvestment": "Acquisition"
         "Credit Rating": "Credit Rating"
         ```
       - *Priority 2 Text Pattern Rules (Positive Material)*:
         ```python
         (r"\b(order\s+win|award\s+of\s+contract|signs?\s+contract|bags?\s+(?:new\s+)?orders?|secures?\s+(?:export\s+|new\s+)?orders?|receives?\s+(?:new\s+)?orders?|letter\s+of\s+award)\b", "Order Win")
         (r"\b(contract\s+with|entered\s+into\s+(?:a\s+)?contract|construction\s+and\s+sale\s+of|award\s+of\s+(?:contract|order)|commercial\s+contract)\b", "Order Win")
         (r"\b(acqui(?:re[ds]?|sition)|amalgamation|merger|takeover|joint\s+venture|stake\s+purchase|investment\s+in\s+subsidiary)\b", "Acquisition")
         (r"\b(commencement\s+of\s+commercial\s+production|commercial\s+production|operationalization\s+of\s+facility)\b", "Production Commencement")
         (r"\b(credit\s+rating\s+(?:upgrade|reaffirm|revised)|crisil|icra|care\s+ratings|india\s+ratings)\b", "Credit Rating")
         ```
       - *Customs / GST Routine Penalty Exclusion Pattern*:
         ```python
         (r"\b(customs\s+duty|gst\s+(?:demand|order|penalty)|income\s+tax\s+(?:demand|order)|differential\s+customs\s+duty|penalty\s+under\s+(?:customs|gst|income\s+tax))\b", "Routine Disclosure")
         ```
     - **Classifier Freeze & Known Defects Discovered in `classifier-v3`**: `classifier-v3` remains FROZEN and unmoved at annotated tag `classifier-v3` (`05b42467fbf451272c98446476e9821c49dd95a7`). Deterministic TEXT-ONLY (`desc` + `attchmntText`), zero PDF, zero network.
       - *Positive Unscheduled-Material Categories (`is_material = 1`)*: Order Win, Acquisition (Third-Party), Production Commencement, Credit Rating (Upgrade), Regulatory Approval.
       - *Regraded 4-Row Fidelity*: ACMESOLAR (Routine), HFCL (Routine), IKS (Acquisition Third-Party), TRITURBINE (Routine TDS fix) verified PASS in `output/audit/classifier_v3_regraded_4rows_8825201.txt`.
       - **TWO REAL DEFECTS FOUND** on the 115,505 cached 2021–2025 filings (NOT patched silently — awaiting user approval for a `classifier-v4` before Stage 1b):
         1. *SAST Priority-0b Regex Bug*: Trailing `\b` after `)` fails because `)` and space are both `\W`, plus bare `Regulation 29/30/31` without parentheses is unhandled. Result: **645 routine SAST disclosures** (out of 649 `Disclosure under SEBI Takeover Regulations` hits with `is_material=1`) are false positives (21.9% of all 2,946 `is_material=1` hits!). Same trailing `\b` affects `is_open_offer`.
         2. *Order-Win `desc` Gap*: NSE uses `"Bagging/Receiving of orders/contracts"`, `"Awarding of order(s)/contract(s)"`, and `"Bagging orders/contract"` — **327 filings** fall into `UNCLEAR` while only **5** hit `Order Win`.
     - **Co-Primary Outcome (Classifier-Free)**:
       - **Forward Excess Return**: Forward return measured from next-day open to $T+10$ close minus matched control's return over the identical horizon ($R_{\text{flag}} - R_{\text{ctrl}}$). Completely free of classification artifacts.

   * **Pre-Registered Success Rule & Questions Answered (Items 2 & 7)**:
     - **Questions Answered**:
       1. **Primary A (Announcement Lift)**: *"Do price/volume moves precede material news?"* Tests information leakage and insider trading mechanisms.
       2. **Primary B (Forward Excess Return)**: *"Is there a tradable post-move return edge?"* Tests economic exploitability and profitability of the anomaly post-move.
     - **Multiple-Testing Correction (Fixed Holm-Bonferroni Order — prereg-v9)**:
       - Evaluating two co-primaries at independent $\alpha = 0.05$ inflates family-wise error rate to ~0.0975.
       - **Fixed Order Decision Rule** (one-sided):
         * **Step 1 (Primary A — Announcement Lift)**: Tested FIRST at $\alpha = 0.025$. If $p_A \ge 0.025$, stop (neither co-primary is declared confirmed).
         * **Step 2 (Primary B — Forward Excess Return)**: Tested ONLY if $p_A < 0.025$, at $\alpha = 0.05$.
       - Sizing targets: 1.25x lift and +1.50% excess return remain sizing benchmarks only; confirmation requires fixed-order Holm significance.
     - **Inference, Clustering & Robustness**:
       - Return regressions use two-way date- and symbol-clustered standard errors (Cameron-Gelbach-Miller).
       - Forward excess returns are winsorized at 1st and 99th percentiles.
       - Both Mean Excess Return and Median Excess Return (with Wilcoxon signed-rank paired test) will be reported.
     - **Inconclusive Threshold**: Any null result ($p \ge 0.025$) obtained when statistical power is $<80\%$ is reported strictly as **INCONCLUSIVE**, not as evidence of absence of edge.

   * **Statistical Power, Clustering & Effective Sample Size (Items 2 & 7a)**:
     - **Removal of Fixed Assumptions**: Fixed DEFF assumptions and ungrounded "100% power" claims are permanently removed.
     - **Monte Carlo MDE Simulation (`scripts/audit_item6_and_mde_v2.py`, seed=42, 2,000 trials/point)**:
       - Empirical `classifier-v3` base rate $P_0 = 6.35\%$ (`[5.58%, 7.22%]`, all 250 symbols; `6.07%` excluding 7 empty caches; note `classifier-v3` still contains the SAST/Order bugs noted above).
       - Preliminary pre-Stage-1a results ($\alpha = 0.025$ one-sided, Holm step 1):
         * $N = 1,250$, unclustered: Power@1.25x = `31.9%`, Power@1.30x = `43.1%`, **MDE (80% Pw) = `1.48x`**.
         * $N = 5,000$, unclustered: Power@1.25x = `88.0%`, Power@1.30x = `95.3%`, **MDE (80% Pw) = `1.23x`**.
         * $N = 5,000$, 2022 date-cluster proxy (`224` dates, `mean=9.28`, `max=35`, shared date random intercept `sd=0.30`): **MDE = `1.22x`** (caveat: a shared pair random intercept partially cancels in McNemar differences; true Stage 1a cluster bootstrap will account for differential date and symbol correlation).
     - **Confirmatory MDE Gate (Item 7a)**: After Stage 1a finishes, re-run the simulation on the actual 2021–2025 clean pairs and cluster structure. If **MDE at 80% power ($\alpha = 0.025$ one-sided) $> 1.30\text{x}$**, the run is labelled **EXPLORATORY** and cannot claim confirmatory power.

   * **Automated Stage 1 Stopping Gates & Rationale (Items 1, 7 & 8)**:
     - Before unblinding Stage 2 outcomes, the Stage 1 artifact (`output/backtest_stage1_flags_controls.csv`) must satisfy all automated gates:
       1. **Data Completeness Gate**: Any year with $> 2\%$ missing trading sessions (~5 days/year) fails the gate once Stage 1a downloads full-year archives.
       2. **Covariate Balance**: Standardized Mean Difference ($|\text{SMD}| < 0.10$) across 20-day Turnover, 60-day Volatility, and $\log(\text{Close})$.
       3. **Clean Matched-Pair Yield**: $\ge 200$ clean matched pairs per calendar year ($\ge 1,000$ total across 2021–2025). Evaluates **CLEAN PAIRS** (both flag AND control clean), not isolated flags.
       4. **Matching Tolerance & Success**: 1:1 nearest-neighbor matching within $\pm 20\%$ on 20-day ADTV and $\pm 20\%$ on 60-day volatility (Cap $C=3$, no same-date reuse). Report matching success among clean flags (2022 dry count achieved `88.0%` on all raw flags; decide tolerance/cap before locking Stage 1a if $\ge 95\%$ is required).
       5. **Measurement Error / UNCLEAR Share**: Measured empirically BEFORE setting a threshold — per-filing UNCLEAR is `28.2%–41.5%` (2021–2025), pre-move `[T-3, T]` stock-day `UncPre%` is `22.9%–37.7%`, and forward `[T+1, T+10]` stock-day `UncPost%` rises from `38.7% (2021)` to `64.9% (2025)`. Threshold will be finalized after `classifier-v4` fixes the 327 Order-Win `UNCLEAR` misses and user hand labels are scored.
       6. **MDE Gate**: MDE at 80% power ($\alpha = 0.025$ one-sided) $\le 1.30\text{x}$, else labelled **EXPLORATORY**.
       7. **User Review & Sign-Off**: Explicit user review and written approval of Stage 1a/1b artifacts before running Stage 2.

   * **Data Completeness & Dry Count Redo Summary (Items 1 & 7)**:
     - **Trading Sessions, Holiday JSONs & Source Probes (2021–2025, `output/audit/data_completeness_and_full_2022_v2_05b4246.txt`)**:
       - `2021`: 261 wkdays | `NO JSON` | `0` local cached | Legacy `17/20`, `sec_bhav` `20/20`, UDDiP `0/20`, MTO `17/20`, CA API `2,324`.
       - `2022`: 260 wkdays | `NO JSON` | `259` local cached (**248 genuine**: 247 regular + 1 Muhurat `2022-10-24`, incl. XLSX-in-CSV `sec_bhav_08082022.csv` with `1,814` EQ rows; 11 duplicate holiday files) | Legacy `18/20`, `sec_bhav` `19/20`, UDDiP `0/20`, MTO `18/20`, CA API `2,482`.
       - `2023`: 260 wkdays | `NO JSON` | `0` local cached | Legacy `19/20`, `sec_bhav` `20/20`, UDDiP `0/20`, MTO `19/20`, CA API `2,586`.
       - `2024`: 262 wkdays | `nse_holidays_2024.json` (17 wk) | `246` local cached (**245 regular, 0 missing** + 1 Muhurat `2024-11-01`) | Legacy `11/20`, `sec_bhav` `20/20`, UDDiP `20/20`, MTO `20/20`, CA API `2,692`.
       - `2025`: 261 wkdays | `nse_holidays_2025.json` (14 wk; Sat `2025-06-07` removed) | `0` local cached | Legacy `0/20`, `sec_bhav` `20/20`, UDDiP `20/20`, MTO `20/20`, CA API `1,927`.
       - **Status**: Only 2022 and 2024 have full-year local bhavcopy archives. 2021, 2023, and 2025 require full download (and 2021–2023 holiday JSONs) during Stage 1a; `nsearchives.nseindia.com` returns HTTP 200 (whereas `archives.nseindia.com` returned HTTP 403).
     - **2022 Truncation Root Cause**: Earlier 105-session run (85 effective) stopped after `2022-05-31`. **147 genuine sessions** (`2022-06-01` to `2022-12-30`, incl. `2022-08-08` XLSX and `2022-10-24` Muhurat) were absent; full ISO list saved in `data_completeness_and_full_2022_v2_05b4246.txt`.
     - **Full-Year 2022 Dry Count (247 Regular Sessions, 227 Effective Post-Warmup, Muhurat Excluded)**:
       - Raw Flags: `2,079` (mean `9.16`/day, median `9.0`, P90 `16.0`, max `35`).
       - Top 5 Dates Share: `123/2,079 (5.9%)`. Unique Symbols: `632` (mean `3.29`, max `12`). Nifty 500 Share: `1,043/2,079 (50.2%)`.
       - Actual Nearest-Neighbor Matching (Cap $C=3$, $\pm 20\%$ ADTV & $\pm 20\%$ Vol60, no sector match yet): **`1,829/2,079 (88.0%)`**, `250` unmatched, `675` unique controls used (max 3 uses).
       - Covariate Balance SMDs: 20d ADTV `+0.0061`, 60d Vol `+0.0310`, `log(Close)` `-0.0273` (all PASS $< 0.10$).
     - **Full-Year 2024 Dry Count (Prior Verified Run)**: `2,014` raw flags (mean `8.91`, median `8.0`, P90 `15.0`, max `28`, `output/audit/stage1_dry_count_redo_bf85152.txt`).
     - **Base Rate $P_0$ (`classifier-v3`, `N=3,500` random stock-days, seed=42, trading-day windows)**:
       - All 250 symbols (`7` empty caches: `ABBOTINDIA, BAGMANE, BHARATCOAL, CMPDI, FRACTAL, J&KBANK, VISL`): `P0 = 6.35% [5.58%, 7.22%]` (`3,401/3,500 = 97.2%` clean).
       - 243 non-empty symbols only: `P0 = 6.07% [5.31%, 6.92%]` (`3,396/3,500 = 97.0%` clean).

   * **Era Validity, Category Migration & Taxonomy Reconciliation (Items 4 & 7b)**:
     - Computed programmatically across all `115,505` cached 2021–2025 filings (`output/audit/era_drift_and_base_rate_v3_05b4246.txt`):
       - **2022 Cluster Totals (Legacy + Alternate Variant = Combined)**:
         * Newspaper: `198 + 1,071 = 1,269` (vs `1,118` in 2021, `1,377` in 2023).
         * Shareholder Meetings/AGM/Postal Ballot: `75 + 611 + 322 = 1,008` (vs `685` in 2021, `1,054` in 2023).
         * Trading Window: `199 + 607 = 806` (vs `769` in 2021, `838` in 2023).
         * ESOP/ESOS/ESPS/SBEB: `72 + 317 = 389` (vs `432` in 2021, `481` in 2023).
         * Share Certificates: `342 + 1,598 = 1,940` (vs `1,575` in 2021, `3,476` in 2023, `3,349` in 2024, `14` in 2025).
         * Analyst/Investor Meets: `624 + 2,917 + 515 + 454 = 4,510` (vs `3,058` in 2021, `5,684` in 2023).
         * Updates/General Updates: `375 + 2,435 = 2,810` (vs `2,137` in 2021, `3,512` in 2023).
       - **Per-Filing `classifier-v3` State Shares (2021–2025)**: `CATALYST = 13.3%–18.4%`, `UNCLEAR = 28.2%–41.5%`, `NONE = 43.2%–58.5%`, `Pos-Unscheduled = 1.72%–4.47%` (total `2.55%`).
       - **Random Stock-Day `[T-3, T]` `UncPre%`**: `22.9% (2021)`, `31.6% (2022)`, `27.6% (2023)`, `34.0% (2024)`, `37.7% (2025)`. Forward `[T+1, T+10]` `UncPost%`: `38.7% (2021)`, `54.1% (2022)`, `46.9% (2023)`, `56.1% (2024)`, `64.9% (2025)`.

   * **Historical Data Span & Evaluation Horizon (Item 6)**:
     - **Pre-Registered Horizon**: The primary backtest evaluation window remains strictly pre-registered as **2021-01-01 through 2025-12-31 (60 calendar months, ~1,230 trading days)**. Pre-2021 data is dropped due to incomplete Bhavcopy/MTO archives. Development data (Feb–May 2026, Nov 2026) remains strictly quarantined.

   * **Authoritative Publication Timing & Operational Rules (Item 6d)**:
     - **Publication Milestones (Verified Ranges from `847a70ad` + `output/audit/raw_headers/`)**:
       - UDDiP Bhavcopy (18–20 Nov): **16:33:01 – 16:33:02 IST** (`11:03:01–11:03:02 GMT`).
       - MTO Delivery Position (18–20 Nov): **16:49:04 – 17:03:04 IST**.
       - Bulk Deals (`bulk.csv`): **18:12:03 – 18:31:03 IST**.
       - Block Deals (`block.csv`): **18:11:04 – 18:32:03 IST**.
       - Security List (`sec_list.csv`): **18:02:10 – 19:29:09 IST**.
     - **As-Of Rules**:
       - The 17:15 IST pass may use UDDiP Bhavcopy and MTO delivery files. It may NOT use same-day bulk deals, block deals, or security list files.
       - The scheduled 20:00 IST logger operates as the authoritative EOD archive pass.
     - **Retry & Abort Policy for 17:15 IST Pass**:
       - Given the 12-minute margin between MTO publication (~17:03 IST) and the 17:15 IST scan, verify HTTP 200 availability of UDDiP and MTO files at 17:15 IST.
       - If either file returns 404, retry at 17:30, 17:45, and 18:00 IST.
       - If files remain unavailable at 18:00 IST, abort with alert log `DATA_NOT_READY_AT_1800` and fall back to scheduled evening pass at 19:30 IST. Zero partial or unverified scans.

   * **Standardized Operational Rules for Backtest Execution**:
     1. **Primary Signal**: Price return $r_{\text{day}} \in [+4.0\%, +15.0\%]$, Volume multiple $V / \text{SMA}_{20}(V) \ge 2.0\text{x}$, Series `EQ`.
     2. **Matching Protocol**: 1:1 nearest-neighbor matching on 20-day Average Daily Turnover quintile ($\pm 20\%$) and 60-day historical volatility quintile ($\pm 20\%$) on the SAME scan date $T$.
     3. **Control Uniqueness**: Zero reuse of the same symbol on the same scan date; symbol reuse capped at $\le 3\text{x}$ per symbol per calendar year.
     4. **Repeat-Flag Cooldown**: **10-trading-day** cooldown on the same symbol (initial flag retained; prevents overlapping `[T+1, T+10]` windows).
     5. **Corporate Action Exclusions**: Flags and controls within ex-date $\pm 2$ trading days of stock splits, bonus issues, or rights issues are strictly excluded.
     6. **Clean-Pair Definition (Updated in `prereg-v10`)**: Both flag AND matched control must have NO material filing (`catalyst_state == "CATALYST"`) of ANY type or sign (scheduled, unscheduled, positive, negative, buyback) in $[T-3, T\text{ 17:15 IST}]$ evaluated under frozen `classifier-v4` (replacing the prior pos-unscheduled-only / stale `classifier-v3` wording). Both must possess verified $T+1$ Open price and full $T+1..T+10$ OHLCV candle history.
     7. **Standardized Window Labels**: Every table must report Pre-Move Window ($[T-3, T\text{ 17:15 IST}]$ baseline or $[T-10, T\text{ 17:15 IST}]$ sensitivity) and Forward Horizon ($[T+1, T+10]$ primary or $[T+1, T+3]$ secondary).
     8. **Stage 1 Decoupling & Protocol Separation (Item 8)**:
        - **Stage 1a**: Pure Price, Volume, and Corporate Action Matching. Generates raw flags, matches controls under Cap $C=3$, computes covariate balance (SMDs on Turnover, Volatility, $\log(\text{Close})$). Zero announcements accessed.
        - **Stage 1b**: Pre-Move Cleanliness Filtering. Filters pairs for pre-move cleanliness under frozen `classifier-v3`. Runs ONLY after `classifier-v3` is frozen and user hand-labels are scored.
        - **Stage 2**: Evaluates forward outcomes in $[T+1, T+10]$ strictly after Stage 1 artifact approval and user hand-label scoring. Zero rule changes after unblinding.
     - **Stage 1b Prior-12m Balance Gate**: Standardized Mean Difference ($|\text{SMD}| < 0.10$) on prior-12-month `classifier-v4` positive-unscheduled filing count (preliminary 244-symbol subset: 2022 `SMD = -0.0973`, 2024 `SMD = +0.0408`).
     - **Inference Scope**: Statistical inference applies strictly to **matched flags**; unmatched outliers (higher ADTV/Vol60) are reported separately by year.
     - **Split/Bonus Adjustment**: Prices AND volumes are backwards-adjusted for splits/bonuses BEFORE computing `SMA20(V)`, `Vol60`, `ADTV20`, and daily returns (plus `ex-date ± 2` trading days exclusion for `SPLIT`, `BONUS`, `RIGHTS`).
     - **Repeat-Flag Cooldown**: **10 trading days** per symbol (updated from 5 to eliminate overlapping `[T+1, T+10]` windows).
     - **Data Completeness Verified (2021–2025, real in-file `DATE1`/`TradDt` validation, `0.00%` failed)**: 2021 `247` reg (`14` dupes), 2022 `247` reg + `1` Muhurat (`11` dupes, `1` XLSX `2022-08-08`), 2023 `245` reg (`15` dupes), 2024 `245` reg + `1` Muhurat, 2025 `247` reg + `1` Muhurat. All 5 years PASS `<= 2%` missing gate.
     - **Stage 1a Code & Rehearsal Hashes**:
       - `scripts/run_historical_backtest.py`: `44103aeb76cd082fa5a5af1b0a9f871dbc9e3fb30d3bab8871a544efd4f5d5ac`
       - `output/backtest_stage1a_2022_rehearsal.csv`: `2ce784aebb43a8b69392346f7d933fa8d1a16828940b54e9ff157c24c12aacb5` (`1,889` flags, `1,753` matched pairs, `92.8%`, `SMD_ADTV=+0.0040`, `SMD_Vol=+0.0277`, `SMD_lnP=-0.0085`).
       - `data/nifty500.csv`: `ce189e60a456f0bed432fa9dbe5007d2865a901586aa37354172bfa29d7c5800`
       - `data/nse_holidays_2021.json`: `69e5d640287b924347e031a978ecb29c5fa4bcd1b880bafd11318cb9ba7c5c10`
       - `data/nse_holidays_2022.json`: `e0fa06728bcce4845fe56946d30fce21c19335f610399fec2e0d8b21c4fa57b4`
       - `data/nse_holidays_2023.json`: `b3bf726e0c25159d270a71c27655d555dc9cf898fdb8901c4d467fb390ba3361`
       - `data/nse_holidays_2024.json`: `9b5a45735da592aebe23b7fd08309aa8fe72a6d645cdb4285a41bad28290bfdb`
       - `data/nse_holidays_2025.json`: `36ee352a107dfdd74c40153f365241ce1bb478cd3fb2b277b87671f830d5bf8f`
     - **Dual Co-Primary MDE (under draft `classifier-v4`, `P0 = 6.03% [5.28%, 6.88%]`, 10d cooldown)**:
       - Primary A (Lift, `alpha=0.025`, Jensen-recentered symbol-clustered `SymSD=0.60`): at `N=5,000`, `MDE=1.24x`; at `N=8,885` (5yr pre-cleanliness proxy), `MDE=1.18x`.
       - Primary B (Excess Return, blinded control-vs-control winsorized SD = `10.20%`): at `N=8,885`, `DEFF=1.5`, `alpha=0.05`: `MDE=+0.33%` (`alpha=0.025`: `+0.37%`).
     - **Stage 1a Code Hashes (unchanged core modules)**:
        - `config.py`: `e5757e345829f46ee71ab8d440504ecba49f0b27078dcd6137c490edd8d0f889`
        - `holidays.py`: `302bcdfd1290d7c935f5bfca32ad57740691109f86e1b766530e0e4130094df7`
        - `corporate_actions.py`: `df10d62f33c76c7fdb2148d1ae38616856a0673aee54b7612c13b13bb6be2bcb`
        - `bhavcopy.py`: `229128ea6afb57d4ee8099ae9d41a16533c03e6290dff7f70f0224a6ae2cf9fc`
        - `data_quality.py`: `927ed54c3b7dbf0c51d96e3a8ba28bfc2ef52eb356e7baa52949d84b801c5457`
        - `scanner.py`: `0fdd4443b574afdda95bcd618371265509434c2e60202dfe4b14255ac064cd32`
        - `scripts/run_historical_backtest.py`: `66c25e3807e4543e4d27dd6890acb3eaa61558c590d9188264a4a1966ae211f7` *(superseded by `prereg-v9` and `prereg-v9.1` hashes below)*
        - `scripts/audit_data_completeness_v2.py`: `26a99884cf2c268583b33f0d5d7fd4c5690543cb390c24169d73e29a19cb323e`

   * **`prereg-v9.1` Amendment (Pre-Stage-1a Audit Completion; `classifier-v4` Still DRAFT/Unfrozen, `prereg-v9` Tag Untouched at `9ef535f`)**:
     - **Flag Count Reconciliation (Item 1, `output/audit/flag_reconcile_and_splits_9ef535f.txt`, SHA-256 `d2e28919bbd91d9c9a20339c29862ebf3c3a2f1b573e52249f699f80e29922be`)**:
       - `2022`: `2,128` (`idx - last_idx >= 5`) vs `2,079` (`idx - last_idx > 5`) — exact match.
       - `2024`: `2,134` (`>= 5`, 245 reg, SBR) → `2,087` (`> 5`) → `2,096` (incl. Muhurat `2024-11-01`, SB-only) → `2,014` (`[:-1]` excl. day `T` / `len >= 21`, `> 5`, Muhurat, SB-only) — exact match.
     - **Split/Bonus Adjustment Bug Fixes & Verification (Item 2, same file)**:
       - Real-data traces refuted the assumption that `sec_bhavdata_full` (and even some `UDDiP` rows like `CGCL`) adjust `PREV_CLOSE` on ex-date; raw `PREV_CLOSE` caused fake ex-date returns of `-58.49%` (`JBMA`), `-52.08%` (`HGS`), `-47.75%` (`EASEMYTRIP`), `-70.00%` (`CGCL`), `-48.58%` (`CHOICEIN`). Fixed in `apply_split_bonus_adjustment` (now adjusts `prev_close` on first candle on/after ex-date when raw `PREV_CLOSE` matches the pre-split ratio).
       - Fixed off-by-one bug on suspended/gap ex-dates (`SBC`, `2022-02-22`, where `t-01` `2022-01-12` was left at `179.35` instead of `8.97`). Regression test added in `tests/test_backtest_stage1a.py` (`48/48` passing).
       - CA event counts: `2022` `{'BONUS': 58, 'SPLIT': 52, 'RIGHTS': 22}` (`98` applied, raw `[ex+1..ex+25]=11`, adj `=7`); `2024` `{'BONUS': 64, 'SPLIT': 65, 'RIGHTS': 56}` (`118` applied, raw `[ex+1..ex+25]=16`, adj `=15`).
     - **`classifier-v4` Pre-Freeze Deep Review (Item 3, `output/audit/classifier_v4_deep_review_9ef535f.txt`, SHA-256 `24255f4ef0d7afe24564298a11ff21ef05f442e16a19d0e06df8ba617aef1f6e`)**:
       - `classifier-v4` remains **UNFROZEN** pending user review of the full 95.6% `desc` table (`output/audit/classifier_v4_mapping_and_composition_7f092e3.txt`, SHA-256 `c84e8948991198207c77efa137680ab452e0960c34f3ac32c7b99b664e63a270`), hand-label scoring, and fixes for two issues surfaced by the seeded sample:
         1. Buyback public announcements (`ATUL` `2024-01-03`, `KPRMILL` `2022-02-09`) matched `Acquisition (Third-Party)` via `"public announcement"`.
         2. ESG ratings (`360ONE` `2024-07-24`, `DALBHARAT` `2025-07-18`) matched `Credit Rating (Upgrade)`.
       - Pre-registered **Per-Year** and **Stable-Category** sensitivity analyses (excluding 3 new 2024–25 order-win `desc`s: `awarding of order(s)/contract(s)`, `bagging orders/contract`, `bagging/receiving of orders/contracts`; `2,492 → 2,160`, `-332` across 2021–2025).
     - **Full `2022 ∪ 2024` Universe `P0`, Clean Pairs & Re-Run MDE (Item 4, `output/audit/items4_5_6_full_universe_9ef535f.txt`, SHA-256 `ad217565deeae7f21edae40fd824666fa14bacb651160d3ce14de3fdbad7a5f5`)**:
       - Fetch log (`output/audit/fetch_universe_2022_2024_log.json`, SHA-256 `2ebcd11f170371f62a144948f113590231076173da0f3c289a5d122dd9c2def0`): `1,099` union symbols (`215` already cached + `791` newly fetched OK = **`1,006` non-empty**, `93` empty, `0` failed, `330,155` new records). Empty symbols exposed **26 ETFs/liquid funds** in the `EQ`-series rank 101–500 band (`BANKBEES`, `NIFTYBEES`, `LIQUIDBEES`, etc.), renamed tickers (`ZOMATO`, `L&TFH`, `SRTRANSFIN`, `ADANITRANS`, etc.), and NSE API empty responses (`ABBOTINDIA`, `HEG`, `MCX`, etc.) — ISIN (`INE*` equity-only) & ETF exclusion plus BSE fallback are required before Stage 1b (and ETF exclusion recommended before Stage 1a).
       - `P0` (`v4` pos-unsched, `seed=42`, `1,000/yr/stratum`): ALL non-empty (`1,006` syms) **`4.78% [4.22%, 5.42%]`** (`2021: 3.56%`, `2022: 4.08%`, `2023: 3.66%`, `2024: 6.10%`, `2025: 6.58%`); Current Nifty 500 (`413` syms) **`6.25% [5.60%, 6.96%]`**; Non-Nifty-500 (`593` syms) **`4.14% [3.62%, 4.74%]`**.
       - Measured clean pairs (both flag AND control clean under `v4`): `2022: 1,639 / 1,760 (93.1%)`, `2024: 1,673 / 1,813 (92.3%)` → projected 5-year clean pairs **`N = 8,280`** (`1,656.0/yr`).
       - Re-run Primary A MDE (`N = 8,280`, `P0 = 4.78%`, `alpha = 0.025`): `SymSD = 0.00 → MDE = 1.20x` (`Pw@1.25x = 92.6%`); `SymSD = 0.60 → MDE = 1.21x` (`Pw@1.25x = 90.1%`).
     - **Excess-Return Co-Primary Costs, Fill & Circuit-Lock Proxy (Item 5, same file)**:
       - Estimated round-trip delivery friction (`mid/small-cap NSE assumptions`, not exchange-quoted guarantees): **`0.70%–1.15%`** (midpoint `~0.93%`: STT `0.20%`, stamp/exchange/SEBI/GST `0.03%`, brokerage `0.02%`, half-spread ×2 `0.20%–0.40%`, market impact `0.25%–0.50%`). Minimum effect `+1.50%` provides `~0.35%–0.80%` net edge.
       - Fill: `T+1` official NSE open → `T+10` close. Exact limit-up lock (`O=H=L=C`, gap `>= +4.5%`): **`2022: 1/1,746 (0.06%)`**, **`2024: 1/1,805 (0.06%)`** (flagged & excluded in fill-adjusted sensitivity).
     - **Stage 1b Prior-12m Balance Hard Gate (Item 6, same file)**:
       - Full-universe baseline (no bucket): `2022 SMD = -0.0030` (`n=1,760`, PASS), `2024 SMD = +0.0071` (`n=1,813`, PASS). Coarse-bucket (`0/1-2/3+`) fallback tested: `2022 SMD = +0.0094` (`1,671/1,889 = 88.5%`), `2024 SMD = -0.0074` (`1,725/1,911 = 90.3%`). Hard gate `|SMD| < 0.10` retained.
     - **Independent Legacy Holiday Calendar Validation (Item 7, `output/audit/holiday_calendar_validation_9ef535f.txt`, SHA-256 `22fba1634e48af42608faddba1db0f67e1e80e44ba2f82be81d8abb3b96b2248`)**:
       - `2022`: `12/12` holidays 404 (`10/10` trading days 200). `2023`: `15/15` holidays 404 (`10/10` 200). `2021`: `13/14` holidays 404 (`10/10` 200); **`2021-11-04` (Diwali Laxmi Pujan Muhurat)** returned HTTP 200 on legacy bhavcopy while `sec_bhavdata` served a `2021-11-03` duplicate → classified as `PARTIAL_SESSION (Muhurat)`. All 5 years (2021–2025) PASS `<= 2%` missing gate (`0.00%` failed requests).
     - **Updated Stage 1a Hashes (Item 8, post-split-fix)**:
       - `scripts/run_historical_backtest.py`: `763aafb4058122c7aa4c711d5b8bc12941d80f09f9498c4ab698807c4d23f341`
       - `tests/test_backtest_stage1a.py`: `2779eba86a8af2267a699e62aa07212edd9732c51a9479e4e3bb51ea59a84ff5`
       - `output/backtest_stage1a_2022_rehearsal.csv`: `880604228cda62b8ab8bbe0602bf892746ef91559729dac818a4ac1602bb0d27` (`1,889` raw flags, `1,760` matched pairs `93.17%`, `129` unmatched, `SMD_ADTV=+0.0027`, `SMD_Vol=+0.0281`, `SMD_lnP=-0.0067`).
       - `filings.py`: `a7b820f41d527b403f52e63879a991f3a1c56b1e0bde7fa533895bb671269090` *(draft `v4`, unfrozen)*
       - `output/audit/universe_2022_2024_union.json`: `d8df3921664d707fd7364f0399e5d56867b11afe8c3f2799d651665ca0f7ee5e`
       - Full 2021–2025 Stage 1a remains locked pending explicit user approval of `prereg-v9.1`.

   * **`prereg-v10` Pre-Registration (Committed & Tagged BEFORE Full 2021–2025 Stage 1a Run; `classifier-v4` Still DRAFT/Unfrozen)**:
     - **Universe (Item 1 — Equities Only, Applies to Flags AND Controls)**:
       - Series `EQ` AND ordinary equity ISIN (`INE*`, security-type `'01'` at `[7:9]`). Excludes `INF*` funds/ETFs, `IN9*` DVRs/PP, `INE*25*` REITs, `INE*23*` InvITs, NCDs, and blanks (`415` unique excluded symbols across 2021–2025; `2021: 124`, `2022: 170`, `2023: 232`, `2024: 253`, `2025: 322`).
       - `2021–2023` ISINs joined by exact date + symbol from cached legacy `cm_bhav.csv.zip` (`739/739` dates OK, `0` misses); `2024–2025` ISINs read natively from `UDDiP`.
       - Turnover rank (`101–500`) and ADTV (`>= Rs 5 Cr`) are recomputed strictly among equities.
     - **Ex-Date & Data-Jump Guard (Item 2)**:
       - Split/bonus backwards adjustment runs continuously across 2021–2025 BEFORE signals (`461` applied events; `PREV_CLOSE` heuristic: `401` raw unadjusted fixed, `85` already adjusted left alone, `15` no candle).
       - Any unexplained `|adjusted close-to-close return| > 35%` day (no `SPLIT`/`BONUS`/`RIGHTS` within `±5` trading days) excludes that symbol for the **next 60 trading sessions** (both flags and controls).
     - **Volume & Turnover Baseline (Item 3 — Matches Live `main:scanner.py` lines 115–121)**:
       - Live `main:scanner.py` strictly **excludes today** (`hist["Volume"].iloc[:-1].tail(20).mean()`).
       - Pre-registered definition for Stage 1a: `SMA20(V)` and `ADTV20` use the **prior 20 trading sessions strictly excluding day `T`** (`exclude_today_baseline=True`).
     - **Clean-Pair Definition (Item 4a)**:
       - Both flag AND control must have NO material filing (`catalyst_state == "CATALYST"`) of ANY type or sign (scheduled, unscheduled, positive, negative, buyback) in `[T-3, T 17:15 IST]` under frozen `classifier-v4`.
       - Measured retention (`output/audit/prereg_v10_prep_113a275.txt`, SHA-256 `a4f86818ce7b11887694a0f6df258d7cfc8dd3615fd4f3e9846516d99ae9b856`): `2022` `1,268/1,758 (72.1%)` vs pos-unsched `1,644/1,758 (93.5%)` (flag-only ANY: `81.7%`); `2024` `1,264/1,834 (68.9%)` vs pos-unsched `1,708/1,834 (93.1%)` (flag-only ANY: `78.4%`).
     - **Success Rule (Item 4b — Standard Holm + Minimum Effects of Interest)**:
       - Standard Holm-Bonferroni: smaller one-sided `p`-value tested at `alpha = 0.025`; if rejected, the other is tested at `alpha = 0.05`.
       - **Primary A (Announcement Lift)**: lift `>= 1.15x` with lower 95% CI `> 1.0`.
       - **Primary B (Forward Excess Return)**: mean winsorized excess return `>= +1.50%` (cost rationale: `0.70%–1.15%` round-trip) with lower CI `> 0`.
       - All effect sizes, medians, and CIs reported regardless of significance.
     - **Era-Stable Primary Outcome & Secondaries (Item 4c)**:
       - **Primary (era-stable)**: `Acquisition (Third-Party)` + `Order Win` *(excluding the 3 new 2024–25 `desc`s: `awarding of order(s)/contract(s)`, `bagging orders/contract`, `bagging/receiving of orders/contracts`)* + `Production Commencement` + `Regulatory Approval`.
       - **Secondary**: full `v4` composite; `Credit Rating (Upgrade)` *(measurement differs by year: 2022 text says `"Upgrade"`, other years do not)*; negative events; per-year lift; stable vs new-`desc` order wins.
     - **Stage 1b Coverage Rule (Item 4d)**:
       - Symmetric pair requirement: BOTH flag and control must have verified announcement coverage (`>= 1` filing in API history in the year; ISIN-based symbol-history mapping for renames; delisted handled explicitly). Dropped pairs reported by year.
     - **Balance Diagnostics & Hard Gates (Item 4e)**:
       - Hard gates: `|SMD| < 0.10` on `ADTV20`, `Vol60`, `log(Close)`, and Stage 1b prior-12m positive-unscheduled filing count.
       - Diagnostic reported: current Nifty-500 membership (`in_nifty500`, as of today).
     - **Real-Pair MDE (Item 4f)**: Re-run on the actual Stage 1a 2021–2025 output (repeated flags/symbol, 10-day cooldown) immediately upon Stage 1a completion.
     - **Stage 1a & Draft `classifier-v4` Pre-Run Artifact Hashes**:
       - `output/audit/prereg_v10_prep_113a275.txt`: `a4f86818ce7b11887694a0f6df258d7cfc8dd3615fd4f3e9846516d99ae9b856`
       - `output/labeling_batch_v4_primary.csv`: `47cba7686dbce23760ad4a304dda6bd448f48df951528134d2d649fbf276d072` (`seed=20261229`, 60 blind rows, no classifier labels)
       - Stage 1b, Stage 2, and `classifier-v4` freeze remain strictly LOCKED pending user scoring of the blind batches and explicit approval.

   * **`prereg-v10.1` Amendment (Post-Stage-1a Audit, Control Pre-Flag Exclusion & Final Era-Stable Power; `prereg-v10` Tag Untouched at `a274a17`; NO Outcome Data Accessed; `classifier-v4` Still DRAFT/Unfrozen)**:
     - **Both Stage 1a Artifacts Preserved (Item 8)**:
       - Original `v10` CSV (`output/backtest_stage1a_flags_controls.csv`): `1923d7805d4fd4807b852a0ae3c8c39cd0e7d854f59697b254a3e86bf8e2095b` (`9,423/10,113 = 93.2%`).
       - New `v10.1` CSV with leak-free control `[T-10, T-1]` pre-flag exclusion (`output/backtest_stage1a_flags_controls_v10_1.csv`): `18bbd86b551f82667a0c9a168401b87bbefee8e51958fb26763e14b2944effb5` (`9,352/10,113 = 92.5%`, `-71` pairs; all hard-gate SMDs `< 0.10` every year: `ALL` `ADTV=+0.0074, Vol=+0.0303, lnCls=-0.0158`; note `2023 lnCls=-0.0994`).
       - **Look-Ahead Note**: Controls flagging in `[T+1, T+10]` (`1,813/9,423 = 19.24%`) are **NOT** excluded because conditioning on future control behavior introduces look-ahead bias. Only backward-looking `[T-10, T-1]` (`2,115/9,423 = 22.45%`) is excluded.
     - **Nifty-500 Diagnostic Retired from Matching/Gating (Item 4)**:
       - `in_nifty500` embeds future index membership and is **never** used for matching or gating. Market-cap-free proxy SMDs on `v10` (`output/audit/stage1a_items2_3_4_6422ab6.txt`, SHA-256 `cb04192861ce1dbe6354393021c0ab36cb6ed1ee797b77181abe78b4f12f3e47`): `SMD_RankPct = -0.0106`, `SMD_lnADTV = +0.0077`, `SMD_lnCls = -0.0064`, `SMD_Vol60 = +0.0288`. Even inside `Q1 (101–200)`, `N500_SMD = +0.0782` (`2025: +0.1357`), confirming Nifty-500 imbalance is **not** explained by rank percentile.
     - **Jump Cluster Dates & Implied-Split Detector (Item 3, same file)**:
       - Cluster dates (`2021-10-12`, `2022-01-04`, `2022-03-29`, `2022-09-13`) are NSE periodic series-reclassification dates (`BE/BZ/Z -> EQ`, `100%` of `|r|>50%` rows have `>5`-session gaps, median `58–101` sessions; zero duplicates).
       - Ratio+volume detector (`pc/c in [1.2, 1.6]` or `~2/3/4/5/10 ±8%`, vol jump `>= 1.5x`, no CA): `428` triggers (`18` int-ratio, `410` small-ratio); catches `20/43 (46.5%)` of known `3:2` and `5:4` bonuses on raw series (`14` missed `vol < 1.5x`, `9` missed ratio). CA adjustment eliminated `12` extra flags in `[ex+1..ex+25]` (`55 -> 43`).
     - **Final Era-Stable Power & Inconclusive Rule (Item 5, `output/audit/item5_power_erastable_6422ab6.txt`, SHA-256 `9b1c6c9d12a8c8f1edeffea19d47bca633decf54946c53a5281a4064a8e801f9`)**:
       - Measured 5-year retention (`v10` + symmetric coverage + ANY-`CATALYST` clean): `9,423 -> 9,045 CovOK (378 dropped) -> 6,328 clean pairs (67.2%)`.
       - Era-stable primary `P0` (`seed=42`, `4,371` clean): **`4.64% [4.06%, 5.31%]`** (`2021: 4.01%`, `2022: 3.57%`, `2023: 5.04%`, `2024: 5.11%`, `2025: 5.48%`).
       - Monte Carlo power (`alpha=0.025`, `SymSD=0.60`, clean clustering `mean=6.32, max=31`): `Pw@1.15x = 39.9%`, `Pw@1.20x = 61.4%`, `Pw@1.25x = 79.8%`, **`MDE(80%) = 1.25x`** (`SymSD=0.00`: `1.24x`).
       - **Pre-Registered Rule**: A null result below **`~1.25x`** is reported as **INCONCLUSIVE** (underpowered for `1.15x–1.20x`).
     - **Holm-Bonferroni Exact CI Levels & Tie/Order Rule (Item 6)**:
       - Standard Holm ordering strictly by one-sided `p`-value: let `p_(1) <= p_(2)`.
       - Step 1 tests the smaller `p`-value at **`alpha = 0.025` one-sided** (corresponding to a **95% two-sided CI**). If `p_(1) >= 0.025`, stop (neither co-primary is confirmed).
       - Step 2 tests the other co-primary at **`alpha = 0.05` one-sided** (corresponding to a **90% two-sided CI**). Thus if **B** has the smaller `p`-value, **B** is tested first at `0.025` (95% two-sided CI), and **A** is tested second at `0.05` (90% two-sided CI) only if `p_B < 0.025`.
     - **Announcement Fetch Complete for Full Stage 1a Universe (Item 7, `output/audit/fetch_universe_2021_2025_log.json`)**:
       - `1,444` universe symbols (`1,031` already cached + `325` newly fetched OK = **`1,356` non-empty**, `0` failures, `81,729` new records; URL-encoded `GVT&D -> ok (436)`, `GET&D -> empty`; `80` renamed ISINs mapped, `51/88` empty resolved via ISIN alias, `37` unresolved).
     - Stage 1b, Stage 2, and `classifier-v4` freeze remain LOCKED pending user scoring of the blind batches and explicit approval.

---

### Phase 4: India-Specific Market Microstructure Data
1. **NSE Bhavcopy Delivery Data**:
   * Ingest official delivery quantity; compute Delivery % and 20-day rolling delivery z-score.
2. **Bulk & Block Deals**:
   * Parse daily bulk and block deals; match against flagged symbols and extract counterparties.
3. **Surveillance & Circuits**:
   * Ingest ASM/GSM surveillance lists and circuit bands (2%, 5%, 10%, 20%). Flag surveillance membership rather than dropping stocks.

---

### Phase 3: Better Signal and Scoring
1. **Residual-Volatility Return Z-Score**:
   * Abnormal return vs. index benchmark ($R_i - R_m$).
   * Normalized by stock's residual volatility (idiosyncratic volatility over 60 days).
2. **Robust Volume Z-Score & Intraday U-Curve**:
   * Volume baseline using median and MAD (Median Absolute Deviation) instead of mean/std:
     $$\text{Robust } Z_{vol} = \frac{\ln(V_t) - \text{median}(\ln(V_{20d}))}{1.4826 \cdot \text{MAD}(\ln(V_{20d}))}$$
   * Time-of-day normalization using empirical U-shaped intraday volume profile.
3. **Multi-day Creeping Accumulation**:
   * Cumulative abnormal return and volume over $t-10$ to $t-1$.
4. **Composite Score (0–100 Mapping)**:
   * Sigmoid / Min-Max normalized composite score mapping purely statistical factors (catalyst state kept separate).
   * Factor attribution breakdown per stock.
   * Walk-forward parameter calibration.
5. **Liquidity Filter & Deduplication**:
   * Turnover floor (ADTV in INR) and $N$-day suppression unless score spikes $\ge 20\%$.

---

### Phase 6: Reporting, Housekeeping & CI/CD
1. **Rebranding & Legal Disclaimer**:
   * Rename "Suspicious Movers" to "Unexplained Movers" across all files, templates, CLI, and exports.
   * Add disclaimer: *"Statistical screen only. Not evidence of wrongdoing. Not investment advice."*
2. **Dashboard UI Updates**:
   * Score breakdown, delivery %, forward return tracking, and direct links to exchange filings.
3. **Repository Cleanliness**:
   * Stop committing daily reports/CSVs to `main`. Sync SQLite DB and exports directly to the orphan `data` branch.
4. **CI/CD Pipeline**:
   * GitHub Actions workflow running `pytest` with coverage on every push to feature branches.
