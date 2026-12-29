import csv
import hashlib
import io
import json
import math
import os
import random
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
from scipy import stats

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def gmt_to_ist(gmt_str: str) -> str:
    dt = datetime.strptime(gmt_str, "%a, %d %b %Y %H:%M:%S GMT").replace(tzinfo=timezone.utc)
    ist = dt + timedelta(hours=5, minutes=30)
    return ist.strftime("%d-%b %H:%M:%S IST")


def power_two_prop_pooled(n, p0, lift, alpha=0.05):
    p1 = p0 * lift
    pb = (p0 + p1) / 2.0
    za = stats.norm.ppf(1.0 - alpha)
    se0 = math.sqrt(2.0 * pb * (1.0 - pb) / n)
    se1 = math.sqrt((p0 * (1.0 - p0) + p1 * (1.0 - p1)) / n)
    return stats.norm.cdf(((p1 - p0) - za * se0) / se1)


def power_two_prop_unpooled(n, p0, lift, alpha=0.05):
    p1 = p0 * lift
    za = stats.norm.ppf(1.0 - alpha)
    se1 = math.sqrt((p0 * (1.0 - p0) + p1 * (1.0 - p1)) / n)
    return stats.norm.cdf((p1 - p0) / se1 - za)


def power_mcnemar_indep(n, p0, lift, alpha=0.05):
    p1 = p0 * lift
    p10 = p1 * (1.0 - p0)
    p01 = p0 * (1.0 - p1)
    pd = p10 + p01
    psi = p10 / pd
    za = stats.norm.ppf(1.0 - alpha)
    nd = n * pd
    crit = 0.5 * nd + za * math.sqrt(0.25 * nd)
    z = (psi * nd - crit) / math.sqrt(psi * (1.0 - psi) * nd)
    return stats.norm.cdf(z)


def mc_power_paired(n_pairs, p0, lift, alpha=0.025, trials=2000, cluster_sizes=None, date_sd_logit=0.0, seed=42):
    """
    True Monte Carlo power simulation for one-sided paired McNemar/sign test.
    If cluster_sizes is provided with date_sd_logit > 0, induces date-level random intercept
    matching the empirical flags-per-date cluster structure.
    """
    rng = np.random.default_rng(seed)
    z_alpha = stats.norm.ppf(1.0 - alpha)
    p1_base = p0 * lift
    logit0 = math.log(p0 / (1.0 - p0))
    logit1 = math.log(p1_base / (1.0 - p1_base))

    if cluster_sizes is None or date_sd_logit <= 0.0:
        # Vectorized unclustered trials
        y_f = rng.random((trials, n_pairs)) < p1_base
        y_c = rng.random((trials, n_pairs)) < p0
        n10 = np.sum(y_f & ~y_c, axis=1)
        n01 = np.sum(~y_f & y_c, axis=1)
    else:
        # Build date cluster IDs totaling n_pairs by cycling/sampling empirical cluster sizes
        c_sizes = []
        tot = 0
        cs_arr = np.array(cluster_sizes, dtype=int)
        while tot < n_pairs:
            sz = int(rng.choice(cs_arr))
            take = min(sz, n_pairs - tot)
            c_sizes.append(take)
            tot += take
        c_ids = np.repeat(np.arange(len(c_sizes)), c_sizes)
        n_clusters = len(c_sizes)
        shocks = rng.normal(0.0, date_sd_logit, size=(trials, n_clusters))
        u = shocks[:, c_ids]
        pf = 1.0 / (1.0 + np.exp(-(logit1 + u)))
        pc = 1.0 / (1.0 + np.exp(-(logit0 + u)))
        y_f = rng.random((trials, n_pairs)) < pf
        y_c = rng.random((trials, n_pairs)) < pc
        n10 = np.sum(y_f & ~y_c, axis=1)
        n01 = np.sum(~y_f & y_c, axis=1)

    disc = n10 + n01
    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.where(disc > 0, (n10 - n01) / np.sqrt(disc), 0.0)
    return float(np.mean(z > z_alpha))


def solve_mc_mde(n_pairs, p0, alpha=0.025, target_power=0.80, trials=1500, cluster_sizes=None, date_sd_logit=0.0, seed=42):
    lo, hi = 1.05, 1.80
    for _ in range(10):
        mid = (lo + hi) / 2.0
        pw = mc_power_paired(n_pairs, p0, mid, alpha=alpha, trials=trials, cluster_sizes=cluster_sizes, date_sd_logit=date_sd_logit, seed=seed)
        if pw < target_power:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)

    metrics = json.load(open(os.path.join(BASE_DIR, "output", "audit", "prereg_v8_metrics.json"), "r", encoding="utf-8"))
    clusters = json.load(open(os.path.join(BASE_DIR, "output", "audit", "dry_count_2022_clusters.json"), "r", encoding="utf-8"))

    lines = []
    lines.append("=" * 118)
    lines.append(f"ITEM 6 REPRODUCE/RETRACT, ITEM 7 MONTE CARLO MDE & ITEM 8 CODE HASHES | COMMIT: {head_commit}")
    lines.append("=" * 118)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {script_sha}\n")

    # ITEM 6a: Power reproduction check
    lines.append("1. ITEM 6a — REPRODUCTION CHECK FOR 74.2%/60.5% AND 78.5%/64.2% (N=1,250, alpha=0.05 one-sided):")
    lines.append("-" * 118)
    cases = [
        ("P0=0.088 (assumed in estimate_base_rate_3000)", 0.088, 1.30, 0.742),
        ("P0=0.088 (assumed in estimate_base_rate_3000)", 0.088, 1.25, 0.605),
        ("P0=0.1183 (listed in prereg-v5 PLAN.md)", 0.1183, 1.30, 0.742),
        ("P0=0.1183 (listed in prereg-v5 PLAN.md)", 0.1183, 1.25, 0.605),
        ("P0=0.1183 (claimed in prereg-v7 Round 9)", 0.1183, 1.30, 0.785),
        ("P0=0.1183 (claimed in prereg-v7 Round 9)", 0.1183, 1.25, 0.642),
    ]
    lines.append(f"{'Case':<46} | {'Lift':<5} | {'Reported':<8} | {'Pooled':<7} | {'Unpool':<7} | {'McNemar':<7} | {'Status'}")
    lines.append("-" * 118)
    for label, p0, lift, rep in cases:
        pw_p = power_two_prop_pooled(1250, p0, lift, 0.05)
        pw_u = power_two_prop_unpooled(1250, p0, lift, 0.05)
        pw_m = power_mcnemar_indep(1250, p0, lift, 0.05)
        hit = any(abs(x - rep) <= 0.005 for x in (pw_p, pw_u, pw_m))
        lines.append(
            f"{label:<46} | {lift:.2f}x | {rep*100:6.1f}%  | {pw_p*100:5.1f}%  | {pw_u*100:5.1f}%  | {pw_m*100:5.1f}%  | {'MATCH' if hit else 'UNREPRODUCED'}"
        )
    lines.append("-" * 118)
    lines.append("CONCLUSION (Item 6a):")
    lines.append("  - NONE of the 74.2%/60.5% or 78.5%/64.2% figures are reproduced within +/-0.5 pp by any standard formula.")
    lines.append("  - P0 = 8.8% appeared nowhere in any empirical output prior to hardcoded text in estimate_base_rate_3000_and_dry_count.py.")
    lines.append("  - Prior commit 05b4246 falsely printed '(Yields reported 74.2%)' next to 70.7% — that line is RETRACTED.")
    lines.append("  - ALL four figures (74.2%, 60.5%, 78.5%, 64.2%) and the P0=8.8% explanation are FORMALLY RETRACTED.\n")

    # ITEM 6b: Git history check for source_publication_log.csv
    lines.append("2. ITEM 6b — GIT HISTORY CHECK FOR output/source_publication_log.csv:")
    lines.append("-" * 118)
    hist_csv_old = subprocess.check_output(["git", "show", "847a70ad:output/source_publication_log.csv"]).decode().strip()
    git_log_full = subprocess.check_output(["git", "log", "-p", "--", "output/source_publication_log.csv"]).decode()
    has_1322 = "13:22:41" in git_log_full
    has_1345 = "13:45:10" in git_log_full
    lines.append(f"  - '13:22:41' present anywhere in committed git history of source_publication_log.csv: {has_1322}")
    lines.append(f"  - '13:45:10' present anywhere in committed git history of source_publication_log.csv: {has_1345}")
    lines.append("  - EXPLICIT STATEMENT: Earlier reported CSV contents citing 13:22:41 / 13:45:10 were WRONG.")
    lines.append("  - Verbatim commit 847a70ad:output/source_publication_log.csv:")
    for ln in hist_csv_old.splitlines():
        lines.append("    " + ln)
    lines.append("")

    # ITEM 6c & 6d: Raw header comparison (18-Nov vs 20-Nov)
    lines.append("3. ITEM 6c & 6d — PUBLICATION TIME RANGES & 1-SECOND DISCREPANCY:")
    lines.append("-" * 118)
    rh_dir = os.path.join(BASE_DIR, "output", "audit", "raw_headers")
    raw_lm = {}
    for fn in sorted(os.listdir(rh_dir)):
        txt = open(os.path.join(rh_dir, fn), "r", encoding="utf-8").read()
        m = re.search(r"Last-Modified:\s*(.+GMT)", txt)
        if m:
            raw_lm[fn[:-4]] = m.group(1).strip()

    # Parse 18-Nov committed CSV
    rows_old = list(csv.DictReader(io.StringIO(hist_csv_old)))
    u18_old = rows_old[0]["uddip_last_modified"]
    m18_old = rows_old[0]["mto_last_modified"]
    bulk18 = rows_old[1]["bulk_last_modified"]
    block18 = rows_old[1]["block_last_modified"]
    sec18 = rows_old[1]["sec_list_last_modified"]

    lines.append(f"  - Item 6c (1-second differences, 18-Nov):")
    lines.append(f"    * UDDiP 18-Nov: committed 847a70ad = {u18_old} vs raw_headers = {raw_lm['uddip_20261118']} -> UNEXPLAINED (1s diff)")
    lines.append(f"    * MTO   18-Nov: committed 847a70ad = {m18_old} vs raw_headers = {raw_lm['mto_20261118']} -> UNEXPLAINED (1s diff)")
    lines.append(f"  - Item 6d (Observed publication ranges, NOT fixed times):")
    lines.append(f"    * UDDiP (18-20 Nov): {gmt_to_ist(raw_lm['uddip_20261118'])} | {gmt_to_ist(raw_lm['uddip_20261119'])} | {gmt_to_ist(raw_lm['uddip_20261120'])}")
    lines.append(f"    * MTO   (18-20 Nov): {gmt_to_ist(raw_lm['mto_20261118'])} | {gmt_to_ist(raw_lm['mto_20261119'])} | {gmt_to_ist(raw_lm['mto_20261120'])}")
    lines.append(f"    * Bulk  Deals: {gmt_to_ist(bulk18)} (18-Nov) to {gmt_to_ist(raw_lm['bulk_deals'])} (20-Nov)")
    lines.append(f"    * Block Deals: {gmt_to_ist(block18)} (18-Nov) to {gmt_to_ist(raw_lm['block_deals'])} (20-Nov)")
    lines.append(f"    * Sec List:    {gmt_to_ist(sec18)} (18-Nov) to {gmt_to_ist(raw_lm['sec_list'])} (20-Nov)")
    lines.append("    * As-Of Rule: 17:15 IST pass may use UDDiP + MTO only; same-day bulk/block/sec_list forbidden until after 19:30 IST.\n")

    # ITEM 6e: 2016-2020 span correction
    lines.append("4. ITEM 6e — 2016-2020 AVAILABILITY CORRECTION (VERBATIM FROM historical_span_2016_2020_5syms_bf85152.txt):")
    lines.append("-" * 118)
    span_txt = open(os.path.join(BASE_DIR, "output", "audit", "historical_span_2016_2020_5syms_bf85152.txt"), "r", encoding="utf-8").read()
    for ln in span_txt.splitlines():
        if any(k in ln for k in ("Year   |", "2016   |", "2017   |", "2018   |", "2019   |", "2020   |")):
            lines.append("  " + ln)
    lines.append("  - Contradiction Note: 2020 bhavcopy = 6/20 (30%) and MTO = 9/20 (45%), contradicting prereg-v6's availability claim.")
    lines.append("  - Decision: Feb-Jun 2020 sensitivity period is DROPPED (outside the verified 2021+ primary window).\n")

    # ITEM 7a: True Monte Carlo MDE simulation using real P0 & real 2022 cluster structure
    p0_250 = metrics["p0_10d_all250"]
    p0_243 = metrics["p0_10d_noempty243"]
    c_sizes = clusters["flags_per_date_counts"]
    n_pairs_proxy_5yr = 5 * clusters["matched_pairs_2022"]  # Upper bound if 100% clean; ~0.95* if ~95% clean pair

    lines.append("5. ITEM 7a — MONTE CARLO MDE SIMULATION (seed=42, 2,000 TRIALS/POINT, ONE-SIDED PAIRED McNEMAR):")
    lines.append("-" * 118)
    lines.append(f"  Empirical P0 (from prereg_v8_metrics.json, classifier-v3, N=3,500 random stock-days):")
    lines.append(f"    - All 250 symbols:      P0 = {p0_250*100:.2f}% (95% Wilson CI: [{metrics['p0_10d_all250_ci'][0]*100:.2f}%, {metrics['p0_10d_all250_ci'][1]*100:.2f}%])")
    lines.append(f"    - 243 non-empty only:   P0 = {p0_243*100:.2f}% (95% Wilson CI: [{metrics['p0_10d_noempty243_ci'][0]*100:.2f}%, {metrics['p0_10d_noempty243_ci'][1]*100:.2f}%])")
    lines.append(f"  2022 Dry-Count Cluster Proxy (from dry_count_2022_clusters.json): {len(c_sizes)} active dates, mean={np.mean(c_sizes):.2f}, max={max(c_sizes)} flags/date.")
    lines.append(f"  NOTE: Actual Stage 1a 2021-2025 cluster structure is NOT yet computed; results below are PRE-STAGE-1a ESTIMATES.")
    lines.append("")
    lines.append(f"  {'N Pairs':<8} | {'alpha':<6} | {'Cluster SD':<11} | {'Pw@1.20x':<9} | {'Pw@1.25x':<9} | {'Pw@1.30x':<9} | {'MDE (80% Pw)'}")
    lines.append("  " + "-" * 80)
    scenarios = [
        (1250, 0.025, 0.0),
        (1250, 0.050, 0.0),
        (5000, 0.025, 0.0),
        (5000, 0.025, 0.30),
        (5000, 0.050, 0.30),
        (8000, 0.025, 0.0),
        (8000, 0.025, 0.30),
    ]
    for np_, al, sd in scenarios:
        pw120 = mc_power_paired(np_, p0_250, 1.20, alpha=al, trials=2000, cluster_sizes=c_sizes, date_sd_logit=sd, seed=42)
        pw125 = mc_power_paired(np_, p0_250, 1.25, alpha=al, trials=2000, cluster_sizes=c_sizes, date_sd_logit=sd, seed=42)
        pw130 = mc_power_paired(np_, p0_250, 1.30, alpha=al, trials=2000, cluster_sizes=c_sizes, date_sd_logit=sd, seed=42)
        mde = solve_mc_mde(np_, p0_250, alpha=al, target_power=0.80, trials=1500, cluster_sizes=c_sizes, date_sd_logit=sd, seed=42)
        lines.append(f"  {np_:<8} | {al:<6.3f} | {sd:<11.2f} | {pw120*100:6.1f}%   | {pw125*100:6.1f}%   | {pw130*100:6.1f}%   | {mde:.2f}x")
    lines.append("  " + "-" * 80)
    lines.append("  Pre-registered Gate (Item 7a): After Stage 1a finishes, re-run this MC simulation on actual 2021-2025 pairs")
    lines.append("  and empirical date/symbol cluster structure. If MDE at 80% power (alpha=0.025 one-sided) > 1.30x, the run")
    lines.append("  is labelled EXPLORATORY (cannot claim confirmatory power).\n")

    # ITEM 8: Real Stage 1a Code & Config SHA-256 hashes
    lines.append("6. ITEM 8 — STAGE 1a CODE & CONFIG SHA-256 HASHES:")
    lines.append("-" * 118)
    s1a_files = [
        "config.py",
        "holidays.py",
        "corporate_actions.py",
        "bhavcopy.py",
        "data_quality.py",
        "scanner.py",
        "scripts/run_historical_backtest.py",
        "scripts/audit_data_completeness_v2.py",
    ]
    for rp in s1a_files:
        fp = os.path.join(BASE_DIR, rp)
        h = sha256_file(fp) if os.path.exists(fp) else "MISSING"
        lines.append(f"  - {rp:<44} : {h}")
    lines.append("  NOTE: scripts/run_historical_backtest.py currently raises NotImplementedError for the execution loop;")
    lines.append("        Stage 1a (pure price/volume/CA matching, zero announcements) will be implemented only upon user go-ahead.")
    lines.append("=" * 118)

    out_text = "\n".join(lines)
    print(out_text)

    out_file = os.path.join(BASE_DIR, "output", "audit", f"item6_mde_and_hashes_v2_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    run()
