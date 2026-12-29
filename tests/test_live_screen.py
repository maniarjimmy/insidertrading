"""Unit tests for the shipped 14:30 IST Unexplained Movers live screen."""

import os
import sys
import tempfile
from datetime import datetime

import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from config import DISCLAIMER_TEXT, INTRADAY_VOLUME_PROGRESS_FACTOR, MIN_ADTV_INR
from db import get_recently_flagged_symbols, init_db, upsert_flag
from report import generate_report
from scanner import filter_movers
from universe import is_equity_isin


def test_is_equity_isin_live():
    assert is_equity_isin("INE117A01022") is True
    assert is_equity_isin("INF109KC1V59") is False
    assert is_equity_isin("INE041025011") is False  # REIT
    assert is_equity_isin("INE0GGX23010") is False  # InvIT
    assert is_equity_isin("IN9155A01020") is False  # DVR
    assert is_equity_isin("") is False


def test_intraday_factor_and_adtv_filter():
    assert 0.5 <= INTRADAY_VOLUME_PROGRESS_FACTOR <= 0.9
    df = pd.DataFrame([
        {"symbol": "LIQ", "pct_change": 6.0, "volume_ratio": 2.3, "adtv_20d": MIN_ADTV_INR + 100},
        {"symbol": "ILLIQ", "pct_change": 6.0, "volume_ratio": 2.5, "adtv_20d": MIN_ADTV_INR - 100},
        {"symbol": "CAP", "pct_change": 18.0, "volume_ratio": 3.0, "adtv_20d": MIN_ADTV_INR * 5},
    ])
    out = filter_movers(df)
    assert out["symbol"].tolist() == ["LIQ"]


def test_repeat_flag_suppression_5_trading_days():
    with tempfile.TemporaryDirectory() as td:
        dbp = os.path.join(td, "test.db")
        init_db(dbp)
        upsert_flag({
            "scan_date": "2026-12-23", "symbol": "RECENT", "company": "Recent Co",
            "current_price": 100.0, "prev_close": 95.0, "price_change": 5.26,
            "current_volume": 100000, "avg_volume_20d": 40000.0, "volume_ratio": 2.5,
            "score": 50.0, "status": "ACTIVE", "catalyst_state": "NONE",
            "run_type": "intraday_1430", "is_control": 0,
        }, db_path=dbp)
        upsert_flag({
            "scan_date": "2026-12-23", "symbol": "CTRL", "company": "Control Co",
            "current_price": 100.0, "prev_close": 99.0, "price_change": 1.0,
            "current_volume": 40000, "avg_volume_20d": 40000.0, "volume_ratio": 1.0,
            "score": 0.0, "status": "ACTIVE", "catalyst_state": "NONE",
            "run_type": "intraday_1430", "is_control": 1,
        }, db_path=dbp)
        rec = get_recently_flagged_symbols(days=5, as_of_date="2026-12-29", db_path=dbp)
        assert "RECENT" in rec
        assert "CTRL" not in rec


def test_report_contains_unexplained_movers_and_disclaimer(monkeypatch, tmp_path):
    import report as rpt
    monkeypatch.setattr(rpt, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(rpt, "get_hit_rate_stats", lambda: {
        "flagged_precision": 0, "flagged_catalysts": 0, "flagged_evaluated": 0,
        "control_precision": 0, "control_catalysts": 0, "control_evaluated": 0,
        "lift": 0, "avg_fwd_ret_10d": 0, "avg_excess_ret_10d": 0, "score_buckets": {},
    })
    monkeypatch.setattr(rpt, "get_recent_resolved_flags", lambda limit=15: [])
    s_df = pd.DataFrame([
        {"symbol": "AAA", "company": "AAA Ltd", "industry": "IT", "current_price": 200.0,
         "pct_change": 5.5, "current_volume": 500000, "volume_ratio": 2.4, "catalyst_state": "NONE", "headlines": "", "news_source": "NO_NEWS"},
        {"symbol": "BBB", "company": "BBB Ltd", "industry": "Auto", "current_price": 300.0,
         "pct_change": 6.1, "current_volume": 700000, "volume_ratio": 2.8, "catalyst_state": "UNCLEAR", "headlines": "Update", "news_source": "NSE_FILING"},
        {"symbol": "YESBANK", "company": "Yes Bank Ltd.", "industry": "Finance", "current_price": 20.0,
         "pct_change": 5.0, "current_volume": 9000000, "volume_ratio": 3.5, "catalyst_state": "EXCHANGE_QUERY",
         "headlines": "The Exchange has sought clarification from Yes Bank Limited with respect to spurt in volume.", "news_source": "NSE_FILING"},
    ])
    p = generate_report(
        s_df, pd.DataFrame(), 250, 3, datetime(2026, 12, 29, 14, 30),
        data_meta={"last_bar_ist": "2026-12-29 14:15 IST", "delay_minutes": 40.0, "volume_factor": 0.69, "stale_warning": True},
    )
    html = open(p, encoding="utf-8").read()
    assert "Unexplained Movers Scanner" in html
    assert DISCLAIMER_TEXT in html
    assert "EXCHANGE_QUERY" in html and "Exchange has queried unusual movement" in html
    assert "Stale Data Warning" in html
    assert "UNCLEAR" in html and "NONE" in html


def test_nonzero_median_volume_baseline_and_min_sessions():
    from scanner import compute_volume_baseline
    # 16 valid non-zero sessions + 4 zeros -> ignores zeros, takes median of 16
    s_ok = pd.Series([0, 0, 0, 0] + [100] * 8 + [200] * 8)
    assert compute_volume_baseline(s_ok, min_valid=15) == 150.0
    # Only 14 valid non-zero sessions -> returns None (symbol dropped)
    s_drop = pd.Series([0] * 6 + [100] * 14)
    assert compute_volume_baseline(s_drop, min_valid=15) is None


def test_intraday_volume_curve_ist():
    from config import get_intraday_volume_factor
    assert get_intraday_volume_factor(datetime(2026, 12, 29, 9, 30)) == 0.12
    assert get_intraday_volume_factor(datetime(2026, 12, 29, 14, 30)) == 0.70
    assert get_intraday_volume_factor(datetime(2026, 12, 29, 14, 17)) == 0.69
    assert get_intraday_volume_factor(datetime(2026, 12, 29, 15, 30)) == 1.00


def test_exchange_query_detection_yesbank():
    from news import is_exchange_query
    assert is_exchange_query(
        "Clarification sought",
        "The Exchange has sought clarification from Yes Bank Limited with respect to news item.",
    ) is True
    assert is_exchange_query("Reply to Clarification Sought", "Reply submitted.") is True
    assert is_exchange_query("Spurt in Volume", "Volume clarification.") is True
    assert is_exchange_query("News Verification", "Clarification regarding media report.") is True
    assert is_exchange_query("Order Win", "Company bags Rs 500 Cr contract.") is False

