# Unexplained Movers Scanner — Plan & Status

> **Disclaimer:** Statistical screen only. Not evidence of wrongdoing. Not investment advice.

## What Was Built
- **Daily 14:30 IST Screen (`main.py`, `scanner.py`, `universe.py`, `config.py`)**:
  - Mid/small-cap equities only (Nifty 500 rank `210–500`, `Series == EQ`, ordinary equity ISIN `INE*` type `'01'`).
  - Liquidity filter: 20-day ADTV `>= ₹5 Cr` (excluding today).
  - Signal: `+4%` to `+15%` daily move (split/bonus-adjusted via `yfinance auto_adjust=True`), volume `>= 2.0x` expected 20-day baseline (prior 20 trading days excluding today, scaled by `INTRADAY_VOLUME_PROGRESS_FACTOR = 0.70` at 14:30 IST).
  - 5-trading-day repeat-flag suppression (`db.get_recently_flagged_symbols`).
  - Dry-run replay (`python main.py --dry-run --as-of YYYY-MM-DD`).
- **Filings & News Check (`filings.py`, `news.py`, `data/nse_to_bse_mapping.json`)**:
  - Primary: official NSE filings with BSE fallback; secondary fallback: Google News.
  - Three-state output: `CATALYST` / `UNCLEAR` / `NONE`.
- **Persistence, Tracker & Holidays (`db.py`, `tracker.py`, `holidays.py`, `data/nse_holidays_2026.json`)**:
  - SQLite (`output/scanner.db`) + diffable SQL dump (`output/scanner.sql`) + cumulative CSVs.
  - Daily outcome tracker evaluates `T+1..T+10` forward returns from next-day open vs benchmark and records post-flag filings + hit rate against random controls.
- **Automation (`.github/workflows/scan.yml`)**:
  - Scheduled Mon–Fri `09:00 UTC` (14:30 IST) with retries, concurrency guard, 20-minute timeout, and `data` branch persistence (never commits outputs to `main`). Includes `target_branch: data-test` input for safe testing.

## What Was Learned (Archived Research)
Full research history, historical backtest code, Stage 1a outputs, and audit logs are preserved on branch **`archive/research-prereg-v10.1`** and annotated tags `prereg-v1`..`prereg-v10.1` / `classifier-v1`..`classifier-v3`. Key takeaways:
- Equity-only ISIN filtering (`INE*` type `'01'`) is necessary to drop ETFs/funds (`INF*`), DVRs (`IN9*`), and REIT/InvIT units.
- NSE raw `PREV_CLOSE` on split/bonus ex-dates is frequently unadjusted; using split-adjusted series prevents false volume/volatility spikes.
- The live scanner's 20-day baseline excludes today; at 14:30 IST a simple `~0.70` partial-day factor prevents under-flagging.
- Today's `nifty500.csv` embeds promotion/survivorship look-ahead relative to historical periods — fine for a live forward screen, not for historical backtesting.
- `output/scanner.db` and exports belong on the `data` branch so `main` stays clean.

## Known Limitations
- **Classifier (`filings.py`)**: `classifier-v3` and draft `classifier-v4` are rule-based and text-only (no PDF parsing in the fast path). NSE taxonomy labels shifted over time (e.g., 2022 `Credit Rating` wording, 2024–25 order-win descriptions). Generic categories (`Updates`, `General Updates`, `Press Release`) often remain `UNCLEAR`. Draft `v4` was **not** validated against hand-labeled blind batches yet.
- **Intraday Volume Factor (`0.70`)**: Simple fixed constant; actual share traded by 14:30 IST varies by stock and market regime.
- **Data Sources**: `yfinance` intraday quotes can lag or drop individual tickers; NSE/BSE filing endpoints can return empty responses or rate-limit CI runners (Google News acts as fallback).
- **No Proven Statistical Edge**: Prior small development samples showed no detectable positive edge; forward hit rates must be treated as exploratory until sufficient `T+10` outcomes accumulate on the `data` branch.
