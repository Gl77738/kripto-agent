"""Simulated execution. Real trading is deliberately not implemented."""
from __future__ import annotations

import json
from datetime import datetime

from journal import Journal
from utils import iso


class LiveExecutor:
    """Placeholder so the interface exists. Every method refuses to trade."""

    def __init__(self, *_, **__):
        raise NotImplementedError("Pravo trgovanje je onemogočeno")

    def buy(self, *_, **__):
        raise NotImplementedError("Pravo trgovanje je onemogočeno")

    def sell(self, *_, **__):
        raise NotImplementedError("Pravo trgovanje je onemogočeno")


class PaperExecutor:
    """Fills: buy at ask*(1+slippage), market sell at bid*(1-slippage); stop and
    target fill at their own price (or the candle open if price gapped through
    the stop). Fees on both sides. Cash is persisted in the journal's meta table
    so a restart continues where it left off."""

    def __init__(self, journal: Journal, cfg: dict):
        self.j = journal
        self.cfg = cfg
        self.fee = cfg["risk"]["fee_per_side"]
        self.slip = cfg["risk"]["slippage"]
        if self.j.get("cash") is None:
            self.j.set("cash", float(cfg["risk"]["start_capital"]))
            self.j.set("start_capital", float(cfg["risk"]["start_capital"]))

    @property
    def cash(self) -> float:
        return float(self.j.get("cash"))

    def open_positions(self) -> list[dict]:
        return self.j.open_trades()

    def equity(self, marks: dict[str, float]) -> float:
        value = sum(p["qty"] * marks.get(p["symbol"], p["entry_price"]) for p in self.open_positions())
        return self.cash + value

    def buy(self, sig: dict, qty: float, ask: float, when: datetime, decision: dict | None,
            multiplier: float, last_checked_ms: int | None = None) -> int:
        price = ask * (1 + self.slip)
        notional = price * qty
        fee = notional * self.fee
        self.j.set("cash", self.cash - notional - fee)
        stop = price - (sig["entry"] - sig["stop"])     # keep the ATR distances from the fill price
        target = price + (sig["target"] - sig["entry"])
        return self.j.insert(
            "sim_trades", symbol=sig["symbol"], status="open", entry_time=iso(when), entry_price=price,
            qty=qty, entry_fee=fee, cost_eur=notional, buy_reason=sig["reason"],
            llm_decision=(decision or {}).get("decision", "izklopljen"),
            llm_reasons=json.dumps((decision or {}).get("reasons", []), ensure_ascii=False),
            llm_multiplier=multiplier, stop_initial=stop, stop=stop, target=target, atr=sig["atr"],
            entry_bar_time=sig.get("candle_time"), last_checked_ms=last_checked_ms,
        )

    def sell(self, pos: dict, raw_price: float, kind: str, reason: str, when: datetime,
             market: bool = True) -> float:
        """Close a position. market=True applies slippage (bid*(1-slippage))."""
        price = raw_price * (1 - self.slip) if market else raw_price
        proceeds = price * pos["qty"]
        fee = proceeds * self.fee
        self.j.set("cash", self.cash + proceeds - fee)
        cost = pos["cost_eur"] + pos["entry_fee"]
        pnl = proceeds - fee - cost
        risk_eur = (pos["entry_price"] - pos["stop_initial"]) * pos["qty"]
        self.j.update_trade(
            pos["id"], status="closed", exit_time=iso(when), exit_price=price, exit_fee=fee,
            exit_kind=kind, sell_reason=reason, pnl_eur=pnl, pnl_pct=pnl / cost * 100,
            r_multiple=(pnl / risk_eur) if risk_eur > 0 else None,
        )
        return pnl
