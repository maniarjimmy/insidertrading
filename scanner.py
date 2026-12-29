"""
Price & Volume Scanner Module — Unexplained Movers Scanner
Fetches split/bonus-adjusted OHLCV via yfinance, computes:
  - Daily % change from adjusted closes
  - Median of NON-ZERO daily volumes among the prior 20 sessions (excluding today);
    requires >= MIN_VALID_VOLUME_SESSIONS (15), dropping and logging symbols otherwise
  - Cumulative IST intraday volume factor applied using the timestamp of the last bar
    actually received from yfinance (logs bar timestamp & delay; warns if > 30 min old)
  - 20-day ADTV liquidity filter (>= Rs 5 Cr)
Note: NSE data from Yahoo Finance can be delayed by ~15 minutes.
"""

import time
import warnings
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import pandas as pd
import yfinance as yf

from config import (
    BATCH_DELAY,
    BATCH_SIZE,
    INTRADAY_VOLUME_PROGRESS_FACTOR,
    MAX_PCT_CHANGE,
    MIN_ADTV_INR,
    MIN_PCT_CHANGE,
    MIN_VALID_VOLUME_SESSIONS,
    MIN_VOLUME_RATIO,
    STALE_BAR_WARNING_MINUTES,
    VOLUME_HISTORY_DAYS,
    get_intraday_volume_factor,
)

warnings.filterwarnings("ignore", category=FutureWarning)

IST = timezone(timedelta(hours=5, minutes=30))


def probe_latest_bar_ist(symbols: List[str]) -> Tuple[Optional[datetime], Optional[float]]:
    """
    Fetch the latest intraday 5m bar timestamp (converted to IST) from yfinance
    using ^NSEI (with fallback to first sample equity ticker).
    Returns (last_bar_ist_dt, delay_minutes).
    """
    now_ist = datetime.now(IST)
    candidates = ["^NSEI"] + [s for s in symbols[:2]]
    for sym in candidates:
        try:
            h = yf.Ticker(sym).history(period="1d", interval="5m")
            if not h.empty:
                ts = pd.to_datetime(h.index[-1])
                if ts.tzinfo is None:
                    ts = ts.tz_localize(timezone.utc)
                bar_ist = ts.astimezone(IST)
                delay_min = (now_ist - bar_ist).total_seconds() / 60.0
                return bar_ist, round(delay_min, 1)
        except Exception:
            continue
    return None, None


def compute_volume_baseline(prior_volumes: pd.Series,
                            min_valid: int = MIN_VALID_VOLUME_SESSIONS) -> Optional[float]:
    """
    Return the median of NON-ZERO daily volumes among the prior 20 sessions.
    Returns None if fewer than `min_valid` non-zero sessions are available.
    """
    nz = prior_volumes[prior_volumes > 0]
    if len(nz) < min_valid:
        return None
    return float(nz.median())


def scan_stocks(universe_df: pd.DataFrame,
                as_of_date: Optional[date] = None,
                use_intraday_factor: bool = True,
                intraday_factor: Optional[float] = None) -> pd.DataFrame:
    """
    Scan all stocks in the universe for split/bonus-adjusted price, volume, and ADTV data.
    Sets `df.attrs["data_meta"]` with bar timestamp, delay_minutes, factor, stale_warning,
    and dropped_low_history symbols for transparent reporting.
    """
    all_results: List[Dict] = []
    dropped_low_hist: List[str] = []
    symbols = universe_df["yf_symbol"].tolist()
    total = len(symbols)

    bar_ist: Optional[datetime] = None
    delay_min: Optional[float] = None
    stale_warning = False

    if intraday_factor is not None:
        factor = intraday_factor
    elif use_intraday_factor and as_of_date is None:
        bar_ist, delay_min = probe_latest_bar_ist(symbols)
        if bar_ist is not None:
            factor = get_intraday_volume_factor(bar_ist)
            stale_warning = (delay_min is not None and delay_min > STALE_BAR_WARNING_MINUTES)
            print(
                f"[Scanner] Latest yfinance bar: {bar_ist.strftime('%Y-%m-%d %H:%M IST')} "
                f"(delay={delay_min:.1f} min, intraday vol factor={factor:.2f})"
            )
            if stale_warning:
                print(
                    f"[Scanner] ⚠️  STALE DATA WARNING: Latest yfinance bar is {delay_min:.1f} min old "
                    f"(> {STALE_BAR_WARNING_MINUTES} min). NSE data from Yahoo can be ~15 min delayed."
                )
        else:
            factor = INTRADAY_VOLUME_PROGRESS_FACTOR
            stale_warning = True
            print(
                f"[Scanner] ⚠️  Could not determine latest intraday bar timestamp; "
                f"using fallback factor={factor:.2f}"
            )
    else:
        factor = 1.0

    label = f"as of {as_of_date.isoformat()}" if as_of_date else "live"
    print(
        f"[Scanner] Scanning {total} stocks ({label}, vol baseline factor={factor:.2f}, "
        f"median non-zero prior-20 >= {MIN_VALID_VOLUME_SESSIONS} sessions) in batches of {BATCH_SIZE}..."
    )

    for i in range(0, total, BATCH_SIZE):
        batch = symbols[i : i + BATCH_SIZE]
        batch_num = (i // BATCH_SIZE) + 1
        total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
        print(f"  Batch {batch_num}/{total_batches} ({len(batch)} stocks)...", end=" ", flush=True)

        try:
            batch_results, batch_dropped = _scan_batch(batch, as_of_date=as_of_date, vol_factor=factor)
            all_results.extend(batch_results)
            dropped_low_hist.extend(batch_dropped)
            print(f"✓ ({len(batch_results)} ok" + (f", {len(batch_dropped)} dropped<15d" if batch_dropped else "") + ")")
        except Exception as e:
            print(f"✗ Error: {e}")

        if i + BATCH_SIZE < total:
            time.sleep(BATCH_DELAY)

    if dropped_low_hist:
        print(
            f"[Scanner] Dropped {len(dropped_low_hist)} symbol(s) with <{MIN_VALID_VOLUME_SESSIONS} "
            f"non-zero volume sessions: {dropped_low_hist}"
        )

    if not all_results:
        print("[Scanner] ⚠️  No data received. Check internet connection.")
        return pd.DataFrame()

    results_df = pd.DataFrame(all_results)
    merged = universe_df.merge(results_df, on="yf_symbol", how="inner")
    merged.attrs["data_meta"] = {
        "last_bar_ist": bar_ist.strftime("%Y-%m-%d %H:%M IST") if bar_ist else (f"{as_of_date.isoformat()} EOD" if as_of_date else "unavailable"),
        "delay_minutes": delay_min,
        "volume_factor": round(factor, 2),
        "stale_warning": stale_warning,
        "dropped_low_history": dropped_low_hist,
    }

    print(f"[Scanner] ✅ Got data for {len(merged)}/{total} stocks")
    return merged


def _scan_batch(yf_symbols: list,
                as_of_date: Optional[date] = None,
                vol_factor: float = 1.0) -> Tuple[list, list]:
    """Fetch split/bonus-adjusted daily history for a batch of symbols."""
    results = []
    dropped = []
    join_str = " ".join(yf_symbols)
    tickers = yf.Tickers(join_str)

    if as_of_date is not None:
        end_dt = datetime.combine(as_of_date + timedelta(days=1), datetime.min.time())
    else:
        end_dt = datetime.now() + timedelta(days=1)
    start_dt = end_dt - timedelta(days=VOLUME_HISTORY_DAYS)

    for sym in yf_symbols:
        try:
            ticker = tickers.tickers.get(sym)
            if ticker is None:
                continue

            hist = ticker.history(
                start=start_dt.strftime("%Y-%m-%d"),
                end=end_dt.strftime("%Y-%m-%d"),
                interval="1d",
                auto_adjust=True,
                actions=True,
            )

            if hist.empty or len(hist) < 2:
                dropped.append(sym.replace(".NS", ""))
                continue

            if as_of_date is not None:
                hist_dates = pd.to_datetime(hist.index).date
                hist = hist[hist_dates <= as_of_date]
                if hist.empty or len(hist) < 2 or pd.to_datetime(hist.index[-1]).date() != as_of_date:
                    continue

            current_price = float(hist["Close"].iloc[-1])
            prev_close = float(hist["Close"].iloc[-2])
            if prev_close <= 0 or current_price <= 0:
                continue

            pct_change = ((current_price - prev_close) / prev_close) * 100.0
            current_volume = float(hist["Volume"].iloc[-1])

            # Strictly prior 20 trading days (excluding today); require >= 15 non-zero sessions
            prior = hist.iloc[:-1].tail(20)
            avg_volume_20d = compute_volume_baseline(prior["Volume"], MIN_VALID_VOLUME_SESSIONS)
            if avg_volume_20d is None or avg_volume_20d <= 0:
                dropped.append(sym.replace(".NS", ""))
                continue

            nz_prior = prior[prior["Volume"] > 0]
            adtv_20d = float((nz_prior["Close"] * nz_prior["Volume"]).mean())
            expected_vol_baseline = avg_volume_20d * max(vol_factor, 0.05)
            volume_ratio = current_volume / expected_vol_baseline

            results.append({
                "yf_symbol": sym,
                "current_price": round(current_price, 2),
                "prev_close": round(prev_close, 2),
                "pct_change": round(pct_change, 2),
                "current_volume": int(current_volume),
                "avg_volume_20d": int(avg_volume_20d),
                "expected_volume_baseline": int(expected_vol_baseline),
                "volume_factor": round(vol_factor, 2),
                "volume_ratio": round(volume_ratio, 2),
                "adtv_20d": round(adtv_20d, 2),
                "valid_vol_sessions": int(len(nz_prior)),
            })
        except Exception:
            pass

    return results, dropped


def filter_movers(df: pd.DataFrame,
                  min_pct: Optional[float] = None,
                  max_pct: Optional[float] = None,
                  min_vol_ratio: Optional[float] = None,
                  min_adtv_inr: Optional[float] = None) -> pd.DataFrame:
    """Filter for positive movers with abnormal volume and minimum liquidity (ADTV >= Rs 5 Cr)."""
    if df.empty:
        return df

    min_pct = min_pct if min_pct is not None else MIN_PCT_CHANGE
    max_pct = max_pct if max_pct is not None else MAX_PCT_CHANGE
    min_vol_ratio = min_vol_ratio if min_vol_ratio is not None else MIN_VOLUME_RATIO
    min_adtv_inr = min_adtv_inr if min_adtv_inr is not None else MIN_ADTV_INR

    liq_mask = pd.Series(True, index=df.index)
    if "adtv_20d" in df.columns and min_adtv_inr > 0:
        liq_mask = df["adtv_20d"] >= min_adtv_inr

    filtered = df[
        liq_mask
        & (df["pct_change"] >= min_pct)
        & (df["pct_change"] <= max_pct)
        & (df["volume_ratio"] >= min_vol_ratio)
    ].copy()

    filtered = filtered.sort_values("volume_ratio", ascending=False).reset_index(drop=True)

    print(
        f"[Scanner] 🎯 {len(filtered)} stocks pass filters "
        f"(price: +{min_pct}% to +{max_pct}%, vol ratio: ≥{min_vol_ratio}x, "
        f"ADTV≥₹{min_adtv_inr/1e7:.1f} Cr)"
    )
    return filtered
