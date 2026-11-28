import shutil
from pathlib import Path

import optimize
from utils import load_config

ROOT = Path(__file__).resolve().parents[1]


def res(score, win=80, dd=-30):
    m = {"cagr_pct": 10, "max_dd_pct": dd, "sharpe": score, "win_years_pct": win, "worst_year_pct": -20,
         "trades_per_year": 10}
    return {"D1": dict(m), "D2": dict(m), "score": score}


HIST = {"D1": None, "D2": None}


def test_small_gain_is_not_enough():
    ok, why = optimize.ok_vs(res(1.0), res(0.95), HIST)
    assert not ok and "Sharpe" in why[0]


def test_fewer_profitable_years_or_deeper_drawdown_rejected():
    assert not optimize.ok_vs(res(1.2, win=70), res(0.9, win=80), HIST)[0]
    assert not optimize.ok_vs(res(1.2, dd=-40), res(0.9, dd=-30), HIST)[0]
    assert optimize.ok_vs(res(1.2, win=85, dd=-31), res(0.9, win=80, dd=-30), HIST)[0]


def test_neighbours_move_one_step_in_one_parameter():
    c = {"lookbacks": (50, 100, 200), "vol_target": 0.4, "rebalance_band": 0.25}
    n = optimize.neighbours(c)
    assert {"lookbacks": (50, 100, 200), "vol_target": 0.3, "rebalance_band": 0.25} in n
    assert {"lookbacks": (50, 100, 200), "vol_target": 0.5, "rebalance_band": 0.25} in n
    assert all(sum(n_[k] != c[k] for k in c) == 1 for n_ in n)


def test_apply_proposal_writes_config(tmp_path):
    p = tmp_path / "config.yaml"
    shutil.copyfile(ROOT / "config.yaml", p)
    optimize.apply_proposal(str(p), {"trend.vol_target": 0.3, "trend.lookbacks": [50, 150, 250]})
    t = load_config(p)["trend"]
    assert t["vol_target"] == 0.3 and t["lookbacks"] == [50, 150, 250]
    assert t["max_position_pct"] == 0.2          # the 1/5 rule is never touched
