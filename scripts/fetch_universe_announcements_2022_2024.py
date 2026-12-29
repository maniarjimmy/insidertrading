"""
Fetch and cache 2021-2025 NSE corporate announcements for the FULL union of 2022 and 2024
flagged symbols + eligible control pool (1,099 symbols).
  - URL-encodes symbols (e.g. J&KBANK -> J%26KBANK).
  - Throttled & cached to output/cache/announcements_historical/<SYMBOL>.json (raw fields only).
  - Skips symbols that already have a non-empty cache file.
  - Reports failures, empty symbols, and total elapsed runtime.
"""
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from run_historical_backtest import (
    load_nifty500_symbols,
    load_or_fetch_yearly_corporate_actions,
    load_year_bhavcopy,
    run_stage1a_on_dataset,
)

CACHE_DIR = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nseindia.com/",
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run():
    t0 = time.time()
    os.makedirs(CACHE_DIR, exist_ok=True)
    n500 = load_nifty500_symbols()

    # Build exact 2022 U 2024 universe symbols from Stage 1a engine
    union_syms = set()
    for yr in (2022, 2024):
        ds, raw, _ = load_year_bhavcopy(yr, exclude_partial=True)
        acts = load_or_fetch_yearly_corporate_actions(yr)
        res = run_stage1a_on_dataset(ds, raw, acts, n500, apply_splits=True, cooldown_days=10)
        union_syms |= res["universe_syms"]

    target_syms = sorted(union_syms)
    print(f"Exact 2022 U 2024 universe symbols: {len(target_syms)}", flush=True)

    # Save exact universe symbol list for reproducibility
    uni_path = os.path.join(BASE_DIR, "output", "audit", "universe_2022_2024_union.json")
    with open(uni_path, "w", encoding="utf-8") as fp:
        json.dump(target_syms, fp, indent=2)

    already_cached = []
    to_fetch = []
    for sym in target_syms:
        cpath = os.path.join(CACHE_DIR, f"{sym}.json")
        if os.path.exists(cpath) and os.path.getsize(cpath) > 10:
            already_cached.append(sym)
        else:
            to_fetch.append(sym)
    print(f"Already cached (non-empty): {len(already_cached)} | To fetch: {len(to_fetch)}", flush=True)

    s = requests.Session()
    s.headers.update(HEADERS)
    s.get("https://www.nseindia.com", timeout=10)
    cookies = s.cookies

    def _fetch_one(sym: str):
        enc = urllib.parse.quote(sym, safe="")
        url = (
            f"https://www.nseindia.com/api/corporate-announcements?"
            f"index=equities&symbol={enc}&from_date=01-01-2021&to_date=31-12-2025"
        )
        cpath = os.path.join(CACHE_DIR, f"{sym}.json")
        last_err = None
        for attempt in range(3):
            try:
                r = requests.get(url, headers=HEADERS, cookies=cookies, timeout=12)
                if r.status_code == 200:
                    data = r.json()
                    items = data if isinstance(data, list) else data.get("data", [])
                    simplified = [
                        {
                            "symbol": sym,
                            "date_str": it.get("sort_date") or it.get("an_dt") or it.get("dt") or "",
                            "desc": it.get("desc", ""),
                            "attchmntText": it.get("attchmntText", ""),
                            "url": it.get("attchmntFile", ""),
                        }
                        for it in items
                    ]
                    with open(cpath, "w", encoding="utf-8") as fp:
                        json.dump(simplified, fp)
                    return sym, ("ok" if simplified else "empty"), len(simplified), None
                last_err = f"HTTP {r.status_code}"
                time.sleep(0.6 * (attempt + 1))
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                time.sleep(0.6 * (attempt + 1))
        return sym, "failed", 0, last_err

    ok_cnt = empty_cnt = fail_cnt = 0
    empty_list = []
    fail_list = []
    total_records_new = 0

    if to_fetch:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futs = [pool.submit(_fetch_one, sym) for sym in to_fetch]
            for i, fut in enumerate(as_completed(futs), 1):
                sym, status, cnt, err = fut.result()
                if status == "ok":
                    ok_cnt += 1
                    total_records_new += cnt
                elif status == "empty":
                    empty_cnt += 1
                    empty_list.append(sym)
                else:
                    fail_cnt += 1
                    fail_list.append((sym, err))
                if i % 100 == 0 or i == len(to_fetch):
                    print(f"  Progress: {i}/{len(to_fetch)} (ok={ok_cnt}, empty={empty_cnt}, fail={fail_cnt}, elapsed={time.time()-t0:.1f}s)", flush=True)

    # Save fetch log
    log = {
        "union_symbols": len(target_syms),
        "already_cached": len(already_cached),
        "fetched_ok": ok_cnt,
        "fetched_empty": empty_cnt,
        "fetched_failed": fail_cnt,
        "new_records": total_records_new,
        "empty_symbols": sorted(empty_list),
        "failed_symbols": sorted(fail_list),
        "elapsed_sec": round(time.time() - t0, 1),
    }
    log_path = os.path.join(BASE_DIR, "output", "audit", "fetch_universe_2022_2024_log.json")
    with open(log_path, "w", encoding="utf-8") as fp:
        json.dump(log, fp, indent=2)
    print("FETCH SUMMARY:", json.dumps(log, indent=2), flush=True)


if __name__ == "__main__":
    run()
