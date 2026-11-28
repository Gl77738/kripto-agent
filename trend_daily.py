"""Daily trend following (time-series momentum) vs buy & hold, with optional shorting.

Rule per coin, decided once a day after the daily close:
    close > SMA(n)  ->  long
    close < SMA(n)  ->  cash (long_flat)  or  short (long_short)
Position size per coin = 1/k of capital, optionally scaled by volatility:
    scale = min(max_scale, target_vol / realized_vol_30d)      (max_scale 1 = no leverage)
Execution at the NEXT day's open, so a decision never uses a price it could not
have traded at. Fees + slippage on every change of position. Borrowed money (a
leveraged long) and borrowed coins (a short) pay a daily borrow / funding cost.
Leverage is simulated at account level: if the day's worst prices (low for longs,
high for shorts, all at once = conservative) push equity below
maint_ratio x used margin, every position is liquidated at those prices and a
liquidation fee is charged. Cash earns nothing.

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
    borrow_cost_per_day: float = 0.0006  # per day, on borrowed EUR (leveraged long) and on short size
    leverage: float = 1.0              # position = signal x leverage x (equity / k)
    max_position_pct: float | None = None  # cap one position at this share of equity (0.2 = 1/5)
    maint_ratio: float = 0.40          # liquidation when equity < maint_ratio x (position value / leverage)
    liq_fee: float = 0.02              # charged on position value at liquidation
    lookbacks: tuple = ()              # ensemble: average of the signals of several SMA lengths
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
    neg = -1.0 if p.mode == "long_short" else 0.0
    parts = []
    for n in (p.lookbacks or (p.sma,)):
        sma = c.rolling(n).mean()
        part = pd.Series(np.where(c > sma, 1.0, neg), index=df.index)
        part[sma.isna()] = np.nan
        parts.append(part)
    sig = pd.concat(parts, axis=1).mean(axis=1, skipna=False)
    if p.vol_target:
        vol = np.log(c / c.shift(1)).rolling(p.vol_lookback).std() * math.sqrt(365)
        scale = (p.vol_target / vol).clip(upper=p.max_scale)
        sig = sig * scale
    return sig


def simulate(data: dict[str, pd.DataFrame], p: Params, start: pd.Timestamp | None = None) -> dict:
    """Account with k coins; target position per coin = signal x leverage x equity / k."""
    k = len(data)
    idx = pd.DatetimeIndex(sorted(set.intersection(*(set(d.index) for d in data.values()))))
    px = {f: pd.DataFrame({s: d[f].reindex(idx) for s, d in data.items()}) for f in ("open", "high", "low")}
    targets = pd.DataFrame({s: target_weights(d, p).reindex(idx) for s, d in data.items()})
    first = targets.dropna().index[0]
    if start is not None:
        first = max(first, start)
    idx = idx[idx >= first]
    O, H, Lo = (px[f].loc[idx] for f in ("open", "high", "low"))
    targets = targets.loc[idx]

    cost_rate = p.fee_per_side + p.slippage
    syms = list(data)
    E = 1.0
    q = {s: 0.0 for s in syms}          # units held (negative = short)
    rows, flips, fees, borrow, liquidations = [], 0, 0.0, 0.0, 0
    for i in range(len(idx) - 1):
        day, nxt = idx[i], idx[i + 1]
        o = {s: O.at[day, s] for s in syms}
        # 1) trade at today's open on yesterday's decision
        if E > 0:
            for s in syms:
                if p.mode == "buy_hold":
                    tgt_val = (E / k) * p.leverage / (1 + cost_rate) if i == 0 else q[s] * o[s]
                else:
                    t = targets.at[idx[i - 1], s] if i > 0 else 0.0
                    tgt_val = t * p.leverage * E / k
                    if p.max_position_pct is not None:
                        cap = p.max_position_pct * E * p.leverage
                        tgt_val = max(-cap, min(cap, tgt_val))
                cur_val = q[s] * o[s]
                flip = np.sign(tgt_val) != np.sign(cur_val)
                drift = abs(tgt_val - cur_val) > p.rebalance_band * max(abs(cur_val), 1e-12)
                if flip or (p.mode != "buy_hold" and drift):
                    c = abs(tgt_val - cur_val) * cost_rate
                    E -= c
                    fees += c
                    flips += int(flip and tgt_val != 0)
                    q[s] = tgt_val / o[s]
        # 2) intraday: liquidation check at the day's worst prices
        if p.leverage > 1 and any(q.values()):
            worst = {s: (Lo.at[day, s] if q[s] > 0 else H.at[day, s]) for s in syms}
            E_w = E + sum(q[s] * (worst[s] - o[s]) for s in syms)
            used = sum(abs(q[s]) * worst[s] for s in syms) / p.leverage
            if E_w < p.maint_ratio * used:
                E = max(0.0, E_w - p.liq_fee * sum(abs(q[s]) * worst[s] for s in syms))
                q = {s: 0.0 for s in syms}
                liquidations += 1
        # 3) hold to tomorrow's open; pay borrow on borrowed EUR and borrowed coins
        long_val = sum(q[s] * o[s] for s in syms if q[s] > 0)
        short_val = sum(-q[s] * o[s] for s in syms if q[s] < 0)
        b = (max(0.0, long_val - E) + short_val) * p.borrow_cost_per_day
        E += sum(q[s] * (O.at[nxt, s] - o[s]) for s in syms) - b
        borrow += b
        if E <= 0:                       # ruin: nothing left to trade
            E, q = 0.0, {s: 0.0 for s in syms}
        expo = (sum(abs(q[s]) * O.at[nxt, s] for s in syms) / E) if E > 0 else 0.0
        rows.append((nxt, E, expo))
    df = pd.DataFrame(rows, columns=["time", "equity", "exposure"]).set_index("time")
    return {"params": p, "equity": df["equity"], "exposure": df["exposure"], "trades": flips,
            "fees": fees, "borrow": borrow, "liquidations": liquidations}


def stats(res: dict) -> dict:
    eq = res["equity"]
    rets = eq.pct_change().dropna()
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    peak = eq.cummax()
    dd = (eq / peak - 1).min()
    sharpe = rets.mean() / rets.std() * math.sqrt(365) if rets.std() > 0 else 0.0
    cagr = eq.iloc[-1] ** (1 / years) - 1 if years > 0 and eq.iloc[-1] > 0 else -1.0
    by_year = eq.groupby(eq.index.year).agg(["first", "last"])
    prev = None
    yearly = {}
    for y, row in by_year.iterrows():
        base = prev if prev is not None else 1.0
        yearly[int(y)] = (row["last"] / base - 1) * 100
        prev = row["last"]
    # consistency: share of all 365-day windows with a positive return
    roll = (eq / eq.shift(365) - 1).dropna()
    return {
        "name": res["params"].name,
        "win_years_pct": float((roll > 0).mean() * 100) if len(roll) else None,
        "worst_year_pct": float(roll.min() * 100) if len(roll) else None,
        "liquidations": res.get("liquidations", 0),
        "borrow": res.get("borrow", 0.0),
        "from": eq.index[0].date().isoformat(), "to": eq.index[-1].date().isoformat(),
        "total_pct": (eq.iloc[-1] - 1) * 100,
        "cagr_pct": cagr * 100,
        "max_dd_pct": dd * 100,
        "sharpe": sharpe,
        "calmar": (cagr / abs(dd)) if dd < 0 else None,
        "trades": res["trades"],
        "trades_per_year": res["trades"] / years if years else None,
        "exposure_pct": float(res["exposure"].mean() * 100),   # gross position / equity
        "yearly_pct": yearly,
    }


def variants(base_fee: float = 0.0026, slip: float = 0.0005) -> list[Params]:
    kw = {"fee_per_side": base_fee, "slippage": slip}
    ens = (50, 100, 200)
    return [
        Params("A kupi in drži", mode="buy_hold", vol_target=None, **kw),
        Params("B1 trend SMA100", sma=100, vol_target=None, **kw),
        Params("B2 trend SMA100 + volatilnost", sma=100, vol_target=0.40, **kw),
        Params("B5 kombinacija SMA 50/100/200", lookbacks=ens, vol_target=None, **kw),
        Params("B6 kombinacija + volatilnost", lookbacks=ens, vol_target=0.40, **kw),
        Params("B3 dolgo/kratko, izposoja 0,06 %", sma=100, mode="long_short", vol_target=0.40,
               borrow_cost_per_day=0.0006, **kw),
    ]


def leverage_variants(base_fee: float = 0.0026, slip: float = 0.0005) -> list[Params]:
    kw = {"fee_per_side": base_fee, "slippage": slip}
    out = []
    for name, extra in (("B1", {"sma": 100, "vol_target": None}), ("B2", {"sma": 100, "vol_target": 0.40})):
        for lev in (1, 2, 3):
            for cost, label in ((0.0006, "0,06 %/dan"), (0.0003, "0,03 %/dan")):
                if lev == 1 and cost == 0.0003:
                    continue
                out.append(Params(f"{name} vzvod {lev}x" + (f", izposoja {label}" if lev > 1 else ""),
                                  leverage=float(lev), borrow_cost_per_day=cost, **extra, **kw))
    return out


def robustness(base: Params) -> list[Params]:
    out = []
    for n in (50, 100, 150, 200):
        q = Params(**{**asdict(base), "sma": n, "name": f"SMA{n}"})
        out.append(q)
    return out


def fmt_table(rows: list[dict]) -> str:
    head = (f"{'agent':40s} {'skupaj %':>9s} {'letno %':>8s} {'max DD %':>9s} {'Sharpe':>7s} "
            f"{'leta v plusu %':>14s} {'najslabše leto %':>16s} {'likv.':>5s} {'posli/l':>8s}")
    lines = [head]
    for r in rows:
        wy = "–" if r["win_years_pct"] is None else f"{r['win_years_pct']:.0f}"
        wo = "–" if r["worst_year_pct"] is None else f"{r['worst_year_pct']:+.0f}"
        lines.append(f"{r['name']:40s} {r['total_pct']:+9.0f} {r['cagr_pct']:+8.1f} {r['max_dd_pct']:9.1f} "
                     f"{r['sharpe']:7.2f} {wy:>14s} {wo:>16s} {r['liquidations']:5d} {r['trades_per_year']:8.1f}")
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
    warm = max(d.index[0] for d in data.values()) + pd.Timedelta(days=210)
    results = [stats(simulate(data, p, start=warm)) for p in variants(args.fee)]
    lev = [stats(simulate(data, p, start=warm)) for p in leverage_variants(args.fee)]
    rob = [stats(simulate(data, p, start=warm)) for p in robustness(variants(args.fee)[2])]

    print(f"Kovanci: {', '.join(args.symbols)} | obdobje {results[0]['from']} – {results[0]['to']} | "
          f"provizija {args.fee * 100:.2f} % + zdrs 0,05 % na stran\n")
    print(fmt_table(results))
    print("\nPo letih (%):")
    print(fmt_years(results))
    print("\nVzvod (likvidacija pri kapitalu < 40 % uporabljene marže, provizija likvidacije 2 %):")
    print(fmt_table(lev))
    print("\nRobustnost B2 (dolžina povprečja):")
    print(fmt_table(rob))
    Path(args.json).write_text(json.dumps({"symbols": args.symbols, "variants": results, "leverage": lev,
                                           "robustness": rob}, ensure_ascii=False, indent=1, default=str),
                               encoding="utf-8")


if __name__ == "__main__":
    main()
