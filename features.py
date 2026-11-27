"""Indicators. All numbers are computed here; the LLM never computes indicators."""
from __future__ import annotations

import numpy as np
import pandas as pd

from utils import TF_MINUTES


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder's RSI."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = gain / loss
    out = 100 - 100 / (1 + rs)
    out[(loss == 0) & (gain > 0)] = 100.0
    return out


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def macd_hist(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.Series:
    line = ema(close, fast) - ema(close, slow)
    return line - ema(line, signal)


def rolling_percentile(s: pd.Series, window: int) -> pd.Series:
    """Fraction of the last `window` values that are <= the current value (0..1)."""
    min_p = max(10, window // 4)
    return s.rolling(window, min_periods=min_p).apply(lambda w: (w <= w[-1]).mean(), raw=True)


def compute(df: pd.DataFrame, timeframe: str, cfg: dict | None = None) -> pd.DataFrame:
    """Add indicator columns to an OHLCV frame (index = candle open time, UTC)."""
    fcfg = (cfg or {}).get("features", {})
    slope_n = fcfg.get("slope_bars", 5)
    vol_n = fcfg.get("vol_window_bars", 20)
    lookback_days = fcfg.get("vol_lookback_days", {}).get(timeframe, 30)
    pct_window = max(20, int(lookback_days * 1440 / TF_MINUTES[timeframe]))

    out = df.copy()
    c = out["close"]
    out["ema20"] = ema(c, 20)
    out["ema50"] = ema(c, 50)
    out["ema200"] = ema(c, 200)
    out["ema50_slope_pct"] = (out["ema50"] / out["ema50"].shift(slope_n) - 1) * 100
    out["rsi14"] = rsi(c, 14)
    out["macd_hist"] = macd_hist(c)
    out["atr"] = atr(out, 14)
    out["atr_pct"] = out["atr"] / c * 100
    for n in (1, 4, 16):
        out[f"ret_{n}_pct"] = (c / c.shift(n) - 1) * 100
    logret = np.log(c / c.shift(1))
    out["realized_vol"] = logret.rolling(vol_n).std()
    out["vol_percentile"] = rolling_percentile(out["realized_vol"], pct_window)
    out["volume_ratio"] = out["volume"] / out["volume"].rolling(20).mean()
    out["dist_ema50_atr"] = (c - out["ema50"]) / out["atr"]
    return out


def last_row(feat: pd.DataFrame) -> dict:
    """Latest closed candle's features as a plain dict (rounded for logging / LLM)."""
    r = feat.iloc[-1]
    d = {k: (None if pd.isna(v) else float(v)) for k, v in r.items()}
    d["time"] = feat.index[-1].isoformat()
    return d


SNAPSHOT_KEYS = [
    "close", "ema20", "ema50", "ema200", "ema50_slope_pct", "rsi14", "macd_hist",
    "atr_pct", "ret_1_pct", "ret_4_pct", "ret_16_pct", "vol_percentile",
    "volume_ratio", "dist_ema50_atr",
]


def compact(row: dict, digits: int = 4) -> dict:
    """Selected features, rounded, for the LLM snapshot."""
    return {k: (round(row[k], digits) if row.get(k) is not None else None) for k in SNAPSHOT_KEYS}
