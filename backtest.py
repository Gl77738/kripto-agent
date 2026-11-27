"""Backtest of the rules WITHOUT Claude on the last 365 days of 15m candles.

Uses the SAME functions as the live loop (features, environment, strategy,
risk, agent, paper executor). Decisions at a 15m close use only closed
candles; fills happen at the next candle's open. Exits are checked with the
15m high/low; if stop and target are both inside one candle, the stop wins.
Fees and slippage are included. There is no order book in history, so the
spread and depth filters are skipped.
"""
from __future__ import annotations

import argparse
import copy
import multiprocessing as mp
import sqlite3
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

import features
from agent import Agent
from data import MarketData
from journal import Journal
from report import compute_metrics, num, render_markdown, write_trades_csv
from utils import iso, load_config

CACHE = Path("data_cache")


def load_history(md: MarketData, exchange_id: str, symbol: str, days: int, refresh: bool) -> pd.DataFrame:
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"{exchange_id}_{symbol.replace('/', '-')}_15m_{days}d.csv"
    if path.exists() and not refresh and time.time() - path.stat().st_mtime < 6 * 3600:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        df.index = pd.to_datetime(df.index, utc=True)
        return df
    df = md.ohlcv_history(symbol, "15m", days)
    df.to_csv(path)
    return df


def resample(df15: pd.DataFrame, rule: str) -> pd.DataFrame:
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    return df15.resample(rule, label="left", closed="left", origin="epoch").agg(agg).dropna()


def run(cfg: dict, days: int = 365, warmup_days: int = 40, refresh: bool = False,
        db_out: str | None = "backtest.db", verbose: bool = True) -> dict:
    cfg = copy.deepcopy(cfg)
    cfg["llm"]["enabled"] = False
    hist_id = cfg.get("history_exchange", cfg["exchange"])
    md = MarketData(hist_id)

    min_orders = {}
    try:
        live = MarketData(cfg["exchange"])
        min_orders = {s: live.min_order(s) for s in cfg["symbols"]}
    except Exception:  # noqa: BLE001
        pass

    data = {}
    for s in cfg["symbols"]:
        df15 = load_history(md, hist_id, s, days + warmup_days, refresh)
        f15 = features.compute(df15, "15m", cfg)
        f1h = features.compute(resample(df15, "1h"), "1h", cfg)
        f4h = features.compute(resample(df15, "4h"), "4h", cfg)
        data[s] = (df15, f15, f1h, f4h)
        if verbose:
            print(f"{s}: {len(df15)} sveč 15m ({df15.index[0]:%Y-%m-%d} – {df15.index[-1]:%Y-%m-%d}) z {hist_id}")

    start = max(d[0].index[-1] for d in data.values()) - pd.Timedelta(days=days)
    j = Journal(":memory:")
    agent = Agent(cfg, j)
    j.set("start_prices", {s: float(d[0].loc[d[0].index >= start, "open"].iloc[0]) for s, d in data.items()})
    j.set("symbols", cfg["symbols"])

    index = sorted(set.intersection(*(set(d[0].index[d[0].index >= start]) for d in data.values())))
    j.set("test_start", iso(index[0].to_pydatetime()))
    j.set("test_end", iso((index[-1] + pd.Timedelta(minutes=15)).to_pydatetime()))

    tf15 = pd.Timedelta(minutes=15)
    for n, ts in enumerate(index[:-1]):
        close_time = ts + tf15
        now = close_time.to_pydatetime()
        for s, (df15, f15, f1h, f4h) in data.items():
            i = df15.index.get_loc(ts)
            if i + 1 >= len(df15):
                continue
            agent.check_intrabar(s, df15.iloc[i:i + 1])
            nxt_open = float(df15["open"].iloc[i + 1])
            h = f1h[f1h.index + pd.Timedelta(hours=1) <= close_time]
            h4 = f4h[f4h.index + pd.Timedelta(hours=4) <= close_time]
            if len(h) < 2 or len(h4) < 2:
                continue
            agent.on_15m_close(s, f15.iloc[max(0, i - 50):i + 1], h.iloc[-2:], h4.iloc[-2:], None,
                               nxt_open, nxt_open, now, min_orders.get(s, {}))
        agent.snapshot_equity(now)
        if agent.enforce_max_drawdown({}, now):
            if verbose:
                print(f"Backtest ustavljen ob {now:%Y-%m-%d %H:%M}: dosežen največji drawdown.")
            break

    last_close = {s: float(d[0]["close"].iloc[-1]) for s, d in data.items()}
    agent.close_all(last_close, "konec backtesta", "end", index[-1].to_pydatetime() + tf15)
    agent.snapshot_equity(index[-1].to_pydatetime() + tf15)
    j.set("finished", iso(index[-1].to_pydatetime()))
    m = compute_metrics(j, last_close, last_close)
    m["periods"] = period_breakdown(j, {s: d[0]["close"] for s, d in data.items()})

    if db_out:
        Path(db_out).unlink(missing_ok=True)
        dst = sqlite3.connect(db_out)
        j.db.backup(dst)
        dst.close()
    m["journal"] = j
    return m


def period_breakdown(j: Journal, closes: dict[str, pd.Series], freq: str = "QS") -> list[dict]:
    """Return per quarter: agent return, trades, win rate, and buy & hold per symbol."""
    eq = pd.DataFrame([dict(r) for r in j.db.execute("SELECT time, equity FROM sim_equity ORDER BY time")])
    if eq.empty:
        return []
    eq["time"] = pd.to_datetime(eq["time"], utc=True)
    eq = eq.set_index("time")["equity"]
    trades = pd.DataFrame(j.closed_trades())
    if not trades.empty:
        trades["exit_time"] = pd.to_datetime(trades["exit_time"], utc=True)
    out = []
    for start, grp in eq.groupby(pd.Grouper(freq=freq)):
        if grp.empty:
            continue
        end = grp.index[-1]
        prev = eq[eq.index < grp.index[0]]
        e0 = prev.iloc[-1] if len(prev) else float(j.get("start_capital"))
        row = {"period": f"{start.year} Q{(start.month - 1) // 3 + 1}",
               "from": grp.index[0].date().isoformat(), "to": end.date().isoformat(),
               "return_pct": (grp.iloc[-1] / e0 - 1) * 100, "trades": 0, "win_rate": None, "bh": {}}
        if not trades.empty:
            t = trades[(trades.exit_time >= grp.index[0]) & (trades.exit_time <= end)]
            row["trades"] = len(t)
            row["win_rate"] = float((t.pnl_eur > 0).mean() * 100) if len(t) else None
        for sym, c in closes.items():
            cs = c[(c.index >= grp.index[0]) & (c.index <= end)]
            if len(cs) > 1:
                row["bh"][sym] = (cs.iloc[-1] / cs.iloc[0] - 1) * 100
        out.append(row)
    return out


def summary(m: dict) -> dict:
    """Metrics without the in-memory journal (picklable / JSON-able)."""
    out = {k: v for k, v in m.items() if k != "journal"}
    if out.get("profit_factor") == float("inf"):
        out["profit_factor"] = None
        out["profit_factor_inf"] = True
    return out


def _run_one(args):
    cfg, days = args
    return summary(run(cfg, days=days, db_out=None, verbose=False))


def compare(cfg_a: dict, cfg_b: dict, days: int = 365) -> tuple[dict, dict]:
    """Run two agents (two settings) on the same history in parallel."""
    with mp.get_context("fork").Pool(2) as pool:
        a, b = pool.map(_run_one, [(cfg_a, days), (cfg_b, days)])
    return a, b


def parse_set(cfg: dict, items: list[str]) -> dict:
    """Apply --set section.key=value overrides through the settings validator."""
    import settings
    changes = {}
    for it in items or []:
        key, _, val = it.partition("=")
        changes[key.strip()] = val.strip()
    new, _ = settings.apply_changes(cfg, changes)
    return new


def print_periods(m: dict) -> None:
    if not m.get("periods"):
        return
    syms = list(m["periods"][0]["bh"].keys())
    print("\nPo četrtletjih:")
    print(f"{'obdobje':10s} {'agent %':>8s} {'posli':>6s} {'zmage %':>8s}  " + "  ".join(f"{s.split('/')[0]+' %':>8s}" for s in syms))
    for p in m["periods"]:
        wr = "–" if p["win_rate"] is None else f"{p['win_rate']:.0f}"
        print(f"{p['period']:10s} {p['return_pct']:+8.2f} {p['trades']:6d} {wr:>8s}  "
              + "  ".join(f"{p['bh'].get(s, float('nan')):+8.1f}" for s in syms))


def print_metrics(m: dict) -> None:
    pf = m["profit_factor"]
    print("\n=== Backtest brez Clauda (pravila + provizije + zdrs) ===")
    print(f"Kapital:            {num(m['start_capital'])} -> {num(m['equity'])} EUR  ({num(m['return_pct'])} %)")
    print(f"Posli:              {m['n_closed']}")
    print(f"Delež dobičkonosnih: {num(m['win_rate'], 1) if m['win_rate'] is not None else '–'} %")
    print(f"Profit factor:      {'∞' if pf == float('inf') else num(pf)}")
    print(f"Povprečen R:        {num(m['avg_r'])}")
    print(f"Največji drawdown:  {num(m['max_drawdown_pct'])} %")
    print(f"Provizije:          {num(m['fees'])} EUR")
    print(f"Okolje primerno:    {num(m['env_suitable_pct'], 1)} % časa")
    for s, r in m["buy_and_hold_pct"].items():
        print(f"Kupi in drži {s:8s}: {num(r)} %")


def main() -> None:
    ap = argparse.ArgumentParser(description="Backtest pravil brez Clauda")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--refresh", action="store_true", help="ponovno prenesi podatke")
    ap.add_argument("--set", action="append", metavar="KLJUČ=VREDNOST",
                    help="spremeni nastavitev samo za ta zagon, npr. --set risk.cost_multiple=2")
    args = ap.parse_args()
    cfg = parse_set(load_config(args.config), args.set)
    m = run(cfg, days=args.days, refresh=args.refresh)
    print_metrics(m)
    print_periods(m)
    tz = ZoneInfo(cfg.get("timezone", "Europe/Ljubljana"))
    j = m["journal"]
    Path("backtest_report.md").write_text(render_markdown(j, m, tz, f"Backtest {args.days} dni (brez Clauda)"),
                                          encoding="utf-8")
    write_trades_csv(j, "backtest_trades.csv", tz)
    print("\nZapisano: backtest_report.md, backtest_trades.csv, backtest.db "
          "(ogled: python dashboard.py --db backtest.db)")


if __name__ == "__main__":
    main()
