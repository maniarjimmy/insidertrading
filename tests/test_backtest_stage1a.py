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
    )
    res10 = run_stage1a_on_dataset(
        dates, data, [], set(), apply_splits=False, cooldown_days=10,
        rank_low=1, rank_high=120, min_adtv_inr=1_000_000.0,
    )
    assert len(res5["raw_flags"]) == 3
    assert len(res10["raw_flags"]) == 2
    assert [f["date"] for f in res10["raw_flags"]] == [dates[22].isoformat(), dates[33].isoformat()]


def test_full_stage1a_respects_lock_file():
    h = BacktestHarness(date(2021, 1, 1), date(2025, 12, 31))
    with pytest.raises(PermissionError):
        h.run_stage1a(dry_run=False)
