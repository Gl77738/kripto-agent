"""Deterministic entry and exit rules ("pullback in trend", 15m). No LLM here."""
from __future__ import annotations

import pandas as pd

from utils import round_trip_cost_pct


def entry_signal(symbol: str, feat15: pd.DataFrame, f1h: dict, env_ok: bool, ask: float, cfg: dict) -> dict | None:
    """Return a signal dict, a rejected signal (status='rejected'), or None if no setup.

    feat15 holds only CLOSED 15m candles with indicator columns.
    """
    if not env_ok or len(feat15) < 2:
        return None
    s, r = cfg["strategy"], cfg["risk"]
    last, prev = feat15.iloc[-1], feat15.iloc[-2]
    window = feat15.iloc[-s["pullback_lookback"]:]

    if last[["ema20", "ema50", "atr", "rsi14"]].isna().any():
        return None
    touched = bool((window["low"] <= window["ema20"]).any())
    reclaim = last["close"] > last["ema20"] and last["close"] > prev["high"]
    rsi_ok = s["rsi_min"] <= last["rsi14"] <= s["rsi_max"]
    not_extended = last["dist_ema50_atr"] <= s["max_dist_ema50_atr"]
    if not (touched and reclaim and rsi_ok and not_extended):
        return None

    atr = float(last["atr"])
    entry = float(ask)
    stop = entry - s["stop_atr"] * atr
    target = entry + s["target_atr"] * atr
    reason = (
        f"pullback na EMA20, RSI {last['rsi14']:.1f}, ATR {last['atr_pct']:.2f} %, "
        f"1h trend {f1h.get('ema50_slope_pct', 0):+.2f} %"
    )
    sig = {
        "symbol": symbol, "side": "buy", "entry": entry, "stop": stop, "target": target,
        "atr": atr, "reason": reason, "status": "ok", "reject_reason": None,
        "candle_time": feat15.index[-1].isoformat(),
    }
    potential_pct = (target - entry) / entry * 100
    need = r["cost_multiple"] * round_trip_cost_pct(r)
    if potential_pct < need:
        sig["status"] = "rejected"
        sig["reject_reason"] = f"premajhen potencial glede na stroške ({potential_pct:.2f} % < {need:.2f} %)"
    return sig


def intrabar_exit(pos: dict, o: float, h: float, l: float, cfg: dict) -> tuple[float, str, str] | None:
    """Check stop/target against one candle's open/high/low.

    Returns (fill_price, kind, reason) or None. Mutates pos['stop'] for the
    breakeven move AFTER exits are checked (conservative). If both stop and
    target are inside the same candle, the stop wins.
    """
    stop, target = pos["stop"], pos["target"]
    if o <= stop:
        return o, "stop", f"stop-loss z gapom (odprtje {o:.6g} pod stopom)"
    if l <= stop:
        kind = "breakeven" if pos.get("breakeven") else "stop"
        label = "breakeven stop" if pos.get("breakeven") else f"stop-loss ({cfg['strategy']['stop_atr']} ATR)"
        return stop, kind, label
    if h >= target:
        return target, "target", f"cilj dosežen ({cfg['strategy']['target_atr']} ATR)"

    s, r = cfg["strategy"], cfg["risk"]
    if not pos.get("breakeven") and h - pos["entry_price"] >= s["breakeven_trigger_atr"] * pos["atr"]:
        be = pos["entry_price"] * (1 + round_trip_cost_pct(r) / 100)
        if be > pos["stop"]:
            pos["stop"] = be
            pos["breakeven"] = True
    return None


def close_exit(pos: dict, last15: pd.Series, bars_held: int, cfg: dict) -> tuple[str, str] | None:
    """Exits evaluated at a 15m close. Returns (kind, reason) or None."""
    if bars_held >= cfg["strategy"]["time_exit_bars"]:
        return "time", f"časovni izhod po {bars_held} svečah (4 ure) brez stopa ali cilja"
    if pd.notna(last15["ema50"]) and last15["close"] < last15["ema50"]:
        return "ema50", "zaprtje 15m pod EMA50"
    return None
