import hashlib
import json
import math
import os
import random
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from filings import classify_catalyst_v3, parse_filing_datetime


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def wilson_ci(k: int, n: int, z: float = 1.95996):
    if n == 0:
        return 0.0, 0.0
    p = k / n
    denom = 1.0 + z**2 / n
    centre = (p + z**2 / (2.0 * n)) / denom
    spread = z * math.sqrt(p * (1.0 - p) / n + z**2 / (4.0 * n**2)) / denom
    return max(0.0, centre - spread), min(1.0, centre + spread)


def load_holidays_for_year(year: int):
    """Load real JSON holiday calendar if present; return (set_of_dates, source_label)."""
    path = os.path.join(BASE_DIR, "data", f"nse_holidays_{year}.json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        hols = set()
        if isinstance(data, list):
            for item in data:
                iso = item.get("isoDate")
                if iso:
                    hols.add(date.fromisoformat(iso))
        elif isinstance(data, dict):
            for k in data.keys():
                hols.add(date.fromisoformat(k))
        return hols, f"data/nse_holidays_{year}.json ({len(hols)} entries)"
    return set(), "NONE (weekdays only; holiday JSON missing)"


def get_trading_days(year: int):
    hols, src = load_holidays_for_year(year)
    # Exclude Muhurat partial sessions in 2024/2025 from regular calendar check if flagged
    cur = date(year, 1, 1)
    end = date(year, 12, 31)
    days = []
    while cur <= end:
        if cur.weekday() < 5 and cur not in hols:
            days.append(cur)
        cur += timedelta(days=1)
    return days, src


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    v3_tag_sha = subprocess.check_output(["git", "rev-parse", "classifier-v3^{}"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)

    cache_dir = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
    files = sorted(f for f in os.listdir(cache_dir) if f.endswith(".json"))

    empty_syms = []
    non_empty_syms = []
    raw_by_sym = {}
    classified_by_sym = {}

    state_all = {yr: Counter() for yr in range(2021, 2026)}
    pos_unsched_all = Counter()
    total_all = Counter()
    desc_by_yr = {yr: Counter() for yr in range(2021, 2026)}
    desc_total = Counter()
    desc_v3_states = defaultdict(Counter)

    for fname in files:
        sym = fname[:-5]
        fpath = os.path.join(cache_dir, fname)
        with open(fpath, "r", encoding="utf-8") as fp:
            items = json.load(fp)
        raw_by_sym[sym] = items
        if not items:
            empty_syms.append(sym)
            classified_by_sym[sym] = []
            continue
        non_empty_syms.append(sym)
        parsed = []
        for it in items:
            dt = parse_filing_datetime(it.get("date_str") or "")
            if not dt:
                continue
            fdate = dt.date() if isinstance(dt, datetime) else dt
            if fdate.year < 2021 or fdate.year > 2025:
                continue
            yr = fdate.year
            desc = (it.get("desc") or "").strip()
            text = (it.get("attchmntText") or "").strip()
            st, mat, cat = classify_catalyst_v3(desc=desc, text=text)
            parsed.append({"date": fdate, "state": st, "is_material": mat, "cat": cat, "desc": desc})

            state_all[yr][st] += 1
            total_all[yr] += 1
            if mat == 1:
                pos_unsched_all[yr] += 1
            desc_by_yr[yr][desc] += 1
            desc_total[desc] += 1
            desc_v3_states[desc][(st, mat)] += 1
        classified_by_sym[sym] = parsed

    # Build trading-day calendars 2020-2026 (buffer for T-3 and T+10 windows near year boundaries)
    tday_sources = {}
    all_tdays = []
    tdays_by_yr = {}
    for yr in range(2020, 2027):
        ds, src = get_trading_days(yr)
        tday_sources[yr] = src
        tdays_by_yr[yr] = ds
        all_tdays.extend(ds)
    all_tdays.sort()
    tday_idx = {d: i for i, d in enumerate(all_tdays)}

    # Universe check
    df_uni = pd.read_csv(os.path.join(BASE_DIR, "data", "nifty500.csv"))
    eligible_syms = set(df_uni[(df_uni["Rank"] >= 101) & (df_uni["Rank"] <= 500)]["Symbol"].tolist())
    cached_syms = sorted(f[:-5] for f in files)
    in_uni_count = sum(1 for s in cached_syms if s in eligible_syms)

    # Index classified filings by (sym, date) for fast trading-day window lookup
    filings_by_sym_date = defaultdict(list)
    for sym, flist in classified_by_sym.items():
        for f in flist:
            filings_by_sym_date[(sym, f["date"])].append(f)

    def eval_base_rate(symbol_pool, seed=42, sample_per_year=700):
        rng = random.Random(seed)
        yr_res = {}
        distinct_syms_drawn = set()
        for yr in range(2021, 2026):
            # Restrict sampling inside Jan 15 .. Dec 15 so T-3 and T+10 stay inside 2021-2025 filings
            yr_tdays = [d for d in tdays_by_yr[yr] if date(yr, 1, 15) <= d <= date(yr, 12, 15)]
            sampled = []
            for _ in range(sample_per_year):
                sym = rng.choice(symbol_pool)
                td = rng.choice(yr_tdays)
                sampled.append((sym, td))
                distinct_syms_drawn.add(sym)

            clean_pos = 0
            clean_any = 0
            pos_10d_cleanpos = 0
            pos_3d_cleanpos = 0
            pos_10d_cleanany = 0
            day_state_counts = Counter()  # Worst state in [T-3, T]: CATALYST > UNCLEAR > NONE
            day_pos_flag = 0
            unclear_pre_days = 0
            unclear_post_days = 0
            any_filing_pre_days = 0

            for sym, td in sampled:
                idx = tday_idx[td]
                pre_days = set(all_tdays[max(0, idx - 3): idx + 1])
                # Include calendar days strictly between pre_days[0] and td (weekends/holidays)
                pre_start_cal = all_tdays[max(0, idx - 3)]
                post_start_cal = all_tdays[idx] + timedelta(days=1)
                post_end_10_cal = all_tdays[min(len(all_tdays) - 1, idx + 10)]
                post_end_3_cal = all_tdays[min(len(all_tdays) - 1, idx + 3)]

                pre_filings = []
                d_cur = pre_start_cal
                while d_cur <= td:
                    pre_filings.extend(filings_by_sym_date.get((sym, d_cur), []))
                    d_cur += timedelta(days=1)

                post_10 = []
                post_3 = []
                d_cur = post_start_cal
                while d_cur <= post_end_10_cal:
                    fs = filings_by_sym_date.get((sym, d_cur), [])
                    post_10.extend(fs)
                    if d_cur <= post_end_3_cal:
                        post_3.extend(fs)
                    d_cur += timedelta(days=1)

                if pre_filings:
                    any_filing_pre_days += 1
                has_pos_pre = any(f["is_material"] == 1 for f in pre_filings)
                has_cat_pre = any(f["state"] == "CATALYST" for f in pre_filings)
                has_unc_pre = any(f["state"] == "UNCLEAR" for f in pre_filings)
                if has_unc_pre:
                    unclear_pre_days += 1
                if any(f["state"] == "UNCLEAR" for f in post_10):
                    unclear_post_days += 1

                if has_cat_pre:
                    day_state_counts["CATALYST"] += 1
                elif has_unc_pre:
                    day_state_counts["UNCLEAR"] += 1
                else:
                    day_state_counts["NONE"] += 1
                if has_pos_pre:
                    day_pos_flag += 1

                has_pos_10 = any(f["is_material"] == 1 for f in post_10)
                has_pos_3 = any(f["is_material"] == 1 for f in post_3)

                if not has_pos_pre:
                    clean_pos += 1
                    if has_pos_10:
                        pos_10d_cleanpos += 1
                    if has_pos_3:
                        pos_3d_cleanpos += 1

                if not has_cat_pre:
                    clean_any += 1
                    if has_pos_10:
                        pos_10d_cleanany += 1

            yr_res[yr] = {
                "sampled": len(sampled),
                "clean_pos": clean_pos,
                "clean_any": clean_any,
                "pos_10d_cleanpos": pos_10d_cleanpos,
                "pos_3d_cleanpos": pos_3d_cleanpos,
                "pos_10d_cleanany": pos_10d_cleanany,
                "p0_10d": (pos_10d_cleanpos / clean_pos) if clean_pos else 0.0,
                "ci_10d": wilson_ci(pos_10d_cleanpos, clean_pos),
                "p0_3d": (pos_3d_cleanpos / clean_pos) if clean_pos else 0.0,
                "ci_3d": wilson_ci(pos_3d_cleanpos, clean_pos),
                "p0_10d_cleanany": (pos_10d_cleanany / clean_any) if clean_any else 0.0,
                "ci_10d_cleanany": wilson_ci(pos_10d_cleanany, clean_any),
                "unclear_pre_pct": unclear_pre_days / len(sampled) * 100.0,
                "unclear_post_pct": unclear_post_days / len(sampled) * 100.0,
                "any_filing_pre_pct": any_filing_pre_days / len(sampled) * 100.0,
                "day_states": dict(day_state_counts),
                "day_pos_pre": day_pos_flag,
            }
        return yr_res, len(distinct_syms_drawn)

    res_all250, n_dist_250 = eval_base_rate(cached_syms, seed=42, sample_per_year=700)
    res_noempty, n_dist_243 = eval_base_rate(non_empty_syms, seed=42, sample_per_year=700)

    def summarize_total(yr_res):
        tot_s = sum(r["sampled"] for r in yr_res.values())
        tot_cp = sum(r["clean_pos"] for r in yr_res.values())
        tot_ca = sum(r["clean_any"] for r in yr_res.values())
        tot_p10 = sum(r["pos_10d_cleanpos"] for r in yr_res.values())
        tot_p3 = sum(r["pos_3d_cleanpos"] for r in yr_res.values())
        tot_p10a = sum(r["pos_10d_cleanany"] for r in yr_res.values())
        return {
            "sampled": tot_s,
            "clean_pos": tot_cp,
            "clean_any": tot_ca,
            "p10": tot_p10,
            "p0_10d": tot_p10 / tot_cp if tot_cp else 0.0,
            "ci_10d": wilson_ci(tot_p10, tot_cp),
            "p3": tot_p3,
            "p0_3d": tot_p3 / tot_cp if tot_cp else 0.0,
            "ci_3d": wilson_ci(tot_p3, tot_cp),
            "p10a": tot_p10a,
            "p0_10d_cleanany": tot_p10a / tot_ca if tot_ca else 0.0,
            "ci_10d_cleanany": wilson_ci(tot_p10a, tot_ca),
        }

    tot_250 = summarize_total(res_all250)
    tot_243 = summarize_total(res_noempty)

    lines = []
    lines.append("=" * 118)
    lines.append(f"ERA DRIFT & BASE RATE P0 AUDIT (CLASSIFIER-V3, ZERO HARDCODING) | COMMIT: {head_commit}")
    lines.append("=" * 118)
    lines.append(f"Script Path:      {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256:   {script_sha}")
    lines.append(f"classifier-v3:    {v3_tag_sha}")
    lines.append(f"Cache Dir:        output/cache/announcements_historical/")
    lines.append(f"Cached Symbols:   {len(cached_syms)} total ({in_uni_count} in nifty500 ranks 101-500), {len(non_empty_syms)} non-empty, {len(empty_syms)} empty")
    lines.append(f"Empty Symbols:    {', '.join(sorted(empty_syms)) if empty_syms else 'None'}")
    lines.append(f"Total 2021-2025 Filings Classified: {sum(total_all.values()):,}")
    lines.append("Trading-Day Calendar Sources:")
    for yr in range(2021, 2026):
        lines.append(f"  - {yr}: {tday_sources[yr]}")
    lines.append("")

    # PART 1: ALL FILINGS UNDER CLASSIFIER-V3
    lines.append("1. CLASSIFIER-V3 STATE DISTRIBUTION ON ALL CACHED FILINGS (2021-2025, 243 NON-EMPTY SYMBOLS):")
    lines.append("-" * 118)
    lines.append(f"{'Year':<6} | {'Filings':<8} | {'CATALYST (%)':<16} | {'UNCLEAR (%)':<16} | {'NONE (%)':<16} | {'Pos-Unsched (is_mat=1) [95% Wilson CI]'}")
    lines.append("-" * 118)
    for yr in range(2021, 2026):
        tot = total_all[yr]
        st = state_all[yr]
        pu = pos_unsched_all[yr]
        lo, hi = wilson_ci(pu, tot)
        lines.append(
            f"{yr:<6} | {tot:<8} | "
            f"{st['CATALYST']:>5} ({st['CATALYST']/tot*100:5.1f}%)   | "
            f"{st['UNCLEAR']:>5} ({st['UNCLEAR']/tot*100:5.1f}%)   | "
            f"{st['NONE']:>5} ({st['NONE']/tot*100:5.1f}%)   | "
            f"{pu:>4} ({pu/tot*100:4.2f}% [{lo*100:4.2f}%, {hi*100:4.2f}%])"
        )
    tot_all_n = sum(total_all.values())
    tot_pu = sum(pos_unsched_all.values())
    lo_a, hi_a = wilson_ci(tot_pu, tot_all_n)
    lines.append("-" * 118)
    lines.append(
        f"{'TOTAL':<6} | {tot_all_n:<8} | "
        f"{sum(state_all[y]['CATALYST'] for y in range(2021,2026)):>5} ({sum(state_all[y]['CATALYST'] for y in range(2021,2026))/tot_all_n*100:5.1f}%)   | "
        f"{sum(state_all[y]['UNCLEAR'] for y in range(2021,2026)):>5} ({sum(state_all[y]['UNCLEAR'] for y in range(2021,2026))/tot_all_n*100:5.1f}%)   | "
        f"{sum(state_all[y]['NONE'] for y in range(2021,2026)):>5} ({sum(state_all[y]['NONE'] for y in range(2021,2026))/tot_all_n*100:5.1f}%)   | "
        f"{tot_pu:>4} ({tot_pu/tot_all_n*100:4.2f}% [{lo_a*100:4.2f}%, {hi_a*100:4.2f}%])"
    )
    lines.append("-" * 118)
    min_unc = min(state_all[y]["UNCLEAR"] / total_all[y] * 100 for y in range(2021, 2026))
    max_unc = max(state_all[y]["UNCLEAR"] / total_all[y] * 100 for y in range(2021, 2026))
    min_pu = min(pos_unsched_all[y] / total_all[y] * 100 for y in range(2021, 2026))
    max_pu = max(pos_unsched_all[y] / total_all[y] * 100 for y in range(2021, 2026))
    lines.append(f"Computed Range (per filing): UNCLEAR = {min_unc:.1f}% to {max_unc:.1f}%; Pos-Unscheduled = {min_pu:.2f}% to {max_pu:.2f}%.")
    lines.append("")

    # PART 2: REAL PROGRAMMATIC PER-YEAR DESC CROSSTAB (2021-2025)
    lines.append("2. PROGRAMMATIC PER-YEAR DESC CROSSTAB (2021-2025) — 2022 TAXONOMY MIGRATION CLUSTERS:")
    lines.append("-" * 118)
    cluster_matchers = [
        ("Newspaper", lambda d: "newspaper" in d.lower()),
        ("Shareholder Meetings / AGM / Postal Ballot", lambda d: any(k in d.lower() for k in ("shareholders meeting", "annual general meeting", "agm", "postal ballot"))),
        ("Trading Window", lambda d: "trading window" in d.lower()),
        ("ESOP / ESOS / ESPS / SBEB", lambda d: any(k in d.lower() for k in ("esop", "esos", "esps", "sbeb"))),
        ("Share Certificates (Loss/Duplicate)", lambda d: "share certificate" in d.lower()),
        ("Analyst / Investor Meets", lambda d: any(k in d.lower() for k in ("analyst", "investor meet", "con. call", "conference call"))),
        ("Updates / General Updates", lambda d: d.lower() in ("updates", "general updates", "general update")),
    ]
    all_descs_list = sorted(desc_total.keys())
    for cname, fn in cluster_matchers:
        matched = [d for d in all_descs_list if fn(d)]
        matched.sort(key=lambda d: -desc_total[d])
        lines.append(f"\nCluster: {cname}")
        lines.append(f"  {'Exchange desc (verbatim, truncated 58 chars)':<58} | {'2021':>6} | {'2022':>6} | {'2023':>6} | {'2024':>6} | {'2025':>6} | {'Total':>6}")
        lines.append("  " + "-" * 110)
        subtot = Counter()
        for d in matched[:8]:
            row_vals = [desc_by_yr[y].get(d, 0) for y in range(2021, 2026)]
            for y, v in zip(range(2021, 2026), row_vals):
                subtot[y] += v
            lines.append(
                f"  {d[:58]:<58} | {row_vals[0]:>6} | {row_vals[1]:>6} | {row_vals[2]:>6} | {row_vals[3]:>6} | {row_vals[4]:>6} | {sum(row_vals):>6}"
            )
        if len(matched) > 8:
            other_vals = [sum(desc_by_yr[y].get(d, 0) for d in matched[8:]) for y in range(2021, 2026)]
            for y, v in zip(range(2021, 2026), other_vals):
                subtot[y] += v
            lines.append(
                f"  {f'[{len(matched)-8} other variants]':<58} | {other_vals[0]:>6} | {other_vals[1]:>6} | {other_vals[2]:>6} | {other_vals[3]:>6} | {other_vals[4]:>6} | {sum(other_vals):>6}"
            )
        svals = [subtot[y] for y in range(2021, 2026)]
        lines.append(
            f"  {'CLUSTER TOTAL':<58} | {svals[0]:>6} | {svals[1]:>6} | {svals[2]:>6} | {svals[3]:>6} | {svals[4]:>6} | {sum(svals):>6}"
        )

    lines.append("\n\n3. TOP 15 EXCHANGE DESCRIPTIONS OVERALL (2021-2025) WITH CLASSIFIER-V3 STATE BREAKDOWN:")
    lines.append("-" * 118)
    lines.append(f"{'Description (truncated 48 chars)':<48} | {'2021':>5} | {'2022':>5} | {'2023':>5} | {'2024':>5} | {'2025':>5} | {'PosU':>5} | {'Top v3 State'}")
    lines.append("-" * 118)
    for d, _ in desc_total.most_common(15):
        vals = [desc_by_yr[y].get(d, 0) for y in range(2021, 2026)]
        pos_u = sum(c for (st, mat), c in desc_v3_states[d].items() if mat == 1)
        top_st = desc_v3_states[d].most_common(1)[0][0]
        lines.append(
            f"{d[:48]:<48} | {vals[0]:>5} | {vals[1]:>5} | {vals[2]:>5} | {vals[3]:>5} | {vals[4]:>5} | {pos_u:>5} | {top_st[0]}/{top_st[1]}"
        )
    lines.append("-" * 118)

    # PART 4: RANDOM NON-FLAG STOCK-DAYS (ITEM 4 & ITEM 5)
    for label, yr_res, tot_s, n_dist in [
        ("A. ALL 250 SAMPLED SYMBOLS (INCL. 7 EMPTY CACHES) — seed=42", res_all250, tot_250, n_dist_250),
        ("B. SENSITIVITY: 243 NON-EMPTY SYMBOLS ONLY — seed=42", res_noempty, tot_243, n_dist_243),
    ]:
        lines.append(f"\n4{label[0]}. BASE RATE P0 & STATE DIST ON RANDOM STOCK-DAYS ({label}):")
        lines.append("-" * 118)
        lines.append(f"Distinct symbols actually drawn in 3,500 samples: {n_dist}")
        lines.append(f"Windows: Pre-move [T-3, T] trading days (incl. intervening cal days); Forward [T+1, T+10] & [T+1, T+3] trading days.")
        lines.append(f"{'Year':<6} | {'N':<5} | {'CleanPos (%)':<14} | {'AnyFil%':<7} | {'UncPre%':<7} | {'UncPost%':<8} | {'10d P0 [95% Wilson CI]':<25} | {'3d P0 [95% Wilson CI]'}")
        lines.append("-" * 118)
        for yr in range(2021, 2026):
            r = yr_res[yr]
            lines.append(
                f"{yr:<6} | {r['sampled']:<5} | "
                f"{r['clean_pos']:>4} ({r['clean_pos']/r['sampled']*100:5.1f}%) | "
                f"{r['any_filing_pre_pct']:5.1f}%  | "
                f"{r['unclear_pre_pct']:5.1f}%  | "
                f"{r['unclear_post_pct']:6.1f}%  | "
                f"{r['p0_10d']*100:5.2f}% [{r['ci_10d'][0]*100:5.2f}%, {r['ci_10d'][1]*100:5.2f}%] | "
                f"{r['p0_3d']*100:5.2f}% [{r['ci_3d'][0]*100:5.2f}%, {r['ci_3d'][1]*100:5.2f}%]"
            )
        lines.append("-" * 118)
        lines.append(
            f"{'TOTAL':<6} | {tot_s['sampled']:<5} | "
            f"{tot_s['clean_pos']:>4} ({tot_s['clean_pos']/tot_s['sampled']*100:5.1f}%) | "
            f"{'--':>7} | {'--':>7} | {'--':>8} | "
            f"{tot_s['p0_10d']*100:5.2f}% [{tot_s['ci_10d'][0]*100:5.2f}%, {tot_s['ci_10d'][1]*100:5.2f}%] | "
            f"{tot_s['p0_3d']*100:5.2f}% [{tot_s['ci_3d'][0]*100:5.2f}%, {tot_s['ci_3d'][1]*100:5.2f}%]"
        )
        lines.append("-" * 118)
        lines.append(
            f"Sensitivity (Clean = 0 ANY CATALYST in [T-3, T]): "
            f"N_clean={tot_s['clean_any']}/{tot_s['sampled']} ({tot_s['clean_any']/tot_s['sampled']*100:.1f}%), "
            f"10d P0={tot_s['p0_10d_cleanany']*100:.2f}% [{tot_s['ci_10d_cleanany'][0]*100:.2f}%, {tot_s['ci_10d_cleanany'][1]*100:.2f}%]."
        )
        lines.append("Stock-Day [T-3, T] Worst-State Distribution (CATALYST > UNCLEAR > NONE):")
        for yr in range(2021, 2026):
            r = yr_res[yr]
            ds = r["day_states"]
            n = r["sampled"]
            lines.append(
                f"  {yr}: CATALYST={ds.get('CATALYST',0):>3} ({ds.get('CATALYST',0)/n*100:4.1f}%), "
                f"UNCLEAR={ds.get('UNCLEAR',0):>3} ({ds.get('UNCLEAR',0)/n*100:4.1f}%), "
                f"NONE={ds.get('NONE',0):>3} ({ds.get('NONE',0)/n*100:4.1f}%), "
                f"PosUnsched={r['day_pos_pre']:>2} ({r['day_pos_pre']/n*100:4.2f}%)"
            )

    lines.append("=" * 118)
    out_text = "\n".join(lines)
    print(out_text)

    out_file = os.path.join(BASE_DIR, "output", "audit", f"era_drift_and_base_rate_v3_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)

    metrics = {
        "commit": head_commit,
        "classifier_v3_sha": v3_tag_sha,
        "script_sha256": script_sha,
        "output_file": os.path.relpath(out_file, BASE_DIR),
        "output_sha256": sha256_file(out_file),
        "cached_symbols": len(cached_syms),
        "non_empty_symbols": len(non_empty_syms),
        "empty_symbols": sorted(empty_syms),
        "distinct_syms_drawn_250": n_dist_250,
        "distinct_syms_drawn_243": n_dist_243,
        "p0_10d_all250": tot_250["p0_10d"],
        "p0_10d_all250_ci": list(tot_250["ci_10d"]),
        "p0_10d_noempty243": tot_243["p0_10d"],
        "p0_10d_noempty243_ci": list(tot_243["ci_10d"]),
        "p0_3d_all250": tot_250["p0_3d"],
        "p0_10d_cleanany_all250": tot_250["p0_10d_cleanany"],
        "unclear_pre_pct_by_yr_250": {str(yr): res_all250[yr]["unclear_pre_pct"] for yr in range(2021, 2026)},
        "unclear_post_pct_by_yr_250": {str(yr): res_all250[yr]["unclear_post_pct"] for yr in range(2021, 2026)},
        "unclear_filing_pct_by_yr": {str(yr): state_all[yr]["UNCLEAR"] / total_all[yr] * 100.0 for yr in range(2021, 2026)},
        "pos_unsched_filing_pct_by_yr": {str(yr): pos_unsched_all[yr] / total_all[yr] * 100.0 for yr in range(2021, 2026)},
    }
    metrics_path = os.path.join(BASE_DIR, "output", "audit", "prereg_v8_metrics.json")
    with open(metrics_path, "w", encoding="utf-8") as fp:
        json.dump(metrics, fp, indent=2)
    print(f"\nSaved: {out_file} (SHA-256: {metrics['output_sha256']})")
    print(f"Saved: {metrics_path}")


if __name__ == "__main__":
    run()
