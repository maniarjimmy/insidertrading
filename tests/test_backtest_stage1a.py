"""
Unit tests for Stage 1a pure price/volume/corporate-action matching harness
(scripts/run_historical_backtest.py). Zero network, zero announcements, zero outcomes.
"""

from datetime import date, timedelta
import os
import sys
import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from run_historical_backtest import (
    BacktestHarness,
    apply_split_bonus_adjustment,
    is_equity_isin,
    run_stage1a_on_dataset,
)


def _synth_market(n_days=40, n_syms=120):
    dates = [date(2022, 1, 3) + timedelta(days=i) for i in range(n_days)]
    data = {}
    for i, d in enumerate(dates):
        day = {}
        for s in range(n_syms):
            sym = f"SYM{s:03d}"
            # Make rank order deterministic: SYM000 highest ADTV, SYM119 lowest
            base_turn = (n_syms - s + 50) * 1_000_000.0
            close = 100.0 + (i % 3) * 0.5
            vol = 100_000.0
            day[sym] = {
                "close": close,
                "prev_close": 100.0,
                "vol": vol,
                "turnover": base_turn,
            }
        data[d] = day
    return dates, data


def test_split_bonus_adjustment_adjusts_price_and_volume():
    dates = [date(2022, 1, 3), date(2022, 1, 4), date(2022, 1, 5), date(2022, 1, 6)]
    data = {
        dates[0]: {"ABC": {"close": 1000.0, "prev_close": 1000.0, "vol": 1000.0, "turnover": 1_000_000.0}},
        dates[1]: {"ABC": {"close": 1000.0, "prev_close": 1000.0, "vol": 1000.0, "turnover": 1_000_000.0}},
        dates[2]: {"ABC": {"close": 200.0, "prev_close": 200.0, "vol": 5000.0, "turnover": 1_000_000.0}},
        dates[3]: {"ABC": {"close": 204.0, "prev_close": 200.0, "vol": 5200.0, "turnover": 1_060_800.0}},
    }
    actions = [{"symbol": "ABC", "ex_date": dates[2].isoformat(), "action_type": "SPLIT", "ratio": 5.0}]
    adj, cnt = apply_split_bonus_adjustment(dates, data, actions)
    assert cnt == 1
    assert adj[dates[0]]["ABC"]["close"] == pytest.approx(200.0)
    assert adj[dates[0]]["ABC"]["vol"] == pytest.approx(5000.0)
    assert adj[dates[0]]["ABC"]["turnover"] == pytest.approx(1_000_000.0)  # turnover invariant
    # Ex-date and post-ex-date stay raw
    assert adj[dates[2]]["ABC"]["close"] == pytest.approx(200.0)
    assert adj[dates[2]]["ABC"]["vol"] == pytest.approx(5000.0)


def test_split_adjustment_noops_on_already_adjusted():
    dates = [date(2022, 1, 3), date(2022, 1, 4)]
    data = {
        dates[0]: {"XYZ": {"close": 200.0, "prev_close": 200.0, "vol": 5000.0, "turnover": 1_000_000.0}},
        dates[1]: {"XYZ": {"close": 202.0, "prev_close": 200.0, "vol": 5100.0, "turnover": 1_030_200.0}},
    }
    actions = [{"symbol": "XYZ", "ex_date": dates[1].isoformat(), "action_type": "SPLIT", "ratio": 5.0}]
    adj, cnt = apply_split_bonus_adjustment(dates, data, actions)
    assert cnt == 0
    assert adj[dates[0]]["XYZ"]["close"] == pytest.approx(200.0)


def test_cooldown_10_days_suppresses_repeat_flags():
    dates, data = _synth_market(n_days=40, n_syms=120)
    # Trigger SYM050 on day 22, day 27 (5d later), and day 33 (11d later)
    for idx in (22, 27, 33):
        data[dates[idx]]["SYM050"]["close"] = 108.0
        data[dates[idx]]["SYM050"]["prev_close"] = 100.0
        data[dates[idx]]["SYM050"]["vol"] = 300_000.0

    res5 = run_stage1a_on_dataset(
        dates, data, [], set(), apply_splits=False, cooldown_days=5,
        rank_low=1, rank_high=120, min_adtv_inr=1_000_000.0,
        exclude_today_baseline=False, require_equity_isin=False,
    )
    res10 = run_stage1a_on_dataset(
        dates, data, [], set(), apply_splits=False, cooldown_days=10,
        rank_low=1, rank_high=120, min_adtv_inr=1_000_000.0,
        exclude_today_baseline=False, require_equity_isin=False,
    )
    assert len(res5["raw_flags"]) == 3
    assert len(res10["raw_flags"]) == 2
    assert [f["date"] for f in res10["raw_flags"]] == [dates[22].isoformat(), dates[33].isoformat()]


def test_is_equity_isin_filters_etfs_reits_invits_dvrs():
    assert is_equity_isin("INE358U01012") is True     # ordinary equity
    assert is_equity_isin("INF109KC1V59") is False    # ETF
    assert is_equity_isin("INF204KB18W4") is False    # Liquid ETF
    assert is_equity_isin("INE041025011") is False    # REIT ('25')
    assert is_equity_isin("INE0GGX23010") is False    # InvIT ('23')
    assert is_equity_isin("INE219X07223") is False    # NCD ('07')
    assert is_equity_isin("IN9155A01020") is False    # DVR ('IN9')
    assert is_equity_isin("") is False


def test_unexplained_jump_excludes_next_60_sessions():
    dates, data = _synth_market(n_days=50, n_syms=120)
    # Unexplained -50% jump on SYM050 at day 25 (no corporate action)
    data[dates[25]]["SYM050"]["close"] = 50.0
    data[dates[25]]["SYM050"]["prev_close"] = 100.0
    # Candidate flag on day 35 (within next 60 sessions) MUST be suppressed
    data[dates[35]]["SYM050"]["close"] = 55.0
    data[dates[35]]["SYM050"]["prev_close"] = 50.0
    data[dates[35]]["SYM050"]["vol"] = 500_000.0
    res = run_stage1a_on_dataset(
        dates, data, [], set(), apply_splits=False, cooldown_days=10,
        rank_low=1, rank_high=120, min_adtv_inr=1_000_000.0,
        require_equity_isin=False, unexplained_jump_pct=35.0, unexplained_excl_days=60,
    )
    assert len(res["unexplained_jump_events"]) >= 1
    assert all(f["symbol"] != "SYM050" for f in res["raw_flags"])


def test_exclude_today_baseline_matches_live_scanner():
    # Day 20 has 100k prior vol and 205k today vol -> ratio 2.05 (excl T) vs 1.95 (incl T)
    dates, data = _synth_market(n_days=25, n_syms=120)
    data[dates[21]]["SYM050"]["close"] = 108.0
    data[dates[21]]["SYM050"]["prev_close"] = 100.0
    data[dates[21]]["SYM050"]["vol"] = 205_000.0
    res_excl = run_stage1a_on_dataset(
        dates, data, [], set(), apply_splits=False, rank_low=1, rank_high=120,
        min_adtv_inr=1_000_000.0, exclude_today_baseline=True, require_equity_isin=False,
    )
    res_incl = run_stage1a_on_dataset(
        dates, data, [], set(), apply_splits=False, rank_low=1, rank_high=120,
        min_adtv_inr=1_000_000.0, exclude_today_baseline=False, require_equity_isin=False,
    )
    assert len(res_excl["raw_flags"]) == 1
    assert len(res_incl["raw_flags"]) == 0


def test_full_stage1a_respects_lock_file():
    h = BacktestHarness(date(2021, 1, 1), date(2025, 12, 31))
    with pytest.raises(PermissionError):
        h.run_stage1a(dry_run=False)


def test_split_adjustment_handles_trading_gap_and_unadjusted_prev_close():
    # Mirrors SBC (2022) suspended across ex_date 2022-02-22 + sec_bhavdata raw PREV_CLOSE
    dates = [date(2022, 1, 11), date(2022, 1, 12), date(2022, 3, 29)]
    data = {
        dates[0]: {"GAP": {"close": 200.0, "prev_close": 200.0, "vol": 100.0, "turnover": 20_000.0}},
        dates[1]: {"GAP": {"close": 180.0, "prev_close": 200.0, "vol": 100.0, "turnover": 18_000.0}},
        dates[2]: {"GAP": {"close": 9.2, "prev_close": 180.0, "vol": 2000.0, "turnover": 18_400.0}},
    }
    actions = [
        {"symbol": "GAP", "ex_date": "2022-02-22", "action_type": "SPLIT", "ratio": 10.0},
        {"symbol": "GAP", "ex_date": "2022-02-22", "action_type": "BONUS", "ratio": 2.0},
    ]
    adj, cnt = apply_split_bonus_adjustment(dates, data, actions)
    assert cnt == 2
    assert adj[dates[0]]["GAP"]["close"] == pytest.approx(10.0)
    assert adj[dates[1]]["GAP"]["close"] == pytest.approx(9.0)  # t-01 MUST be adjusted!
    assert adj[dates[1]]["GAP"]["vol"] == pytest.approx(2000.0)
    assert adj[dates[2]]["GAP"]["close"] == pytest.approx(9.2)
    assert adj[dates[2]]["GAP"]["prev_close"] == pytest.approx(9.0)  # raw PREV_CLOSE fixed!

