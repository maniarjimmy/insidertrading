"""
Insider Activity Scanner — Main Orchestrator (Phase 1)
Detects suspicious stock moves (positive price + abnormal volume + no news)
in Indian mid/small-cap stocks (market cap rank 210–500), tracks outcomes,
evaluates catalyst precision, and persists data to SQLite.

Usage:
    python main.py                          # Run scan now
    python main.py --track                  # Run outcome tracker (T+1..T+10 evaluation)
    python main.py --min-pct 3              # Minimum 3% price change
    python main.py --min-vol-ratio 2.5      # Minimum 2.5x volume ratio
    python main.py --schedule               # Schedule daily at 2:30 PM IST
"""

import argparse
from datetime import datetime
import logging
import sys
from typing import Optional

import pandas as pd

# Ensure utf-8 encoding on Windows consoles
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

from config import (
    APP_NAME,
    CONTROL_SAMPLE_SIZE,
    DISCLAIMER_TEXT,
    MAX_PCT_CHANGE,
    MIN_ADTV_INR,
    MIN_PCT_CHANGE,
    MIN_VOLUME_RATIO,
    REPEAT_FLAG_SUPPRESSION_DAYS,
    SCAN_TIME,
    setup_logging,
)
from db import (
    export_db_to_csv,
    export_db_to_sql,
    fetch_sources_last_modified,
    get_recently_flagged_symbols,
    init_db,
    log_run,
    upsert_flag,
)
from tracker import run_tracker

logger = setup_logging("main")


def compute_heuristic_score(vol_ratio: float, pct_change: float) -> float:
    """Compute normalized score (0-100) based on volume ratio and price change."""
    try:
        vr = float(vol_ratio or 1.0)
        pc = float(pct_change or 0.0)
        vr_score = min(50.0, max(0.0, (vr - 2.0) / 8.0 * 50.0))
        pc_score = min(50.0, max(0.0, (pc - 4.0) / 11.0 * 50.0))
        return round(vr_score + pc_score, 1)
    except Exception:
        return 50.0


def run_scan(min_pct: Optional[float] = None,
             max_pct: Optional[float] = None,
             min_vol_ratio: Optional[float] = None,
             dry_run: bool = False,
             as_of_date: Optional[str] = None,
             use_intraday_factor: Optional[bool] = None) -> Optional[str]:
    """
    Execute the Unexplained Movers scanning pipeline:
    1. Load equities-only stock universe (rank 210–500, Series EQ, ISIN INE*)
    2. Scan split/bonus-adjusted price, volume & ADTV (>= Rs 5 Cr)
    3. Filter movers (+4%..+15%, >=2x expected volume) & apply 5-day repeat suppression
    4. Check NSE/BSE filings (fallback: Google News) -> CATALYST / UNCLEAR / NONE
    5. Persist to SQLite (unless --dry-run) and generate HTML + CSV reports
    """
    from datetime import date as _date
    from pandas import DataFrame
    from universe import load_universe
    from scanner import scan_stocks, filter_movers
    from news import classify_stocks
    from report import generate_report, save_csv, append_to_master_csv

    start_time = datetime.now()
    min_pct = min_pct if min_pct is not None else MIN_PCT_CHANGE
    max_pct = max_pct if max_pct is not None else MAX_PCT_CHANGE
    min_vol_ratio = min_vol_ratio if min_vol_ratio is not None else MIN_VOLUME_RATIO
    as_of_d = _date.fromisoformat(as_of_date) if as_of_date else None
    timestamp = datetime.combine(as_of_d, datetime.strptime(SCAN_TIME, "%H:%M").time()) if as_of_d else datetime.now()
    scan_date_str = timestamp.strftime("%Y-%m-%d")
    eff_intraday = (as_of_d is None) if use_intraday_factor is None else use_intraday_factor

    if not dry_run:
        init_db()

    print("=" * 70)
    print(f"  🔍 {APP_NAME.upper()}" + (" [DRY RUN]" if dry_run else ""))
    print(f"  {timestamp.strftime('%d %b %Y, %I:%M %p IST')} | {DISCLAIMER_TEXT}")
    print("=" * 70)
    print()

    # ── Step 1: Load Universe ───────────────────────────────────────────
    print("─── Step 1/5: Loading Stock Universe ───")
    universe = load_universe()
    if universe.empty:
        logger.error("No stocks in universe. Exiting.")
        return None
    print()

    # ── Step 2: Scan Price & Volume ─────────────────────────────────────
    print("─── Step 2/5: Scanning Price & Volume ───")
    scan_results = scan_stocks(universe, as_of_date=as_of_d, use_intraday_factor=eff_intraday)
    if scan_results.empty:
        logger.error("No scan data received. Check connection. Exiting.")
        if not dry_run:
            log_run("scan", "yfinance", (datetime.now() - start_time).total_seconds(), 0, 0, "FAILURE", "No scan data")
        return None
    total_scanned = len(scan_results)
    data_meta = scan_results.attrs.get("data_meta", {})
    print()

    # ── Step 3: Filter Movers (+ 5-day repeat-flag suppression) ─────────
    print("─── Step 3/5: Filtering Positive Movers ───")
    movers = filter_movers(scan_results, min_pct, max_pct, min_vol_ratio, MIN_ADTV_INR)
    recent_syms = set() if dry_run else get_recently_flagged_symbols(REPEAT_FLAG_SUPPRESSION_DAYS, scan_date_str)
    if not movers.empty and recent_syms:
        suppressed = movers[movers["symbol"].isin(recent_syms)]
        if not suppressed.empty:
            print(f"[Main] Suppressed {len(suppressed)} repeat flags (prior {REPEAT_FLAG_SUPPRESSION_DAYS} trading days): {suppressed['symbol'].tolist()}")
        movers = movers[~movers["symbol"].isin(recent_syms)].copy().reset_index(drop=True)
    total_flagged = len(movers)

    if movers.empty:
        print("[Main] No stocks passed the price/volume filter today.")
        report_path = generate_report(DataFrame(), DataFrame(), total_scanned, 0, timestamp, data_meta=data_meta)
        if not dry_run:
            append_to_master_csv(DataFrame(), "suspicious_master", timestamp)
            append_to_master_csv(DataFrame(), "news_driven_master", timestamp)
            export_db_to_sql()
            export_db_to_csv()
            log_run("scan", "yfinance", (datetime.now() - start_time).total_seconds(), total_scanned, 0, "SUCCESS")
        print(f"\n📊 Report (empty): {report_path}")
        return report_path
    print()

    # ── Step 4: Check Filings & News (CATALYST / UNCLEAR / NONE) ────────
    print("─── Step 4/5: Verifying Filings & News Coverage ───")
    suspicious, news_driven = classify_stocks(movers)
    print()

    # ── Step 5: Database Persistence & Control Group ────────────────────
    if not dry_run:
        flagged_symbols = set(movers["symbol"].tolist())
        unflagged_pool = scan_results[~scan_results["symbol"].isin(flagged_symbols)]

        for _, row in suspicious.iterrows():
            cat_state = str(row.get("catalyst_state", "NONE")).upper()
            if cat_state not in ("EXCHANGE_QUERY", "UNCLEAR", "NONE"):
                cat_state = "NONE"
            score = compute_heuristic_score(row.get("volume_ratio", 1.0), row.get("pct_change", 0.0))
            upsert_flag({
                "scan_date": scan_date_str,
                "symbol": row["symbol"],
                "company": row.get("company", ""),
                "industry": row.get("industry", ""),
                "current_price": float(row.get("current_price", 0.0)),
                "prev_close": float(row.get("prev_close", 0.0)),
                "price_change": float(row.get("pct_change", 0.0)),
                "current_volume": int(row.get("current_volume", 0)),
                "avg_volume_20d": float(row.get("avg_volume_20d", 0.0)),
                "volume_ratio": float(row.get("volume_ratio", 0.0)),
                "score": score,
                "status": "ACTIVE",
                "catalyst_state": cat_state,
                "delivery_pct": None,
                "run_type": "intraday_1430" if eff_intraday else "eod",
                "is_control": 0,
            })

        for _, row in news_driven.iterrows():
            score = compute_heuristic_score(row.get("volume_ratio", 1.0), row.get("pct_change", 0.0))
            upsert_flag({
                "scan_date": scan_date_str,
                "symbol": row["symbol"],
                "company": row.get("company", ""),
                "industry": row.get("industry", ""),
                "current_price": float(row.get("current_price", 0.0)),
                "prev_close": float(row.get("prev_close", 0.0)),
                "price_change": float(row.get("pct_change", 0.0)),
                "current_volume": int(row.get("current_volume", 0)),
                "avg_volume_20d": float(row.get("avg_volume_20d", 0.0)),
                "volume_ratio": float(row.get("volume_ratio", 0.0)),
                "score": score,
                "status": "ACTIVE",
                "catalyst_state": "CATALYST",
                "delivery_pct": None,
                "run_type": "intraday_1430" if eff_intraday else "eod",
                "is_control": 0,
            })

        if not unflagged_pool.empty:
            n_sample = min(CONTROL_SAMPLE_SIZE, len(unflagged_pool))
            control_sample = unflagged_pool.sample(n=n_sample, random_state=int(timestamp.timestamp()) % 100000)
            for _, row in control_sample.iterrows():
                upsert_flag({
                    "scan_date": scan_date_str,
                    "symbol": row["symbol"],
                    "company": row.get("company", ""),
                    "industry": row.get("industry", ""),
                    "current_price": float(row.get("current_price", 0.0)) if pd.notnull(row.get("current_price")) else None,
                    "prev_close": float(row.get("prev_close", 0.0)) if pd.notnull(row.get("prev_close")) else None,
                    "price_change": float(row.get("pct_change", 0.0)) if pd.notnull(row.get("pct_change")) else 0.0,
                    "current_volume": int(row.get("current_volume", 0)) if pd.notnull(row.get("current_volume")) else 0,
                    "avg_volume_20d": float(row.get("avg_volume_20d", 0.0)) if pd.notnull(row.get("avg_volume_20d")) else 0.0,
                    "volume_ratio": float(row.get("volume_ratio", 0.0)) if pd.notnull(row.get("volume_ratio")) else 0.0,
                    "score": 0.0,
                    "status": "ACTIVE",
                    "catalyst_state": "NONE",
                    "delivery_pct": None,
                    "run_type": "intraday_1430" if eff_intraday else "eod",
                    "is_control": 1,
                })
            logger.info("Logged %d random control group stocks into database", n_sample)

    # ── Step 6: Generate Reports & Exports ──────────────────────────────
    print("─── Step 5/5: Generating Reports & Master Exports ───")
    report_path = generate_report(suspicious, news_driven, total_scanned, total_flagged, timestamp, data_meta=data_meta)

    if not dry_run:
        if not suspicious.empty:
            save_csv(suspicious, "suspicious", timestamp)
        if not news_driven.empty:
            save_csv(news_driven, "news_driven", timestamp)
        append_to_master_csv(suspicious, "suspicious_master", timestamp)
        append_to_master_csv(news_driven, "news_driven_master", timestamp)
        export_db_to_sql()
        export_db_to_csv()
        runtime = (datetime.now() - start_time).total_seconds()
        last_mod_headers = fetch_sources_last_modified()
        log_run(
            "scan", "yfinance", runtime, total_scanned, total_flagged, "SUCCESS",
            source_last_modified=last_mod_headers
        )

    n_query = int((suspicious["catalyst_state"] == "EXCHANGE_QUERY").sum()) if (not suspicious.empty and "catalyst_state" in suspicious.columns) else 0
    n_unclear = int((suspicious["catalyst_state"] == "UNCLEAR").sum()) if (not suspicious.empty and "catalyst_state" in suspicious.columns) else 0
    n_none = int((suspicious["catalyst_state"] == "NONE").sum()) if (not suspicious.empty and "catalyst_state" in suspicious.columns) else len(suspicious)

    if not dry_run:
        import os as _os
        subj_suffix = f" | Exchange has queried unusual movement ({n_query})" if n_query > 0 else ""
        with open(_os.path.join(_os.path.dirname(report_path), "email_subject.txt"), "w", encoding="utf-8") as _f:
            _f.write(f"Unexplained Movers Scan Report — {scan_date_str}{subj_suffix}")
        with open(_os.path.join(_os.path.dirname(report_path), "email_summary.txt"), "w", encoding="utf-8") as _f:
            q_syms = suspicious[suspicious["catalyst_state"] == "EXCHANGE_QUERY"]["symbol"].tolist() if n_query > 0 else []
            _f.write(
                f"Date: {scan_date_str}\n"
                f"Scanned: {total_scanned} | Flagged: {total_flagged}\n"
                f"EXCHANGE_QUERY: {n_query}" + (f" ({', '.join(q_syms)}) — Exchange has queried unusual movement" if q_syms else "") + "\n"
                f"NONE (Unexplained): {n_none} | UNCLEAR: {n_unclear} | CATALYST: {len(news_driven)}\n"
                f"Latest yfinance bar: {data_meta.get('last_bar_ist', 'n/a')} (factor={data_meta.get('volume_factor', 'n/a')})\n"
                + ("WARNING: Latest yfinance bar is >30 min old (stale data).\n" if data_meta.get("stale_warning") else "")
            )

    print()
    print("=" * 70)
    print(f"  📊 {APP_NAME.upper()} — SUMMARY" + (" [DRY RUN]" if dry_run else ""))
    print("=" * 70)
    print(f"  Stocks Scanned:        {total_scanned}")
    print(f"  Price+Volume Flagged:  {total_flagged}")
    if data_meta:
        print(f"  Latest Bar (IST):      {data_meta.get('last_bar_ist', 'n/a')} (factor={data_meta.get('volume_factor', 'n/a')})")
        if data_meta.get("stale_warning"):
            print(f"  ⚠️  STALE DATA WARNING: bar delay={data_meta.get('delay_minutes')} min (>30 min)")
    print(f"  🚨 EXCHANGE_QUERY:       {n_query}" + (" — Exchange has queried unusual movement" if n_query > 0 else ""))
    print(f"  🔴 NONE (unexplained):   {n_none}")
    print(f"  🟡 UNCLEAR (ambiguous):  {n_unclear}")
    print(f"  🟢 CATALYST (explained): {len(news_driven)}")
    print(f"  📄 Report:               {report_path}")
    print(f"  ℹ️  {DISCLAIMER_TEXT}")
    print("=" * 70)

    if not suspicious.empty:
        print("\n  EXCHANGE QUERIES / UNEXPLAINED / UNCLEAR MOVERS:")
        print("  " + "─" * 68)
        for _, row in suspicious.iterrows():
            st_lbl = row.get("catalyst_state", "NONE")
            print(
                f"    [{st_lbl:14s}] {row['symbol']:13s} │ +{row['pct_change']:5.1f}% │ "
                f"{row['volume_ratio']:5.1f}x vol │ ₹{row['current_price']:>8.2f} │ {row['company']}"
            )
        print()

    return report_path


def run_scheduled():
    """Run the scanner on a daily schedule at SCAN_TIME IST."""
    try:
        import schedule
    except ImportError:
        logger.error("Install schedule: pip install schedule")
        sys.exit(1)

    import time
    from holidays import is_trading_day

    print(f"[Scheduler] Will run scan daily at {SCAN_TIME} IST (skipping market holidays)")
    print(f"[Scheduler] Press Ctrl+C to stop\n")

    def scheduled_job():
        today = datetime.now().date()
        if not is_trading_day(today):
            logger.info("Today (%s) is an NSE market holiday or weekend. Skipping scan.", today)
            return
        logger.info("Triggering scheduled insider scan...")
        run_scan()
        logger.info("Triggering scheduled outcome tracking...")
        run_tracker()

    schedule.every().day.at(SCAN_TIME).do(scheduled_job)

    # Initial check if within market hours
    now = datetime.now()
    if 9 <= now.hour <= 16 and is_trading_day(now.date()):
        print("[Scheduler] Running initial scan...")
        scheduled_job()

    while True:
        schedule.run_pending()
        time.sleep(30)


def main():
    parser = argparse.ArgumentParser(
        description="Insider Activity Scanner — Detect suspicious stock moves & track outcomes",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                         Run scan immediately
  python main.py --track                 Run outcome tracker for T+1..T+10 evaluations
  python main.py --min-pct 3             Raise minimum price change to 3%
  python main.py --min-vol-ratio 3       Raise minimum volume ratio to 3x
  python main.py --schedule              Schedule daily at 2:30 PM IST
        """
    )
    parser.add_argument("--min-pct", type=float, default=None,
                        help=f"Minimum price change %% (default: {MIN_PCT_CHANGE})")
    parser.add_argument("--max-pct", type=float, default=None,
                        help=f"Maximum price change %% (default: {MAX_PCT_CHANGE})")
    parser.add_argument("--min-vol-ratio", type=float, default=None,
                        help=f"Minimum volume ratio (default: {MIN_VOLUME_RATIO})")
    parser.add_argument("--schedule", action="store_true",
                        help="Schedule daily at 2:30 PM IST")
    parser.add_argument("--track", action="store_true",
                        help="Run outcome tracker job (evaluate T+1..T+10 returns & catalysts)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Run without writing to SQLite DB or master CSVs")
    parser.add_argument("--as-of", type=str, default=None,
                        help="Replay completed EOD scan as of YYYY-MM-DD (disables 0.70 intraday factor)")
    args = parser.parse_args()

    if args.track:
        run_tracker()
    elif args.schedule:
        run_scheduled()
    else:
        run_scan(
            min_pct=args.min_pct,
            max_pct=args.max_pct,
            min_vol_ratio=args.min_vol_ratio,
            dry_run=args.dry_run,
            as_of_date=args.as_of,
        )


if __name__ == "__main__":
    main()
