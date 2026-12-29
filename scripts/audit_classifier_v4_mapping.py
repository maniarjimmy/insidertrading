"""
Audit classifier-v4 (DRAFT, unfrozen) across the 115,505 cached 2021-2025 filings
(plus re-fetched J%26KBANK if present):
  - Directive 1c: Mapping table for all NSE desc values covering >= 95% of filings
    (desc, count by year 2021-2025, v4 class, sign: positive / negative / scheduled / routine / unclear)
  - Directive 1d: Primary outcome composition (is_material=1) by category and year
  - Directive 2e: UNCLEAR share by year under v4 vs v3
  - Zero outcome peeking, zero flag-vs-control comparisons.
"""
import hashlib
import json
import math
import os
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from filings import classify_catalyst_v3, classify_catalyst_v4, parse_filing_datetime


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
    d = 1.0 + z**2 / n
    c = (p + z**2 / (2 * n)) / d
    s = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / d
    return max(0.0, c - s), min(1.0, c + s)


def sign_label(st: str, mat: int, cat: str) -> str:
    if mat == 1:
        return "positive"
    if st == "NONE":
        return "routine"
    if st == "UNCLEAR":
        return "unclear"
    if cat in ("Board Meeting", "Financial Results", "Dividend", "Monthly Business Update"):
        return "scheduled"
    if cat in ("Regulatory Action", "Litigation/Dispute", "Credit Rating (Downgrade)", "Disinvestment"):
        return "negative"
    if cat in ("Fund Raising", "Acquisition (Intra-Group/JV)"):
        return "neutral/other"
    return "other"


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)
    filings_sha = sha256_file(os.path.join(BASE_DIR, "filings.py"))

    cache_dir = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
    files = sorted(f for f in os.listdir(cache_dir) if f.endswith(".json"))

    desc_by_yr = defaultdict(Counter)
    desc_total = Counter()
    desc_v4_dist = defaultdict(Counter)
    desc_v4_sign = defaultdict(Counter)

    v4_state_by_yr = {y: Counter() for y in range(2021, 2026)}
    v3_state_by_yr = {y: Counter() for y in range(2021, 2026)}
    v4_pos_cat_by_yr = {y: Counter() for y in range(2021, 2026)}
    v4_pos_desc_by_yr = {y: Counter() for y in range(2021, 2026)}
    v3_pos_by_yr = Counter()
    v4_pos_by_yr = Counter()
    tot_by_yr = Counter()

    # Check specific SAST & Order Win stats
    sast_v4 = Counter()
    order_v4 = Counter()
    lodr30_samples = 0

    for fn in files:
        items = json.load(open(os.path.join(cache_dir, fn), "r", encoding="utf-8"))
        for it in items:
            dt = parse_filing_datetime(it.get("date_str") or "")
            if not dt:
                continue
            yr = dt.year
            if yr < 2021 or yr > 2025:
                continue
            desc = (it.get("desc") or "").strip()
            text = (it.get("attchmntText") or "").strip()
            st3, mat3, cat3 = classify_catalyst_v3(desc=desc, text=text)
            st4, mat4, cat4 = classify_catalyst_v4(desc=desc, text=text)

            tot_by_yr[yr] += 1
            v3_state_by_yr[yr][st3] += 1
            v4_state_by_yr[yr][st4] += 1
            if mat3 == 1:
                v3_pos_by_yr[yr] += 1
            if mat4 == 1:
                v4_pos_by_yr[yr] += 1
                v4_pos_cat_by_yr[yr][cat4] += 1
                v4_pos_desc_by_yr[yr][desc] += 1

            desc_by_yr[yr][desc] += 1
            desc_total[desc] += 1
            desc_v4_dist[desc][f"{st4}/{mat4}:{cat4}"] += 1
            desc_v4_sign[desc][sign_label(st4, mat4, cat4)] += 1

            if desc == "Disclosure under SEBI Takeover Regulations":
                sast_v4[(st4, mat4, cat4)] += 1
            if any(k in desc.lower() for k in ("bagging/receiving of order", "awarding of order", "bagging orders/contract")):
                order_v4[(st4, mat4, cat4)] += 1
            if "regulation 30" in text.lower() and "lodr" in text.lower() and mat4 == 1:
                lodr30_samples += 1

    grand_tot = sum(tot_by_yr.values())

    lines = []
    lines.append("=" * 130)
    lines.append(f"CLASSIFIER-V4 (DRAFT) 95% DESC MAPPING, COMPOSITION & V3-VS-V4 AUDIT | BASE COMMIT: {head_commit}")
    lines.append("=" * 130)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {script_sha}")
    lines.append(f"filings.py SHA: {filings_sha}")
    lines.append(f"Corpus:         {len(files)} cached symbol files, {grand_tot:,} filings (2021-2025). Zero outcome peeking.\n")

    # 1. V4 vs V3 state distribution & UNCLEAR share
    lines.append("1. V4 VS V3 STATE DISTRIBUTION & UNCLEAR SHARE BY YEAR (2021-2025):")
    lines.append("-" * 130)
    lines.append(f"{'Year':<6} | {'Filings':>7} | {'v3 UNCL%':>8} | {'v4 UNCL%':>8} | {'v4 CAT%':>7} | {'v4 NONE%':>8} | {'v3 PosU':>7} | {'v4 PosU (%) [95% Wilson CI]'}")
    lines.append("-" * 130)
    for yr in range(2021, 2026):
        n = tot_by_yr[yr]
        u3 = v3_state_by_yr[yr]["UNCLEAR"] / n * 100
        u4 = v4_state_by_yr[yr]["UNCLEAR"] / n * 100
        c4 = v4_state_by_yr[yr]["CATALYST"] / n * 100
        n4 = v4_state_by_yr[yr]["NONE"] / n * 100
        p4 = v4_pos_by_yr[yr]
        lo, hi = wilson_ci(p4, n)
        lines.append(
            f"{yr:<6} | {n:>7} | {u3:>7.1f}% | {u4:>7.1f}% | {c4:>6.1f}% | {n4:>7.1f}% | {v3_pos_by_yr[yr]:>7} | "
            f"{p4:>4} ({p4/n*100:4.2f}% [{lo*100:4.2f}%, {hi*100:4.2f}%])"
        )
    tot_u3 = sum(v3_state_by_yr[y]["UNCLEAR"] for y in range(2021, 2026)) / grand_tot * 100
    tot_u4 = sum(v4_state_by_yr[y]["UNCLEAR"] for y in range(2021, 2026)) / grand_tot * 100
    tot_c4 = sum(v4_state_by_yr[y]["CATALYST"] for y in range(2021, 2026)) / grand_tot * 100
    tot_n4 = sum(v4_state_by_yr[y]["NONE"] for y in range(2021, 2026)) / grand_tot * 100
    tot_p3 = sum(v3_pos_by_yr.values())
    tot_p4 = sum(v4_pos_by_yr.values())
    lo_t, hi_t = wilson_ci(tot_p4, grand_tot)
    lines.append("-" * 130)
    lines.append(
        f"{'TOTAL':<6} | {grand_tot:>7} | {tot_u3:>7.1f}% | {tot_u4:>7.1f}% | {tot_c4:>6.1f}% | {tot_n4:>7.1f}% | {tot_p3:>7} | "
        f"{tot_p4:>4} ({tot_p4/grand_tot*100:4.2f}% [{lo_t*100:4.2f}%, {hi_t*100:4.2f}%])"
    )
    lines.append(f"\nTargeted Bug Checks:")
    lines.append(f"  - 'Disclosure under SEBI Takeover Regulations' under v4: {dict(sast_v4)}")
    lines.append(f"  - Order-win descs (Bagging/Receiving, Awarding, Bagging) under v4: {dict(order_v4)}")
    lines.append(f"  - LODR Regulation 30 material filings retained (mat=1) under v4: {lodr30_samples}\n")

    # 2. Directive 1d: Primary outcome composition by category and year
    lines.append("2. PRIMARY OUTCOME (v4 is_material=1) COMPOSITION BY CATEGORY & YEAR (DIRECTIVE 1d):")
    lines.append("-" * 130)
    all_pos_cats = sorted({c for y in range(2021, 2026) for c in v4_pos_cat_by_yr[y]}, key=lambda c: -sum(v4_pos_cat_by_yr[y][c] for y in range(2021, 2026)))
    lines.append(f"{'Category':<30} | {'2021':>6} | {'2022':>6} | {'2023':>6} | {'2024':>6} | {'2025':>6} | {'Total':>6} | {'Share%'}")
    lines.append("-" * 130)
    for c in all_pos_cats:
        vals = [v4_pos_cat_by_yr[y][c] for y in range(2021, 2026)]
        s = sum(vals)
        lines.append(f"{c:<30} | {vals[0]:>6} | {vals[1]:>6} | {vals[2]:>6} | {vals[3]:>6} | {vals[4]:>6} | {s:>6} | {s/tot_p4*100:5.1f}%")
    lines.append("-" * 130)
    tvals = [v4_pos_by_yr[y] for y in range(2021, 2026)]
    lines.append(f"{'TOTAL Pos-Unscheduled':<30} | {tvals[0]:>6} | {tvals[1]:>6} | {tvals[2]:>6} | {tvals[3]:>6} | {tvals[4]:>6} | {tot_p4:>6} | 100.0%")
    lines.append("\nTop 12 Exchange Descs Contributing to v4 is_material=1:")
    all_pdescs = Counter()
    for y in range(2021, 2026):
        all_pdescs.update(v4_pos_desc_by_yr[y])
    for d, cnt in all_pdescs.most_common(12):
        lines.append(f"  {d[:60]:<60}: {cnt:>5} ({cnt/tot_p4*100:4.1f}%)")
    lines.append("")

    # 3. Directive 1c: Full mapping table covering >= 95% of filings
    lines.append("3. NSE DESC MAPPING TABLE COVERING >= 95% OF ALL FILINGS (DIRECTIVE 1c — FOR USER REVIEW BEFORE FREEZE):")
    lines.append("-" * 130)
    lines.append(f"{'Exchange desc (42 chars)':<42} | {'2021':>5} | {'2022':>5} | {'2023':>5} | {'2024':>5} | {'2025':>5} | {'Cum%':>5} | {'Top v4 Class':<26} | {'Sign'}")
    lines.append("-" * 130)
    cum = 0
    for d, cnt in desc_total.most_common():
        cum += cnt
        vals = [desc_by_yr[y][d] for y in range(2021, 2026)]
        top_cls = desc_v4_dist[d].most_common(1)[0][0]
        # Sign: if mixed across filings (e.g. Updates, Press Release), show top sign + '*'
        top_sign, top_sign_cnt = desc_v4_sign[d].most_common(1)[0]
        sign_str = top_sign if top_sign_cnt == cnt else f"mixed({top_sign})"
        lines.append(
            f"{d[:42]:<42} | {vals[0]:>5} | {vals[1]:>5} | {vals[2]:>5} | {vals[3]:>5} | {vals[4]:>5} | "
            f"{cum/grand_tot*100:4.1f}% | {top_cls[:26]:<26} | {sign_str}"
        )
        if cum / grand_tot >= 0.955:
            break
    lines.append("=" * 130)

    out_text = "\n".join(lines)
    print(out_text)

    out_file = os.path.join(BASE_DIR, "output", "audit", f"classifier_v4_mapping_and_composition_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    run()
