"""Quick counterfactual test for Item 2c: adding leak-free [T-10, T-1] flag exclusion on controls (NO outcomes, NO announcements)."""
import hashlib
import os
import subprocess
import sys
from collections import Counter

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from run_historical_backtest import (
    compute_smd,
    load_nifty500_symbols,
    load_or_fetch_yearly_corporate_actions,
    load_year_bhavcopy,
    run_stage1a_on_dataset,
    write_pairs_csv,
)


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fp:
        for ch in iter(lambda: fp.read(65536), b""):
            h.update(ch)
    return h.hexdigest()


def run_with_pre10_excl(dates, raw, acts, n500, pre_days=10, save_csv=None):
    # Modify run by calling engine after checking last_flag_idx? Better: mirror matching loop cleanly using engine's exact adjusted data
    from run_historical_backtest import apply_split_bonus_adjustment, is_equity_isin
    import math
    from collections import defaultdict
    from datetime import date

    filt_raw = {d: {s: m for s, m in raw[d].items() if is_equity_isin(m.get("isin"))} for d in dates}
    data_by_date, _ = apply_split_bonus_adjustment(dates, filt_raw, acts)
    date_idx = {d: i for i, d in enumerate(dates)}
    excluded_ca = set()
    ca_near = set()
    for a in acts:
        if a.get("action_type") not in ("SPLIT", "BONUS", "RIGHTS"):
            continue
        ex_d = date.fromisoformat(a["ex_date"])
        ix = date_idx.get(ex_d) or next((i for i, dd in enumerate(dates) if dd >= ex_d), None)
        if ix is None:
            continue
        for off in range(-2, 3):
            if 0 <= ix + off < len(dates):
                excluded_ca.add((a["symbol"], dates[ix + off]))
        for off in range(-5, 6):
            if 0 <= ix + off < len(dates):
                ca_near.add((a["symbol"], dates[ix + off]))
    excluded_jump = set()
    prev_cls = {}
    for ix, d in enumerate(dates):
        for s, m in data_by_date[d].items():
            pc = prev_cls.get(s)
            if pc and pc > 0 and m["close"] > 0 and abs((m["close"] - pc) / pc * 100.0) > 35.0 and (s, d) not in ca_near:
                for k in range(ix, min(len(dates), ix + 61)):
                    excluded_jump.add((s, dates[k]))
            prev_cls[s] = m["close"]

    turn_h, vol_h, ret_h = defaultdict(list), defaultdict(list), defaultdict(list)
    last_flag_idx = {}
    ctrl_usage_by_yr = defaultdict(Counter)
    raw_flags, matched_pairs, unmatched = [], [], []

    for idx, d in enumerate(dates):
        day = data_by_date[d]
        for s, m in day.items():
            turn_h[s].append(m["turnover"])
            vol_h[s].append(m["vol"])
            ret_h[s].append((m["close"] - m["prev_close"]) / m["prev_close"] if m["prev_close"] > 0 else 0.0)
        if idx < 20:
            continue
        adtv_20 = {s: sum(turn_h[s][-21:-1]) / 20.0 for s in day if len(turn_h[s]) >= 21}
        sma_v20 = {s: sum(vol_h[s][-21:-1]) / 20.0 for s in day if len(vol_h[s]) >= 21}
        ranked = sorted(adtv_20, key=adtv_20.get, reverse=True)
        ranks = {s: i + 1 for i, s in enumerate(ranked)}
        vol_60 = {}
        for rk_i in range(100, min(len(ranked), 500)):
            s = ranked[rk_i]
            win = ret_h[s][-60:]
            nw = len(win)
            if nw >= 2:
                mw = sum(win) / nw
                vol_60[s] = math.sqrt(sum((x - mw) * (x - mw) for x in win) / (nw - 1))
            else:
                vol_60[s] = 0.0

        day_flagged = set()
        day_fobjs = []
        for s, m in day.items():
            rk = ranks.get(s, 999999)
            adtv = adtv_20.get(s, 0.0)
            sv = sma_v20.get(s, 0.0)
            if not (101 <= rk <= 500 and adtv >= 5e7) or (s, d) in excluded_ca or (s, d) in excluded_jump:
                continue
            pct = ret_h[s][-1] * 100.0
            vr = (m["vol"] / sv) if sv > 0 else 0.0
            if 4.0 <= pct <= 15.0 and vr >= 2.0 and idx - last_flag_idx.get(s, -999999) >= 10:
                fo = {
                    "date": d.isoformat(), "year": d.year, "symbol": s, "isin": m.get("isin", ""),
                    "pct_chg": round(pct, 4), "vol_ratio": round(vr, 4), "close": round(m["close"], 2),
                    "log_close": math.log(m["close"]), "adtv_20d": adtv, "vol_60d": vol_60.get(s, 0.0),
                    "rank": rk, "in_nifty500": s in n500,
                }
                raw_flags.append(fo)
                day_fobjs.append(fo)
                day_flagged.add(s)
                last_flag_idx[s] = idx

        cu = ctrl_usage_by_yr[d.year]
        pool = []
        for s in ranked:
            rk = ranks[s]
            if 101 <= rk <= 500 and adtv_20[s] >= 5e7:
                if s in day and s not in day_flagged and (s, d) not in excluded_ca and (s, d) not in excluded_jump:
                    # Leak-free pre-period exclusion: exclude if s flagged in [T-pre_days, T-1]
                    if idx - last_flag_idx.get(s, -999999) <= pre_days:
                        continue
                    if cu[s] < 3:
                        pool.append({
                            "symbol": s, "isin": day[s].get("isin", ""), "adtv_20d": adtv_20[s],
                            "vol_60d": vol_60.get(s, 0.0), "close": day[s]["close"],
                            "log_close": math.log(day[s]["close"]), "rank": rk, "in_nifty500": s in n500,
                        })
        used = set()
        for fo in day_fobjs:
            fa, fv = fo["adtv_20d"], fo["vol_60d"]
            cands = [
                c for c in pool
                if c["symbol"] not in used and c["symbol"] != fo["symbol"]
                and 0.80 * fa <= c["adtv_20d"] <= 1.20 * fa
                and (fv == 0.0 or 0.80 * fv <= c["vol_60d"] <= 1.20 * fv)
            ]
            if cands:
                cands.sort(key=lambda c: ((c["adtv_20d"] - fa) / fa) ** 2 + (((c["vol_60d"] - fv) / fv) ** 2 if fv > 0 else 0.0))
                ch = cands[0]
                used.add(ch["symbol"])
                cu[ch["symbol"]] += 1
                matched_pairs.append({
                    "scan_date": fo["date"], "year": fo["year"],
                    "flag_symbol": fo["symbol"], "flag_isin": fo["isin"], "flag_pct_chg": fo["pct_chg"],
                    "flag_vol_ratio": fo["vol_ratio"], "flag_close": fo["close"], "flag_log_close": round(fo["log_close"], 6),
                    "flag_adtv_20d": round(fo["adtv_20d"], 2), "flag_vol_60d": round(fo["vol_60d"], 6),
                    "flag_rank": fo["rank"], "flag_in_nifty500": int(fo["in_nifty500"]),
                    "ctrl_symbol": ch["symbol"], "ctrl_isin": ch["isin"], "ctrl_close": round(ch["close"], 2),
                    "ctrl_log_close": round(ch["log_close"], 6), "ctrl_adtv_20d": round(ch["adtv_20d"], 2),
                    "ctrl_vol_60d": round(ch["vol_60d"], 6), "ctrl_rank": ch["rank"], "ctrl_in_nifty500": int(ch["in_nifty500"]),
                })
            else:
                unmatched.append(fo)

    sha = write_pairs_csv(matched_pairs, save_csv) if save_csv else None
    return raw_flags, matched_pairs, unmatched, ctrl_usage_by_yr, sha


def main():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    n500 = load_nifty500_symbols()
    all_dates, all_raw, all_actions = [], {}, []
    for yr in range(2021, 2026):
        ds, data, _ = load_year_bhavcopy(yr, exclude_partial=True)
        all_dates.extend(ds)
        all_raw.update(data)
        all_actions.extend(load_or_fetch_yearly_corporate_actions(yr))
    all_dates.sort()

    out_csv = os.path.join(BASE_DIR, "output", "backtest_stage1a_flags_controls_v10_1.csv")
    rf, mp, um, cu_yr, sha = run_with_pre10_excl(all_dates, all_raw, all_actions, n500, pre_days=10, save_csv=out_csv)

    lines = []
    lines.append("=" * 124)
    lines.append(f"ITEM 2c/8: STAGE 1a V10.1 WITH LEAK-FREE CONTROL [T-10, T-1] PRE-FLAG EXCLUSION | COMMIT: {head_commit}")
    lines.append("=" * 124)
    lines.append("Announcements Accessed: FALSE | Outcomes Accessed: FALSE")
    lines.append(f"New Artifact: output/backtest_stage1a_flags_controls_v10_1.csv (SHA-256: {sha})")
    lines.append("Original v10 Artifact Preserved: output/backtest_stage1a_flags_controls.csv (SHA-256: 1923d7805d4fd4807b852a0ae3c8c39cd0e7d854f59697b254a3e86bf8e2095b)\n")
    for yr in range(2021, 2026):
        rf_y = [x for x in rf if x["year"] == yr]
        mp_y = [x for x in mp if x["year"] == yr]
        um_y = [x for x in um if x["year"] == yr]
        cu = Counter(cu_yr[yr].values())
        sa = compute_smd([p["flag_adtv_20d"] for p in mp_y], [p["ctrl_adtv_20d"] for p in mp_y])
        sv = compute_smd([p["flag_vol_60d"] for p in mp_y], [p["ctrl_vol_60d"] for p in mp_y])
        sl = compute_smd([p["flag_log_close"] for p in mp_y], [p["ctrl_log_close"] for p in mp_y])
        lines.append(
            f"  [{yr}] flags={len(rf_y):>4} | matched={len(mp_y):>4} ({len(mp_y)/len(rf_y)*100:5.1f}%) | unmat={len(um_y):>3} "
            f"| uses(1/2/3)={cu.get(1,0)}/{cu.get(2,0)}/{cu.get(3,0)} | SMDs: ADTV={sa:+.4f}, Vol={sv:+.4f}, lnCls={sl:+.4f}"
        )
    sa = compute_smd([p["flag_adtv_20d"] for p in mp], [p["ctrl_adtv_20d"] for p in mp])
    sv = compute_smd([p["flag_vol_60d"] for p in mp], [p["ctrl_vol_60d"] for p in mp])
    sl = compute_smd([p["flag_log_close"] for p in mp], [p["ctrl_log_close"] for p in mp])
    lines.append(f"  [ALL] flags={len(rf):>4} | matched={len(mp):>4} ({len(mp)/len(rf)*100:5.1f}%) | unmat={len(um):>3} | SMDs: ADTV={sa:+.4f}, Vol={sv:+.4f}, lnCls={sl:+.4f}")
    lines.append("=" * 124)
    txt = "\n".join(lines)
    print(txt)
    out_txt = os.path.join(BASE_DIR, "output", "audit", f"stage1a_v10_1_pre10_ctrl_{head_commit}.txt")
    with open(out_txt, "w", encoding="utf-8") as fp:
        fp.write(txt)
    print(f"Saved: {out_txt} (SHA-256: {sha256_file(out_txt)})")


if __name__ == "__main__":
    main()
