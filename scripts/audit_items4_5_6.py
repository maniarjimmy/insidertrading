"""
Items 4, 5 & 6 Audit (on full 2022 U 2024 universe = 1,099 symbols):
  4. Re-estimate P0 per year (v4 positive-unscheduled, clean def, seed=42, sha256) for:
     - All cached symbols in the 2022 U 2024 universe
     - Current Nifty 500 only
     - Non-Nifty-500 only
     Measure ACTUAL CLEAN PAIRS (both flag AND control clean under v4) on 2022 & 2024 dry runs,
     explain derivation of 5,000 and 8,885, and re-run MDE with measured clean pairs.
  5. Excess-return co-primary: round-trip cost breakdown (assumptions explicitly stated),
     next-open fill assumption, circuit-lock proxy on real 2022 & 2024 OHLC data
     (checking how many flags open at/near upper circuit lock with zero/tiny range).
  6. Stage 1b prior-12m unscheduled-filing balance: evaluate coarse-bucket matching
     (0, 1-2, 3+) on top of ADTV +/-20% & Vol60 +/-20% (Cap C=3), report SMDs before vs after.
"""
import csv
import hashlib
import io
import json
import math
import os
import random
import statistics
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta

import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from audit_v4_p0_and_mde import load_trading_days, mc_power_symbol_clustered, solve_mde_sym, wilson_ci
from filings import classify_catalyst_v4, parse_filing_datetime
from run_historical_backtest import (
    CACHE_BHAV_ROOT,
    apply_split_bonus_adjustment,
    compute_smd,
    load_nifty500_symbols,
    load_or_fetch_yearly_corporate_actions,
    load_year_bhavcopy,
    run_stage1a_on_dataset,
)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_ohlc_for_date_map(year: int):
    """Load open/high/low/close/prev_close for circuit-lock proxy inspection (EQ only)."""
    yr_dir = os.path.join(CACHE_BHAV_ROOT, str(year))
    out = {}
    for fn in sorted(os.listdir(yr_dir)):
        p = os.path.join(yr_dir, fn)
        if year >= 2024 and fn.endswith(".zip"):
            d = date.fromisoformat(f"{fn[5:9]}-{fn[9:11]}-{fn[11:13]}")
            m = {}
            with zipfile.ZipFile(p) as zf:
                with zf.open(zf.namelist()[0]) as fp:
                    for row in csv.DictReader(io.TextIOWrapper(fp, encoding="utf-8")):
                        if row.get("Sgmt") == "CM" and row.get("SctySrs") == "EQ":
                            try:
                                m[row["TckrSymb"].strip()] = (
                                    float(row["OpnPric"]), float(row["HghPric"]),
                                    float(row["LwPric"]), float(row["ClsPric"]),
                                    float(row["PrvsClsgPric"]), float(row["TtlTradgVol"]),
                                )
                            except Exception:
                                pass
            out[d] = m
        elif year < 2024 and fn.endswith(".csv"):
            with open(p, "rb") as fp:
                if fp.read(4) == b"PK\x03\x04":
                    continue
            dstr = fn.replace("sec_bhav_", "").replace(".csv", "")
            d = date(int(dstr[4:8]), int(dstr[2:4]), int(dstr[0:2]))
            m = {}
            with open(p, "r", encoding="utf-8", errors="ignore") as fp:
                for raw in csv.DictReader(fp):
                    rec = {k.strip(): v.strip() for k, v in raw.items() if k and v is not None}
                    if rec.get("SERIES") == "EQ":
                        try:
                            m[rec["SYMBOL"]] = (
                                float(rec["OPEN_PRICE"]), float(rec["HIGH_PRICE"]),
                                float(rec["LOW_PRICE"]), float(rec["CLOSE_PRICE"]),
                                float(rec["PREV_CLOSE"]), float(rec["TTL_TRD_QNTY"]),
                            )
                        except Exception:
                            pass
            out[d] = m
    return out


def p12_bucket(cnt: int) -> int:
    if cnt == 0:
        return 0
    if cnt <= 2:
        return 1
    return 2


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)
    n500 = load_nifty500_symbols()

    uni_path = os.path.join(BASE_DIR, "output", "audit", "universe_2022_2024_union.json")
    uni_syms = set(json.load(open(uni_path)))
    fetch_log = json.load(open(os.path.join(BASE_DIR, "output", "audit", "fetch_universe_2022_2024_log.json")))

    # Load all cached v4 filings for the union symbols
    cache_dir = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
    filings_by_sym_date = defaultdict(list)
    pos_dates_by_sym = defaultdict(list)
    non_empty_uni = []
    empty_uni = []
    for sym in sorted(uni_syms):
        cp = os.path.join(cache_dir, f"{sym}.json")
        if not os.path.exists(cp):
            empty_uni.append(sym)
            continue
        items = json.load(open(cp, "r", encoding="utf-8"))
        if not items:
            empty_uni.append(sym)
            continue
        non_empty_uni.append(sym)
        for it in items:
            dt = parse_filing_datetime(it.get("date_str") or "")
            if not dt or dt.year < 2021 or dt.year > 2025:
                continue
            st4, mat4, cat4 = classify_catalyst_v4(it.get("desc", ""), it.get("attchmntText", ""))
            filings_by_sym_date[(sym, dt.date())].append((st4, mat4, cat4))
            if mat4 == 1:
                pos_dates_by_sym[sym].append(dt.date())

    # Trading-day calendar 2020-2026
    all_td = []
    td_by_yr = {}
    for yr in range(2020, 2027):
        ds = load_trading_days(yr)
        td_by_yr[yr] = ds
        all_td.extend(ds)
    all_td.sort()
    td_idx = {d: i for i, d in enumerate(all_td)}

    def eval_p0_subset(pool_syms, label, seed=42, per_yr=1000):
        rng = random.Random(seed)
        rows = {}
        for yr in range(2021, 2026):
            cands = [d for d in td_by_yr[yr] if date(yr, 1, 15) <= d <= date(yr, 12, 15)]
            samp = [(rng.choice(pool_syms), rng.choice(cands)) for _ in range(per_yr)]
            clean = pos10 = 0
            for sym, td in samp:
                ix = td_idx[td]
                pre_s = all_td[max(0, ix - 3)]
                post_e10 = all_td[min(len(all_td) - 1, ix + 10)]
                has_pre = False
                dc = pre_s
                while dc <= td:
                    if any(x[1] == 1 for x in filings_by_sym_date.get((sym, dc), [])):
                        has_pre = True
                        break
                    dc += timedelta(days=1)
                if has_pre:
                    continue
                clean += 1
                dc = td + timedelta(days=1)
                while dc <= post_e10:
                    if any(x[1] == 1 for x in filings_by_sym_date.get((sym, dc), [])):
                        pos10 += 1
                        break
                    dc += timedelta(days=1)
            rows[yr] = (len(samp), clean, pos10, pos10 / clean if clean else 0.0, wilson_ci(pos10, clean))
        tc = sum(v[1] for v in rows.values())
        tp = sum(v[2] for v in rows.values())
        return label, rows, (sum(v[0] for v in rows.values()), tc, tp, tp / tc if tc else 0.0, wilson_ci(tp, tc))

    pool_all = non_empty_uni
    pool_n500 = [s for s in non_empty_uni if s in n500]
    pool_non500 = [s for s in non_empty_uni if s not in n500]

    p0_all = eval_p0_subset(pool_all, f"ALL non-empty ({len(pool_all)} syms)")
    p0_n500 = eval_p0_subset(pool_n500, f"Current Nifty 500 ({len(pool_n500)} syms)")
    p0_non = eval_p0_subset(pool_non500, f"Non-Nifty-500 ({len(pool_non500)} syms)")

    # Helper: check pre-move clean [T-3, T] under v4
    def is_clean_pre(sym, scan_d):
        ix = td_idx.get(scan_d)
        if ix is None:
            return True
        dc = all_td[max(0, ix - 3)]
        while dc <= scan_d:
            if any(x[1] == 1 for x in filings_by_sym_date.get((sym, dc), [])):
                return False
            dc += timedelta(days=1)
        return True

    def prior_12m_cnt(sym, scan_d):
        lo = scan_d - timedelta(days=365)
        hi = scan_d - timedelta(days=1)
        return sum(1 for d in pos_dates_by_sym.get(sym, []) if lo <= d <= hi)

    lines = []
    lines.append("=" * 124)
    lines.append(f"ITEMS 4, 5 & 6: FULL-UNIVERSE P0, CLEAN PAIRS, MDE, COSTS/CIRCUIT-LOCK & PRIOR-12M MATCHING | COMMIT: {head_commit}")
    lines.append("=" * 124)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {script_sha}")
    lines.append(f"Universe Union (2022 U 2024): {len(uni_syms)} syms | non-empty cached={len(non_empty_uni)} | empty/failed={len(empty_uni)}")
    lines.append(f"Fetch Log: ok={fetch_log['fetched_ok']}, already_cached={fetch_log['already_cached']}, empty={fetch_log['fetched_empty']}, failed={fetch_log['fetched_failed']}, elapsed={fetch_log['elapsed_sec']}s")
    if fetch_log["failed_symbols"]:
        lines.append(f"Failed Symbols: {fetch_log['failed_symbols'][:20]}")
    lines.append("")

    # ITEM 4a: P0 tables
    lines.append("1. ITEM 4 — PER-YEAR P0 UNDER CLASSIFIER-V4 ON FULL 2022 U 2024 UNIVERSE (seed=42, 1,000/yr/stratum):")
    lines.append("-" * 124)
    for lbl, rows, tot in (p0_all, p0_n500, p0_non):
        lines.append(f"  Stratum: {lbl}")
        lines.append(f"  {'Year':<6} | {'N':>5} | {'CleanPos':>8} | {'10d P0 [95% Wilson CI]'}")
        for yr in range(2021, 2026):
            n, c, p, rate, (lo, hi) = rows[yr]
            lines.append(f"  {yr:<6} | {n:>5} | {c:>8} | {rate*100:5.2f}% [{lo*100:5.2f}%, {hi*100:5.2f}%] (k={p})")
        tn, tc, tp, tr, (tlo, thi) = tot
        lines.append(f"  {'TOTAL':<6} | {tn:>5} | {tc:>8} | {tr*100:5.2f}% [{tlo*100:5.2f}%, {thi*100:5.2f}%] (k={tp})\n")

    # ITEM 4b, 5, 6 on real 2022 & 2024 Stage 1a pairs
    lines.append("2. ITEMS 4, 5 & 6 — MEASURED CLEAN PAIRS, CIRCUIT-LOCK UNFILLABLE CHECK & PRIOR-12M BUCKET MATCHING (2022 & 2024):")
    lines.append("-" * 124)
    lines.append("  Derivation of earlier 5,000 and 8,885 numbers:")
    lines.append("    - 8,885 = ((1,753 [2022 matched] + 1,801 [2024 matched]) / 2) * 5 years = 1,777 * 5 (PRE-cleanliness).")
    lines.append("    - 5,000 = conservative illustrative lower bound (~56% of 8,885) used to stress-test power.\n")

    clean_pair_counts = {}
    sym_counts_clean = []
    for yr in (2022, 2024):
        ds, raw, _ = load_year_bhavcopy(yr, exclude_partial=True)
        acts = load_or_fetch_yearly_corporate_actions(yr)
        res = run_stage1a_on_dataset(ds, raw, acts, n500, apply_splits=True, cooldown_days=10)
        pairs = res["matched_pairs"]

        # Measured clean pairs (BOTH flag AND control clean under v4 [T-3, T])
        cp = [p for p in pairs if is_clean_pre(p["flag_symbol"], date.fromisoformat(p["scan_date"])) and is_clean_pre(p["ctrl_symbol"], date.fromisoformat(p["scan_date"]))]
        clean_pair_counts[yr] = len(cp)
        sym_counts_clean.extend(Counter(p["flag_symbol"] for p in cp).values())

        # Prior-12m SMD BEFORE bucket matching
        f_p12 = [float(prior_12m_cnt(p["flag_symbol"], date.fromisoformat(p["scan_date"]))) for p in pairs]
        c_p12 = [float(prior_12m_cnt(p["ctrl_symbol"], date.fromisoformat(p["scan_date"]))) for p in pairs]
        smd_p12_before = compute_smd(f_p12, c_p12)

        # Item 6: Evaluate re-matching WITH coarse prior-12m bucket (0, 1-2, 3+)
        # Run same-day rematching using the existing raw_flags and universe pool on each date
        turn_h = defaultdict(list)
        vol_h = defaultdict(list)
        ret_h = defaultdict(list)
        flags_by_d = defaultdict(list)
        for f in res["raw_flags"]:
            flags_by_d[date.fromisoformat(f["date"])].append(f)

        adj_data, _ = apply_split_bonus_adjustment(ds, raw, acts)
        ctrl_usage = Counter()
        rematched = []
        for idx, d in enumerate(ds):
            day = adj_data[d]
            for s, m in day.items():
                turn_h[s].append(m["turnover"])
                vol_h[s].append(m["vol"])
                ret_h[s].append((m["close"] - m["prev_close"]) / m["prev_close"] if m["prev_close"] > 0 else 0.0)
            if d not in flags_by_d:
                continue
            adtv20 = {s: sum(h[-20:]) / 20.0 for s, h in turn_h.items() if len(h) >= 20}
            ranked = sorted(adtv20.keys(), key=lambda s: adtv20[s], reverse=True)
            ranks = {s: i + 1 for i, s in enumerate(ranked)}
            vol60 = {}
            for s in ranked[100:500]:
                win = ret_h[s][-60:]
                nw = len(win)
                if nw >= 2:
                    mw = sum(win) / nw
                    vol60[s] = math.sqrt(sum((x - mw) * (x - mw) for x in win) / (nw - 1))
                else:
                    vol60[s] = 0.0
            f_today = {f["symbol"] for f in flags_by_d[d]}
            pool = []
            for s in ranked:
                if 101 <= ranks[s] <= 500 and adtv20[s] >= 50_000_000.0 and s in day and s not in f_today and ctrl_usage[s] < 3:
                    pool.append((s, adtv20[s], vol60.get(s, 0.0), math.log(day[s]["close"]), p12_bucket(prior_12m_cnt(s, d))))
            used = set()
            for f in flags_by_d[d]:
                fa, fv = f["adtv_20d"], f["vol_60d"]
                fb = p12_bucket(prior_12m_cnt(f["symbol"], d))
                cands = [
                    c for c in pool
                    if c[0] not in used and c[0] != f["symbol"]
                    and c[4] == fb
                    and (0.80 * fa <= c[1] <= 1.20 * fa)
                    and (fv == 0.0 or 0.80 * fv <= c[2] <= 1.20 * fv)
                ]
                if cands:
                    cands.sort(key=lambda c: ((c[1] - fa) / fa) ** 2 + (((c[2] - fv) / fv) ** 2 if fv > 0 else 0.0))
                    ch = cands[0]
                    used.add(ch[0])
                    ctrl_usage[ch[0]] += 1
                    rematched.append((f, ch, float(prior_12m_cnt(f["symbol"], d)), float(prior_12m_cnt(ch[0], d))))

        smd_p12_after = compute_smd([x[2] for x in rematched], [x[3] for x in rematched]) if len(rematched) >= 2 else 0.0
        smd_adtv_after = compute_smd([x[0]["adtv_20d"] for x in rematched], [x[1][1] for x in rematched]) if len(rematched) >= 2 else 0.0
        smd_vol_after = compute_smd([x[0]["vol_60d"] for x in rematched], [x[1][2] for x in rematched]) if len(rematched) >= 2 else 0.0

        # Item 5: Circuit-lock proxy on T+1 open for matched flags
        ohlc = load_ohlc_for_date_map(yr)
        d_idx = {d: i for i, d in enumerate(ds)}
        checked_t1 = 0
        locked_exact = 0  # O == H == L == C and open > prev_close * 1.045
        locked_near = 0   # O == H (no upside fill) and open >= prev_close * 1.045
        for p in pairs:
            sd = date.fromisoformat(p["scan_date"])
            ix = d_idx.get(sd)
            if ix is None or ix + 1 >= len(ds):
                continue
            nd = ds[ix + 1]
            rec = ohlc.get(nd, {}).get(p["flag_symbol"])
            if not rec:
                continue
            op, hi, lo, cl, pc, vol = rec
            checked_t1 += 1
            if op == hi == lo == cl and pc > 0 and op >= pc * 1.045:
                locked_exact += 1
            if op == hi and lo == op and pc > 0 and op >= pc * 1.045:
                locked_near += 1

        lines.append(f"  [{yr}] Stage 1a matched={len(pairs)} -> CLEAN PAIRS (both flag & ctrl clean under v4) = {len(cp)} ({len(cp)/len(pairs)*100:.1f}%)")
        lines.append(f"    Prior-12m v4 pos-unsched SMD (NO bucket, n={len(pairs)}):   {smd_p12_before:+.4f} ({'PASS' if abs(smd_p12_before)<0.10 else 'FAIL'})")
        lines.append(f"    Prior-12m v4 pos-unsched SMD (WITH bucket 0/1-2/3+, matched={len(rematched)}/{len(res['raw_flags'])} [{len(rematched)/len(res['raw_flags'])*100:.1f}%]): {smd_p12_after:+.4f} (ADTV={smd_adtv_after:+.4f}, Vol={smd_vol_after:+.4f})")
        lines.append(f"    Circuit-lock T+1 fill proxy (checked={checked_t1}): exact limit-up lock (O=H=L=C, gap>=+4.5%) = {locked_exact} ({locked_exact/checked_t1*100:.2f}% unfillable)\n")

    # Projected 5-year CLEAN pairs & MDE
    avg_clean = (clean_pair_counts[2022] + clean_pair_counts[2024]) / 2.0
    proj_5yr_clean = int(round(avg_clean * 5))
    p0_rate = p0_all[2][3]

    lines.append(f"3. ITEM 4 — MDE RE-RUN USING MEASURED 5-YEAR CLEAN PAIRS (N={proj_5yr_clean:,}, P0={p0_rate*100:.2f}%):")
    lines.append("-" * 124)
    lines.append(f"  (2022 clean={clean_pair_counts[2022]}, 2024 clean={clean_pair_counts[2024]}, avg={avg_clean:.1f}/yr -> {proj_5yr_clean:,} clean pairs/5yr)")
    for sd in (0.0, 0.60):
        pw20, _ = mc_power_symbol_clustered(proj_5yr_clean, p0_rate, 1.20, sym_counts_clean, sd, 0.025, 1500)
        pw25, _ = mc_power_symbol_clustered(proj_5yr_clean, p0_rate, 1.25, sym_counts_clean, sd, 0.025, 1500)
        pw30, _ = mc_power_symbol_clustered(proj_5yr_clean, p0_rate, 1.30, sym_counts_clean, sd, 0.025, 1500)
        mde = solve_mde_sym(proj_5yr_clean, p0_rate, sym_counts_clean, sd, 0.025, 0.80)
        lines.append(f"  N={proj_5yr_clean}, alpha=0.025, SymSD={sd:.2f}: Pw@1.20x={pw20*100:.1f}%, Pw@1.25x={pw25*100:.1f}%, Pw@1.30x={pw30*100:.1f}%, MDE(80%)={mde:.2f}x")
    lines.append("")

    # Item 5: Cost justification
    lines.append("4. ITEM 5 — EXCESS-RETURN MINIMUM EFFECT (+1.50%) COST JUSTIFICATION (MID/SMALL-CAP NSE ASSUMPTIONS):")
    lines.append("-" * 124)
    lines.append("  Delivery equity round-trip statutory + execution cost assumptions (NOT exchange-quoted guarantees):")
    lines.append("    - STT (0.10% buy + 0.10% sell):                   0.20%")
    lines.append("    - Stamp duty (0.015% buy) + exchange/SEBI/GST:    0.03%")
    lines.append("    - Discount brokerage (flat/capped):               0.02%")
    lines.append("    - Bid-ask half-spread x2 (mid/small-cap):         0.20% - 0.40%")
    lines.append("    - Market impact (entry T+1 open + exit T+10):     0.25% - 0.50%")
    lines.append("    - Total estimated round-trip cost:                0.70% - 1.15% (midpoint ~0.93%)")
    lines.append("  Justification: +1.50% gross excess return provides ~0.35% - 0.80% net edge above estimated friction.")
    lines.append("  Fill assumption: Entry at T+1 official NSE open after a +4..+15% day; exit at T+10 close. Unfillable")
    lines.append("                   limit-up locked opens (O=H=L=C, gap>=+4.5%) are flagged and excluded in fill-adjusted sensitivity.")
    lines.append("=" * 124)

    out_text = "\n".join(lines)
    print(out_text)
    out_file = os.path.join(BASE_DIR, "output", "audit", f"items4_5_6_full_universe_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    run()
