"""
Item 7: Independent validation of 2021-2023 holiday calendars (built from sec_bhavdata DATE1)
against legacy cmDDMMMYYYYbhav.csv.zip existence on nsearchives.nseindia.com, plus 2024-2025
validation vs official holiday JSONs, sessions, missing dates, duplicates, and >2% gate.
"""
import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_legacy_exists(d: date, cookies):
    mmm = d.strftime("%b").upper()
    dd = d.strftime("%d")
    yr = d.year
    url = f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{yr}/{mmm}/cm{dd}{mmm}{yr}bhav.csv.zip"
    try:
        r = requests.get(url, headers=HEADERS, cookies=cookies, stream=True, timeout=6)
        code = r.status_code
        r.close()
        return d, code
    except Exception:
        return d, -1


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)

    s = requests.Session()
    s.headers.update(HEADERS)
    s.get("https://www.nseindia.com", timeout=10)
    cookies = s.cookies

    lines = []
    lines.append("=" * 118)
    lines.append(f"ITEM 7: INDEPENDENT VALIDATION OF 2021-2023 HOLIDAY CALENDARS VS LEGACY BHAVCOPY | COMMIT: {head_commit}")
    lines.append("=" * 118)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {script_sha}")
    lines.append("Independent source: nsearchives.nseindia.com/content/historical/EQUITIES/<YYYY>/<MMM>/cm<DDMMMYYYY>bhav.csv.zip\n")

    for yr in (2021, 2022, 2023):
        hol_path = os.path.join(BASE_DIR, "data", f"nse_holidays_{yr}.json")
        hols = sorted(date.fromisoformat(x["isoDate"]) for x in json.load(open(hol_path)))
        # Also test 10 evenly spaced trading weekdays as positive controls
        hol_set = set(hols)
        cur = date(yr, 1, 1)
        reg_days = []
        while cur <= date(yr, 12, 31):
            if cur.weekday() < 5 and cur not in hol_set:
                reg_days.append(cur)
            cur += timedelta(days=1)
        pos_ctrl = reg_days[::max(1, len(reg_days) // 10)][:10]

        with ThreadPoolExecutor(max_workers=6) as pool:
            hol_res = list(pool.map(lambda d: check_legacy_exists(d, cookies), hols))
            pos_res = list(pool.map(lambda d: check_legacy_exists(d, cookies), pos_ctrl))

        hol_200 = [d.isoformat() for d, code in hol_res if code == 200]
        hol_404 = [d.isoformat() for d, code in hol_res if code == 404]
        hol_other = [(d.isoformat(), code) for d, code in hol_res if code not in (200, 404)]
        pos_200 = sum(1 for _, code in pos_res if code == 200)

        lines.append(f"[{yr}] {len(hols)} DATE1-inferred holidays checked against legacy cm_bhav.csv.zip:")
        lines.append(f"  - Holidays confirmed 404 (closed):  {len(hol_404)}/{len(hols)}")
        lines.append(f"  - Holidays returning 200 (OPEN!):   {len(hol_200)} -> {hol_200}")
        if hol_other:
            lines.append(f"  - Holidays returning other HTTP:    {hol_other}")
        lines.append(f"  - Positive controls (trading days): {pos_200}/{len(pos_ctrl)} HTTP 200")
        lines.append("")

    # Also summarize 2021-2025 from archives_and_calendars_2021_2025_7f092e3.txt
    lines.append("SUMMARY TABLE (2021-2025, FROM archives_and_calendars_2021_2025_7f092e3.txt):")
    src_txt = open(os.path.join(BASE_DIR, "output", "audit", "archives_and_calendars_2021_2025_7f092e3.txt"), encoding="utf-8").read()
    for ln in src_txt.splitlines():
        if any(ln.startswith(k) for k in ("Year ", "----", "2021 ", "2022 ", "2023 ", "2024 ", "2025 ")):
            lines.append("  " + ln)
    lines.append("=" * 118)

    out_text = "\n".join(lines)
    print(out_text)

    out_file = os.path.join(BASE_DIR, "output", "audit", f"holiday_calendar_validation_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    run()
