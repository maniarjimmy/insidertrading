import csv
import datetime
import hashlib
import io
import json
import math
import os
import re
import statistics
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from corporate_actions import parse_action_purpose
from filings import get_nse_session

CACHE_2022_DIR = os.path.join(BASE_DIR, "output", "cache", "bhavcopy", "2022")
CACHE_2024_DIR = os.path.join(BASE_DIR, "output", "cache", "bhavcopy", "2024")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def get_weekdays(year: int):
    cur = date(year, 1, 1)
    end = date(year, 12, 31)
    out = []
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def load_holiday_json(year: int):
    path = os.path.join(BASE_DIR, "data", f"nse_holidays_{year}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    wk_hols = set()
    all_hols = set()
    for item in data:
        d = date.fromisoformat(item["isoDate"])
        all_hols.add(d)
        if d.weekday() < 5:
            wk_hols.add(d)
    return {"all": all_hols, "weekday": wk_hols, "path": os.path.relpath(path, BASE_DIR)}


def parse_xlsx_sec_bhav(path: str):
    """Parse an XLSX-formatted sec_bhavdata file using stdlib zipfile + ElementTree."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", ns):
                txt = "".join(t.text or "" for t in si.findall(".//m:t", ns))
                shared.append(txt)
        ws = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        rows = []
        for row_el in ws.findall(".//m:sheetData/m:row", ns):
            vals = {}
            for c in row_el.findall("m:c", ns):
                ref = c.attrib.get("r", "")
                col = re.sub(r"\d+", "", ref)
                ctype = c.attrib.get("t")
                v_el = c.find("m:v", ns)
                if v_el is None or v_el.text is None:
                    vals[col] = ""
                elif ctype == "s":
                    vals[col] = shared[int(v_el.text)]
                else:
                    vals[col] = v_el.text
            rows.append(vals)
    if not rows:
        return None, {}
    header = {col: v.strip() for col, v in rows[0].items()}
    found_date = None
    stocks = {}
    for r in rows[1:]:
        rec = {header[col]: r.get(col, "").strip() for col in header if col in r}
        if not found_date and rec.get("DATE1"):
            raw_d = rec["DATE1"]
            try:
                found_date = datetime.datetime.strptime(raw_d, "%d-%b-%Y").date()
            except ValueError:
                try:
                    # Excel serial date (1899-12-30 epoch)
                    found_date = date(1899, 12, 30) + timedelta(days=int(float(raw_d)))
                except ValueError:
                    pass
        if rec.get("SERIES") == "EQ":
            sym = rec.get("SYMBOL", "").strip()
            try:
                cls_p = float(rec.get("CLOSE_PRICE", 0))
                prv_p = float(rec.get("PREV_CLOSE", 0))
                vol = float(rec.get("TTL_TRD_QNTY", 0))
                turnover = float(rec.get("TURNOVER_LACS", 0)) * 100000.0
                if prv_p > 0 and cls_p > 0:
                    stocks[sym] = {
                        "close": cls_p,
                        "prev_close": prv_p,
                        "pct_chg": (cls_p - prv_p) / prv_p * 100.0,
                        "vol": vol,
                        "turnover": turnover,
                    }
            except (ValueError, TypeError):
                pass
    return found_date, stocks


def parse_csv_sec_bhav(path: str):
    found_date = None
    stocks = {}
    with open(path, "r", encoding="utf-8", errors="ignore") as fp:
        reader = csv.DictReader(fp)
        for raw in reader:
            rec = {k.strip(): v.strip() for k, v in raw.items() if k and v is not None}
            if not found_date and rec.get("DATE1"):
                try:
                    found_date = datetime.datetime.strptime(rec["DATE1"], "%d-%b-%Y").date()
                except ValueError:
                    pass
            if rec.get("SERIES") == "EQ":
                sym = rec.get("SYMBOL", "").strip()
                try:
                    cls_p = float(rec.get("CLOSE_PRICE", 0))
                    prv_p = float(rec.get("PREV_CLOSE", 0))
                    vol = float(rec.get("TTL_TRD_QNTY", 0))
                    turnover = float(rec.get("TURNOVER_LACS", 0)) * 100000.0
                    if prv_p > 0 and cls_p > 0:
                        stocks[sym] = {
                            "close": cls_p,
                            "prev_close": prv_p,
                            "pct_chg": (cls_p - prv_p) / prv_p * 100.0,
                            "vol": vol,
                            "turnover": turnover,
                        }
                except (ValueError, TypeError):
                    pass
    return found_date, stocks


def compute_smd(vals_t, vals_c):
    if len(vals_t) < 2 or len(vals_c) < 2:
        return 0.0
    mt = statistics.mean(vals_t)
    mc = statistics.mean(vals_c)
    vt = statistics.variance(vals_t)
    vc = statistics.variance(vals_c)
    pooled_sd = math.sqrt((vt + vc) / 2.0)
    return (mt - mc) / pooled_sd if pooled_sd > 0 else 0.0


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)
    session = get_nse_session()

    # 1. Per-year holiday JSONs + live corporate actions + 20-date source availability probe
    source_rows = []
    for yr in range(2021, 2026):
        wks = get_weekdays(yr)
        hj = load_holiday_json(yr)
        hol_count_str = f"{len(hj['weekday'])} wk ({len(hj['all'])} tot)" if hj else "NO JSON"
        exp_str = str(len(wks) - len(hj["weekday"])) if hj else "N/A"
        hol_set = hj["weekday"] if hj else set()

        # Sample 20 evenly spaced non-holiday weekdays in parallel
        from concurrent.futures import ThreadPoolExecutor
        cand = [d for d in wks if d not in hol_set]
        step = max(1, len(cand) // 20)
        sampled = cand[::step][:20]

        def _probe_date(d):
            import requests as _req
            dmy = d.strftime("%d%m%Y")
            ymd = d.strftime("%Y%m%d")
            mmm = d.strftime("%b").upper()
            dd = d.strftime("%d")
            hdrs = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Accept": "*/*",
                "Referer": "https://www.nseindia.com/",
            }
            urls = [
                f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{yr}/{mmm}/cm{dd}{mmm}{yr}bhav.csv.zip",
                f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{dmy}.csv",
                f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip",
                f"https://nsearchives.nseindia.com/archives/equities/mto/MTO_{dmy}.DAT",
            ]
            res = []
            for url in urls:
                try:
                    r = _req.get(url, headers=hdrs, cookies=session.cookies, stream=True, timeout=6)
                    ok = (r.status_code == 200)
                    r.close()
                except Exception:
                    ok = False
                res.append(1 if ok else 0)
            return res

        leg_ok = sec_ok = udd_ok = mto_ok = 0
        with ThreadPoolExecutor(max_workers=6) as pool:
            for l1, s1, u1, m1 in pool.map(_probe_date, sampled):
                leg_ok += l1
                sec_ok += s1
                udd_ok += u1
                mto_ok += m1
        print(f"Probed {yr}: leg={leg_ok}/{len(sampled)} sec={sec_ok}/{len(sampled)} udd={udd_ok}/{len(sampled)} mto={mto_ok}/{len(sampled)}", flush=True)

        # Live corporate actions count
        ca_url = f"https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=01-01-{yr}&to_date=31-12-{yr}"
        ca_count = "ERR"
        ca_events = []
        try:
            r = session.get(ca_url, timeout=15)
            if r.status_code == 200:
                ca_events = r.json()
                ca_count = str(len(ca_events))
            else:
                ca_count = f"HTTP {r.status_code}"
        except Exception as exc:
            ca_count = f"ERR:{type(exc).__name__}"

        # Local cache count
        cdir = os.path.join(BASE_DIR, "output", "cache", "bhavcopy", str(yr))
        local_cnt = len(os.listdir(cdir)) if os.path.isdir(cdir) else 0

        source_rows.append({
            "year": yr,
            "weekdays": len(wks),
            "hol_str": hol_count_str,
            "exp_str": exp_str,
            "local_cached": local_cnt,
            "sampled": len(sampled),
            "leg": f"{leg_ok}/{len(sampled)}",
            "sec": f"{sec_ok}/{len(sampled)}",
            "udd": f"{udd_ok}/{len(sampled)}",
            "mto": f"{mto_ok}/{len(sampled)}",
            "ca_count": ca_count,
            "ca_events": ca_events if yr == 2022 else [],
        })

    # 2. Verify 2022 local cache completely (CSV + XLSX!)
    files_2022 = sorted(f for f in os.listdir(CACHE_2022_DIR) if f.endswith(".csv"))
    genuine_2022 = []
    dupes_2022 = []
    xlsx_dates = []
    data_by_date_2022 = {}

    for f in files_2022:
        p = os.path.join(CACHE_2022_DIR, f)
        dstr = f.replace("sec_bhav_", "").replace(".csv", "")
        req_d = datetime.datetime.strptime(dstr, "%d%m%Y").date()
        with open(p, "rb") as fp:
            magic = fp.read(4)
        if magic == b"PK\x03\x04":
            found_d, stocks = parse_xlsx_sec_bhav(p)
            xlsx_dates.append((req_d, found_d, len(stocks)))
        else:
            found_d, stocks = parse_csv_sec_bhav(p)
        if found_d == req_d:
            genuine_2022.append(req_d)
            data_by_date_2022[req_d] = stocks
        else:
            dupes_2022.append((req_d, found_d))

    genuine_2022.sort()
    missing_vs_weekdays_2022 = sorted(set(get_weekdays(2022)) - set(genuine_2022))
    missing_after_may31_2022 = [d for d in genuine_2022 if d > date(2022, 5, 31)]

    # 2024 local cache check
    files_2024 = sorted(f for f in os.listdir(CACHE_2024_DIR) if f.endswith(".zip"))
    dates_2024 = [datetime.datetime.strptime(f.replace("bhav_", "").replace(".zip", ""), "%Y%m%d").date() for f in files_2024]
    h24 = load_holiday_json(2024)
    hols24_on_cache = sorted(d.isoformat() for d in dates_2024 if d in h24["weekday"])
    missing_2024 = sorted(d.isoformat() for d in get_weekdays(2024) if d not in h24["weekday"] and d not in dates_2024)

    # 3. Corporate actions 2022 for ex-date +/-2d exclusion (splits/bonuses/rights)
    ca_2022_raw = [r["ca_events"] for r in source_rows if r["year"] == 2022][0]
    ca_2022 = defaultdict(list)
    for it in ca_2022_raw:
        sym = (it.get("symbol") or "").strip()
        ex_str = it.get("exDate") or ""
        purpose = it.get("subject") or it.get("purpose") or ""
        act_type, ratio = parse_action_purpose(purpose)
        if act_type in ("SPLIT", "BONUS", "RIGHTS") and ex_str and ex_str != "-" and sym:
            try:
                ex_d = datetime.datetime.strptime(ex_str, "%d-%b-%Y").date()
                ca_2022[sym].append((ex_d, act_type, ratio))
            except ValueError:
                pass

    # Exclude Diwali Laxmi Pujan Muhurat partial session (2022-10-24) from event counting
    partial_2022 = {date(2022, 10, 24)}
    regular_2022 = [d for d in genuine_2022 if d not in partial_2022]
    date_idx_2022 = {d: i for i, d in enumerate(regular_2022)}

    excluded_ca = set()
    for sym, evs in ca_2022.items():
        for ex_d, act_type, ratio in evs:
            if ex_d in date_idx_2022:
                i = date_idx_2022[ex_d]
                for off in range(-2, 3):
                    ni = i + off
                    if 0 <= ni < len(regular_2022):
                        excluded_ca.add((sym, regular_2022[ni]))

    # Load Nifty 500
    nifty500 = set()
    with open(os.path.join(BASE_DIR, "data", "nifty500.csv"), "r", encoding="utf-8") as fp:
        for r in csv.DictReader(fp):
            if r.get("Symbol"):
                nifty500.add(r["Symbol"].strip())

    # 4. Run full 2022 dry count with proper split-free price returns + quintile matching (+/-20% tolerance)
    turn_hist = defaultdict(list)
    vol_hist = defaultdict(list)
    ret_hist = defaultdict(list)
    last_flag_idx = {}

    raw_flags = []
    matched_pairs = []
    unmatched_flags = 0
    ctrl_usage = Counter()
    cap_c = 3

    for idx, d in enumerate(regular_2022):
        day_data = data_by_date_2022[d]
        for sym, m in day_data.items():
            turn_hist[sym].append(m["turnover"])
            vol_hist[sym].append(m["vol"])
            ret_hist[sym].append(m["pct_chg"] / 100.0)

        if idx < 60:
            # Wait for 60-day volatility history? No: report flags after 20d warmup, use available >=20d vol
            if idx < 20:
                continue

        adtv_20 = {s: sum(h[-20:]) / 20.0 for s, h in turn_hist.items() if len(h) >= 20}
        sma_v20 = {s: sum(h[-20:]) / 20.0 for s, h in vol_hist.items() if len(h) >= 20}
        vol_60 = {}
        for s, h in ret_hist.items():
            if len(h) >= 20:
                win = h[-60:]
                vol_60[s] = statistics.stdev(win) if len(win) >= 2 else 0.0

        ranked = sorted(adtv_20.keys(), key=lambda s: adtv_20[s], reverse=True)
        ranks = {s: i + 1 for i, s in enumerate(ranked)}

        day_flagged = set()
        day_flags_objs = []
        for sym, m in day_data.items():
            rk = ranks.get(sym, 99999)
            adtv = adtv_20.get(sym, 0.0)
            sv = sma_v20.get(sym, 0.0)
            if not (101 <= rk <= 500 and adtv >= 50000000.0):
                continue
            if (sym, d) in excluded_ca:
                continue
            vr = (m["vol"] / sv) if sv > 0 else 0.0
            if 4.0 <= m["pct_chg"] <= 15.0 and vr >= 2.0:
                if idx - last_flag_idx.get(sym, -999) > 5:
                    fobj = {
                        "date": d,
                        "symbol": sym,
                        "adtv": adtv,
                        "vol60": vol_60.get(sym, 0.0),
                        "log_close": math.log(m["close"]),
                        "close": m["close"],
                        "pct_chg": m["pct_chg"],
                        "vol_ratio": vr,
                        "in_nifty500": sym in nifty500,
                    }
                    raw_flags.append(fobj)
                    day_flags_objs.append(fobj)
                    day_flagged.add(sym)
                    last_flag_idx[sym] = idx

        # Eligible controls for date d
        ctrl_pool = []
        for sym in ranked:
            rk = ranks[sym]
            if 101 <= rk <= 500 and adtv_20[sym] >= 50000000.0:
                if sym in day_data and sym not in day_flagged and (sym, d) not in excluded_ca and ctrl_usage[sym] < cap_c:
                    ctrl_pool.append({
                        "symbol": sym,
                        "adtv": adtv_20[sym],
                        "vol60": vol_60.get(sym, 0.0),
                        "log_close": math.log(day_data[sym]["close"]),
                    })

        used_today = set()
        for fobj in day_flags_objs:
            fa = fobj["adtv"]
            fv = fobj["vol60"]
            # Matching tolerance: +/- 20% on 20-day ADTV and +/- 20% on 60-day volatility
            cands = [
                c for c in ctrl_pool
                if c["symbol"] not in used_today
                and c["symbol"] != fobj["symbol"]
                and (0.80 * fa <= c["adtv"] <= 1.20 * fa)
                and (fv == 0.0 or (0.80 * fv <= c["vol60"] <= 1.20 * fv))
            ]
            if cands:
                # Nearest neighbor in standardized (adtv, vol60) relative distance
                cands.sort(key=lambda c: ((c["adtv"] - fa) / fa) ** 2 + (((c["vol60"] - fv) / fv) ** 2 if fv > 0 else 0.0))
                ch = cands[0]
                used_today.add(ch["symbol"])
                ctrl_usage[ch["symbol"]] += 1
                matched_pairs.append((fobj, ch))
            else:
                unmatched_flags += 1

    eff_days = len(regular_2022) - 20
    flags_by_date = Counter(f["date"] for f in raw_flags)
    daily_counts = sorted(flags_by_date.get(d, 0) for d in regular_2022[20:])
    mean_f = sum(daily_counts) / len(daily_counts)
    median_f = daily_counts[len(daily_counts) // 2]
    p90_f = daily_counts[int(len(daily_counts) * 0.90)]
    max_f = daily_counts[-1]
    top5 = flags_by_date.most_common(5)
    top5_sum = sum(c for _, c in top5)
    sym_counts = Counter(f["symbol"] for f in raw_flags)
    n500_cnt = sum(1 for f in raw_flags if f["in_nifty500"])

    # Covariate SMDs on matched pairs
    smd_turn = compute_smd([p[0]["adtv"] for p in matched_pairs], [p[1]["adtv"] for p in matched_pairs])
    smd_vol = compute_smd([p[0]["vol60"] for p in matched_pairs], [p[1]["vol60"] for p in matched_pairs])
    smd_lcls = compute_smd([p[0]["log_close"] for p in matched_pairs], [p[1]["log_close"] for p in matched_pairs])

    lines = []
    lines.append("=" * 118)
    lines.append(f"DATA COMPLETENESS (2021-2025) & FULL-YEAR 2022 DRY COUNT V2 (ZERO HARDCODING) | COMMIT: {head_commit}")
    lines.append("=" * 118)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {script_sha}\n")

    lines.append("1. PER-YEAR TRADING CALENDAR, HOLIDAY JSON & SOURCE AVAILABILITY AUDIT (2021-2025):")
    lines.append("-" * 118)
    lines.append(f"{'Year':<5} | {'Wkdays':<6} | {'Holiday JSON':<16} | {'Exp':<4} | {'Cached':<6} | {'Legacy':<7} | {'sec_bhav':<8} | {'UDDiP':<7} | {'MTO':<7} | {'CA API'}")
    lines.append("-" * 118)
    for r in source_rows:
        lines.append(
            f"{r['year']:<5} | {r['weekdays']:<6} | {r['hol_str']:<16} | {r['exp_str']:<4} | "
            f"{r['local_cached']:<6} | {r['leg']:<7} | {r['sec']:<8} | {r['udd']:<7} | {r['mto']:<7} | {r['ca_count']}"
        )
    lines.append("-" * 118)
    lines.append("NOTE ON COMPLETENESS:")
    lines.append("  - ONLY 2022 (248 genuine files) and 2024 (246 UDDiP zips) are downloaded locally for the full year.")
    lines.append("  - 2021, 2023, and 2025 have 20-date availability probes ONLY (NOT full-year local archives yet).")
    lines.append("  - data/nse_holidays_2021/2022/2023.json do NOT exist in repo yet; earlier commit 05b4246 hardcoded lists")
    lines.append("    (including Saturday 2025-06-07 as a weekday holiday). That hardcoded table is RETRACTED.")
    lines.append("  - Pre-registered gate: Any year with >2% missing sessions (~5 days/yr) fails completeness once Stage 1a downloads full archives.\n")

    lines.append("2. LOCAL CACHE VERIFICATION — 2022 (sec_bhavdata) & 2024 (UDDiP):")
    lines.append("-" * 118)
    lines.append(f"2022 Cache: {len(files_2022)} files -> {len(genuine_2022)} genuine trading dates ({len(regular_2022)} regular + {len(genuine_2022)-len(regular_2022)} partial Muhurat 2022-10-24), {len(dupes_2022)} duplicate holiday files.")
    for req_d, fd, nrows in xlsx_dates:
        lines.append(f"  - XLSX-in-CSV anomaly detected: sec_bhav_{req_d.strftime('%d%m%Y')}.csv is XLSX zip; internal DATE1={fd}, EQ rows={nrows}")
    lines.append(f"2022 Duplicate/Holiday Files (DATE1 != requested date): {', '.join(f'{a.isoformat()}(->{b.isoformat() if b else None})' for a, b in sorted(dupes_2022))}")
    lines.append(f"2022 Genuine Dates Absent from Earlier 105-Session Run (after 2022-05-31): {len(missing_after_may31_2022)} sessions ({missing_after_may31_2022[0]} to {missing_after_may31_2022[-1]})")
    lines.append(f"  Full missing-after-May-31 list (ISO):")
    for i in range(0, len(missing_after_may31_2022), 10):
        lines.append("    " + ", ".join(d.isoformat() for d in missing_after_may31_2022[i:i+10]))
    lines.append(f"2024 Cache: {len(files_2024)} UDDiP zips; non-holiday weekdays missing: {len(missing_2024)} ({missing_2024}); cached holiday/partial sessions: {hols24_on_cache}\n")

    lines.append(f"3. FULL-YEAR 2022 DRY COUNT REDO ({len(regular_2022)} REGULAR SESSIONS, {eff_days} EFFECTIVE POST-WARMUP):")
    lines.append("-" * 118)
    lines.append("Filters: EQ-only, ADTV_20d >= Rs 5 Cr, rank 101-500, ex-date +/-2d exclusion (SPLIT/BONUS/RIGHTS), 5-day cooldown,")
    lines.append("         2022-10-24 Muhurat excluded, r_day in [+4.0%, +15.0%], vol_ratio >= 2.0x. (Note: no split price adjustment applied")
    lines.append("         to rolling vol/turnover inside this dry count; full adjuster runs in Stage 1a.)")
    lines.append(f"Total Raw Flags (2022 Full Year): {len(raw_flags)}")
    lines.append(f"Flags/Date: Mean={mean_f:.2f}, Median={median_f:.1f}, P90={p90_f:.1f}, Max={max_f}")
    lines.append(f"Top 5 Dates Share: {top5_sum}/{len(raw_flags)} ({top5_sum/len(raw_flags)*100:.1f}%)")
    for d, cnt in top5:
        lines.append(f"  {d.isoformat()}: {cnt} flags")
    lines.append(f"Unique Flagged Symbols: {len(sym_counts)} (mean {len(raw_flags)/len(sym_counts):.2f}, max {max(sym_counts.values())} flags/symbol)")
    lines.append(f"Nifty 500 Constituent Share: {n500_cnt}/{len(raw_flags)} ({n500_cnt/len(raw_flags)*100:.1f}%)\n")

    lines.append("4. ACTUAL NEAREST-NEIGHBOR MATCHING (CAP C=3, +/-20% ADTV & +/-20% VOL60 TOLERANCE; NO SECTOR MATCH YET):")
    lines.append("-" * 118)
    lines.append(f"Matched Pairs (all raw flags): {len(matched_pairs)}/{len(raw_flags)} ({len(matched_pairs)/len(raw_flags)*100:.1f}%) | Unmatched: {unmatched_flags}")
    lines.append(f"Unique Controls Used: {len(ctrl_usage)} (max uses/symbol: {max(ctrl_usage.values()) if ctrl_usage else 0})")
    lines.append(f"Covariate Balance SMDs (gate < 0.10):")
    lines.append(f"  - 20d ADTV:     SMD = {smd_turn:+.4f} ({'PASS' if abs(smd_turn) < 0.10 else 'FAIL'})")
    lines.append(f"  - 60d Vol:      SMD = {smd_vol:+.4f} ({'PASS' if abs(smd_vol) < 0.10 else 'FAIL'})")
    lines.append(f"  - log(Close):   SMD = {smd_lcls:+.4f} ({'PASS' if abs(smd_lcls) < 0.10 else 'FAIL'})")
    lines.append("=" * 118)

    out_text = "\n".join(lines)
    print(out_text)

    out_file = os.path.join(BASE_DIR, "output", "audit", f"data_completeness_and_full_2022_v2_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)

    clusters = {
        "commit": head_commit,
        "output_file": os.path.relpath(out_file, BASE_DIR),
        "output_sha256": sha256_file(out_file),
        "regular_sessions_2022": len(regular_2022),
        "effective_sessions_2022": eff_days,
        "raw_flags_2022": len(raw_flags),
        "matched_pairs_2022": len(matched_pairs),
        "flags_per_date_counts": [cnt for _, cnt in flags_by_date.items()],
        "flags_per_symbol_counts": [cnt for _, cnt in sym_counts.items()],
    }
    cl_path = os.path.join(BASE_DIR, "output", "audit", "dry_count_2022_clusters.json")
    with open(cl_path, "w", encoding="utf-8") as fp:
        json.dump(clusters, fp, indent=2)
    print(f"\nSaved: {out_file} (SHA-256: {clusters['output_sha256']})")
    print(f"Saved: {cl_path}")


if __name__ == "__main__":
    run()
