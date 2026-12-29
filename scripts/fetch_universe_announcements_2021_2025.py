"""
Item 7: Fetch raw NSE corporate announcements (2021-2025) for ALL uncached candidate
symbols in the Stage 1a 2021-2025 universe (flags U eligible control candidates).
  - ZERO classification statistics computed beyond fetch success/empty/failed.
  - ZERO outcome calculations.
  - URL-encodes symbols (e.g. M&M, J&KBANK, S&SPOWER).
  - Builds ISIN -> [list of symbols seen 2021-2025] mapping to flag renamed symbols explicitly.
  - Caches raw fields only to output/cache/announcements_historical/<SYMBOL>.json.
"""
import csv
import hashlib
import json
import os
import sys
import time
import urllib.parse
from collections import defaultdict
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


def main():
    t0 = time.time()
    os.makedirs(CACHE_DIR, exist_ok=True)
    n500 = load_nifty500_symbols()

    # Load exact 2021-2025 Stage 1a universe & build ISIN -> chronological symbols map
    all_dates = []
    all_raw = {}
    all_actions = []
    isin_to_syms = defaultdict(list)
    isin_sym_seen = defaultdict(set)
    for yr in range(2021, 2026):
        ds, data, _ = load_year_bhavcopy(yr, exclude_partial=True)
        all_dates.extend(ds)
        all_raw.update(data)
        all_actions.extend(load_or_fetch_yearly_corporate_actions(yr))
    all_dates.sort()

    for d in all_dates:
        for sym, m in all_raw[d].items():
            isin = (m.get("isin") or "").strip().upper()
            if isin and sym not in isin_sym_seen[isin]:
                isin_sym_seen[isin].add(sym)
                isin_to_syms[isin].append((d.isoformat(), sym))

    res = run_stage1a_on_dataset(
        dates=all_dates,
        raw_data_by_date=all_raw,
        actions=all_actions,
        nifty500_symbols=n500,
        apply_splits=True,
        cooldown_days=10,
        exclude_today_baseline=True,
        require_equity_isin=True,
        unexplained_jump_pct=35.0,
        unexplained_excl_days=60,
    )
    universe_syms = sorted(res["universe_syms"])

    # Save exact universe & ISIN rename map
    with open(os.path.join(BASE_DIR, "output", "audit", "universe_2021_2025_stage1a.json"), "w", encoding="utf-8") as fp:
        json.dump(universe_syms, fp, indent=2)

    renamed_isins = {
        isin: syms for isin, syms in isin_to_syms.items()
        if len(syms) > 1 and any(s in res["universe_syms"] for _, s in syms)
    }
    with open(os.path.join(BASE_DIR, "output", "audit", "isin_symbol_history_2021_2025.json"), "w", encoding="utf-8") as fp:
        json.dump(renamed_isins, fp, indent=2)

    already_cached_nonempty = []
    already_cached_empty = []
    to_fetch = []
    for sym in universe_syms:
        cp = os.path.join(CACHE_DIR, f"{sym}.json")
        if os.path.exists(cp):
            if os.path.getsize(cp) > 10:
                already_cached_nonempty.append(sym)
            else:
                already_cached_empty.append(sym)
        else:
            to_fetch.append(sym)

    print(
        f"Stage 1a 2021-2025 universe={len(universe_syms)} | already_nonempty={len(already_cached_nonempty)} | "
        f"already_empty={len(already_cached_empty)} | to_fetch={len(to_fetch)} | renamed_ISINs_in_universe={len(renamed_isins)}",
        flush=True,
    )

    s = requests.Session()
    s.headers.update(HEADERS)
    s.get("https://www.nseindia.com", timeout=10)
    cookies = s.cookies

    def _fetch_one(sym: str):
        enc = urllib.parse.quote(sym, safe="")
        url_encoded_diff = (enc != sym)
        url = (
            f"https://www.nseindia.com/api/corporate-announcements?"
            f"index=equities&symbol={enc}&from_date=01-01-2021&to_date=31-12-2025"
        )
        cp = os.path.join(CACHE_DIR, f"{sym}.json")
        last_err = None
        for attempt in range(3):
            try:
                r = requests.get(url, headers=HEADERS, cookies=cookies, timeout=15)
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
                    with open(cp, "w", encoding="utf-8") as fp:
                        json.dump(simplified, fp)
                    return sym, ("ok" if simplified else "empty"), len(simplified), url_encoded_diff, None
                last_err = f"HTTP {r.status_code}"
                time.sleep(0.6 * (attempt + 1))
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                time.sleep(0.6 * (attempt + 1))
        return sym, "failed", 0, url_encoded_diff, last_err

    ok_cnt = empty_cnt = fail_cnt = new_recs = 0
    empty_list = []
    fail_list = []
    url_enc_syms = []

    if to_fetch:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futs = [pool.submit(_fetch_one, sym) for sym in to_fetch]
            for i, fut in enumerate(as_completed(futs), 1):
                sym, status, cnt, enc_diff, err = fut.result()
                if enc_diff:
                    url_enc_syms.append((sym, status, cnt))
                if status == "ok":
                    ok_cnt += 1
                    new_recs += cnt
                elif status == "empty":
                    empty_cnt += 1
                    empty_list.append(sym)
                else:
                    fail_cnt += 1
                    fail_list.append((sym, err))
                if i % 100 == 0 or i == len(to_fetch):
                    print(f"  Progress: {i}/{len(to_fetch)} (ok={ok_cnt}, empty={empty_cnt}, fail={fail_cnt}, elapsed={time.time()-t0:.1f}s)", flush=True)

    # Also report which empty symbols in universe have an alternate non-empty symbol under the SAME ISIN
    sym_to_isin = {}
    for isin, pairs in isin_to_syms.items():
        for _, sym in pairs:
            sym_to_isin[sym] = isin
    all_empty_syms = sorted(set(already_cached_empty) | set(empty_list))
    resolved_via_isin = []
    unresolved_empty = []
    for sym in all_empty_syms:
        isin = sym_to_isin.get(sym, "")
        alts = [s2 for _, s2 in isin_to_syms.get(isin, []) if s2 != sym]
        nonempty_alts = [s2 for s2 in alts if os.path.exists(os.path.join(CACHE_DIR, f"{s2}.json")) and os.path.getsize(os.path.join(CACHE_DIR, f"{s2}.json")) > 10]
        if nonempty_alts:
            resolved_via_isin.append({"old_sym": sym, "isin": isin, "nonempty_alias": nonempty_alts})
        else:
            unresolved_empty.append({"symbol": sym, "isin": isin, "other_syms_same_isin": alts})

    log = {
        "universe_symbols": len(universe_syms),
        "already_cached_nonempty": len(already_cached_nonempty),
        "already_cached_empty": len(already_cached_empty),
        "fetched_ok": ok_cnt,
        "fetched_empty": empty_cnt,
        "fetched_failed": fail_cnt,
        "new_records": new_recs,
        "url_encoded_symbols": sorted(url_enc_syms),
        "renamed_isins_in_universe_count": len(renamed_isins),
        "empty_total_in_universe": len(all_empty_syms),
        "empty_resolved_via_isin_alias": resolved_via_isin,
        "empty_unresolved": unresolved_empty,
        "failed_symbols": sorted(fail_list),
        "elapsed_sec": round(time.time() - t0, 1),
    }
    log_path = os.path.join(BASE_DIR, "output", "audit", "fetch_universe_2021_2025_log.json")
    with open(log_path, "w", encoding="utf-8") as fp:
        json.dump(log, fp, indent=2)
    print("FETCH SUMMARY:", json.dumps({k: (len(v) if isinstance(v, list) and len(v) > 25 else v) for k, v in log.items()}, indent=2), flush=True)


if __name__ == "__main__":
    main()
