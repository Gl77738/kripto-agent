import numpy as np
import pandas as pd
import pytest

import features
from data import drop_unclosed, summarize_book, to_frame


def frame(closes, spread=1.0):
    idx = pd.date_range("2026-01-01", periods=len(closes), freq="15min", tz="UTC")
    c = pd.Series(closes, index=idx, dtype=float)
    return pd.DataFrame({"open": c.shift(1).fillna(c.iloc[0]), "high": c + spread, "low": c - spread,
                         "close": c, "volume": 1.0}, index=idx)


def test_ema_constant_series_equals_constant():
    s = pd.Series([5.0] * 50)
    assert features.ema(s, 20).iloc[-1] == pytest.approx(5.0)


def test_ema_known_values():
    s = pd.Series([1.0, 2.0, 3.0])
    # span=3 -> alpha = 0.5: 1, 1.5, 2.25
    assert list(features.ema(s, 3)) == pytest.approx([1.0, 1.5, 2.25])


def test_rsi_bounds_and_extremes():
    up = pd.Series(np.arange(1, 40, dtype=float))
    assert features.rsi(up).iloc[-1] == pytest.approx(100.0)
    down = pd.Series(np.arange(40, 1, -1, dtype=float))
    assert features.rsi(down).iloc[-1] == pytest.approx(0.0)
    zig = pd.Series([10, 11] * 30, dtype=float)
    assert 40 < features.rsi(zig).iloc[-1] < 60


def test_atr_of_constant_range():
    df = frame([100.0] * 40, spread=1.0)  # true range = 2 every bar
    assert features.atr(df).iloc[-1] == pytest.approx(2.0)


def test_compute_has_all_columns(cfg):
    df = frame(list(np.linspace(100, 120, 300)))
    out = features.compute(df, "15m", cfg)  # 7-day window -> enough data
    for col in ["ema20", "ema50", "ema200", "ema50_slope_pct", "rsi14", "macd_hist", "atr", "atr_pct",
                "ret_1_pct", "ret_4_pct", "ret_16_pct", "vol_percentile", "volume_ratio", "dist_ema50_atr"]:
        assert col in out
    assert out["ema50_slope_pct"].iloc[-1] > 0
    assert 0 <= out["vol_percentile"].iloc[-1] <= 1


def test_drop_unclosed_removes_forming_candle():
    rows = [[0, 1, 1, 1, 1, 1], [15 * 60_000, 1, 1, 1, 1, 1]]
    df = to_frame(rows)
    out = drop_unclosed(df, "15m", now_ms=20 * 60_000)  # second candle closes at 30 min
    assert len(out) == 1


def test_book_summary():
    ob = {"bids": [[99.0, 10], [98.0, 10]], "asks": [[101.0, 5], [200.0, 5]]}
    b = summarize_book(ob, depth_pct=2.5)  # mid 100 -> 97.5 .. 102.5
    assert b["spread_bps"] == pytest.approx(200.0)
    assert b["bid_depth_eur"] == pytest.approx(990 + 980)
    assert b["ask_depth_eur"] == pytest.approx(505)
    assert b["depth_eur"] == pytest.approx(505)
