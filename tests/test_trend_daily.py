import numpy as np
import pandas as pd
import pytest

from trend_daily import Params, simulate, stats, target_weights


def series(prices):
    idx = pd.date_range("2020-01-01", periods=len(prices), freq="D", tz="UTC")
    p = pd.Series(prices, index=idx, dtype=float)
    return pd.DataFrame({"open": p, "high": p, "low": p, "close": p, "volume": 1.0}, index=idx)


def test_signal_long_above_sma_cash_or_short_below():
    up = series(np.linspace(100, 200, 50))
    down = series(np.linspace(200, 100, 50))
    p = Params(sma=10, vol_target=None)
    assert target_weights(up, p).iloc[-1] == 1.0
    assert target_weights(down, p).iloc[-1] == 0.0
    assert target_weights(down, Params(sma=10, vol_target=None, mode="long_short")).iloc[-1] == -1.0


def test_vol_scaling_never_levers():
    df = series(100 * np.exp(np.cumsum(np.full(80, 0.001))))   # very calm uptrend
    w = target_weights(df, Params(sma=10, vol_target=0.4, max_scale=1.0))
    assert w.dropna().max() <= 1.0


def test_no_lookahead_jump_is_not_captured():
    # flat, then a one-day jump: the rule can only react after it has seen the jump
    prices = [100.0] * 30 + [150.0] * 30
    res = simulate({"X": series(prices)}, Params(sma=5, vol_target=None, fee_per_side=0, slippage=0))
    eq = res["equity"]
    assert eq.loc[:"2020-01-31"].iloc[-1] == pytest.approx(1.0)   # nothing gained from the jump itself


def test_buy_and_hold_matches_price_minus_entry_cost():
    df = series(np.linspace(100, 200, 40))
    res = simulate({"X": df}, Params(mode="buy_hold", vol_target=None, fee_per_side=0.0026, slippage=0.0005))
    # held from the first open to the last open
    expected = (200 / 100) * (1 - 0.0031 / 1.0031)   # the whole capital is invested net of the fee
    assert res["equity"].iloc[-1] == pytest.approx(expected, rel=1e-6)


def test_short_pays_borrow_cost_in_flat_market():
    df = series([100.0] * 40)
    base = Params(sma=5, mode="long_short", vol_target=None, fee_per_side=0, slippage=0)
    # price == SMA -> close > SMA is false -> short the whole time after warm-up
    cheap = simulate({"X": df}, Params(**{**base.__dict__, "borrow_cost_per_day": 0.0}))
    costly = simulate({"X": df}, Params(**{**base.__dict__, "borrow_cost_per_day": 0.001}))
    assert cheap["equity"].iloc[-1] == pytest.approx(1.0)
    assert costly["equity"].iloc[-1] < 1.0
    assert stats(costly)["max_dd_pct"] < 0
