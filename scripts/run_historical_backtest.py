"""
Historical Event Study & Backtest Harness (scripts/run_historical_backtest.py)
Phase 5b — Stage 1a Implementation (Pure Price / Volume / Corporate Action Matching):
  - ZERO announcements accessed in Stage 1a.
  - ZERO forward outcomes evaluated in Stage 1a.
  - Handles sec_bhavdata (2021-2023, CSV + XLSX-zip with strict DATE1 == requested date)
    and UDDiP (2024-2025, zip with strict TradDt == requested date).
  - Applies backwards split/bonus adjustment to prices AND volumes BEFORE computing
    SMA20(V), Vol60, ADTV20, and daily returns (plus excludes ex-date +/-2 trading days
    for SPLIT, BONUS, and RIGHTS).
  - Enforces 10-trading-day per-symbol cooldown (prevents overlapping [T+1, T+10] windows).
  - 1:1 nearest-neighbor matching on same date T within +/-20% ADTV20 and +/-20% Vol60,
    no same-date reuse, Cap C = 3 control uses per symbol per calendar year.
  - Full 2021-2025 Stage 1a remains locked behind output/backtest/lock.json;
    --rehearse-2022 runs the authorized 2022 rehearsal only.
"""

import argparse
import csv
import datetime
import hashlib
import io
import json
import math
import os
import re
import statistics
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from config import setup_logging
from corporate_actions import parse_action_purpose
from holidays import parse_date

logger = setup_logging("backtest_stage1a")

CACHE_BHAV_ROOT = os.path.join(BASE_DIR, "output", "cache", "bhavcopy")
CACHE_CA_YEAR_DIR = os.path.join(BASE_DIR, "output", "cache", "corporate_actions_yearly")
CACHE_ISIN_DIR = os.path.join(BASE_DIR, "output", "cache", "isin_maps")
DEFAULT_NIFTY500_PATH = os.path.join(BASE_DIR, "data", "nifty500.csv")


def is_equity_isin(isin: Optional[str]) -> bool:
    """Keep ordinary equity shares only: INE* with security-type '01' at [7:9].
    Excludes INF* funds/ETFs, IN9* DVRs/PP, INE*25* REITs, INE*23* InvITs, NCDs ('07'), and blanks."""
    s = (isin or "").strip().upper()
    return len(s) == 12 and s.startswith("INE") and s[7:9] == "01"


def load_year_isin_map(year: int) -> Dict[str, Dict[str, str]]:
    """Load cached date-keyed symbol -> ISIN map for sec_bhavdata years (2021-2023)."""
    p = os.path.join(CACHE_ISIN_DIR, f"isin_{year}.json")
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as fp:
            return json.load(fp)
    return {}

KNOWN_WEEKDAY_MUHURAT = {
    date(2021, 11, 4),
    date(2022, 10, 24),
    date(2024, 11, 1),
    date(2025, 10, 21),
}

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nseindia.com/",
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_xlsx_sec_bhav(path: str) -> Tuple[Optional[date], Dict[str, Dict[str, float]]]:
    """Parse an XLSX-formatted sec_bhavdata file using stdlib zipfile + ElementTree."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))
        ws = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        rows = []
        for row_el in ws.findall(".//m:sheetData/m:row", ns):
            vals = {}
            for c in row_el.findall("m:c", ns):
                col = re.sub(r"\d+", "", c.attrib.get("r", ""))
                v_el = c.find("m:v", ns)
                if v_el is None or v_el.text is None:
                    vals[col] = ""
                elif c.attrib.get("t") == "s":
                    vals[col] = shared[int(v_el.text)]
                else:
                    vals[col] = v_el.text
            rows.append(vals)
    if not rows:
        return None, {}
    header = {col: v.strip() for col, v in rows[0].items()}
    found_date = None
    stocks: Dict[str, Dict[str, float]] = {}
    for r in rows[1:]:
        rec = {header[col]: r.get(col, "").strip() for col in header if col in r}
        if found_date is None and rec.get("DATE1"):
            raw_d = rec["DATE1"]
            try:
                found_date = datetime.datetime.strptime(raw_d, "%d-%b-%Y").date()
            except ValueError:
                try:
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
                        "vol": vol,
                        "turnover": turnover,
                    }
            except (ValueError, TypeError):
                pass
    return found_date, stocks


def parse_csv_sec_bhav(path: str) -> Tuple[Optional[date], Dict[str, Dict[str, float]]]:
    """Parse a CSV sec_bhavdata_full file (EQ series only)."""
    found_date = None
    stocks: Dict[str, Dict[str, float]] = {}
    with open(path, "r", encoding="utf-8", errors="ignore") as fp:
        reader = csv.DictReader(fp)
        for raw in reader:
            rec = {k.strip(): v.strip() for k, v in raw.items() if k and v is not None}
            if found_date is None and rec.get("DATE1"):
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
                            "vol": vol,
                            "turnover": turnover,
                        }
                except (ValueError, TypeError):
                    pass
    return found_date, stocks


def parse_uddip_zip(path: str) -> Tuple[Optional[date], Dict[str, Dict[str, float]]]:
    """Parse a UDDiP bhavcopy zip (CM segment, EQ series only)."""
    found_date = None
    stocks: Dict[str, Dict[str, float]] = {}
    with zipfile.ZipFile(path) as zf:
        name = zf.namelist()[0]
        with zf.open(name) as fp:
            reader = csv.DictReader(io.TextIOWrapper(fp, encoding="utf-8"))
            for row in reader:
                if found_date is None and row.get("TradDt"):
                    try:
                        found_date = date.fromisoformat(row["TradDt"].strip())
                    except ValueError:
                        pass
                if row.get("Sgmt") == "CM" and row.get("SctySrs") == "EQ":
                    sym = (row.get("TckrSymb") or "").strip()
                    try:
                        cls_p = float(row.get("ClsPric", 0))
                        prv_p = float(row.get("PrvsClsgPric", 0))
                        vol = float(row.get("TtlTradgVol", 0))
                        turnover = float(row.get("TtlTrfVal", 0))
                        if prv_p > 0 and cls_p > 0:
                            stocks[sym] = {
                                "close": cls_p,
                                "prev_close": prv_p,
                                "vol": vol,
                                "turnover": turnover,
                                "isin": (row.get("ISIN") or "").strip().upper(),
                            }
                    except (ValueError, TypeError):
                        pass
    return found_date, stocks


def load_year_bhavcopy(year: int, exclude_partial: bool = True) -> Tuple[List[date], Dict[date, Dict[str, Dict[str, float]]], List[Tuple[date, Optional[date]]]]:
    """
    Load all genuine EQ trading sessions for `year` from local cache.
    Strictly rejects any file whose internal DATE1/TradDt != requested date.
    Returns (sorted_dates, data_by_date, rejected_duplicates).
    """
    yr_dir = os.path.join(CACHE_BHAV_ROOT, str(year))
    if not os.path.isdir(yr_dir):
        raise FileNotFoundError(f"Bhavcopy cache missing for {year}: {yr_dir}")

    data_by_date: Dict[date, Dict[str, Dict[str, Any]]] = {}
    rejected: List[Tuple[date, Optional[date]]] = []
    isin_map = load_year_isin_map(year) if year < 2024 else {}

    for fname in sorted(os.listdir(yr_dir)):
        fpath = os.path.join(yr_dir, fname)
        if year >= 2024 and fname.endswith(".zip"):
            req_d = datetime.datetime.strptime(fname.replace("bhav_", "").replace(".zip", ""), "%Y%m%d").date()
            found_d, stocks = parse_uddip_zip(fpath)
        elif year < 2024 and fname.endswith(".csv"):
            req_d = datetime.datetime.strptime(fname.replace("sec_bhav_", "").replace(".csv", ""), "%d%m%Y").date()
            with open(fpath, "rb") as fp:
                magic = fp.read(4)
            if magic == b"PK\x03\x04":
                found_d, stocks = parse_xlsx_sec_bhav(fpath)
            else:
                found_d, stocks = parse_csv_sec_bhav(fpath)
            day_isins = isin_map.get(req_d.isoformat(), {})
            for sym, rec in stocks.items():
                rec["isin"] = day_isins.get(sym, "")
        else:
            continue

        if found_d != req_d:
            rejected.append((req_d, found_d))
            continue
        if exclude_partial and req_d in KNOWN_WEEKDAY_MUHURAT:
            continue
        data_by_date[req_d] = stocks

    return sorted(data_by_date.keys()), data_by_date, rejected


def load_or_fetch_yearly_corporate_actions(year: int) -> List[Dict[str, Any]]:
    """Load cached yearly corporate actions JSON (or fetch from NSE API and cache)."""
    os.makedirs(CACHE_CA_YEAR_DIR, exist_ok=True)
    cpath = os.path.join(CACHE_CA_YEAR_DIR, f"ca_{year}.json")
    if os.path.exists(cpath):
        with open(cpath, "r", encoding="utf-8") as fp:
            return json.load(fp)

    url = f"https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=01-01-{year}&to_date=31-12-{year}"
    s = requests.Session()
    s.headers.update(NSE_HEADERS)
    s.get("https://www.nseindia.com", timeout=10)
    r = s.get(url, timeout=15)
    r.raise_for_status()
    raw_items = r.json()
    parsed = []
    for it in raw_items:
        sym = (it.get("symbol") or "").strip()
        ex_str = (it.get("exDate") or "").strip()
        purpose = (it.get("subject") or it.get("purpose") or "").strip()
        if not sym or not ex_str or ex_str == "-":
            continue
        try:
            ex_d = datetime.datetime.strptime(ex_str, "%d-%b-%Y").date()
        except ValueError:
            continue
        act_type, ratio = parse_action_purpose(purpose)
        if act_type in ("SPLIT", "BONUS", "RIGHTS"):
            parsed.append({
                "symbol": sym,
                "ex_date": ex_d.isoformat(),
                "action_type": act_type,
                "ratio": ratio,
                "purpose": purpose,
            })
    with open(cpath, "w", encoding="utf-8") as fp:
        json.dump(parsed, fp, indent=2)
    return parsed


def apply_split_bonus_adjustment(
    dates: List[date],
    data_by_date: Dict[date, Dict[str, Dict[str, float]]],
    actions: List[Dict[str, Any]],
) -> Tuple[Dict[date, Dict[str, Dict[str, float]]], int]:
    """
    Backwards-adjust raw EQ prices AND volumes for verified SPLIT/BONUS events
    with ratio > 1.0 BEFORE computing SMA20(V), Vol60, ADTV20, and returns.
    Includes continuity guard so already-adjusted series are never double-adjusted.
    Note: Turnover = close * vol is mathematically invariant under split/bonus adjustment,
    so raw `turnover` (INR traded value) is preserved verbatim.
    Returns (adjusted_data_by_date, num_applied_actions).
    """
    # Group candidate SPLIT/BONUS actions by symbol
    sb_by_sym: Dict[str, List[Tuple[date, float]]] = defaultdict(list)
    for a in actions:
        if a.get("action_type") in ("SPLIT", "BONUS") and float(a.get("ratio", 1.0)) > 1.0:
            sb_by_sym[a["symbol"]].append((date.fromisoformat(a["ex_date"]), float(a["ratio"])))

    # Deep copy only dicts we adjust (faster than deepcopy on whole year)
    adj_data: Dict[date, Dict[str, Dict[str, float]]] = {
        d: {s: dict(m) for s, m in smap.items()} for d, smap in data_by_date.items()
    }
    applied_count = 0

    for sym, evs in sb_by_sym.items():
        # Collect chronological trading dates where sym traded
        sym_dates = [d for d in dates if sym in adj_data[d]]
        if not sym_dates:
            continue
        evs_sorted = sorted(evs, key=lambda x: x[0])

        # Filter to events that show a genuine unadjusted price discontinuity
        valid_evs: List[Tuple[date, float]] = []
        for ex_d, ratio in evs_sorted:
            ex_idx = next((i for i, d in enumerate(sym_dates) if d >= ex_d), None)
            if ex_idx is not None and ex_idx > 0:
                c_pre = adj_data[sym_dates[ex_idx - 1]][sym]["close"]
                c_ex = adj_data[sym_dates[ex_idx]][sym]["close"]
                if c_pre > 0 and c_ex > 0:
                    raw_ratio = c_pre / c_ex
                    if ratio >= 1.3 and abs(raw_ratio - 1.0) < abs(raw_ratio - ratio):
                        # Already adjusted or no discontinuity -> skip to prevent double adjustment
                        continue
            valid_evs.append((ex_d, ratio))

        if not valid_evs:
            continue

        # Walk backwards: adjust every candle strictly before an event's ex_date,
        # AND adjust `prev_close` on the first candle on/after ex_date if raw PREV_CLOSE is unadjusted.
        cum_factor = 1.0
        ev_ptr = len(valid_evs) - 1
        # Track the first trading candle on/after each event's ex_date
        ex_first_candle_ratios: Dict[date, float] = {}
        for ex_d, ratio in valid_evs:
            first_d = next((sd for sd in sym_dates if sd >= ex_d), None)
            if first_d is not None:
                ex_first_candle_ratios[first_d] = ex_first_candle_ratios.get(first_d, 1.0) * ratio

        for d in reversed(sym_dates):
            # Step cum_factor BEFORE adjusting d for any events whose ex_date is strictly AFTER d
            while ev_ptr >= 0 and d < valid_evs[ev_ptr][0]:
                cum_factor *= valid_evs[ev_ptr][1]
                applied_count += 1
                ev_ptr -= 1

            rec = adj_data[d][sym]
            if cum_factor > 1.0:
                rec["close"] = rec["close"] / cum_factor
                rec["prev_close"] = rec["prev_close"] / cum_factor
                rec["vol"] = rec["vol"] * cum_factor

            # If d is the first trading candle on/after an ex_date, check if exchange PREV_CLOSE
            # is still raw/unadjusted (common in sec_bhavdata_full) and adjust it if so.
            r_ev = ex_first_candle_ratios.get(d)
            if r_ev is not None and r_ev > 1.0 and rec["close"] > 0 and rec["prev_close"] > 0:
                raw_pr = rec["prev_close"] / rec["close"]
                if abs(raw_pr / r_ev - 1.0) < abs(raw_pr - 1.0):
                    rec["prev_close"] = rec["prev_close"] / r_ev

    return adj_data, applied_count


def compute_smd(vals_t: List[float], vals_c: List[float]) -> float:
    if len(vals_t) < 2 or len(vals_c) < 2:
        return 0.0
    mt = statistics.mean(vals_t)
    mc = statistics.mean(vals_c)
    vt = statistics.variance(vals_t)
    vc = statistics.variance(vals_c)
    pooled_sd = math.sqrt((vt + vc) / 2.0)
    return (mt - mc) / pooled_sd if pooled_sd > 0 else 0.0


def run_stage1a_on_dataset(
    dates: List[date],
    raw_data_by_date: Dict[date, Dict[str, Dict[str, Any]]],
    actions: List[Dict[str, Any]],
    nifty500_symbols: Set[str],
    apply_splits: bool = True,
    cooldown_days: int = 10,
    min_pct: float = 4.0,
    max_pct: float = 15.0,
    min_vol_ratio: float = 2.0,
    rank_low: int = 101,
    rank_high: int = 500,
    min_adtv_inr: float = 50_000_000.0,
    adtv_tol: float = 0.20,
    vol_tol: float = 0.20,
    control_cap_per_year: int = 3,
    ca_window_days: int = 2,
    exclude_today_baseline: bool = True,
    require_equity_isin: bool = True,
    unexplained_jump_pct: float = 35.0,
    unexplained_excl_days: int = 60,
) -> Dict[str, Any]:
    """
    Pure Stage 1a engine: detects flags, matches controls, reports covariate SMDs
    and unmatched characteristics. ZERO announcements, ZERO forward outcomes.
    - Equities-only (INE*, isin[7:9]=='01', series EQ) applied BEFORE turnover ranking.
    - exclude_today_baseline=True matches live main:scanner.py (prior 20 sessions excluding T).
    - Any unexplained |adj close-to-close return| > 35% day excludes that symbol for next 60 sessions.
    """
    # Filter to equity-only ISINs BEFORE split adjustment, ranking, and signals
    excluded_non_equity: Dict[int, Set[str]] = defaultdict(set)
    if require_equity_isin:
        filt_raw: Dict[date, Dict[str, Dict[str, Any]]] = {}
        for d in dates:
            day_out: Dict[str, Dict[str, Any]] = {}
            for sym, m in raw_data_by_date[d].items():
                if is_equity_isin(m.get("isin")):
                    day_out[sym] = m
                else:
                    excluded_non_equity[d.year].add(sym)
            filt_raw[d] = day_out
    else:
        filt_raw = raw_data_by_date

    if apply_splits:
        data_by_date, applied_splits = apply_split_bonus_adjustment(dates, filt_raw, actions)
    else:
        data_by_date, applied_splits = filt_raw, 0

    date_idx = {d: i for i, d in enumerate(dates)}
    excluded_ca: Set[Tuple[str, date]] = set()
    ca_near_dates: Set[Tuple[str, date]] = set()
    for a in actions:
        if a.get("action_type") not in ("SPLIT", "BONUS", "RIGHTS"):
            continue
        ex_d = date.fromisoformat(a["ex_date"])
        idx = date_idx.get(ex_d)
        if idx is None:
            idx = next((i for i, dd in enumerate(dates) if dd >= ex_d), None)
        if idx is None:
            continue
        for off in range(-ca_window_days, ca_window_days + 1):
            ni = idx + off
            if 0 <= ni < len(dates):
                excluded_ca.add((a["symbol"], dates[ni]))
        for off in range(-5, 6):
            ni = idx + off
            if 0 <= ni < len(dates):
                ca_near_dates.add((a["symbol"], dates[ni]))

    # Pre-scan for unexplained |adjusted close-to-close return| > unexplained_jump_pct
    excluded_jump: Set[Tuple[str, date]] = set()
    unexplained_jump_events: List[Dict[str, Any]] = []
    if unexplained_jump_pct > 0 and unexplained_excl_days > 0:
        prev_cls_map: Dict[str, float] = {}
        for idx, d in enumerate(dates):
            for sym, m in data_by_date[d].items():
                pc = prev_cls_map.get(sym)
                c = m["close"]
                if pc is not None and pc > 0 and c > 0:
                    adj_r = (c - pc) / pc * 100.0
                    if abs(adj_r) > unexplained_jump_pct and (sym, d) not in ca_near_dates:
                        unexplained_jump_events.append({
                            "date": d.isoformat(),
                            "year": d.year,
                            "symbol": sym,
                            "isin": m.get("isin", ""),
                            "adj_ret_pct": round(adj_r, 2),
                        })
                        for k in range(idx, min(len(dates), idx + unexplained_excl_days + 1)):
                            excluded_jump.add((sym, dates[k]))
                prev_cls_map[sym] = c

    turn_hist: Dict[str, List[float]] = defaultdict(list)
    vol_hist: Dict[str, List[float]] = defaultdict(list)
    ret_hist: Dict[str, List[float]] = defaultdict(list)
    last_flag_idx: Dict[str, int] = {}
    ctrl_usage_by_yr: Dict[int, Counter] = defaultdict(Counter)

    raw_flags_no_cd_by_yr: Counter = Counter()
    raw_flags: List[Dict[str, Any]] = []
    matched_pairs: List[Dict[str, Any]] = []
    unmatched_flags: List[Dict[str, Any]] = []
    control_candidate_syms: Set[str] = set()
    flagged_syms: Set[str] = set()

    for idx, d in enumerate(dates):
        day_data = data_by_date[d]
        for sym, m in day_data.items():
            turn_hist[sym].append(m["turnover"])
            vol_hist[sym].append(m["vol"])
            prev_c = m["prev_close"]
            pct_chg = (m["close"] - prev_c) / prev_c * 100.0 if prev_c > 0 else 0.0
            ret_hist[sym].append(pct_chg / 100.0)

        min_hist_needed = 21 if exclude_today_baseline else 20
        if idx < (20 if exclude_today_baseline else 19):
            continue

        if exclude_today_baseline:
            adtv_20 = {s: sum(turn_hist[s][-21:-1]) / 20.0 for s in day_data if len(turn_hist[s]) >= min_hist_needed}
            sma_v20 = {s: sum(vol_hist[s][-21:-1]) / 20.0 for s in day_data if len(vol_hist[s]) >= min_hist_needed}
        else:
            adtv_20 = {s: sum(h[-20:]) / 20.0 for s, h in turn_hist.items() if len(h) >= min_hist_needed}
            sma_v20 = {s: sum(h[-20:]) / 20.0 for s, h in vol_hist.items() if len(h) >= min_hist_needed}

        ranked = sorted(adtv_20.keys(), key=lambda s: adtv_20[s], reverse=True)
        ranks = {s: i + 1 for i, s in enumerate(ranked)}

        vol_60: Dict[str, float] = {}
        for rk_i in range(max(0, rank_low - 1), min(len(ranked), rank_high)):
            s = ranked[rk_i]
            win = ret_hist[s][-60:]
            nw = len(win)
            if nw >= 2:
                mw = sum(win) / nw
                ss = sum((x - mw) * (x - mw) for x in win)
                vol_60[s] = math.sqrt(ss / (nw - 1))
            else:
                vol_60[s] = 0.0

        day_flagged: Set[str] = set()
        day_flag_objs: List[Dict[str, Any]] = []

        for sym, m in day_data.items():
            rk = ranks.get(sym, 999999)
            adtv = adtv_20.get(sym, 0.0)
            sv = sma_v20.get(sym, 0.0)
            if not (rank_low <= rk <= rank_high and adtv >= min_adtv_inr):
                continue
            if (sym, d) in excluded_ca or (sym, d) in excluded_jump:
                continue
            pct_chg = ret_hist[sym][-1] * 100.0
            vr = (m["vol"] / sv) if sv > 0 else 0.0
            if min_pct <= pct_chg <= max_pct and vr >= min_vol_ratio:
                raw_flags_no_cd_by_yr[d.year] += 1
                if idx - last_flag_idx.get(sym, -999999) >= cooldown_days:
                    fobj = {
                        "date": d.isoformat(),
                        "year": d.year,
                        "symbol": sym,
                        "isin": m.get("isin", ""),
                        "pct_chg": round(pct_chg, 4),
                        "vol_ratio": round(vr, 4),
                        "close": round(m["close"], 2),
                        "log_close": math.log(m["close"]),
                        "adtv_20d": adtv,
                        "vol_60d": vol_60.get(sym, 0.0),
                        "rank": rk,
                        "in_nifty500": sym in nifty500_symbols,
                    }
                    raw_flags.append(fobj)
                    day_flag_objs.append(fobj)
                    day_flagged.add(sym)
                    flagged_syms.add(sym)
                    last_flag_idx[sym] = idx

        # Eligible control pool on date d
        ctrl_usage = ctrl_usage_by_yr[d.year]
        ctrl_pool: List[Dict[str, Any]] = []
        for sym in ranked:
            rk = ranks[sym]
            if rank_low <= rk <= rank_high and adtv_20[sym] >= min_adtv_inr:
                if sym in day_data and sym not in day_flagged and (sym, d) not in excluded_ca and (sym, d) not in excluded_jump:
                    control_candidate_syms.add(sym)
                    if ctrl_usage[sym] < control_cap_per_year:
                        ctrl_pool.append({
                            "symbol": sym,
                            "isin": day_data[sym].get("isin", ""),
                            "adtv_20d": adtv_20[sym],
                            "vol_60d": vol_60.get(sym, 0.0),
                            "close": day_data[sym]["close"],
                            "log_close": math.log(day_data[sym]["close"]),
                            "rank": rk,
                            "in_nifty500": sym in nifty500_symbols,
                        })

        used_today: Set[str] = set()
        for fobj in day_flag_objs:
            fa = fobj["adtv_20d"]
            fv = fobj["vol_60d"]
            cands = [
                c for c in ctrl_pool
                if c["symbol"] not in used_today
                and c["symbol"] != fobj["symbol"]
                and ((1.0 - adtv_tol) * fa <= c["adtv_20d"] <= (1.0 + adtv_tol) * fa)
                and (fv == 0.0 or ((1.0 - vol_tol) * fv <= c["vol_60d"] <= (1.0 + vol_tol) * fv))
            ]
            if cands:
                cands.sort(key=lambda c: ((c["adtv_20d"] - fa) / fa) ** 2 + (((c["vol_60d"] - fv) / fv) ** 2 if fv > 0 else 0.0))
                ch = cands[0]
                used_today.add(ch["symbol"])
                ctrl_usage[ch["symbol"]] += 1
                matched_pairs.append({
                    "scan_date": fobj["date"],
                    "year": fobj["year"],
                    "flag_symbol": fobj["symbol"],
                    "flag_isin": fobj["isin"],
                    "flag_pct_chg": fobj["pct_chg"],
                    "flag_vol_ratio": fobj["vol_ratio"],
                    "flag_close": fobj["close"],
                    "flag_log_close": round(fobj["log_close"], 6),
                    "flag_adtv_20d": round(fobj["adtv_20d"], 2),
                    "flag_vol_60d": round(fobj["vol_60d"], 6),
                    "flag_rank": fobj["rank"],
                    "flag_in_nifty500": int(fobj["in_nifty500"]),
                    "ctrl_symbol": ch["symbol"],
                    "ctrl_isin": ch["isin"],
                    "ctrl_close": round(ch["close"], 2),
                    "ctrl_log_close": round(ch["log_close"], 6),
                    "ctrl_adtv_20d": round(ch["adtv_20d"], 2),
                    "ctrl_vol_60d": round(ch["vol_60d"], 6),
                    "ctrl_rank": ch["rank"],
                    "ctrl_in_nifty500": int(ch["in_nifty500"]),
                })
            else:
                unmatched_flags.append(fobj)

    smd_adtv = compute_smd([p["flag_adtv_20d"] for p in matched_pairs], [p["ctrl_adtv_20d"] for p in matched_pairs])
    smd_vol = compute_smd([p["flag_vol_60d"] for p in matched_pairs], [p["ctrl_vol_60d"] for p in matched_pairs])
    smd_lcls = compute_smd([p["flag_log_close"] for p in matched_pairs], [p["ctrl_log_close"] for p in matched_pairs])
    smd_n500 = compute_smd([float(p["flag_in_nifty500"]) for p in matched_pairs], [float(p["ctrl_in_nifty500"]) for p in matched_pairs])

    return {
        "sessions": len(dates),
        "effective_sessions": max(0, len(dates) - (20 if exclude_today_baseline else 19)),
        "applied_splits": applied_splits,
        "raw_flags_no_cd_by_yr": dict(sorted(raw_flags_no_cd_by_yr.items())),
        "raw_flags": raw_flags,
        "matched_pairs": matched_pairs,
        "unmatched_flags": unmatched_flags,
        "flagged_syms": flagged_syms,
        "control_candidate_syms": control_candidate_syms,
        "universe_syms": flagged_syms | control_candidate_syms,
        "excluded_non_equity_by_yr": {y: sorted(s) for y, s in sorted(excluded_non_equity.items())},
        "unexplained_jump_events": unexplained_jump_events,
        "ctrl_usage_by_yr": {y: dict(c) for y, c in sorted(ctrl_usage_by_yr.items())},
        "smds": {
            "adtv_20d": round(smd_adtv, 4),
            "vol_60d": round(smd_vol, 4),
            "log_close": round(smd_lcls, 4),
            "in_nifty500": round(smd_n500, 4),
        },
    }


def write_pairs_csv(pairs: List[Dict[str, Any]], out_path: str) -> str:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    fields = [
        "scan_date", "year",
        "flag_symbol", "flag_isin", "flag_pct_chg", "flag_vol_ratio", "flag_close", "flag_log_close",
        "flag_adtv_20d", "flag_vol_60d", "flag_rank", "flag_in_nifty500",
        "ctrl_symbol", "ctrl_isin", "ctrl_close", "ctrl_log_close", "ctrl_adtv_20d", "ctrl_vol_60d", "ctrl_rank", "ctrl_in_nifty500",
    ]
    with open(out_path, "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=fields)
        w.writeheader()
        for p in pairs:
            w.writerow(p)
    return sha256_file(out_path)


def load_nifty500_symbols(path: str = DEFAULT_NIFTY500_PATH) -> Set[str]:
    syms: Set[str] = set()
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fp:
            for r in csv.DictReader(fp):
                s = (r.get("Symbol") or r.get("symbol") or "").strip()
                if s:
                    syms.add(s)
    return syms


class BacktestHarness:
    """
    Backwards-compatible wrapper with lock-file enforcement for full 2021-2025 runs.
    """

    def __init__(self,
                 start_date: date,
                 end_date: date,
                 is_in_sample: bool = True,
                 pre_move_window_days: int = 3,
                 forward_window_days: int = 10,
                 output_dir: Optional[str] = None):
        self.start_date = start_date
        self.end_date = end_date
        self.is_in_sample = is_in_sample
        self.pre_move_window_days = pre_move_window_days
        self.forward_window_days = forward_window_days
        self.output_dir = output_dir or os.path.join(BASE_DIR, "output", "backtest")
        os.makedirs(self.output_dir, exist_ok=True)

    def _check_lock(self) -> Dict[str, Any]:
        lock_file = os.path.join(BASE_DIR, "output", "backtest", "lock.json")
        lock_info: Dict[str, Any] = {}
        if os.path.exists(lock_file):
            with open(lock_file, "r", encoding="utf-8") as f:
                lock_info = json.load(f)
        if lock_info.get("locked", True) and not lock_info.get("override_logged", False):
            raise PermissionError(
                f"Full Stage 1a/1b/2 execution is locked behind {lock_info.get('prereg_tag', 'prereg-v9')} "
                f"lock file ({lock_file}). Explicit user approval required."
            )
        return lock_info

    def run_stage1a(self, dry_run: bool = True, allow_rehearsal_year: Optional[int] = None) -> Dict[str, Any]:
        if dry_run:
            return {
                "status": "DRY_RUN_SUCCESS",
                "stage": "1a",
                "start_date": self.start_date.isoformat(),
                "end_date": self.end_date.isoformat(),
                "announcements_accessed": False,
                "outcomes_accessed": False,
            }
        if allow_rehearsal_year is None:
            self._check_lock()
            years = list(range(self.start_date.year, self.end_date.year + 1))
        else:
            years = [allow_rehearsal_year]

        all_dates: List[date] = []
        all_raw: Dict[date, Dict[str, Dict[str, float]]] = {}
        all_actions: List[Dict[str, Any]] = []
        rejected_total: List[Tuple[date, Optional[date]]] = []

        for yr in years:
            ds, data, rej = load_year_bhavcopy(yr, exclude_partial=True)
            all_dates.extend(ds)
            all_raw.update(data)
            rejected_total.extend(rej)
            all_actions.extend(load_or_fetch_yearly_corporate_actions(yr))

        all_dates.sort()
        n500 = load_nifty500_symbols()
        res = run_stage1a_on_dataset(
            dates=all_dates,
            raw_data_by_date=all_raw,
            actions=all_actions,
            nifty500_symbols=n500,
            apply_splits=True,
            cooldown_days=10,
        )

        out_csv = (
            os.path.join(BASE_DIR, "output", f"backtest_stage1a_{allow_rehearsal_year}_rehearsal.csv")
            if allow_rehearsal_year is not None
            else os.path.join(BASE_DIR, "output", "backtest_stage1a_flags_controls.csv")
        )
        csv_sha = write_pairs_csv(res["matched_pairs"], out_csv)

        return {
            "status": "STAGE1A_REHEARSAL_DONE" if allow_rehearsal_year else "STAGE1A_DONE",
            "years": years,
            "sessions": res["sessions"],
            "effective_sessions": res["effective_sessions"],
            "rejected_duplicates": len(rejected_total),
            "applied_splits": res["applied_splits"],
            "raw_flags": len(res["raw_flags"]),
            "matched_pairs": len(res["matched_pairs"]),
            "unmatched_flags": len(res["unmatched_flags"]),
            "match_rate_pct": round(len(res["matched_pairs"]) / len(res["raw_flags"]) * 100.0, 2) if res["raw_flags"] else 0.0,
            "unique_flagged_symbols": len(res["flagged_syms"]),
            "universe_candidate_symbols": len(res["universe_syms"]),
            "smds": res["smds"],
            "output_csv": os.path.relpath(out_csv, BASE_DIR),
            "output_csv_sha256": csv_sha,
            "announcements_accessed": False,
            "outcomes_accessed": False,
        }

    def run_simulation(self, dry_run: bool = True) -> Dict[str, Any]:
        if dry_run:
            return {
                "status": "DRY_RUN_SUCCESS",
                "start_date": self.start_date.isoformat(),
                "end_date": self.end_date.isoformat(),
                "in_sample": self.is_in_sample,
                "pre_move_window": f"[T-{self.pre_move_window_days}, T]",
                "forward_window": f"[T+1, T+{self.forward_window_days}]",
                "locked": True,
            }
        self._check_lock()
        raise NotImplementedError("Stage 1b and Stage 2 remain locked pending user approval and classifier-v4 freeze.")


def main():
    parser = argparse.ArgumentParser(description="Insider Activity Scanner — Stage 1a Backtest Harness")
    parser.add_argument("--start", type=str, default="2021-01-01", help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end", type=str, default="2025-12-31", help="End date (YYYY-MM-DD)")
    parser.add_argument("--rehearse-2022", action="store_true", help="Run authorized 2022 Stage 1a rehearsal only")
    parser.add_argument("--stage1a", action="store_true", help="Run full Stage 1a (locked behind lock.json)")
    parser.add_argument("--dry-run", action="store_true", help="Validate harness config without executing")
    args = parser.parse_args()

    harness = BacktestHarness(start_date=parse_date(args.start), end_date=parse_date(args.end))
    if args.rehearse_2022:
        res = harness.run_stage1a(dry_run=False, allow_rehearsal_year=2022)
    elif args.stage1a:
        res = harness.run_stage1a(dry_run=False)
    else:
        res = harness.run_stage1a(dry_run=True)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
