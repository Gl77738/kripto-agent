"""Decision engine shared by the live paper loop (run_paper.py) and backtest.py.

Data comes in from outside; this module decides. Order per symbol at every
15m close: exits first (bypass Claude), then environment, entry rule, risk
limits, Claude filter, position size, simulated fill.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import environment
import risk
import strategy
from features import last_row
from journal import Journal
from llm_filter import build_snapshot
from paper_executor import PaperExecutor
from utils import iso, parse_iso, round_trip_cost_pct


def utc_midnight(now: datetime) -> datetime:
    return now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def regime(f1h: dict, f4h: dict) -> str:
    up1 = (f1h.get("close") or 0) > (f1h.get("ema50") or 0) and (f1h.get("ema50_slope_pct") or 0) > 0
    up4 = (f4h.get("close") or 0) > (f4h.get("ema200") or float("inf")) or (f4h.get("ema50_slope_pct") or 0) > 0
    if up1 and up4:
        return "uptrend"
    if not up1 and not up4:
        return "downtrend"
    return "mixed"


class Agent:
    def __init__(self, cfg: dict, journal: Journal, llm=None, stop_file: str | None = None):
        self.cfg = cfg
        self.j = journal
        self.ex = PaperExecutor(journal, cfg)
        self.llm = llm  # used only while cfg["llm"]["enabled"] is true (can change at runtime)
        self.stop_path = Path(stop_file) if stop_file else None
        self.marks: dict[str, float] = {}
        self.halted = False

    # ---- state --------------------------------------------------------
    def equity(self) -> float:
        return self.ex.equity(self.marks)

    def roll_day(self, now: datetime) -> None:
        day = utc_midnight(now).date().isoformat()
        if self.j.get("day") != day:
            self.j.set("day", day)
            self.j.set("day_start_equity", self.equity())

    def state(self, now: datetime) -> dict:
        eq = self.equity()
        peak = max(self.j.get("peak_equity", eq), eq)
        self.j.set("peak_equity", peak)
        paused = parse_iso(self.j.get("paused_until"))
        if paused and now >= paused:
            paused = None
            self.j.set("paused_until", None)
        st = {
            "equity": eq, "cash": self.ex.cash, "peak_equity": peak,
            "day_start_equity": self.j.get("day_start_equity", eq),
            "open_positions": self.ex.open_positions(),
            "trades_today": self.j.count_entries_since(iso(utc_midnight(now))),
            "paused_until": paused,
            "consecutive_losses": self.j.get("consecutive_losses", 0),
            "last_entry_by_symbol": {k: parse_iso(v) for k, v in (self.j.get("last_entry_by_symbol") or {}).items()},
            "stop_file": bool(self.stop_path and self.stop_path.exists()),
        }
        st["daily_limit_hit"] = risk.daily_pnl_pct(st) <= -self.cfg["risk"]["daily_loss_limit"]
        return st

    def _after_close(self, pnl: float, now: datetime) -> None:
        st = {"consecutive_losses": self.j.get("consecutive_losses", 0)}
        risk.after_close(st, pnl, now, self.cfg)
        self.j.set("consecutive_losses", st["consecutive_losses"])
        if st.get("paused_until"):
            self.j.set("paused_until", iso(st["paused_until"]))

    def snapshot_equity(self, now: datetime) -> None:
        st = self.state(now)
        self.j.log_equity(now, st["equity"], st["cash"], risk.drawdown(st), len(st["open_positions"]))

    # ---- exits --------------------------------------------------------
    def check_intrabar(self, symbol: str, candles: pd.DataFrame, now: datetime | None = None) -> None:
        """Check stop / target / breakeven with candle high/low (1m live, 15m backtest)."""
        if candles.empty:
            return
        for pos in [p for p in self.ex.open_positions() if p["symbol"] == symbol]:
            entry_floor = parse_iso(pos["entry_time"]).replace(second=0, microsecond=0)
            start_ms = max(pos["last_checked_ms"] or 0, int(entry_floor.timestamp() * 1000) - 1)
            pos["breakeven"] = bool(pos["breakeven"])
            closed = False
            for ts, c in candles.iterrows():
                ts_ms = int(ts.timestamp() * 1000)
                if ts_ms <= start_ms:
                    continue
                old_stop = pos["stop"]
                hit = strategy.intrabar_exit(pos, c["open"], c["high"], c["low"], self.cfg)
                if hit:
                    price, kind, reason = hit
                    # live: the cycle time; backtest: end of the 15m candle that hit
                    when = now or (ts.to_pydatetime() + timedelta(minutes=15))
                    pnl = self.ex.sell(pos, price, kind, reason, when, market=False)
                    self._after_close(pnl, when)
                    closed = True
                    break
                if pos["stop"] != old_stop:
                    self.j.update_trade(pos["id"], stop=pos["stop"], breakeven=1)
                start_ms = ts_ms
            if not closed:
                self.j.update_trade(pos["id"], last_checked_ms=start_ms)
        self.marks[symbol] = float(candles["close"].iloc[-1])

    def close_all(self, bids: dict[str, float], reason: str, kind: str, now: datetime) -> None:
        for pos in self.ex.open_positions():
            bid = bids.get(pos["symbol"], self.marks.get(pos["symbol"], pos["entry_price"]))
            pnl = self.ex.sell(pos, bid, kind, reason, now, market=True)
            self._after_close(pnl, now)

    def enforce_max_drawdown(self, bids: dict[str, float], now: datetime) -> bool:
        st = self.state(now)
        dd = risk.drawdown(st)
        if dd >= self.cfg["risk"]["max_drawdown"]:
            self.close_all(bids, f"največji drawdown {dd * 100:.1f} % dosežen - agent ustavljen", "kill", now)
            if self.stop_path:
                self.stop_path.write_text(f"max drawdown {dd * 100:.2f} % at {iso(now)}\n", encoding="utf-8")
            self.j.set("halted", f"max drawdown {dd * 100:.2f} %")
            self.halted = True
        return self.halted

    # ---- 15m decision -------------------------------------------------
    def on_15m_close(self, symbol: str, feat15: pd.DataFrame, feat1h: pd.DataFrame, feat4h: pd.DataFrame,
                     book: dict | None, ask: float, bid: float, now: datetime, min_order: dict,
                     fill_time: datetime | None = None) -> dict:
        """Run one decision cycle for a symbol. Returns a small summary dict."""
        fill_time = fill_time or now
        f15, f1h, f4h = last_row(feat15), last_row(feat1h), last_row(feat4h)
        self.marks[symbol] = bid
        out = {"symbol": symbol, "exit": None, "suitable": False, "signal": None}

        # 1) exits at the 15m close (never go through Claude)
        for pos in [p for p in self.ex.open_positions() if p["symbol"] == symbol]:
            entry_bar = pd.Timestamp(pos["entry_bar_time"]) if pos["entry_bar_time"] else None
            bars_held = int((feat15.index > entry_bar).sum()) if entry_bar is not None else 0
            hit = strategy.close_exit(pos, feat15.iloc[-1], bars_held, self.cfg)
            if hit:
                kind, reason = hit
                pnl = self.ex.sell(pos, bid, kind, reason, fill_time, market=True)
                self._after_close(pnl, fill_time)
                out["exit"] = reason

        # 2) environment
        self.roll_day(now)
        st = self.state(now)
        suitable, reasons = environment.evaluate(f15, f1h, f4h, book, st, self.cfg)
        self.j.log_environment(now, symbol, suitable, reasons, f15, book)
        out["suitable"] = suitable
        if self.halted:
            return out

        # 3) entry rule
        sig = strategy.entry_signal(symbol, feat15, f1h, suitable, ask, self.cfg)
        if sig is None:
            return out
        out["signal"] = sig
        if sig["status"] == "rejected":
            self.j.log_signal(now, sig, "zavrnjen", sig["reject_reason"])
            return out

        # 4) hard risk limits
        ok, why = risk.can_open(st, symbol, now, self.cfg)
        if not ok:
            self.j.log_signal(now, sig, "blokiran", why)
            return out

        # 5) Claude filter (only when a valid signal exists)
        decision = None
        mult = 1.0
        if self.cfg["llm"].get("enabled") and self.llm is None:
            self.j.log_signal(now, sig, "blokiran", "Claude je vklopljen, a ni na voljo (manjka API ključ)")
            return out
        if self.cfg["llm"].get("enabled"):
            calls_today = self.j.llm_calls_since(iso(utc_midnight(now)))
            if calls_today >= self.cfg["risk"]["max_llm_calls_per_day"]:
                self.j.log_signal(now, sig, "blokiran", "dosežen dnevni limit klicev Clauda")
                return out
            snap = build_snapshot(
                sig, regime(f1h, f4h), f15, f1h, f4h, book or {"spread_bps": 0, "depth_eur": 0, "imbalance": 0},
                portfolio={
                    "kapital_eur": round(st["equity"], 2), "gotovina_eur": round(st["cash"], 2),
                    "odprte_pozicije": [
                        {"symbol": p["symbol"], "nerealiziran_pct": round(
                            (self.marks.get(p["symbol"], p["entry_price"]) / p["entry_price"] - 1) * 100, 3)}
                        for p in st["open_positions"]],
                    "dnevni_pnl_pct": round(risk.daily_pnl_pct(st) * 100, 3),
                    "posli_danes": st["trades_today"],
                },
                costs={"round_trip_pct": round(round_trip_cost_pct(self.cfg["risk"]), 3),
                       "cost_multiple": self.cfg["risk"]["cost_multiple"]},
                recent=self.j.recent_closed(10),
            )
            decision = self.llm.review(snap, symbol, iso(now))
            mult = decision["final_multiplier"]
            if mult <= 0:
                self.j.log_signal(now, sig, "zavrnil Claude", "; ".join(decision["reasons"]), decision["decision"])
                return out

        # 6) size and fill
        qty, why = risk.position_size(st["equity"], st["cash"], ask, sig["stop"], mult, min_order, self.cfg)
        if why:
            self.j.log_signal(now, sig, "blokiran", why, (decision or {}).get("decision"))
            return out
        # intrabar checks start with the candle that contains the fill
        tid = self.ex.buy(sig, qty, ask, fill_time, decision, mult)
        self.j.log_signal(now, sig, "izveden", None, (decision or {}).get("decision"), tid)
        last = self.j.get("last_entry_by_symbol") or {}
        last[symbol] = iso(fill_time)
        self.j.set("last_entry_by_symbol", last)
        return out


def describe_decision(trade: dict) -> str:
    reasons = json.loads(trade.get("llm_reasons") or "[]")
    return f"{trade.get('llm_decision')}: {'; '.join(reasons)}" if reasons else str(trade.get("llm_decision"))
