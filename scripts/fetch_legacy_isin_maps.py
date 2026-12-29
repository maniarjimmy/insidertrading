"""
Download and cache legacy NSE bhavcopy zips (2021-2023) to build exact date-keyed
symbol -> ISIN maps (since sec_bhavdata_full lacks an ISIN column).
Saves per-year JSON: output/cache/isin_maps/isin_<YEAR>.json
  format: { "YYYY-MM-DD": { "SYMBOL": "ISIN" } }
Also saves summary of REIT/InvIT/ETF prefixes detected.
"""
import csv
import io
import json
import os
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from run_historical_backtest import load_year_bhavcopy

OUT_DIR = os.path.join(BASE_DIR, "output", "cache", "isin_maps")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "*/*",
}


def fetch_one_legacy(d: date):
    mon = d.strftime("%b").upper()
    dmy = d.strftime("%d%b%Y").upper()
    url = f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{d.year}/{mon}/cm{dmy}bhav.csv.zip"
    for attempt in range(3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            if r.status_code == 200 and len(r.content) > 500:
                out = {}
                with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                    with zf.open(zf.namelist()[0]) as fp:
                        for row in csv.DictReader(io.TextIOWrapper(fp, encoding="utf-8", errors="ignore")):
                            if (row.get("SERIES") or "").strip() == "EQ":
                                sym = (row.get("SYMBOL") or "").strip()
                                isin = (row.get("ISIN") or "").strip()
                                if sym and isin:
                                    out[sym] = isin
                return d, out, None
            if r.status_code == 404:
                return d, {}, "HTTP 404"
            time.sleep(0.5 * (attempt + 1))
        except Exception as exc:
            if attempt == 2:
                return d, {}, f"{type(exc).__name__}: {exc}"
            time.sleep(0.5 * (attempt + 1))
    return d, {}, "retries exhausted"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for yr in (2021, 2022, 2023):
        out_path = os.path.join(OUT_DIR, f"isin_{yr}.json")
        if os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
            data = json.load(open(out_path))
            print(f"[{yr}] Already cached: {len(data)} dates -> {out_path}")
            continue
        t0 = time.time()
        ds, _, _ = load_year_bhavcopy(yr, exclude_partial=True)
        print(f"[{yr}] Fetching legacy ISINs for {len(ds)} regular sessions...", flush=True)
        yr_map = {}
        misses = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(fetch_one_legacy, d) for d in ds]
            for fut in as_completed(futs):
                d, mp, err = fut.result()
                if mp:
                    yr_map[d.isoformat()] = mp
                else:
                    misses.append((d.isoformat(), err))
        yr_map_sorted = dict(sorted(yr_map.items()))
        with open(out_path, "w", encoding="utf-8") as fp:
            json.dump(yr_map_sorted, fp)
        print(f"[{yr}] Done in {time.time()-t0:.1f}s: {len(yr_map_sorted)}/{len(ds)} dates OK, {len(misses)} misses={misses[:10]}", flush=True)


if __name__ == "__main__":
    main()
