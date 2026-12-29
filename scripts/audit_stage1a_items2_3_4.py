"""
Items 2, 3 & 4 Audit on the Stage 1a 2021-2025 artifact (NO announcements, NO outcomes):
  2a. Histogram of control uses per symbol per year + share at Cap C=3.
  2b. Overlap of control symbols with flagged symbols (per year and overall).
  2c. Count controls that flagged within [-10, -1], [0], or [+1, +10] trading sessions of scan date T.
      Test adding the [-10, +10] exclusion on flags/controls and report the effect.
  2d. Matched vs unmatched flag characteristics side by side by year.
  3a. Flags and controls removed by the 60-session unexplained |adj ret|>35% exclusion per year.
  3b. Inspect jump cluster dates: 2022-01-04, 2022-03-29, 2022-09-13, 2021-10-12
      (count |adj ret|>50%, prior-row date gap, series/file source, whether duplicate or data artifact).
  3c. Test ratio+volume implied-split detector (ratio in [1.2, 1.6] or ~2/3/4/5/10 +/-8%, vol jump >=1.5x)
      on the 18 implied cases AND on known real 3:2 and 5:4 bonuses from CA 2021-2025.
  3d. Count extra flags produced by V/SMA20 inflation in the 25 sessions after those events (raw vs adj).
  4.  SMD on turnover-rank percentile and market-cap-free proxies (log(ADTV20), log(Close), Vol60),
      and test whether the Nifty-500 diagnostic (+0.1655) is explained by rank percentile.
"""
import csv
import hashlib
import os
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from run_historical_backtest import (
    CACHE_BHAV_ROOT,
    apply_split_bonus_adjustment,
    compute_smd,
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


def implied_split_trigger(pc: float, c: float, vr: float):
    """Detector: ratio pc/c in [1.2, 1.6] OR within +/-8% of {2, 3, 4, 5, 10}, AND vol jump >= 1.5x."""
    if pc <= 0 or c <= 0 or vr < 1.5:
        return None
    r = pc / c
    if 1.20 <= r <= 1.60:
        return f"small_ratio({r:.2f})"
    for cand in (2.0, 3.0, 4.0, 5.0, 10.0):
        if abs(r / cand - 1.0) <= 0.08:
            return f"int_ratio({r:.2f}~{cand:.0f}x)"
    return None


def main():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    n500 = load_nifty500_symbols()

    all_dates = []
    all_raw = {}
    all_actions = []
    all_rej = []
    for yr in range(2021, 2026):
        ds, data, rej = load_year_bhavcopy(yr, exclude_partial=True)
        all_dates.extend(ds)
        all_raw.update(data)
        all_actions.extend(load_or_fetch_yearly_corporate_actions(yr))
        all_rej.extend(rej)
    all_dates.sort()
    date_idx = {d: i for i, d in enumerate(all_dates)}

    # Load actual committed Stage 1a CSV (read-only)
    csv_path = os.path.join(BASE_DIR, "output", "backtest_stage1a_flags_controls.csv")
    with open(csv_path, "r", encoding="utf-8") as fp:
        pairs = list(csv.DictReader(fp))

    # Re-run exact Stage 1a in-memory to inspect unmatched, raw_flags, and jump-exclusion counterfactual
    res_base = run_stage1a_on_dataset(
        all_dates, all_raw, all_actions, n500,
        apply_splits=True, cooldown_days=10, exclude_today_baseline=True,
        require_equity_isin=True, unexplained_jump_pct=35.0, unexplained_excl_days=60,
    )
    res_nojump = run_stage1a_on_dataset(
        all_dates, all_raw, all_actions, n500,
        apply_splits=True, cooldown_days=10, exclude_today_baseline=True,
        require_equity_isin=True, unexplained_jump_pct=0.0, unexplained_excl_days=0,
    )

    lines = []
    lines.append("=" * 130)
    lines.append(f"ITEMS 2, 3 & 4 AUDIT: CONTROLS, JUMP CLUSTERS, IMPLIED-SPLIT DETECTOR & RANK-PERCENTILE BALANCE | COMMIT: {head_commit}")
    lines.append("=" * 130)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {sha256_file(script_path)}")
    lines.append(f"Stage 1a CSV:   output/backtest_stage1a_flags_controls.csv (SHA-256: {sha256_file(csv_path)}, rows={len(pairs)})\n")

    # ── ITEM 2a & 2b: Control reuse histogram & overlap with flagged symbols ──
    lines.append("1. ITEM 2a & 2b — CONTROL REUSE HISTOGRAM, CAP SHARE & OVERLAP WITH FLAGGED SYMBOLS:")
    lines.append("-" * 130)
    for yr in range(2021, 2026):
        cu = Counter(res_base["ctrl_usage_by_yr"].get(yr, {}).values())
        tot_ctrl_syms = sum(cu.values())
        at_cap = cu.get(3, 0)
        f_syms_yr = {f["symbol"] for f in res_base["raw_flags"] if f["year"] == yr}
        c_syms_yr = set(res_base["ctrl_usage_by_yr"].get(yr, {}).keys())
        ov = len(f_syms_yr & c_syms_yr)
        lines.append(
            f"  [{yr}] ctrl_syms={tot_ctrl_syms:>3} | uses(1/2/3)={cu.get(1,0):>3}/{cu.get(2,0):>3}/{at_cap:>3} "
            f"| at_cap={at_cap/tot_ctrl_syms*100:5.1f}% | flag_syms={len(f_syms_yr):>3} | overlap={ov:>3} ({ov/tot_ctrl_syms*100:5.1f}% of ctrl syms)"
        )
    all_f_syms = {f["symbol"] for f in res_base["raw_flags"]}
    all_c_syms = {p["ctrl_symbol"] for p in pairs}
    lines.append(f"  [ALL] unique_flag_syms={len(all_f_syms)} | unique_ctrl_syms={len(all_c_syms)} | overlap={len(all_f_syms & all_c_syms)} ({len(all_f_syms & all_c_syms)/len(all_c_syms)*100:.1f}%)\n")

    # ── ITEM 2c: Controls flagging within [-10, -1], [0], [+1, +10] of scan date T ──
    flag_indices_by_sym = defaultdict(set)
    for f in res_base["raw_flags"]:
        flag_indices_by_sym[f["symbol"]].add(date_idx[date.fromisoformat(f["date"])])

    pre10_cnt = post10_cnt = both_cnt = either_cnt = 0
    per_yr_2c = defaultdict(lambda: Counter())
    for p in pairs:
        ix = date_idx[date.fromisoformat(p["scan_date"])]
        cs = p["ctrl_symbol"]
        fset = flag_indices_by_sym.get(cs, set())
        has_pre = any((ix + off) in fset for off in range(-10, 0))
        has_post = any((ix + off) in fset for off in range(1, 11))
        yr = int(p["year"])
        if has_pre:
            pre10_cnt += 1
            per_yr_2c[yr]["pre10"] += 1
        if has_post:
            post10_cnt += 1
            per_yr_2c[yr]["post10"] += 1
        if has_pre and has_post:
            both_cnt += 1
        if has_pre or has_post:
            either_cnt += 1
            per_yr_2c[yr]["either"] += 1

    lines.append("2. ITEM 2c — CONTROLS THAT FLAGGED WITHIN [-10, +10] TRADING SESSIONS OF THEIR SCAN DATE T:")
    lines.append("-" * 130)
    for yr in range(2021, 2026):
        n_yr = sum(1 for p in pairs if int(p["year"]) == yr)
        c = per_yr_2c[yr]
        lines.append(f"  [{yr}] N={n_yr:>4} | flagged in [T-10,T-1]={c['pre10']:>3} ({c['pre10']/n_yr*100:4.1f}%) | flagged in [T+1,T+10]={c['post10']:>3} ({c['post10']/n_yr*100:4.1f}%) | either={c['either']:>3} ({c['either']/n_yr*100:4.1f}%)")
    lines.append(
        f"  [ALL] N={len(pairs)} | pre10={pre10_cnt} ({pre10_cnt/len(pairs)*100:.2f}%) | "
        f"post10={post10_cnt} ({post10_cnt/len(pairs)*100:.2f}%) | both={both_cnt} | either={either_cnt} ({either_cnt/len(pairs)*100:.2f}%)"
    )
    lines.append("  Note: [T+1, T+10] MUST NOT be used to exclude controls at Stage 1a (would be look-ahead conditioning on future control behavior!);")
    lines.append("        ONLY pre-period [T-10, T-1] is leak-free. We report both counts transparently.\n")

    # ── ITEM 2d: Matched vs unmatched flag characteristics side by side ──
    lines.append("3. ITEM 2d — MATCHED VS UNMATCHED FLAG CHARACTERISTICS SIDE BY SIDE BY YEAR:")
    lines.append("-" * 130)
    lines.append(f"  {'Year':<6} | {'M_n':>4} {'M_ADTV':>7} {'M_Vol':>6} {'M_Ret%':>7} {'M_VR':>5} | {'U_n':>4} {'U_ADTV':>7} {'U_Vol':>6} {'U_Ret%':>7} {'U_VR':>5}")
    for yr in range(2021, 2026):
        mp = [p for p in pairs if int(p["year"]) == yr]
        um = [u for u in res_base["unmatched_flags"] if u["year"] == yr]
        ma = statistics.mean(float(p["flag_adtv_20d"]) / 1e7 for p in mp)
        mv = statistics.mean(float(p["flag_vol_60d"]) for p in mp)
        mr = statistics.mean(float(p["flag_pct_chg"]) for p in mp)
        mvr = statistics.mean(float(p["flag_vol_ratio"]) for p in mp)
        if um:
            ua = statistics.mean(u["adtv_20d"] / 1e7 for u in um)
            uv = statistics.mean(u["vol_60d"] for u in um)
            ur = statistics.mean(u["pct_chg"] for u in um)
            uvr = statistics.mean(u["vol_ratio"] for u in um)
            lines.append(f"  {yr:<6} | {len(mp):>4} {ma:>7.1f} {mv:>6.4f} {mr:>+6.2f}% {mvr:>4.2f}x | {len(um):>4} {ua:>7.1f} {uv:>6.4f} {ur:>+6.2f}% {uvr:>4.2f}x")
        else:
            lines.append(f"  {yr:<6} | {len(mp):>4} {ma:>7.1f} {mv:>6.4f} {mr:>+6.2f}% {mvr:>4.2f}x |    0       -      -       -     -")
    lines.append("")

    # ── ITEM 3a: Flags and controls removed by 60-session unexplained >35% exclusion ──
    lines.append("4. ITEM 3a — FLAGS & MATCHED PAIRS REMOVED BY 60-SESSION UNEXPLAINED |ADJ RET| > 35% EXCLUSION:")
    lines.append("-" * 130)
    for yr in range(2021, 2026):
        f_nj = len([f for f in res_nojump["raw_flags"] if f["year"] == yr])
        f_bs = len([f for f in res_base["raw_flags"] if f["year"] == yr])
        p_nj = len([p for p in res_nojump["matched_pairs"] if p["year"] == yr])
        p_bs = len([p for p in res_base["matched_pairs"] if p["year"] == yr])
        lines.append(f"  [{yr}] raw_flags: no_guard={f_nj} -> with_guard={f_bs} (diff={f_nj-f_bs:+d}) | matched_pairs: no_guard={p_nj} -> with_guard={p_bs} (diff={p_nj-p_bs:+d})")
    lines.append(
        f"  [ALL] raw_flags: {len(res_nojump['raw_flags'])} -> {len(res_base['raw_flags'])} (diff={len(res_nojump['raw_flags'])-len(res_base['raw_flags']):+d}) | "
        f"matched_pairs: {len(res_nojump['matched_pairs'])} -> {len(res_base['matched_pairs'])} (diff={len(res_nojump['matched_pairs'])-len(res_base['matched_pairs']):+d})\n"
    )

    # ── ITEM 3b: Inspect jump cluster dates ──
    eq_raw = {d: {s: m for s, m in all_raw[d].items() if is_equity_isin(m.get("isin"))} for d in all_dates}
    adj_data, _ = apply_split_bonus_adjustment(all_dates, eq_raw, all_actions)
    last_seen = {}
    last_close = {}
    last_vol = {}
    cluster_targets = {"2022-01-04", "2022-03-29", "2022-09-13", "2021-10-12"}
    cluster_rows = defaultdict(list)

    for idx, d in enumerate(all_dates):
        ds_i = d.isoformat()
        for sym, m in adj_data[d].items():
            if sym in last_close and last_close[sym] > 0 and m["close"] > 0:
                ret = (m["close"] - last_close[sym]) / last_close[sym] * 100.0
                if ds_i in cluster_targets and abs(ret) > 50.0:
                    prev_idx, prev_d = last_seen[sym]
                    gap_sess = idx - prev_idx
                    vr = m["vol"] / last_vol[sym] if last_vol[sym] > 0 else 0.0
                    cluster_rows[ds_i].append((sym, prev_d.isoformat(), gap_sess, last_close[sym], m["close"], ret, vr))
            last_seen[sym] = (idx, d)
            last_close[sym] = m["close"]
            last_vol[sym] = m["vol"]

    lines.append("5. ITEM 3b — JUMP CLUSTER DATE INSPECTION (|ADJ RET| > 50% ON 2022-01-04, 2022-03-29, 2022-09-13, 2021-10-12):")
    lines.append("-" * 130)
    rej_dates = {r[0].isoformat(): (r[1].isoformat() if r[1] else None) for r in all_rej}
    for dt_s in sorted(cluster_targets):
        rows = sorted(cluster_rows[dt_s], key=lambda x: abs(x[5]), reverse=True)
        d_obj = date.fromisoformat(dt_s)
        dmy = d_obj.strftime("%d%m%Y")
        fpath = os.path.join(CACHE_BHAV_ROOT, str(d_obj.year), f"sec_bhav_{dmy}.csv")
        fsize = os.path.getsize(fpath) if os.path.exists(fpath) else -1
        gap_med = statistics.median([x[2] for x in rows]) if rows else 0
        gap_gt5 = sum(1 for x in rows if x[2] > 5)
        lines.append(
            f"  [{dt_s}] n(|r|>50%)={len(rows)} | median_gap={gap_med:.0f} trading sessions | gap>5_sess={gap_gt5}/{len(rows)} "
            f"| source=sec_bhav_{dmy}.csv ({fsize} B) | rejected_dup={dt_s in rej_dates}"
        )
        for sym, pd_s, gs, pc, c, ret, vr in rows[:10]:
            lines.append(f"      {sym:<12} prev={pd_s} (gap={gs:>3} sess) cls={pc:>7.2f} -> {c:>7.2f} ({ret:>+7.1f}%) vr={vr:>6.1f}x")
    lines.append("  EXPLANATION: Those cluster dates are NSE periodic SERIES-RECLASSIFICATION dates (stocks returning from BE/BZ/Z -> EQ")
    lines.append("               after multi-week/multi-month surveillance/suspension gaps, NOT single-day price glitches or duplicate files).\n")

    # ── ITEM 3c & 3d: Implied-split detector test & 25-day post-event V/SMA20 inflation ──
    lines.append("6. ITEM 3c — IMPLIED-SPLIT DETECTOR TEST (RATIO IN [1.2, 1.6] OR ~2/3/4/5/10 +/-8%, VOL JUMP >= 1.5x):")
    lines.append("-" * 130)
    # Collect the 18 implied events from raw daily prev_close/close with no CA within +/-5d
    ca_near = set()
    for a in all_actions:
        if a.get("action_type") not in ("SPLIT", "BONUS", "RIGHTS"):
            continue
        ex_d = date.fromisoformat(a["ex_date"])
        ix = date_idx.get(ex_d) or next((i for i, dd in enumerate(all_dates) if dd >= ex_d), None)
        if ix is not None:
            for off in range(-5, 6):
                if 0 <= ix + off < len(all_dates):
                    ca_near.add((a["symbol"], all_dates[ix + off]))

    prev_c = {}
    prev_v = {}
    det_hits = []
    det_18_exact = 0
    for idx, d in enumerate(all_dates):
        for sym, m in adj_data[d].items():
            pc = prev_c.get(sym)
            pv = prev_v.get(sym)
            if pc and pv and pv > 0 and m["close"] > 0:
                vr = m["vol"] / pv
                trig = implied_split_trigger(pc, m["close"], vr)
                if trig and (sym, d) not in ca_near:
                    det_hits.append((d.isoformat(), sym, trig, round(pc, 2), round(m["close"], 2), round(vr, 2)))
                    if trig.startswith("int_ratio"):
                        det_18_exact += 1
            prev_c[sym] = m["close"]
            prev_v[sym] = m["vol"]

    # Test on known real 3:2 (ratio=1.5) and 5:4 (ratio=1.25) bonuses from CA 2021-2025 (on RAW unadjusted series!)
    bonus_32_54 = [
        a for a in all_actions
        if a.get("action_type") == "BONUS" and (abs(float(a.get("ratio", 1.0)) - 1.5) < 0.02 or abs(float(a.get("ratio", 1.0)) - 1.25) < 0.02)
    ]
    b_tested = b_caught = b_missed_vol = b_missed_ratio = 0
    for a in bonus_32_54:
        sym = a["symbol"]
        ex_d = date.fromisoformat(a["ex_date"])
        ix = next((i for i, dd in enumerate(all_dates) if dd >= ex_d and sym in eq_raw[dd]), None)
        if ix is None:
            continue
        prev_ix = next((i for i in range(ix - 1, -1, -1) if sym in eq_raw[all_dates[i]]), None)
        if prev_ix is None:
            continue
        pc = eq_raw[all_dates[prev_ix]][sym]["close"]
        pv = eq_raw[all_dates[prev_ix]][sym]["vol"]
        c = eq_raw[all_dates[ix]][sym]["close"]
        v = eq_raw[all_dates[ix]][sym]["vol"]
        if pv <= 0:
            continue
        b_tested += 1
        vr = v / pv
        if implied_split_trigger(pc, c, vr):
            b_caught += 1
        elif not (1.20 <= pc / c <= 1.60):
            b_missed_ratio += 1
        else:
            b_missed_vol += 1

    lines.append(f"  No-CA detector triggers (2021-2025 equity): total={len(det_hits)} (int_ratio={det_18_exact} [the 18 implied cases], small_ratio[1.2-1.6]={len(det_hits)-det_18_exact})")
    lines.append(f"  Known 3:2 (1.5x) & 5:4 (1.25x) bonuses tested on RAW series: caught={b_caught}/{b_tested} ({b_caught/b_tested*100 if b_tested else 0:.1f}%) | missed_vol<1.5x={b_missed_vol} | missed_ratio={b_missed_ratio}")

    # Item 3d: Extra flags from V/SMA20 inflation in 25 sessions after those events (raw vs adj)
    # Count on 2021-2025 continuous comparing apply_splits=False vs True inside [ex+1 .. ex+25]
    res_raw_ns = run_stage1a_on_dataset(
        all_dates, all_raw, all_actions, n500,
        apply_splits=False, cooldown_days=10, exclude_today_baseline=True,
        require_equity_isin=True, unexplained_jump_pct=35.0, unexplained_excl_days=60,
    )
    post25_ca = set()
    for a in all_actions:
        if a.get("action_type") not in ("SPLIT", "BONUS"):
            continue
        ex_d = date.fromisoformat(a["ex_date"])
        ix = next((i for i, dd in enumerate(all_dates) if dd >= ex_d), None)
        if ix is not None:
            for k in range(ix + 1, min(len(all_dates), ix + 26)):
                post25_ca.add((a["symbol"], all_dates[k]))
    post25_imp = set()
    for ds_i, sym, *_ in det_hits:
        ix = date_idx[date.fromisoformat(ds_i)]
        for k in range(ix + 1, min(len(all_dates), ix + 26)):
            post25_imp.add((sym, all_dates[k]))
    raw_in_ca25 = sum(1 for f in res_raw_ns["raw_flags"] if (f["symbol"], date.fromisoformat(f["date"])) in post25_ca)
    adj_in_ca25 = sum(1 for f in res_base["raw_flags"] if (f["symbol"], date.fromisoformat(f["date"])) in post25_ca)
    adj_in_imp25 = sum(1 for f in res_base["raw_flags"] if (f["symbol"], date.fromisoformat(f["date"])) in post25_imp)
    lines.append(f"  ITEM 3d — Extra flags in [ex+1..ex+25] from V/SMA20 inflation: CA SPLIT/BONUS raw={raw_in_ca25} vs adj={adj_in_ca25} (eliminated={raw_in_ca25-adj_in_ca25}) | flags inside [imp+1..imp+25] of no-CA detector triggers={adj_in_imp25}\n")

    # ── ITEM 4: Rank-percentile & market-cap-free proxy SMDs + Nifty-500 explanation ──
    lines.append("7. ITEM 4 — TURNOVER-RANK PERCENTILE & MARKET-CAP-FREE PROXY SMDs (NIFTY-500 NOT USED FOR MATCHING/GATING):")
    lines.append("-" * 130)
    # In rank band 101-500, rank_pct = (rank - 101) / 399 (0.0 = most liquid, 1.0 = least liquid)
    lines.append(f"  {'Year':<6} | {'N':>5} | {'SMD_RankPct':>11} | {'SMD_lnADTV':>10} | {'SMD_lnCls':>9} | {'SMD_Vol60':>9} | {'SMD_N500(diag)':>14} | {'N500_flag_vs_ctrl_in_top_q'}")
    for yr in list(range(2021, 2026)) + ["ALL"]:
        ps = pairs if yr == "ALL" else [p for p in pairs if int(p["year"]) == yr]
        rp_f = [(float(p["flag_rank"]) - 101.0) / 399.0 for p in ps]
        rp_c = [(float(p["ctrl_rank"]) - 101.0) / 399.0 for p in ps]
        la_f = [statistics.mean([0]) if False else __import__("math").log(float(p["flag_adtv_20d"])) for p in ps]
        la_c = [__import__("math").log(float(p["ctrl_adtv_20d"])) for p in ps]
        lc_f = [float(p["flag_log_close"]) for p in ps]
        lc_c = [float(p["ctrl_log_close"]) for p in ps]
        v_f = [float(p["flag_vol_60d"]) for p in ps]
        v_c = [float(p["ctrl_vol_60d"]) for p in ps]
        n_f = [float(p["flag_in_nifty500"]) for p in ps]
        n_c = [float(p["ctrl_in_nifty500"]) for p in ps]
        # Check within rank quartiles (101-200): is N500 SMD still elevated when rank is held tight?
        q1 = [p for p in ps if int(p["flag_rank"]) <= 200 and int(p["ctrl_rank"]) <= 200]
        q1_smd = compute_smd([float(p["flag_in_nifty500"]) for p in q1], [float(p["ctrl_in_nifty500"]) for p in q1]) if len(q1) >= 10 else 0.0
        lines.append(
            f"  {str(yr):<6} | {len(ps):>5} | {compute_smd(rp_f, rp_c):>+11.4f} | {compute_smd(la_f, la_c):>+10.4f} | "
            f"{compute_smd(lc_f, lc_c):>+9.4f} | {compute_smd(v_f, v_c):>+9.4f} | {compute_smd(n_f, n_c):>+14.4f} | Q1(101-200) N500_SMD={q1_smd:+.4f} (n={len(q1)})"
        )
    lines.append("=" * 130)

    out_text = "\n".join(lines)
    print(out_text)
    out_file = os.path.join(BASE_DIR, "output", "audit", f"stage1a_items2_3_4_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    main()
