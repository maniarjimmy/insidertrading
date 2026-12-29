"""
prereg-v10 Pre-Run Audit Script (Items 1, 2, 3, 4a):
  1. Equity-only ISIN filter (INE*, isin[7:9]=='01', EQ): excluded symbols & counts by year (2021-2025),
     plus 2022 rehearsal before vs after equity-only filter.
  2. Systematic ex-date validation (2021-2025 continuous equity series):
     - All symbol-days with |adj close-to-close return| > 25%: CA-explained vs unexplained counts.
     - Top 40 largest unexplained jumps with prices and vol jump.
     - Data-implied split ratios (prev_close / close ~ 2,3,4,5,10 with vol jump >= 1.5x).
     - Unexplained |adj ret| > 35% -> 60-session exclusion counts by year.
     - PREV_CLOSE heuristic behavior across all SPLIT/BONUS events (already-adjusted vs raw).
  3. Volume baseline comparison on 2022 rehearsal: exclude_today_baseline=True (main:scanner.py) vs False.
  4. Item 4a clean-pair retention table (ANY material filing vs pos-unscheduled-only in [T-3, T]) on 2022 & 2024.
"""
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from filings import classify_catalyst_v4, parse_filing_datetime
from run_historical_backtest import (
    apply_split_bonus_adjustment,
    is_equity_isin,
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


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    n500 = load_nifty500_symbols()

    all_dates = []
    all_raw = {}
    all_actions = []
    for yr in range(2021, 2026):
        ds, data, rej = load_year_bhavcopy(yr, exclude_partial=True)
        all_dates.extend(ds)
        all_raw.update(data)
        all_actions.extend(load_or_fetch_yearly_corporate_actions(yr))
    all_dates.sort()

    lines = []
    lines.append("=" * 130)
    lines.append(f"PREREG-V10 PREP AUDIT: ISIN EQUITY FILTER, EX-DATE VALIDATION (2021-2025), SMA20 BASELINE & CLEAN RETENTION | COMMIT: {head_commit}")
    lines.append("=" * 130)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {sha256_file(script_path)}\n")

    # ITEM 1: Excluded non-equity symbols by year
    excl_by_yr = defaultdict(set)
    excl_reason = defaultdict(dict)
    eq_raw = {}
    for d in all_dates:
        eq_day = {}
        for sym, m in all_raw[d].items():
            isin = (m.get("isin") or "").strip().upper()
            if is_equity_isin(isin):
                eq_day[sym] = m
            else:
                excl_by_yr[d.year].add(sym)
                if not isin:
                    rsn = "NO_ISIN"
                elif isin.startswith("INF"):
                    rsn = "INF_ETF_MF"
                elif isin.startswith("IN9"):
                    rsn = "IN9_DVR_PP"
                elif isin.startswith("INE") and len(isin) == 12:
                    rsn = f"INE_TYPE_{isin[7:9]}"
                else:
                    rsn = f"OTHER_{isin[:3]}"
                excl_reason[d.year][sym] = rsn
        eq_raw[d] = eq_day

    lines.append("1. ITEM 1 — NON-EQUITY SYMBOLS EXCLUDED (EQ SERIES, KEPT INE* WITH TYPE '01' ONLY):")
    lines.append("-" * 130)
    for yr in range(2021, 2026):
        syms = sorted(excl_by_yr[yr])
        rc = Counter(excl_reason[yr].values())
        lines.append(f"  [{yr}] excluded={len(syms)} | breakdown={dict(sorted(rc.items()))}")
        lines.append(f"    sample (first 30): {syms[:30]}")
    all_excl = sorted(set().union(*excl_by_yr.values()))
    lines.append(f"  TOTAL unique excluded across 2021-2025: {len(all_excl)}\n")

    # ITEM 2: Systematic ex-date validation on continuous 2021-2025 equity series
    adj_data, applied_sb = apply_split_bonus_adjustment(all_dates, eq_raw, all_actions)

    # Check PREV_CLOSE heuristic behavior on all SPLIT/BONUS events
    sb_pc_already_adj = sb_pc_raw_fixed = sb_no_candle = 0
    for a in all_actions:
        if a.get("action_type") not in ("SPLIT", "BONUS") or float(a.get("ratio", 1.0)) <= 1.0:
            continue
        sym = a["symbol"]
        ex_d = date.fromisoformat(a["ex_date"])
        r_ev = float(a["ratio"])
        first_d = next((d for d in all_dates if d >= ex_d and sym in eq_raw[d]), None)
        if not first_d:
            sb_no_candle += 1
            continue
        m = eq_raw[first_d][sym]
        raw_pr = m["prev_close"] / m["close"] if m["close"] > 0 else 1.0
        if abs(raw_pr / r_ev - 1.0) < abs(raw_pr - 1.0):
            sb_pc_raw_fixed += 1
        else:
            sb_pc_already_adj += 1

    # CA near dates (+/- 5 trading days)
    date_idx = {d: i for i, d in enumerate(all_dates)}
    ca_near = set()
    for a in all_actions:
        if a.get("action_type") not in ("SPLIT", "BONUS", "RIGHTS"):
            continue
        ex_d = date.fromisoformat(a["ex_date"])
        ix = date_idx.get(ex_d)
        if ix is None:
            ix = next((i for i, dd in enumerate(all_dates) if dd >= ex_d), None)
        if ix is not None:
            for off in range(-5, 6):
                if 0 <= ix + off < len(all_dates):
                    ca_near.add((a["symbol"], all_dates[ix + off]))

    prev_c_map = {}
    prev_v_map = {}
    explained_25 = 0
    unexplained_25 = []
    implied_splits = []
    unexpl_35_by_yr = Counter()
    excl_60_syms_by_yr = defaultdict(set)

    for d in all_dates:
        for sym, m in adj_data[d].items():
            pc = prev_c_map.get(sym)
            pv = prev_v_map.get(sym)
            c = m["close"]
            v = m["vol"]
            if pc is not None and pc > 0 and c > 0:
                adj_r = (c - pc) / pc * 100.0
                if abs(adj_r) > 25.0:
                    vr = (v / pv) if (pv and pv > 0) else 0.0
                    ratio_pc = pc / c
                    if (sym, d) in ca_near:
                        explained_25 += 1
                    else:
                        row = (abs(adj_r), d.isoformat(), sym, m.get("isin", ""), pc, c, adj_r, vr, ratio_pc)
                        unexplained_25.append(row)
                        if abs(adj_r) > 35.0:
                            unexpl_35_by_yr[d.year] += 1
                            excl_60_syms_by_yr[d.year].add(sym)
                        # Data-implied split ratio check: pc/c within +/-8% of 2,3,4,5,10 and vol jump >= 1.5x
                        for cand in (2.0, 3.0, 4.0, 5.0, 10.0):
                            if abs(ratio_pc / cand - 1.0) <= 0.08 and vr >= 1.5:
                                implied_splits.append((d.isoformat(), sym, round(ratio_pc, 2), cand, round(pc, 2), round(c, 2), round(vr, 2)))
                                break
            prev_c_map[sym] = c
            prev_v_map[sym] = v

    unexplained_25.sort(reverse=True)
    lines.append("2. ITEM 2 — SYSTEMATIC EX-DATE VALIDATION (2021-2025 CONTINUOUS ADJUSTED EQUITY SERIES):")
    lines.append("-" * 130)
    lines.append(f"  Applied SPLIT/BONUS adjustments: {applied_sb}")
    lines.append(f"  PREV_CLOSE heuristic across all CA SPLIT/BONUS events: raw_unadjusted_fixed={sb_pc_raw_fixed}, already_adjusted_left_alone={sb_pc_already_adj}, no_candle={sb_no_candle}")
    lines.append(f"  Symbol-days with |adj close-to-close return| > 25%: total={explained_25 + len(unexplained_25)} | CA-explained={explained_25} | unexplained={len(unexplained_25)}")
    lines.append(f"  Unexplained |adj ret| > 35% events by year (exclude next 60 sessions): {dict(sorted(unexpl_35_by_yr.items()))} (unique syms: { {y: len(s) for y, s in sorted(excl_60_syms_by_yr.items())} })")
    lines.append(f"  Data-implied split candidates (ratio ~ 2/3/4/5/10 +/-8% AND vol jump >=1.5x, no CA): {len(implied_splits)}")
    for is_row in implied_splits[:20]:
        lines.append(f"    IMPLIED: {is_row[0]} {is_row[1]:<12} pc/c={is_row[2]} (~{is_row[3]:.0f}x) pc={is_row[4]} c={is_row[5]} vr={is_row[6]}x")
    lines.append("\n  TOP 40 LARGEST UNEXPLAINED |ADJ RETURN| > 25% EVENTS:")
    lines.append(f"  {'#':>3} | {'Date':<10} | {'Symbol':<12} | {'ISIN':<12} | {'PrevCls':>9} | {'Close':>9} | {'AdjRet%':>8} | {'VolJump':>7}")
    lines.append("  " + "-" * 92)
    for idx, (_, ds_i, sym, isin, pc, c, rpct, vr, _) in enumerate(unexplained_25[:40], 1):
        lines.append(f"  {idx:>3} | {ds_i:<10} | {sym:<12} | {isin:<12} | {pc:>9.2f} | {c:>9.2f} | {rpct:>+7.2f}% | {vr:>6.2f}x")
    lines.append("")

    # ITEM 1 & 3: 2022 Rehearsal ablations
    ds22, raw22, _ = load_year_bhavcopy(2022, exclude_partial=True)
    acts22 = load_or_fetch_yearly_corporate_actions(2022)
    r22_old = run_stage1a_on_dataset(ds22, raw22, acts22, n500, apply_splits=True, cooldown_days=10, exclude_today_baseline=False, require_equity_isin=False, unexplained_jump_pct=0.0)
    r22_eq_incl = run_stage1a_on_dataset(ds22, raw22, acts22, n500, apply_splits=True, cooldown_days=10, exclude_today_baseline=False, require_equity_isin=True, unexplained_jump_pct=35.0)
    r22_eq_excl = run_stage1a_on_dataset(ds22, raw22, acts22, n500, apply_splits=True, cooldown_days=10, exclude_today_baseline=True, require_equity_isin=True, unexplained_jump_pct=35.0)
    r22_noeq_excl = run_stage1a_on_dataset(ds22, raw22, acts22, n500, apply_splits=True, cooldown_days=10, exclude_today_baseline=True, require_equity_isin=False, unexplained_jump_pct=35.0)

    lines.append("3. ITEMS 1 & 3 — 2022 REHEARSAL: EQUITY-ONLY ISIN & SMA20(V) BASELINE COMPARISON (cd=10d):")
    lines.append("-" * 130)
    for lbl, r in [
        ("No ISIN filter, incl T (prereg-v9.1 baseline)", r22_old),
        ("No ISIN filter, excl T (live scanner) + >35% 60d", r22_noeq_excl),
        ("EQ-only ISIN,   incl T                + >35% 60d", r22_eq_incl),
        ("EQ-only ISIN,   excl T (prereg-v10)   + >35% 60d", r22_eq_excl),
    ]:
        lines.append(f"  {lbl:<50} | flags={len(r['raw_flags']):>4} | matched={len(r['matched_pairs']):>4} ({len(r['matched_pairs'])/len(r['raw_flags'])*100:5.1f}%) | SMDs={r['smds']}")
    lines.append("")

    # ITEM 4a: Clean-pair retention table (ANY material filing vs pos-unscheduled-only) on 2022 & 2024
    cache_dir = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
    uni_syms = set(json.load(open(os.path.join(BASE_DIR, "output", "audit", "universe_2022_2024_union.json"))))
    filings_by_sym_date = defaultdict(list)
    for sym in sorted(uni_syms):
        cp = os.path.join(cache_dir, f"{sym}.json")
        if not os.path.exists(cp):
            continue
        items = json.load(open(cp, "r", encoding="utf-8"))
        for it in items:
            dt = parse_filing_datetime(it.get("date_str") or "")
            if not dt or dt.year < 2021 or dt.year > 2025:
                continue
            st, mat, cat = classify_catalyst_v4(it.get("desc", ""), it.get("attchmntText", ""))
            filings_by_sym_date[(sym, dt.date())].append((st, mat, cat))

    td_idx = {d: i for i, d in enumerate(all_dates)}

    def pair_clean(sym, sd, mode):
        ix = td_idx.get(sd)
        if ix is None:
            return True
        dc = all_dates[max(0, ix - 3)]
        while dc <= sd:
            for st, mat, cat in filings_by_sym_date.get((sym, dc), []):
                if mode == "pos_unsched" and mat == 1:
                    return False
                if mode == "any_catalyst" and st == "CATALYST":
                    return False
            dc += timedelta(days=1)
        return True

    lines.append("4. ITEM 4a — CLEAN-PAIR RETENTION TABLE: ANY MATERIAL ('CATALYST') VS POS-UNSCHEDULED-ONLY ([T-3, T], v4):")
    lines.append("-" * 130)
    lines.append(f"  {'Year':<6} | {'Matched':>7} | {'Clean (pos-unsched)':>22} | {'Clean (ANY CATALYST)':>22} | {'Flag-only clean (ANY)':>21}")
    for yr in (2022, 2024):
        ds, raw, _ = load_year_bhavcopy(yr, exclude_partial=True)
        acts = load_or_fetch_yearly_corporate_actions(yr)
        res = run_stage1a_on_dataset(ds, raw, acts, n500, apply_splits=True, cooldown_days=10, exclude_today_baseline=True, require_equity_isin=True, unexplained_jump_pct=35.0)
        ps = res["matched_pairs"]
        c_pos = sum(1 for p in ps if pair_clean(p["flag_symbol"], date.fromisoformat(p["scan_date"]), "pos_unsched") and pair_clean(p["ctrl_symbol"], date.fromisoformat(p["scan_date"]), "pos_unsched"))
        c_any = sum(1 for p in ps if pair_clean(p["flag_symbol"], date.fromisoformat(p["scan_date"]), "any_catalyst") and pair_clean(p["ctrl_symbol"], date.fromisoformat(p["scan_date"]), "any_catalyst"))
        f_any = sum(1 for p in ps if pair_clean(p["flag_symbol"], date.fromisoformat(p["scan_date"]), "any_catalyst"))
        lines.append(f"  {yr:<6} | {len(ps):>7} | {c_pos:>6} ({c_pos/len(ps)*100:5.1f}%)       | {c_any:>6} ({c_any/len(ps)*100:5.1f}%)       | {f_any:>6} ({f_any/len(ps)*100:5.1f}%)")
    lines.append("=" * 130)

    out_text = "\n".join(lines)
    print(out_text)
    out_file = os.path.join(BASE_DIR, "output", "audit", f"prereg_v10_prep_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    run()
