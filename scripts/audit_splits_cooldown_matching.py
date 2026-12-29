"""
Directives 3, 4, 6 Audit:
  - Directive 3: Split/bonus adjustment BEFORE SMA20(V), Vol60, ADTV20, returns
    (re-run 2022 and 2024 dry counts raw vs adjusted; report exact flag delta).
  - Directive 4: 10-trading-day cooldown vs 5-trading-day cooldown on 2022 and 2024.
  - Directive 6: Unmatched-flag characteristics (ADTV, Vol60, return, vol_ratio) vs matched
    by year; state inference applies to matched flags. Preliminary prior-12-month
    unscheduled-filing balance SMD check on the 250-symbol cached subset.
"""
import hashlib
import json
import os
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from filings import classify_catalyst_v4, parse_filing_datetime
from run_historical_backtest import (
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


def fmt_stats(vals):
    if not vals:
        return "n=0"
    return f"mean={statistics.mean(vals):.4f}, med={statistics.median(vals):.4f}"


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)
    n500 = load_nifty500_symbols()

    lines = []
    lines.append("=" * 122)
    lines.append(f"SPLIT ADJUSTMENT, 10-DAY COOLDOWN & MATCHING DIAGNOSTICS (2022 & 2024) | BASE COMMIT: {head_commit}")
    lines.append("=" * 122)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {script_sha}")
    lines.append("Policy (Directive 3): Backwards-adjust prices AND volumes for splits/bonuses BEFORE computing")
    lines.append("                      SMA20(V), Vol60, ADTV20, and returns (plus ex-date +/-2d exclusion for SPLIT/BONUS/RIGHTS).")
    lines.append("                      Why adjust instead of excluding 60 trading days? Preserves post-split sample size")
    lines.append("                      without discarding ~60 trading days (~24% of a year) per split event.\n")

    primary_results = {}
    for yr in (2022, 2024):
        ds, raw_data, rej = load_year_bhavcopy(yr, exclude_partial=True)
        acts = load_or_fetch_yearly_corporate_actions(yr)

        r_raw_c5 = run_stage1a_on_dataset(ds, raw_data, acts, n500, apply_splits=False, cooldown_days=5)
        r_adj_c5 = run_stage1a_on_dataset(ds, raw_data, acts, n500, apply_splits=True, cooldown_days=5)
        r_adj_c10 = run_stage1a_on_dataset(ds, raw_data, acts, n500, apply_splits=True, cooldown_days=10)
        primary_results[yr] = r_adj_c10

        raw_keys_c5 = {(f["date"], f["symbol"]) for f in r_raw_c5["raw_flags"]}
        adj_keys_c5 = {(f["date"], f["symbol"]) for f in r_adj_c5["raw_flags"]}
        added = adj_keys_c5 - raw_keys_c5
        removed = raw_keys_c5 - adj_keys_c5

        lines.append(f"YEAR {yr} ({len(ds)} regular sessions, {len(rej)} rejected duplicate files, {r_adj_c10['applied_splits']} split/bonus adjustments applied):")
        lines.append("-" * 122)
        lines.append(f"  Variant                     | Raw Flags | Matched | Unmatched | Match% | FlagSyms | UnivSyms | SMD_ADTV | SMD_Vol | SMD_lnP")
        lines.append("  " + "-" * 116)
        for lbl, r in [
            ("Raw  (no split adj), cd=5d", r_raw_c5),
            ("Adj  (split+bonus),  cd=5d", r_adj_c5),
            ("Adj  (split+bonus),  cd=10d*", r_adj_c10),
        ]:
            rf = len(r["raw_flags"])
            mp = len(r["matched_pairs"])
            um = len(r["unmatched_flags"])
            pct = mp / rf * 100.0 if rf else 0.0
            lines.append(
                f"  {lbl:<27} | {rf:>9} | {mp:>7} | {um:>9} | {pct:>5.1f}% | {len(r['flagged_syms']):>8} | {len(r['universe_syms']):>8} | "
                f"{r['smds']['adtv_20d']:>+8.4f} | {r['smds']['vol_60d']:>+7.4f} | {r['smds']['log_close']:>+7.4f}"
            )
        lines.append(f"  Split-adj delta (cd=5d):  {len(r_raw_c5['raw_flags'])} -> {len(r_adj_c5['raw_flags'])} ({len(r_adj_c5['raw_flags'])-len(r_raw_c5['raw_flags']):+d} flags; +{len(added)} added, -{len(removed)} removed.")
        lines.append(f"  Cooldown delta (adj):     5d {len(r_adj_c5['raw_flags'])} flags/{len(r_adj_c5['matched_pairs'])} pairs -> 10d {len(r_adj_c10['raw_flags'])} flags/{len(r_adj_c10['matched_pairs'])} pairs ({len(r_adj_c10['matched_pairs'])-len(r_adj_c5['matched_pairs']):+d} pairs).")

        # Directive 6: Unmatched vs Matched flag characteristics
        mf = r_adj_c10["matched_pairs"]
        uf = r_adj_c10["unmatched_flags"]
        lines.append(f"\n  Unmatched vs Matched Flag Characteristics ({yr}, Adj + cd=10d):")
        lines.append(f"    Matched   (n={len(mf):>4}): ADTV_Cr {fmt_stats([p['flag_adtv_20d']/1e7 for p in mf])}")
        lines.append(f"                        Vol60   {fmt_stats([p['flag_vol_60d'] for p in mf])}")
        lines.append(f"                        Ret%    {fmt_stats([p['flag_pct_chg'] for p in mf])}")
        lines.append(f"                        VolRat  {fmt_stats([p['flag_vol_ratio'] for p in mf])}")
        lines.append(f"    Unmatched (n={len(uf):>4}): ADTV_Cr {fmt_stats([f['adtv_20d']/1e7 for f in uf])}")
        lines.append(f"                        Vol60   {fmt_stats([f['vol_60d'] for f in uf])}")
        lines.append(f"                        Ret%    {fmt_stats([f['pct_chg'] for f in uf])}")
        lines.append(f"                        VolRat  {fmt_stats([f['vol_ratio'] for f in uf])}")
        lines.append("    NOTE: Statistical inference applies STRICTLY to MATCHED flags (unmatched high-ADTV/high-vol outliers excluded).\n")

    # Save 2022+2024 cluster & universe counts JSON for audit_v4_p0_and_mde.py
    u22 = primary_results[2022]["universe_syms"]
    u24 = primary_results[2024]["universe_syms"]
    summary_json = {
        "commit": head_commit,
        "2022": {
            "raw_flags": len(primary_results[2022]["raw_flags"]),
            "matched_pairs": len(primary_results[2022]["matched_pairs"]),
            "unmatched_flags": len(primary_results[2022]["unmatched_flags"]),
            "flagged_syms": len(primary_results[2022]["flagged_syms"]),
            "universe_syms": len(u22),
            "flags_per_date": list(Counter(p["scan_date"] for p in primary_results[2022]["matched_pairs"]).values()),
            "flags_per_symbol": list(Counter(p["flag_symbol"] for p in primary_results[2022]["matched_pairs"]).values()),
        },
        "2024": {
            "raw_flags": len(primary_results[2024]["raw_flags"]),
            "matched_pairs": len(primary_results[2024]["matched_pairs"]),
            "unmatched_flags": len(primary_results[2024]["unmatched_flags"]),
            "flagged_syms": len(primary_results[2024]["flagged_syms"]),
            "universe_syms": len(u24),
            "flags_per_date": list(Counter(p["scan_date"] for p in primary_results[2024]["matched_pairs"]).values()),
            "flags_per_symbol": list(Counter(p["flag_symbol"] for p in primary_results[2024]["matched_pairs"]).values()),
        },
        "union_2022_2024_universe_syms": len(u22 | u24),
    }

    # Directive 6: Preliminary prior-12-month unscheduled-filing balance SMD check on cached 250-symbol subset
    lines.append("PRELIMINARY STAGE 1b BALANCE CHECK — PRIOR-12-MONTH v4 POS-UNSCHED FILING COUNT (2022 & 2024, 250-SYMBOL SUBSET):")
    lines.append("-" * 122)
    cache_dir = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
    pos_dates_by_sym = defaultdict(list)
    cached_syms = set()
    for fn in os.listdir(cache_dir):
        if not fn.endswith(".json"):
            continue
        sym = fn[:-5]
        items = json.load(open(os.path.join(cache_dir, fn), "r", encoding="utf-8"))
        if not items:
            continue
        cached_syms.add(sym)
        for it in items:
            dt = parse_filing_datetime(it.get("date_str") or "")
            if not dt or dt.year < 2021 or dt.year > 2025:
                continue
            _, mat, _ = classify_catalyst_v4(it.get("desc", ""), it.get("attchmntText", ""))
            if mat == 1:
                pos_dates_by_sym[sym].append(dt.date())

    for yr in (2022, 2024):
        f_cnts = []
        c_cnts = []
        for p in primary_results[yr]["matched_pairs"]:
            fs, cs = p["flag_symbol"], p["ctrl_symbol"]
            if fs in cached_syms and cs in cached_syms:
                sd = date.fromisoformat(p["scan_date"])
                lo = sd - timedelta(days=365)
                hi = sd - timedelta(days=1)
                f_cnts.append(float(sum(1 for d in pos_dates_by_sym[fs] if lo <= d <= hi)))
                c_cnts.append(float(sum(1 for d in pos_dates_by_sym[cs] if lo <= d <= hi)))
        smd_p12 = compute_smd(f_cnts, c_cnts) if len(f_cnts) >= 2 else 0.0
        lines.append(
            f"  {yr} (pairs with BOTH in 244 non-empty cached syms: n={len(f_cnts)}): "
            f"Flag mean={statistics.mean(f_cnts) if f_cnts else 0:.3f}, Ctrl mean={statistics.mean(c_cnts) if c_cnts else 0:.3f}, "
            f"SMD={smd_p12:+.4f} ({'PASS' if abs(smd_p12) < 0.10 else 'FAIL'})"
        )
    lines.append("  NOTE: Preliminary subset check only. Full-universe prior-12m SMD gate (<0.10) runs in Stage 1b after v4 freeze.")
    lines.append("=" * 122)

    out_text = "\n".join(lines)
    print(out_text)

    out_file = os.path.join(BASE_DIR, "output", "audit", f"splits_cooldown_matching_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    sj_path = os.path.join(BASE_DIR, "output", "audit", "stage1a_dry_2022_2024_summary.json")
    with open(sj_path, "w", encoding="utf-8") as fp:
        json.dump(summary_json, fp, indent=2)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")
    print(f"Saved: {sj_path}")


if __name__ == "__main__":
    run()
