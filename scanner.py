"""
Price & Volume Scanner Module — Unexplained Movers Scanner
Fetches split/bonus-adjusted OHLCV via yfinance, computes:
  - Daily % change from adjusted closes (or prev_close fallback)
  - 20-day average volume excluding today, adjusted by INTRADAY_VOLUME_PROGRESS_FACTOR
    during the live 14:30 IST scan (~0.70 expected share traded)
  - 20-day ADTV liquidity filter (>= Rs 5 Cr)
"""

import time
import warnings
from datetime import date, datetime, timedelta
from typing import Optional

import pandas as pd
import yfinance as yf

from config import (
    BATCH_DELAY,
    BATCH_SIZE,
    INTRADAY_VOLUME_PROGRESS_FACTOR,
    MAX_PCT_CHANGE,
    MIN_ADTV_INR,
    MIN_PCT_CHANGE,
    MIN_VOLUME_RATIO,
    VOLUME_HISTORY_DAYS,
)

warnings.filterwarnings("ignore", category=FutureWarning)


def scan_stocks(universe_df: pd.DataFrame,
                as_of_date: Optional[date] = None,
                use_intraday_factor: bool = True,
                intraday_factor: Optional[float] = None) -> pd.DataFrame:
    """
    Scan all stocks in the universe for split/bonus-adjusted price, volume, and ADTV data.
    If `as_of_date` is provided, replays completed daily bars strictly up to `as_of_date`
    (for historical dry-runs without look-ahead).
    """
    all_results = []
    symbols = universe_df["yf_symbol"].tolist()
    total = len(symbols)
    factor = (
        intraday_factor
        if intraday_factor is not None
        else (INTRADAY_VOLUME_PROGRESS_FACTOR if use_intraday_factor else 1.0)
    )

    label = f"as of {as_of_date.isoformat()}" if as_of_date else "live"
    print(
        f"[Scanner] Scanning {total} stocks ({label}, vol baseline factor={factor:.2f}) "
        f"in batches of {BATCH_SIZE}..."
    )

    for i in range(0, total, BATCH_SIZE):
        batch = symbols[i : i + BATCH_SIZE]
        batch_num = (i // BATCH_SIZE) + 1
        total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
        print(f"  Batch {batch_num}/{total_batches} ({len(batch)} stocks)...", end=" ", flush=True)

        try:
            batch_results = _scan_batch(batch, as_of_date=as_of_date, vol_factor=factor)
            all_results.extend(batch_results)
            print(f"✓ ({len(batch_results)} ok)")
        except Exception as e:
            print(f"✗ Error: {e}")

        if i + BATCH_SIZE < total:
            time.sleep(BATCH_DELAY)

    if not all_results:
        print("[Scanner] ⚠️  No data received. Check internet connection.")
        return pd.DataFrame()

    results_df = pd.DataFrame(all_results)
    merged = universe_df.merge(results_df, on="yf_symbol", how="inner")

    print(f"[Scanner] ✅ Got data for {len(merged)}/{total} stocks")
    return merged


def _scan_batch(yf_symbols: list,
                as_of_date: Optional[date] = None,
                vol_factor: float = 1.0) -> list:
    """Fetch split/bonus-adjusted daily history for a batch of symbols."""
    results = []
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

            # auto_adjust=True adjusts historical OHLC and Volume consistently for splits/bonuses
            hist = ticker.history(
                start=start_dt.strftime("%Y-%m-%d"),
                end=end_dt.strftime("%Y-%m-%d"),
                interval="1d",
                auto_adjust=True,
                actions=True,
            )

            if hist.empty or len(hist) < 6:
                continue

            if as_of_date is not None:
                # Strictly restrict to bars on/before as_of_date
                hist_dates = pd.to_datetime(hist.index).date
                hist = hist[hist_dates <= as_of_date]
                if hist.empty or len(hist) < 6:
                    continue
                if pd.to_datetime(hist.index[-1]).date() != as_of_date:
                    continue

            current_price = float(hist["Close"].iloc[-1])
            prev_close = float(hist["Close"].iloc[-2])
            if prev_close <= 0 or current_price <= 0:
                continue

            pct_change = ((current_price - prev_close) / prev_close) * 100.0
            current_volume = float(hist["Volume"].iloc[-1])

            # Strictly prior 20 trading days (excluding today) for both volume and ADTV baselines
            prior = hist.iloc[:-1].tail(20)
            if prior.empty:
                continue

            avg_volume_20d = float(prior["Volume"].mean())
            if avg_volume_20d <= 0:
                continue

            adtv_20d = float((prior["Close"] * prior["Volume"]).mean())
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
            })
        except Exception:
            # Skip individual ticker errors cleanly
            pass

    return results


def filter_movers(df: pd.DataFrame,
                  min_pct: Optional[float] = None,
                  max_pct: Optional[float] = None,
                  min_vol_ratio: Optional[float] = None,
                  min_adtv_inr: Optional[float] = None) -> pd.DataFrame:
    """
    Filter for positive movers with abnormal volume and minimum liquidity (ADTV >= Rs 5 Cr).
    """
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


if __name__ == "__main__":
    test_symbols = ["COCHINSHIP.NS", "CDSL.NS", "BSE.NS", "MAZDOCK.NS", "BDL.NS"]
    test_df = pd.DataFrame({
        "symbol": [s.replace(".NS", "") for s in test_symbols],
        "company": ["Test"] * len(test_symbols),
        "industry": ["Test"] * len(test_symbols),
        "yf_symbol": test_symbols,
        "rank": range(210, 210 + len(test_symbols)),
    })
    res = scan_stocks(test_df, use_intraday_factor=False)
    if not res.empty:
        print(res[["symbol", "pct_change", "volume_ratio", "current_price", "adtv_20d"]].to_string(index=False))
        print(filter_movers(res))
