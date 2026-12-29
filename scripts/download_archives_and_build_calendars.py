"""
Download full 2021, 2023, and 2025 NSE EOD bhavcopy archives, verify existing
2022 and 2024 caches with strict in-file DATE1 / TradDt validation (handling
XLSX-in-CSV files and rejecting duplicate holiday copies), and build
data/nse_holidays_2021/2022/2023.json strictly from archive existence.
"""
import csv
import datetime
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

CACHE_ROOT = os.path.join(BASE_DIR, "output", "cache", "bhavcopy")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}

# Known Diwali Laxmi Pujan Muhurat Trading partial sessions on weekdays (excluded from regular count)
KNOWN_WEEKDAY_MUHURAT = {
    date(2021, 11, 4),
    date(2022, 10, 24),
    date(2024, 11, 1),
    date(2025, 10, 21),
}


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


def extract_date1_from_xlsx(path: str):
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    try:
        with zipfile.ZipFile(path) as zf:
            shared = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.findall("m:si", ns):
                    shared.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))
            ws = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
            rows = ws.findall(".//m:sheetData/m:row", ns)
            if len(rows) < 2:
                return None
            # Header
            hdr = {}
            for c in rows[0].findall("m:c", ns):
                col = re.sub(r"\d+", "", c.attrib.get("r", ""))
                v = c.find("m:v", ns)
                if v is not None and v.text is not None:
                    hdr[col] = (shared[int(v.text)] if c.attrib.get("t") == "s" else v.text).strip()
            dcol = next((col for col, name in hdr.items() if name == "DATE1"), None)
            if not dcol:
                return None
            for c in rows[1].findall("m:c", ns):
                col = re.sub(r"\d+", "", c.attrib.get("r", ""))
                if col == dcol:
                    v = c.find("m:v", ns)
                    if v is None or v.text is None:
                        return None
                    raw = (shared[int(v.text)] if c.attrib.get("t") == "s" else v.text).strip()
                    try:
                        return datetime.datetime.strptime(raw, "%d-%b-%Y").date()
                    except ValueError:
                        return date(1899, 12, 30) + timedelta(days=int(float(raw)))
    except Exception:
        return None
    return None


def extract_date1_from_sec_bhav(path: str):
    """Return (internal_date, fmt) where fmt is 'csv' or 'xlsx'."""
    with open(path, "rb") as fp:
        magic = fp.read(4)
    if magic == b"PK\x03\x04":
        return extract_date1_from_xlsx(path), "xlsx"
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fp:
            reader = csv.DictReader(fp)
            for row in reader:
                for k, v in row.items():
                    if k and k.strip() == "DATE1" and v and v.strip():
                        return datetime.datetime.strptime(v.strip(), "%d-%b-%Y").date(), "csv"
    except Exception:
        pass
    return None, "csv"


def extract_traddt_from_uddip_zip(path: str):
    try:
        with zipfile.ZipFile(path) as zf:
            name = zf.namelist()[0]
            with zf.open(name) as fp:
                reader = csv.DictReader(io.TextIOWrapper(fp, encoding="utf-8"))
                for row in reader:
                    td = (row.get("TradDt") or "").strip()
                    if td:
                        return date.fromisoformat(td), "uddip_zip"
    except Exception:
        pass
    return None, "uddip_zip"


def download_sec_bhav_day(year: int, d: date, cookies):
    yr_dir = os.path.join(CACHE_ROOT, str(year))
    os.makedirs(yr_dir, exist_ok=True)
    dmy = d.strftime("%d%m%Y")
    dest = os.path.join(yr_dir, f"sec_bhav_{dmy}.csv")
    if os.path.exists(dest) and os.path.getsize(dest) > 1000:
        return d, dest, "cached"
    url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{dmy}.csv"
    for attempt in range(3):
        try:
            r = requests.get(url, headers=HEADERS, cookies=cookies, timeout=10)
            if r.status_code == 200 and len(r.content) > 1000:
                with open(dest, "wb") as fp:
                    fp.write(r.content)
                return d, dest, "downloaded"
            if r.status_code == 404:
                return d, None, "404"
            time.sleep(0.3 * (attempt + 1))
        except Exception:
            time.sleep(0.4 * (attempt + 1))
    return d, None, "failed"


def download_uddip_day(year: int, d: date, cookies):
    yr_dir = os.path.join(CACHE_ROOT, str(year))
    os.makedirs(yr_dir, exist_ok=True)
    ymd = d.strftime("%Y%m%d")
    dest = os.path.join(yr_dir, f"bhav_{ymd}.zip")
    if os.path.exists(dest) and os.path.getsize(dest) > 1000:
        return d, dest, "cached"
    url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
    for attempt in range(3):
        try:
            r = requests.get(url, headers=HEADERS, cookies=cookies, timeout=10)
            if r.status_code == 200 and len(r.content) > 1000:
                with open(dest, "wb") as fp:
                    fp.write(r.content)
                return d, dest, "downloaded"
            if r.status_code == 404:
                return d, None, "404"
            time.sleep(0.3 * (attempt + 1))
        except Exception:
            time.sleep(0.4 * (attempt + 1))
    return d, None, "failed"


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)

    # Bootstrap NSE session cookies once
    s = requests.Session()
    s.headers.update(HEADERS)
    try:
        s.get("https://www.nseindia.com", timeout=10)
    except Exception:
        pass
    cookies = s.cookies

    summary = {}
    for yr in (2021, 2022, 2023, 2024, 2025):
        wks = get_weekdays(yr)
        use_uddip = yr >= 2024
        print(f"Processing {yr} ({len(wks)} weekdays, source={'UDDiP' if use_uddip else 'sec_bhavdata'})...", flush=True)

        fn = download_uddip_day if use_uddip else download_sec_bhav_day
        dl_counts = {"cached": 0, "downloaded": 0, "404": 0, "failed": 0}
        genuine = []
        dupes = []
        xlsx_files = []
        not_found = []
        failed = []

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda d: fn(yr, d, cookies), wks))

        for d, path, status in sorted(results, key=lambda x: x[0]):
            dl_counts[status] += 1
            if not path:
                if status == "404":
                    not_found.append(d)
                else:
                    failed.append(d)
                continue
            if use_uddip:
                ind, fmt = extract_traddt_from_uddip_zip(path)
            else:
                ind, fmt = extract_date1_from_sec_bhav(path)
                if fmt == "xlsx":
                    xlsx_files.append((d, ind, os.path.basename(path)))
            if ind == d:
                genuine.append(d)
            else:
                dupes.append((d, ind))

        # Holidays = weekdays that are NOT genuine sessions (404, dupe, or failed)
        hol_set = sorted(set(wks) - set(genuine))
        regular = [d for d in genuine if d not in KNOWN_WEEKDAY_MUHURAT]
        partial = [d for d in genuine if d in KNOWN_WEEKDAY_MUHURAT]

        # Build holiday JSON for 2021-2023 if missing
        hol_json_path = os.path.join(BASE_DIR, "data", f"nse_holidays_{yr}.json")
        hol_diff_note = ""
        if yr <= 2023:
            entries = []
            for hd in hol_set:
                entries.append({
                    "tradingDate": hd.strftime("%d-%b-%Y"),
                    "isoDate": hd.isoformat(),
                    "weekDay": hd.strftime("%A"),
                    "description": "EXCHANGE_CLOSED (inferred from bhavcopy DATE1 existence)",
                })
            with open(hol_json_path, "w", encoding="utf-8") as fp:
                json.dump(entries, fp, indent=2)
            hol_diff_note = f"WROTE {os.path.relpath(hol_json_path, BASE_DIR)} ({len(entries)} holidays)"
        else:
            with open(hol_json_path, "r", encoding="utf-8") as fp:
                existing = {date.fromisoformat(x["isoDate"]) for x in json.load(fp) if date.fromisoformat(x["isoDate"]).weekday() < 5}
            in_json_but_open = sorted(existing - set(hol_set))
            closed_not_in_json = sorted(set(hol_set) - existing)
            hol_diff_note = f"vs existing JSON: open_on_holiday={ [x.isoformat() for x in in_json_but_open] }, closed_not_in_json={ [x.isoformat() for x in closed_not_in_json] }"

        # Completeness gate (>2% missing sessions relative to non-holiday weekdays)
        missing_dates = failed  # HTTP failures (not 404/dupe holidays)
        miss_pct = (len(missing_dates) / len(genuine) * 100.0) if genuine else 100.0
        gate = "PASS" if miss_pct <= 2.0 else "FAIL"

        summary[yr] = {
            "weekdays": len(wks),
            "source": "UDDiP" if use_uddip else "sec_bhavdata",
            "dl_counts": dl_counts,
            "genuine": len(genuine),
            "regular": len(regular),
            "partial": [d.isoformat() for d in partial],
            "holidays": len(hol_set),
            "holiday_list": [d.isoformat() for d in hol_set],
            "dupes": [(a.isoformat(), b.isoformat() if b else None) for a, b in dupes],
            "xlsx": [(a.isoformat(), b.isoformat() if b else None, fn_) for a, b, fn_ in xlsx_files],
            "failed": [d.isoformat() for d in failed],
            "not_found_404": [d.isoformat() for d in not_found],
            "miss_pct": miss_pct,
            "gate": gate,
            "hol_diff_note": hol_diff_note,
        }
        print(f"  {yr}: genuine={len(genuine)} (reg={len(regular)}, partial={len(partial)}), dupes={len(dupes)}, 404={len(not_found)}, failed={len(failed)}, xlsx={len(xlsx_files)}, gate={gate}", flush=True)

    lines = []
    lines.append("=" * 118)
    lines.append(f"FULL ARCHIVE VERIFICATION (2021-2025) & HOLIDAY CALENDARS | COMMIT: {head_commit}")
    lines.append("=" * 118)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {script_sha}")
    lines.append("Validation: Every sec_bhavdata file checked for in-file DATE1 == requested date (CSV + XLSX-zip);")
    lines.append("            every UDDiP zip checked for internal TradDt == requested date. Duplicates rejected.\n")

    lines.append(f"{'Year':<5} | {'Source':<12} | {'Wkdays':<6} | {'Genuine':<7} | {'Reg':<4} | {'Part':<4} | {'Hols':<4} | {'Dupes':<5} | {'404':<4} | {'Fail':<4} | {'XLSX':<4} | {'Gate'}")
    lines.append("-" * 118)
    for yr in (2021, 2022, 2023, 2024, 2025):
        s_ = summary[yr]
        lines.append(
            f"{yr:<5} | {s_['source']:<12} | {s_['weekdays']:<6} | {s_['genuine']:<7} | {s_['regular']:<4} | "
            f"{len(s_['partial']):<4} | {s_['holidays']:<4} | {len(s_['dupes']):<5} | {len(s_['not_found_404']):<4} | "
            f"{len(s_['failed']):<4} | {len(s_['xlsx']):<4} | {s_['gate']} ({s_['miss_pct']:.2f}%)"
        )
    lines.append("-" * 118)

    for yr in (2021, 2022, 2023, 2024, 2025):
        s_ = summary[yr]
        lines.append(f"\n[{yr}] {s_['hol_diff_note']}")
        lines.append(f"  Partial/Muhurat sessions: {s_['partial']}")
        lines.append(f"  Failed (HTTP != 200/404): {s_['failed']}")
        if s_["xlsx"]:
            lines.append(f"  XLSX-in-CSV files:        {s_['xlsx']}")
        if s_["dupes"]:
            lines.append(f"  Rejected duplicates ({len(s_['dupes'])}): " + ", ".join(f"{a}(->{b})" for a, b in s_["dupes"]))
        if s_["not_found_404"]:
            lines.append(f"  404 dates ({len(s_['not_found_404'])}): " + ", ".join(s_["not_found_404"]))
        lines.append(f"  All non-trading weekdays ({s_['holidays']}): " + ", ".join(s_["holiday_list"]))

    lines.append("=" * 118)
    out_text = "\n".join(lines)
    print(out_text)

    out_file = os.path.join(BASE_DIR, "output", "audit", f"archives_and_calendars_2021_2025_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    run()
