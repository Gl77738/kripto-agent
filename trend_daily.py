"""Daily trend following (time-series momentum) vs buy & hold, with optional shorting.

Rule per coin, decided once a day after the daily close:
    close > SMA(n)  ->  long
    close < SMA(n)  ->  cash (long_flat)  or  short (long_short)
Position size per coin = 1/k of capital, optionally scaled by volatility:
    scale = min(max_scale, target_vol / realized_vol_30d)      (max_scale 1 = no leverage)
Execution at the NEXT day's open, so a decision never uses a price it could not
have traded at. Fees + slippage on every change of position. A short pays a daily
borrow / funding cost on its size. Cash earns nothing.

    python trend_daily.py                     # BTC + ETH since 2018, all variants
    python trend_daily.py --symbols BTC/EUR ETH/EUR SOL/EUR
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from data import MarketData

CACHE = Path("data_cache")


@dataclass
class Params:
    name: str = "trend"
    sma: int = 100
    mode: str = "long_flat"            # long_flat | long_short | buy_hold
    vol_target: float | None = 0.40    # annualised; None = fixed size
    vol_lookback: int = 30
    max_scale: float = 1.0             # 1.0 = never more than the coin's 1/k slice (no leverage)
    rebalance_band: float = 0.25       # resize only if size changes by >25 % (sign changes always trade)
    fee_per_side: float = 0.0026
    slippage: float = 0.0005
    short_cost_per_day: float = 0.0006  # borrow / funding paid by a short, per day of its size
    extra: dict = field(default_factory=dict)


def load_daily(symbol: str, refresh: bool = False, exchange: str = "bitstamp") -> pd.DataFrame:
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"{exchange}_{symbol.replace('/', '-')}_1d.csv"
    if path.exists() and not refresh:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        df.index = pd.to_datetime(df.index, utc=True)
        return df
    df = MarketData(exchange).ohlcv_history(symbol, "1d", days=365 * 12)
    df.to_csv(path)
    return df


def target_weights(df: pd.DataFrame, p: Params) -> pd.Series:
    """Desired position (fraction of this coin's slice) decided at each daily close."""
    c = df["close"]
    if p.mode == "buy_hold":
        return pd.Series(1.0, index=df.index)
    sma = c.rolling(p.sma).mean()
    sig = pd.Series(np.where(c > sma, 1.0, -1.0 if p.mode == "long_short" else 0.0), index=df.index)
    sig[sma.isna()] = np.nan
    if p.vol_target:
        vol = np.log(c / c.shift(1)).rolling(p.vol_lookback).std() * math.sqrt(365)
        scale = (p.vol_target / vol).clip(upper=p.max_scale)
        sig = sig * scale
    return sig


def simulate(data: dict[str, pd.DataFrame], p: Params, start: pd.Timestamp | None = None) -> dict:
    """Portfolio of k coins, each with 1/k of capital. Returns daily equity and stats."""
    k = len(data)
    idx = sorted(set.intersection(*(set(d.index) for d in data.values())))
    idx = pd.DatetimeIndex(idx)
    opens = pd.DataFrame({s: d["open"].reindex(idx) for s, d in data.items()})
    targets = pd.DataFrame({s: target_weights(d, p).reindex(idx) for s, d in data.items()})
    # first day where every coin has a decision
    first = targets.dropna().index[0]
    if start is not None:
        first = max(first, start)
    idx = idx[idx >= first]
    opens, targets = opens.loc[idx], targets.loc[idx]

    cost_rate = p.fee_per_side + p.slippage
    equity = 1.0
    w = {s: 0.0 for s in data}           # current fraction of each slice (signed)
    rows, trades, fees_paid = [], 0, 0.0
    for i in range(len(idx) - 1):
        day, nxt = idx[i], idx[i + 1]
        # decision from the PREVIOUS close (idx[i-1]) executes at today's open
        if i > 0:
            for s in data:
                tgt = targets.at[idx[i - 1], s]
                cur = w[s]
                flip = np.sign(tgt) != np.sign(cur)
                drift = abs(tgt - cur) > p.rebalance_band * max(abs(cur), 1e-9)
                if flip or (p.mode != "buy_hold" and drift):
                    change = abs(tgt - cur) / k
                    equity -= equity * change * cost_rate
                    fees_paid += change * cost_rate
                    trades += 1 if flip else 0
                    w[s] = tgt
        else:
            for s in data:
                tgt = targets.at[idx[0], s] if p.mode == "buy_hold" else 0.0
                if tgt:
                    equity -= equity * abs(tgt) / k * cost_rate
                    trades += 1
                w[s] = tgt
        # hold from today's open to tomorrow's open
        r = 0.0
        for s in data:
            ret = opens.at[nxt, s] / opens.at[day, s] - 1
            r += w[s] / k * ret
            if w[s] < 0:
                r -= abs(w[s]) / k * p.short_cost_per_day
        if p.mode == "buy_hold":
            # let the slices drift like a real buy & hold
            gross = {s: w[s] * opens.at[nxt, s] / opens.at[day, s] for s in data}
            tot = sum(gross.values()) / k + (1 - sum(w.values()) / k)
            equity *= 1 + r
            w = {s: gross[s] / tot for s in data}
        else:
            equity *= 1 + r
        rows.append((nxt, equity, sum(abs(v) for v in w.values()) / k))
    eq = pd.DataFrame(rows, columns=["time", "equity", "exposure"]).set_index("time")["equity"]
    exp_ = pd.DataFrame(rows, columns=["time", "equity", "exposure"]).set_index("time")["exposure"]
    return {"params": p, "equity": eq, "exposure": exp_, "trades": trades, "fees": fees_paid}


def stats(res: dict) -> dict:
    eq = res["equity"]
    rets = eq.pct_change().dropna()
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    peak = eq.cummax()
    dd = (eq / peak - 1).min()
    sharpe = rets.mean() / rets.std() * math.sqrt(365) if rets.std() > 0 else 0.0
    cagr = eq.iloc[-1] ** (1 / years) - 1 if years > 0 else 0.0
    by_year = eq.groupby(eq.index.year).agg(["first", "last"])
    prev = None
    yearly = {}
    for y, row in by_year.iterrows():
        base = prev if prev is not None else 1.0
        yearly[int(y)] = (row["last"] / base - 1) * 100
        prev = row["last"]
    return {
        "name": res["params"].name,
        "from": eq.index[0].date().isoformat(), "to": eq.index[-1].date().isoformat(),
        "total_pct": (eq.iloc[-1] - 1) * 100,
        "cagr_pct": cagr * 100,
        "max_dd_pct": dd * 100,
        "sharpe": sharpe,
        "calmar": (cagr / abs(dd)) if dd < 0 else None,
        "trades": res["trades"],
        "trades_per_year": res["trades"] / years if years else None,
        "exposure_pct": float(res["exposure"].mean() * 100),
        "yearly_pct": yearly,
    }


def variants(base_fee: float = 0.0026, slip: float = 0.0005) -> list[Params]:
    kw = {"fee_per_side": base_fee, "slippage": slip}
    return [
        Params("A kupi in drži", mode="buy_hold", vol_target=None, **kw),
        Params("B1 trend SMA100, dolgo/gotovina", sma=100, mode="long_flat", vol_target=None, **kw),
        Params("B2 trend SMA100 + volatilnost 40 %", sma=100, mode="long_flat", vol_target=0.40, **kw),
        Params("B3 dolgo/kratko, izposoja 0,06 %/dan", sma=100, mode="long_short", vol_target=0.40,
               short_cost_per_day=0.0006, **kw),
        Params("B4 dolgo/kratko, brez stroška izposoje", sma=100, mode="long_short", vol_target=0.40,
               short_cost_per_day=0.0, **kw),
    ]


def robustness(base: Params) -> list[Params]:
    out = []
    for n in (50, 100, 150, 200):
        q = Params(**{**asdict(base), "sma": n, "name": f"SMA{n}"})
        out.append(q)
    return out


def fmt_table(rows: list[dict]) -> str:
    head = f"{'agent':42s} {'skupaj %':>10s} {'letno %':>8s} {'max DD %':>9s} {'Sharpe':>7s} {'posli/l':>8s} {'v trgu %':>9s}"
    lines = [head]
    for r in rows:
        lines.append(f"{r['name']:42s} {r['total_pct']:+10.0f} {r['cagr_pct']:+8.1f} {r['max_dd_pct']:9.1f} "
                     f"{r['sharpe']:7.2f} {r['trades_per_year']:8.1f} {r['exposure_pct']:9.0f}")
    return "\n".join(lines)


def fmt_years(rows: list[dict]) -> str:
    years = sorted(set().union(*(r["yearly_pct"].keys() for r in rows)))
    lines = [f"{'leto':6s} " + " ".join(f"{r['name'][:3]:>9s}" for r in rows)]
    for y in years:
        lines.append(f"{y:<6d} " + " ".join(f"{r['yearly_pct'].get(y, float('nan')):+9.1f}" for r in rows))
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Sledenje trendu na dnevnih svečah proti kupi in drži")
    ap.add_argument("--symbols", nargs="+", default=["BTC/EUR", "ETH/EUR"])
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--fee", type=float, default=0.0026)
    ap.add_argument("--json", default="trend_results.json")
    args = ap.parse_args()

    data = {s: load_daily(s, args.refresh) for s in args.symbols}
    vs = variants(args.fee)
    # common start: first day the slowest variant (SMA200 in robustness) has a signal
    warm = max(d.index[0] for d in data.values()) + pd.Timedelta(days=210)
    results = [stats(simulate(data, p, start=warm)) for p in vs]
    rob = [stats(simulate(data, p, start=warm)) for p in robustness(vs[2])]

    print(f"Kovanci: {', '.join(args.symbols)} | obdobje {results[0]['from']} – {results[0]['to']} | "
          f"provizija {args.fee * 100:.2f} % + zdrs 0,05 % na stran\n")
    print(fmt_table(results))
    print("\nPo letih (%):")
    print(fmt_years(results))
    print("\nRobustnost B2 (dolžina povprečja):")
    print(fmt_table(rob))
    Path(args.json).write_text(json.dumps({"symbols": args.symbols, "variants": results, "robustness": rob},
                                          ensure_ascii=False, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
