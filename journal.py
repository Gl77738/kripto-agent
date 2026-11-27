"""SQLite journal: every trade, signal, environment check, LLM call and error."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from utils import iso, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sim_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT, status TEXT,
    entry_time TEXT, entry_price REAL, qty REAL, entry_fee REAL, cost_eur REAL,
    buy_reason TEXT, llm_decision TEXT, llm_reasons TEXT, llm_multiplier REAL,
    stop_initial REAL, stop REAL, target REAL, atr REAL, breakeven INTEGER DEFAULT 0,
    entry_bar_time TEXT, last_checked_ms INTEGER,
    exit_time TEXT, exit_price REAL, exit_fee REAL, exit_kind TEXT, sell_reason TEXT,
    pnl_eur REAL, pnl_pct REAL, r_multiple REAL
);
CREATE TABLE IF NOT EXISTS sim_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time TEXT, symbol TEXT, entry REAL, stop REAL, target REAL,
    reason TEXT, status TEXT, detail TEXT, llm_decision TEXT, trade_id INTEGER
);
CREATE TABLE IF NOT EXISTS sim_environment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time TEXT, symbol TEXT, suitable INTEGER, reasons TEXT,
    close REAL, atr_pct REAL, rsi14 REAL, spread_bps REAL, depth_eur REAL
);
CREATE TABLE IF NOT EXISTS sim_equity (
    time TEXT PRIMARY KEY, equity REAL, cash REAL, drawdown REAL, open_positions INTEGER
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time TEXT, symbol TEXT, model TEXT, latency_ms REAL,
    input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL,
    decision TEXT, response TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, symbol TEXT, place TEXT, message TEXT
);
CREATE INDEX IF NOT EXISTS ix_trades_status ON sim_trades(status);
CREATE INDEX IF NOT EXISTS ix_env_time ON sim_environment(time);
"""


class Journal:
    def __init__(self, path: str = "paper.db"):
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # ---- meta ---------------------------------------------------------
    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value) -> None:
        self.db.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, default=str)),
        )

    # ---- inserts ------------------------------------------------------
    def insert(self, table: str, **fields) -> int:
        cols = ", ".join(fields)
        qs = ", ".join("?" for _ in fields)
        cur = self.db.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", tuple(fields.values()))
        return cur.lastrowid

    def update_trade(self, trade_id: int, **fields) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE sim_trades SET {sets} WHERE id=?", (*fields.values(), trade_id))

    def log_signal(self, when: datetime, sig: dict, status: str, detail: str | None = None,
                   llm_decision: str | None = None, trade_id: int | None = None) -> None:
        self.insert(
            "sim_signals", time=iso(when), symbol=sig["symbol"], entry=sig["entry"], stop=sig["stop"],
            target=sig["target"], reason=sig["reason"], status=status, detail=detail,
            llm_decision=llm_decision, trade_id=trade_id,
        )

    def log_environment(self, when: datetime, symbol: str, suitable: bool, reasons: list[str],
                        f15: dict, book: dict | None) -> None:
        self.insert(
            "sim_environment", time=iso(when), symbol=symbol, suitable=int(suitable),
            reasons="; ".join(reasons), close=f15.get("close"), atr_pct=f15.get("atr_pct"),
            rsi14=f15.get("rsi14"), spread_bps=(book or {}).get("spread_bps"),
            depth_eur=(book or {}).get("depth_eur"),
        )

    def log_equity(self, when: datetime, equity: float, cash: float, drawdown: float, n_open: int) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO sim_equity(time, equity, cash, drawdown, open_positions) VALUES(?,?,?,?,?)",
            (iso(when), equity, cash, drawdown, n_open),
        )

    def log_error(self, place: str, message: str, symbol: str | None = None) -> None:
        self.insert("errors", time=iso(utc_now()), symbol=symbol, place=place, message=message[:2000])

    # ---- queries ------------------------------------------------------
    def open_trades(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM sim_trades WHERE status='open' ORDER BY id")]

    def closed_trades(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM sim_trades WHERE status='closed' ORDER BY id")]

    def recent_closed(self, n: int = 10) -> list[dict]:
        rows = self.db.execute(
            "SELECT symbol, pnl_eur, pnl_pct, r_multiple, exit_kind FROM sim_trades "
            "WHERE status='closed' ORDER BY id DESC LIMIT ?", (n,))
        return [dict(r) for r in rows]

    def count_entries_since(self, since_iso: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM sim_trades WHERE entry_time >= ?", (since_iso,)).fetchone()[0]

    def llm_calls_since(self, since_iso: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM llm_calls WHERE time >= ?", (since_iso,)).fetchone()[0]

    def close(self):
        self.db.close()
