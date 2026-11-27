"""Risk limits. Checked before every order; the LLM cannot bypass them."""
from __future__ import annotations

from datetime import datetime, timedelta


def can_open(state: dict, symbol: str, now: datetime, cfg: dict) -> tuple[bool, str | None]:
    """state keys: equity, peak_equity, day_start_equity, open_positions (list of dicts
    with 'symbol'), trades_today, paused_until (datetime|None), last_entry_by_symbol
    (dict symbol -> datetime), stop_file (bool)."""
    r = cfg["risk"]
    if state.get("stop_file"):
        return False, "datoteka STOP obstaja"
    dd = drawdown(state)
    if dd >= r["max_drawdown"]:
        return False, f"največji drawdown dosežen ({dd * 100:.1f} %)"
    if daily_pnl_pct(state) <= -r["daily_loss_limit"]:
        return False, "dosežena dnevna meja izgube"
    if state.get("paused_until") and now < state["paused_until"]:
        return False, f"premor po zaporednih izgubah do {state['paused_until']:%H:%M} UTC"
    opens = state.get("open_positions", [])
    if len(opens) >= r["max_open_positions"]:
        return False, "preveč odprtih pozicij"
    if sum(1 for p in opens if p["symbol"] == symbol) >= r["max_positions_per_symbol"]:
        return False, "pozicija v tem simbolu je že odprta"
    if state.get("trades_today", 0) >= r["max_trades_per_day"]:
        return False, "dosežen dnevni limit poslov"
    last = (state.get("last_entry_by_symbol") or {}).get(symbol)
    if last and now - last < timedelta(minutes=r["min_minutes_between_entries_same_symbol"]):
        return False, "premalo časa od zadnjega vstopa v ta simbol"
    return True, None


def drawdown(state: dict) -> float:
    peak = max(state.get("peak_equity") or 0, state["equity"])
    return 0.0 if peak <= 0 else 1 - state["equity"] / peak


def daily_pnl_pct(state: dict) -> float:
    start = state.get("day_start_equity") or state["equity"]
    return (state["equity"] - start) / start if start else 0.0


def position_size(equity: float, cash: float, entry: float, stop: float, llm_multiplier: float,
                  min_order: dict, cfg: dict) -> tuple[float, str | None]:
    """Quantity from fixed fractional risk; returns (qty, reject_reason)."""
    r = cfg["risk"]
    per_unit_risk = entry - stop
    if per_unit_risk <= 0 or llm_multiplier <= 0:
        return 0.0, "neveljavna velikost (tveganje ali multiplikator 0)"
    qty = equity * r["risk_per_trade"] * llm_multiplier / per_unit_risk
    qty = min(qty, equity * r["max_position_pct"] / entry)
    qty = min(qty, cash / (entry * (1 + r["fee_per_side"] + r["slippage"])))
    if qty <= 0:
        return 0.0, "ni razpoložljive gotovine"
    if qty < (min_order.get("min_amount") or 0):
        return 0.0, f"pozicija premajhna: {qty:.6g} < min. količina {min_order['min_amount']}"
    if qty * entry < (min_order.get("min_cost") or 0):
        return 0.0, f"pozicija premajhna: {qty * entry:.2f} EUR < min. vrednost {min_order['min_cost']}"
    return qty, None


def after_close(state: dict, pnl_eur: float, now: datetime, cfg: dict) -> None:
    """Update loss streak / pause after a closed trade (mutates state)."""
    r = cfg["risk"]
    if pnl_eur < 0:
        state["consecutive_losses"] = state.get("consecutive_losses", 0) + 1
        if state["consecutive_losses"] >= r["consecutive_losses_pause"]:
            state["paused_until"] = now + timedelta(minutes=r["pause_minutes"])
            state["consecutive_losses"] = 0
    else:
        state["consecutive_losses"] = 0


def llm_multiplier(decision: str, requested: float) -> float:
    """Final size multiplier is decided by code, not by the LLM."""
    if decision == "approve":
        return 1.0
    if decision == "reduce":
        return min(max(requested, 0.25), 0.75)
    return 0.0
