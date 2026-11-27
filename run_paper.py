"""7-day paper trading run on live public prices. No real orders are ever sent.

Rhythm: the loop wakes every minute at second 5.
  every minute   : check stop / target / breakeven of open positions with 1m high/low
  every 15m close: refresh 15m/1h/4h candles, features, environment, entry signal
  every 15 min   : heartbeat + equity snapshot in the database
Restart-safe: state lives in the SQLite file and the test continues.
Stop safely with Ctrl+C. A file named STOP blocks new entries.
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from datetime import timedelta

from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

import features
import settings
from agent import Agent
from data import MarketData
from journal import Journal
from utils import iso, load_config, parse_iso, utc_now

RUNNING = True


def _stop(*_):
    global RUNNING
    RUNNING = False
    print("\nUstavljam ... (počakam na konec cikla)", flush=True)


def sleep_until_next_minute(offset_s: int = 5) -> None:
    now = time.time()
    target = (now // 60 + 1) * 60 + offset_s
    while RUNNING and time.time() < target:
        time.sleep(min(1.0, target - time.time()))


def floor_15m(ts: pd.Timestamp) -> pd.Timestamp:
    return ts.floor("15min")


def export_snapshot(cfg: dict) -> None:
    """Refresh the self-contained dashboard file (dashboard.snapshot in config.yaml)."""
    out = cfg.get("dashboard", {}).get("snapshot")
    if not out:
        return
    try:
        from dashboard import export_html
        export_html(cfg["db_path"], cfg, out)
    except Exception as e:  # noqa: BLE001 - a snapshot must never stop the agent
        print(f"Posnetek nadzorne plošče ni uspel: {e}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="7-dnevni simulacijski test")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--once", action="store_true", help="en cikel in konec (za preizkus)")
    args = ap.parse_args()

    load_dotenv()
    cfg = load_config(args.config)
    if cfg.get("mode") != "paper":
        print("Dovoljen je samo mode: paper. Pravo trgovanje je onemogočeno.")
        return 2

    config_path = Path(args.config)
    config_mtime = config_path.stat().st_mtime
    j = Journal(cfg["db_path"])
    md = MarketData(cfg["exchange"])
    llm = None
    if os.getenv("ANTHROPIC_API_KEY"):
        from llm_filter import ClaudeFilter
        llm = ClaudeFilter(cfg, j)
    elif cfg["llm"]["enabled"]:
        print("Manjka ANTHROPIC_API_KEY v .env (ali nastavi llm.enabled: false).")
        return 2
    agent = Agent(cfg, j, llm, stop_file=cfg.get("stop_file", "STOP"))

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    symbols = cfg["symbols"]
    start = parse_iso(j.get("test_start"))
    if start is None:
        start = utc_now()
        j.set("test_start", iso(start))
        j.set("config_snapshot", cfg)
        prices = {}
        for s in symbols:
            try:
                prices[s] = md.order_book(s, cfg["features"]["book_depth_pct"])["mid"]
            except Exception as e:  # noqa: BLE001
                j.log_error("start_prices", repr(e), s)
        j.set("start_prices", prices)
        print(f"Začetek testa {start:%Y-%m-%d %H:%M} UTC, trajanje {cfg['duration_days']} dni.")
    else:
        print(f"Nadaljujem test, ki se je začel {start:%Y-%m-%d %H:%M} UTC.")
    end = start + timedelta(days=cfg["duration_days"])
    j.set("test_end", iso(end))
    j.set("symbols", symbols)

    min_orders: dict[str, dict] = {}
    last_bar: dict[str, str] = j.get("last_bar") or {}
    last_heartbeat = None

    while RUNNING:
        now = utc_now()
        j.set("heartbeat", iso(now))

        # settings changed (e.g. from the dashboard)? reload strategy / risk / llm in place
        try:
            mtime = config_path.stat().st_mtime
            if mtime != config_mtime:
                config_mtime = mtime
                changed = settings.reload_into(cfg, config_path)
                if changed:
                    log = j.get("config_changes") or []
                    log.append({"time": iso(now), "keys": changed})
                    j.set("config_changes", log[-100:])
                    print(f"{now:%m-%d %H:%M} nove nastavitve: {', '.join(changed)}", flush=True)
        except Exception as e:  # noqa: BLE001 - keep running on the old settings
            j.log_error("config_reload", repr(e))

        if now >= end:
            bids = {}
            for s in symbols:
                try:
                    bids[s] = md.order_book(s)["bid"]
                except Exception as e:  # noqa: BLE001
                    j.log_error("end_prices", repr(e), s)
            agent.close_all(bids, "konec testa", "end", now)
            agent.snapshot_equity(now)
            j.set("finished", iso(now))
            export_snapshot(cfg)
            print("Test končan. Poženi: python report.py")
            break

        # 1) every minute: intrabar exits of open positions
        for s in sorted({p["symbol"] for p in agent.ex.open_positions()}):
            try:
                since = int((now - timedelta(minutes=30)).timestamp() * 1000)
                c1 = md.ohlcv(s, "1m", limit=60, since_ms=since)
                agent.check_intrabar(s, c1, now)
            except Exception as e:  # noqa: BLE001
                j.log_error("exits_1m", repr(e), s)

        # 2) each 15m close: decisions per symbol
        expected = floor_15m(pd.Timestamp(now)) - pd.Timedelta(minutes=15)
        for s in symbols:
            if last_bar.get(s) and pd.Timestamp(last_bar[s]) >= expected:
                continue
            try:
                f15 = features.compute(md.ohlcv(s, "15m"), "15m", cfg)
                if f15.index[-1] < expected:
                    continue  # exchange has not published the closed candle yet; retry next minute
                f1h = features.compute(md.ohlcv(s, "1h"), "1h", cfg)
                f4h = features.compute(md.ohlcv(s, "4h"), "4h", cfg)
                book = md.order_book(s, cfg["features"]["book_depth_pct"])
                if s not in min_orders:
                    min_orders[s] = md.min_order(s)
                res = agent.on_15m_close(s, f15, f1h, f4h, book, book["ask"], book["bid"], now, min_orders[s])
                last_bar[s] = f15.index[-1].isoformat()
                j.set("last_bar", last_bar)
                flag = "PRIMERNO" if res["suitable"] else "neprimerno"
                note = f" | signal: {res['signal']['status']}" if res["signal"] else ""
                print(f"{now:%m-%d %H:%M} {s:9s} {flag}{note}", flush=True)
            except Exception as e:  # noqa: BLE001
                j.log_error("cycle_15m", repr(e), s)
                print(f"{now:%m-%d %H:%M} {s:9s} NAPAKA: {e}", flush=True)

        # 3) heartbeat + equity every 15 minutes, kill switch on max drawdown
        if last_heartbeat is None or now - last_heartbeat >= timedelta(minutes=15):
            agent.snapshot_equity(now)
            last_heartbeat = now
            export_snapshot(cfg)
        if agent.enforce_max_drawdown({}, now):
            print("Največji drawdown dosežen: pozicije zaprte, ustvarjena datoteka STOP.")
            break

        if args.once:
            break
        sleep_until_next_minute(5)

    j.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
