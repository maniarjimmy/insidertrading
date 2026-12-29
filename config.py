"""
Insider Activity Scanner — Configuration
All tuneable parameters and system paths are centralized here.
"""

import logging
import os
import sys
from typing import List

# ── Stock Universe ──────────────────────────────────────────────────────────
UNIVERSE_FILE = os.path.join(os.path.dirname(__file__), "data", "nifty500.csv")
RANK_START = 210   # inclusive
RANK_END = 500     # inclusive (NIFTY 500 covers up to rank 500)
EQUITY_SERIES_ONLY = True      # keep series == "EQ" only
EQUITY_ISIN_PREFIX = "INE"     # keep ordinary equity ISINs (INE*, type '01')

# ── Scanner Thresholds ──────────────────────────────────────────────────────
MIN_PCT_CHANGE = 4.0       # minimum price % change to flag (positive only)
MAX_PCT_CHANGE = 15.0      # ignore moves > this % (likely circuit / operator pump)
MIN_VOLUME_RATIO = 2.0     # (today volume) / (expected volume vs 20-day median non-zero vol)
VOLUME_HISTORY_DAYS = 45   # calendar days to fetch for computing 20-day baseline (>=21 trading days)
MIN_VALID_VOLUME_SESSIONS = 15          # require >= 15 non-zero volume sessions in prior 20; else drop
INTRADAY_VOLUME_PROGRESS_FACTOR = 0.70  # fallback cumulative share of daily vol traded by 14:30 IST
STALE_BAR_WARNING_MINUTES = 30          # warn in report if latest yfinance bar is older than 30 min
MIN_ADTV_INR = 50_000_000.0             # liquidity floor: 20-day ADTV >= Rs 5 Cr
REPEAT_FLAG_SUPPRESSION_DAYS = 5        # suppress repeat flags for same symbol within N trading days

# Cumulative share of full-day NSE EQ volume typically traded by IST time (15-min steps).
# Note: NSE quotes from Yahoo Finance can be delayed by ~15 minutes; the scanner applies
# the factor matching the timestamp of the latest bar actually received.
INTRADAY_VOLUME_CURVE_IST = {
    "09:30": 0.12,
    "09:45": 0.19,
    "10:00": 0.25,
    "10:15": 0.30,
    "10:30": 0.35,
    "10:45": 0.39,
    "11:00": 0.43,
    "11:15": 0.46,
    "11:30": 0.49,
    "11:45": 0.52,
    "12:00": 0.54,
    "12:15": 0.56,
    "12:30": 0.58,
    "12:45": 0.60,
    "13:00": 0.61,
    "13:15": 0.63,
    "13:30": 0.65,
    "13:45": 0.66,
    "14:00": 0.68,
    "14:15": 0.69,
    "14:30": 0.70,
    "14:45": 0.76,
    "15:00": 0.83,
    "15:15": 0.91,
    "15:30": 1.00,
}


def get_intraday_volume_factor(ist_dt) -> float:
    """Return cumulative expected volume fraction for an IST datetime (15-min steps)."""
    hhmm = ist_dt.strftime("%H:%M")
    if hhmm <= "09:30":
        return INTRADAY_VOLUME_CURVE_IST["09:30"]
    if hhmm >= "15:30":
        return 1.00
    keys = sorted(INTRADAY_VOLUME_CURVE_IST.keys())
    # Pick the latest 15-min bucket <= hhmm
    chosen = keys[0]
    for k in keys:
        if k <= hhmm:
            chosen = k
        else:
            break
    return INTRADAY_VOLUME_CURVE_IST[chosen]

# ── Branding & Legal Disclaimer ─────────────────────────────────────────────
APP_NAME = "Unexplained Movers Scanner"
DISCLAIMER_TEXT = (
    "Statistical screen only. Not evidence of wrongdoing. Not investment advice."
)

# ── News Verification ──────────────────────────────────────────────────────
NEWS_LOOKBACK_HOURS = 24   # search window for news articles
NEWS_SEARCH_DELAY = 2.0    # seconds between Google News requests (rate limit)
NEWS_MAX_RESULTS = 5       # max articles to retrieve per stock

# ── Scheduling ──────────────────────────────────────────────────────────────
SCAN_TIME = "14:30"        # IST — 2:30 PM (market closes at 3:30 PM)

# ── Output & Persistent Storage (Phase 1) ────────────────────────────────────
OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "output")
DB_PATH = os.path.join(OUTPUT_DIR, "scanner.db")
DB_SQL_DUMP_PATH = os.path.join(OUTPUT_DIR, "scanner.sql")
HOLIDAYS_FILE = os.path.join(os.path.dirname(__file__), "data", "nse_holidays_2026.json")

# Master CSV Export Files
SUSPICIOUS_MASTER_CSV = os.path.join(OUTPUT_DIR, "suspicious_master.csv")
NEWS_DRIVEN_MASTER_CSV = os.path.join(OUTPUT_DIR, "news_driven_master.csv")
UNEXPLAINED_MASTER_CSV = os.path.join(OUTPUT_DIR, "unexplained_master.csv")

# ── Outcome Tracking & Hit Rate (Phase 1) ────────────────────────────────────
TRACKING_HORIZONS: List[int] = [1, 2, 3, 5, 10]    # Trading day evaluation horizons (T+N)
TRACKING_MIN_DAYS = 1                             # Flags older than 1 trading day
TRACKING_MAX_DAYS = 15                            # Flags younger than 15 trading days
CONTROL_SAMPLE_SIZE = 10                          # Unflagged control group stocks per scan

# Primary benchmark ticker for abnormal returns (Nifty Midcap 150), with fallbacks
BENCHMARK_TICKERS: List[str] = ["NIFTYMIDCAP150.NS", "^CRSLDX", "^NSEI"]
DEFAULT_BENCHMARK = "NIFTYMIDCAP150.NS"

# Material corporate announcements vs routine disclosures
MATERIAL_ANNOUNCEMENT_KEYWORDS: List[str] = [
    "financial result",
    "financial results",
    "board meeting",
    "dividend",
    "acquisition",
    "merger",
    "amalgamation",
    "takeover",
    "order win",
    "award of contract",
    "contract win",
    "fund raise",
    "fund raising",
    "qip",
    "preferential issue",
    "rights issue",
    "bonus issue",
    "credit rating",
    "commercial production",
    "regulatory approval",
    "usfda",
    "fda approval",
    "patent",
    "joint venture",
    "demerger",
    "expansion",
    "strategic alliance",
    "allotment of shares",
]

ROUTINE_ANNOUNCEMENT_KEYWORDS: List[str] = [
    "loss of share certificate",
    "loss of share certificates",
    "duplicate share certificate",
    "newspaper publication",
    "newspaper advertisement",
    "investor presentation",
    "earnings call transcript",
    "audio recording",
    "compliance certificate",
    "shareholding pattern",
    "closure of trading window",
    "trading window closure",
    "annual general meeting",
    "agm",
    "egm",
    "secretarial audit",
    "clarification on price movement",
    "change in directors",
    "resignation",
    "re-appointment",
]

# ── Network & Resiliency ────────────────────────────────────────────────────
REQUEST_MAX_RETRIES = 3
REQUEST_BACKOFF_FACTOR = 1.5
REQUEST_TIMEOUT = 12

# ── yfinance Batch Settings ─────────────────────────────────────────────────
BATCH_SIZE = 20            # stocks per yfinance batch request
BATCH_DELAY = 1.0          # seconds between batches

# ── Logging Setup ───────────────────────────────────────────────────────────
def setup_logging(name: str = "scanner", level: int = logging.INFO) -> logging.Logger:
    """Centralized logger configuration with clean timestamped formatting."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        logger.setLevel(level)
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level)
        formatter = logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger
