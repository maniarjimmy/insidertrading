"""
Item 5 Power Re-Estimation:
  - Measured pair retention across ALL 5 years (2021-2025) from committed Stage 1a CSV
    + raw announcement cache (ANY-CATALYST clean pairs in [T-3, T] under draft classifier-v4).
  - Re-estimate P0 for the FINAL ERA-STABLE primary outcome:
      Acquisition (Third-Party) + Order Win (excl. 3 new 2024-25 descs)
      + Production Commencement + Regulatory Approval
    using ANY-CATALYST clean definition, equity-only 2021-2025 Stage 1a universe,
    draft classifier-v4, seeded (seed=42, 5,000 random stock-days, >=1,000/yr).
  - Monte Carlo power with ACTUAL Stage 1a symbol clustering (mean 8.54 flags/sym, max 38)
    at 1.15x / 1.20x / 1.25x and MDE(80%), alpha=0.025 (Holm step 1, one-sided).
"""
import csv
import hashlib
import json
import os
import random
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from audit_v4_p0_and_mde import load_trading_days, mc_power_symbol_clustered, solve_mde_sym, wilson_ci
from filings import classify_catalyst_v4, parse_filing_datetime

NEW_ORDER_DESCS = {
    "awarding of order(s)/contract(s)",
    "bagging orders/contract",
    "bagging/receiving of orders/contracts",
}
ERA_STABLE_CATS = {
    "Acquisition (Third-Party)",
    "Order Win",
    "Production Commencement",
    "Regulatory Approval",
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def is_era_stable_primary(st: str, mat: int, cat: str, desc_lc: str) -> bool:
    if mat != 1 or st != "CATALYST":
        return False
    if cat == "Order Win" and desc_lc in NEW_ORDER_DESCS:
        return False
    return cat in ERA_STABLE_CATS


def main():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    csv_path = os.path.join(BASE_DIR, "output", "backtest_stage1a_flags_controls.csv")
    cache_dir = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
    uni_path = os.path.join(BASE_DIR, "output", "audit", "universe_2021_2025_stage1a.json")
    uni_syms = set(json.load(open(uni_path)))

    with open(csv_path, "r", encoding="utf-8") as fp:
        pairs = list(csv.DictReader(fp))

    # Build ISIN -> alias mapping for rename coverage check
    hist_path = os.path.join(BASE_DIR, "output", "audit", "isin_symbol_history_2021_2025.json")
    renamed = json.load(open(hist_path)) if os.path.exists(hist_path) else {}
    sym_aliases = defaultdict(set)
    for isin, rows in renamed.items():
        slist = [s for _, s in rows]
        for s in slist:
            sym_aliases[s].update(slist)

    # Load and classify announcements for all universe symbols (NO outcome peeking on flags!)
    # Only record per-(sym, date): (has_any_catalyst, has_era_stable_primary) + per-year filing count (coverage).
    day_any_cat = defaultdict(bool)
    day_era_prim = defaultdict(bool)
    yr_cov = defaultdict(set)  # sym -> set of years with >=1 filing

    for sym in sorted(uni_syms):
        cp = os.path.join(cache_dir, f"{sym}.json")
        if not os.path.exists(cp):
            continue
        items = json.load(open(cp, "r", encoding="utf-8"))
        if not items:
            continue
        for it in items:
            dt = parse_filing_datetime(it.get("date_str") or "")
            if not dt or dt.year < 2021 or dt.year > 2025:
                continue
            d = dt.date()
            yr_cov[sym].add(dt.year)
            desc = (it.get("desc") or "").strip()
            st, mat, cat = classify_catalyst_v4(desc, it.get("attchmntText", ""))
            if st == "CATALYST":
                day_any_cat[(sym, d)] = True
                if is_era_stable_primary(st, mat, cat, desc.lower()):
                    day_era_prim[(sym, d)] = True

    def has_cov(sym: str, yr: int) -> bool:
        if yr in yr_cov.get(sym, set()):
            return True
        for al in sym_aliases.get(sym, ()):
            if yr in yr_cov.get(al, set()):
                return True
        return False

    # Trading calendar 2020-2026
    all_td = []
    td_by_yr = {}
    for yr in range(2020, 2027):
        ds = load_trading_days(yr)
        td_by_yr[yr] = ds
        all_td.extend(ds)
    all_td.sort()
    td_idx = {d: i for i, d in enumerate(all_td)}

    def is_clean_any_cat(sym: str, sd: date) -> bool:
        ix = td_idx.get(sd)
        if ix is None:
            return True
        dc = all_td[max(0, ix - 3)]
        while dc <= sd:
            if day_any_cat.get((sym, dc), False):
                return False
            dc += timedelta(days=1)
        return True

    # 1. Measured pair retention across ALL 5 years (ANY-CATALYST clean pairs + symmetric coverage)
    #    ZERO forward outcomes inspected for flags or controls!
    clean_pairs_total = 0
    clean_sym_counts = Counter()
    ret_rows = []
    for yr in range(2021, 2026):
        ps = [p for p in pairs if int(p["year"]) == yr]
        cov_ok = [p for p in ps if has_cov(p["flag_symbol"], yr) and has_cov(p["ctrl_symbol"], yr)]
        clean_ok = [
            p for p in cov_ok
            if is_clean_any_cat(p["flag_symbol"], date.fromisoformat(p["scan_date"]))
            and is_clean_any_cat(p["ctrl_symbol"], date.fromisoformat(p["scan_date"]))
        ]
        clean_pairs_total += len(clean_ok)
        for p in clean_ok:
            clean_sym_counts[p["flag_symbol"]] += 1
        ret_rows.append((yr, len(ps), len(cov_ok), len(clean_ok), len(clean_ok) / len(ps) * 100.0 if ps else 0.0))

    # 2. P0 for FINAL era-stable primary outcome on random equity-only stock-days (NO flag outcomes!)
    rng = random.Random(42)
    covered_pool = sorted(s for s in uni_syms if yr_cov.get(s))
    p0_rows = []
    tot_c = tot_k = 0
    for yr in range(2021, 2026):
        yr_pool = [s for s in covered_pool if yr in yr_cov[s]]
        cands = [d for d in td_by_yr[yr] if date(yr, 1, 15) <= d <= date(yr, 12, 15)]
        clean = hit = 0
        for _ in range(1000):
            sym = rng.choice(yr_pool)
            td = rng.choice(cands)
            if not is_clean_any_cat(sym, td):
                continue
            clean += 1
            ix = td_idx[td]
            post_e = all_td[min(len(all_td) - 1, ix + 10)]
            dc = td + timedelta(days=1)
            while dc <= post_e:
                if day_era_prim.get((sym, dc), False):
                    hit += 1
                    break
                dc += timedelta(days=1)
        tot_c += clean
        tot_k += hit
        lo, hi = wilson_ci(hit, clean)
        p0_rows.append((yr, 1000, clean, hit, hit / clean if clean else 0.0, lo, hi))
    p0_pool = tot_k / tot_c if tot_c else 0.0
    plo, phi = wilson_ci(tot_k, tot_c)

    # 3. Monte Carlo power with actual clean-pair symbol clustering
    sym_cnt_list = list(clean_sym_counts.values())
    all_sym_cnt_list = list(Counter(p["flag_symbol"] for p in pairs).values())

    lines = []
    lines.append("=" * 130)
    lines.append(f"ITEM 5: POWER RE-ESTIMATION FOR FINAL ERA-STABLE PRIMARY OUTCOME (ZERO FLAG OUTCOMES) | COMMIT: {head_commit}")
    lines.append("=" * 130)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {sha256_file(script_path)}")
    lines.append(f"Seed:           42 | filings.py SHA-256: {sha256_file(os.path.join(BASE_DIR, 'filings.py'))} (draft v4, unfrozen)")
    lines.append(f"Stage 1a CSV:   output/backtest_stage1a_flags_controls.csv ({len(pairs)} pairs)\n")

    lines.append("1. MEASURED ANY-CATALYST CLEAN-PAIR RETENTION ACROSS ALL 5 YEARS (WITH SYMMETRIC COVERAGE RULE):")
    lines.append("-" * 130)
    lines.append(f"  {'Year':<6} | {'Stage1a':>7} | {'CovOK':>7} | {'DroppedCov':>10} | {'CleanANY':>8} | {'Retention%'}")
    for yr, n1, nc, ncl, pct in ret_rows:
        lines.append(f"  {yr:<6} | {n1:>7} | {nc:>7} | {n1-nc:>10} | {ncl:>8} | {pct:5.1f}%")
    tot_cov = sum(r[2] for r in ret_rows)
    lines.append(f"  {'TOTAL':<6} | {len(pairs):>7} | {tot_cov:>7} | {len(pairs)-tot_cov:>10} | {clean_pairs_total:>8} | {clean_pairs_total/len(pairs)*100:5.1f}%\n")

    lines.append("2. P0 — FINAL ERA-STABLE PRIMARY OUTCOME (ANY-CATALYST CLEAN, EQUITY-ONLY UNIVERSE, DRAFT V4, SEED=42):")
    lines.append("-" * 130)
    lines.append(f"  {'Year':<6} | {'Sampled':>7} | {'CleanANY':>8} | {'P0 [95% Wilson CI]'}")
    for yr, ns, nc, hk, rt, lo, hi in p0_rows:
        lines.append(f"  {yr:<6} | {ns:>7} | {nc:>8} | {rt*100:5.2f}% [{lo*100:5.2f}%, {hi*100:5.2f}%] (k={hk})")
    lines.append(f"  {'TOTAL':<6} | {5000:>7} | {tot_c:>8} | {p0_pool*100:5.2f}% [{plo*100:5.2f}%, {phi*100:5.2f}%] (k={tot_k})\n")

    lines.append("3. MONTE CARLO POWER & MDE (ALPHA=0.025 ONE-SIDED, HOLM STEP 1, 2,000 TRIALS):")
    lines.append("-" * 130)
    lines.append(f"  Actual clean pairs N={clean_pairs_total} | unique flag syms={len(sym_cnt_list)} | mean flags/sym={statistics.mean(sym_cnt_list):.2f} | max={max(sym_cnt_list)}")
    lines.append(f"  (Stage 1a pre-clean clustering: mean={statistics.mean(all_sym_cnt_list):.2f}, max={max(all_sym_cnt_list)})")
    for sd in (0.00, 0.30, 0.60):
        pw15, _ = mc_power_symbol_clustered(clean_pairs_total, p0_pool, 1.15, sym_cnt_list, sd, 0.025, 2000)
        pw20, _ = mc_power_symbol_clustered(clean_pairs_total, p0_pool, 1.20, sym_cnt_list, sd, 0.025, 2000)
        pw25, _ = mc_power_symbol_clustered(clean_pairs_total, p0_pool, 1.25, sym_cnt_list, sd, 0.025, 2000)
        mde = solve_mde_sym(clean_pairs_total, p0_pool, sym_cnt_list, sd, 0.025, 0.80)
        lines.append(
            f"  N={clean_pairs_total} | P0={p0_pool*100:.2f}% | SymSD={sd:.2f} | Pw@1.15x={pw15*100:5.1f}% | Pw@1.20x={pw20*100:5.1f}% | Pw@1.25x={pw25*100:5.1f}% | MDE(80%)={mde:.2f}x"
        )
    lines.append("=" * 130)

    out_text = "\n".join(lines)
    print(out_text)
    out_file = os.path.join(BASE_DIR, "output", "audit", f"item5_power_erastable_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    main()
