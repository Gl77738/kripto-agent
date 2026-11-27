"""Is the market environment suitable for opening new positions?

Entries are allowed only when ALL conditions hold; otherwise the agent only
manages open positions.

Note on the ATR condition: the specification literally reads
``ATR% >= cost_multiple * round_trip_cost_pct``. With the default costs that is
3 * 0.62 % = 1.86 %, which is above ``max_atr_pct`` (1.5 %), so the environment
could never be suitable. We therefore require that the move to the target
(``target_atr`` ATRs) covers ``cost_multiple`` times the round-trip cost, the
same test the entry rule applies:
``target_atr * ATR% >= cost_multiple * round_trip_cost_pct``.
"""
from __future__ import annotations

from utils import round_trip_cost_pct


def _missing(*vals) -> bool:
    return any(v is None for v in vals)


def evaluate(f15: dict, f1h: dict, f4h: dict, book: dict | None, state: dict, cfg: dict) -> tuple[bool, list[str]]:
    """Return (suitable, reasons). Reasons list every failed condition (Slovenian)."""
    r, s = cfg["risk"], cfg["strategy"]
    reasons: list[str] = []

    if _missing(f1h.get("close"), f1h.get("ema50"), f1h.get("ema50_slope_pct")):
        reasons.append("premalo podatkov 1h")
    elif not (f1h["close"] > f1h["ema50"] and f1h["ema50_slope_pct"] > 0):
        reasons.append(f"1h trend ni navzgor (naklon EMA50 {f1h['ema50_slope_pct']:+.2f} %)")

    if _missing(f4h.get("close"), f4h.get("ema200"), f4h.get("ema50_slope_pct")):
        reasons.append("premalo podatkov 4h")
    elif not (f4h["close"] > f4h["ema200"] or f4h["ema50_slope_pct"] > 0):
        reasons.append("4h pod EMA200 in naklon EMA50 ni pozitiven")

    atr_pct = f15.get("atr_pct")
    rt = round_trip_cost_pct(r)
    if atr_pct is None:
        reasons.append("premalo podatkov 15m")
    else:
        min_atr = r["cost_multiple"] * rt / s["target_atr"]
        if atr_pct < min_atr:
            reasons.append(f"premalo gibanja: ATR {atr_pct:.2f} % < {min_atr:.2f} %")
        if atr_pct > r["max_atr_pct"]:
            reasons.append(f"kaotičen trg: ATR {atr_pct:.2f} % > {r['max_atr_pct']} %")

    vp = f15.get("vol_percentile")
    if vp is None:
        reasons.append("ni percentila volatilnosti")
    elif vp >= s["max_vol_percentile"]:
        reasons.append(f"volatilnost v zgornjih {100 - s['max_vol_percentile'] * 100:.0f} % (percentil {vp:.2f})")

    if book is not None:
        if book["spread_bps"] >= r["max_spread_bps"]:
            reasons.append(f"širok spread {book['spread_bps']:.1f} bps")
        if book["depth_eur"] <= r["min_depth_eur"]:
            reasons.append(f"plitva knjiga {book['depth_eur']:,.0f} EUR")

    if state.get("paused_until"):
        reasons.append(f"premor po zaporednih izgubah do {state['paused_until']}")
    if state.get("daily_limit_hit"):
        reasons.append("dosežena dnevna meja izgube")

    return (not reasons), reasons
