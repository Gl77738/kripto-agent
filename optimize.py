"""Weekly parameter test for the B6 trend agent: propose a better setting, never apply it.

For every candidate in a small grid (SMA set x volatility target x rebalance band) the
backtest from trend_daily.py runs on two histories:
    D1 = BTC + ETH since 2018 (several bull and bear markets)
    D2 = all agent coins since the youngest one has 200+ days of data
The score of a candidate is its WORSE Sharpe of the two, so it has to work on both.
A proposal is made only if the best candidate
    - improves that score by at least min_sharpe_gain,
    - has at least as many profitable 365-day windows on both histories,
    - has a max drawdown at most max_dd_worse percentage points worse,
    - and at least half of its grid neighbours also beat the current setting
      (an isolated lucky spike is rejected as overfitting).
The 1/5 position cap, the coins and the costs are never changed.

A walk-forward check also shows whether choosing parameters this way would have
helped in the past: for each year, pick the best candidate on data before it,
then measure that year, against keeping the current setting.

    python optimize.py --out state/optimization.json
    python optimize.py --apply proposal --config config.yaml   # write the proposal into config.yaml
"""
from __future__ import annotations

import argparse
import copy
import itertools
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from trend_daily import Params, load_daily, simulate, stats
from utils import load_config

GRID = {
    "lookbacks": [(20, 50, 100), (50, 100, 200), (100, 150, 200), (50, 150, 250)],
    "vol_target": [0.3, 0.4, 0.5, 0.6],
    "rebalance_band": [0.15, 0.25, 0.4],
}
RULES = {"min_sharpe_gain": 0.10, "max_dd_worse": 3.0, "neighbour_share": 0.5}


def params_from(t: dict, **over) -> Params:
    base = {"lookbacks": tuple(t["lookbacks"]), "vol_target": t["vol_target"],
            "rebalance_band": t["rebalance_band"]}
    base.update(over)
    return Params(name=str(base), lookbacks=tuple(base["lookbacks"]), vol_target=base["vol_target"],
                  vol_lookback=t["vol_lookback"], rebalance_band=base["rebalance_band"],
                  fee_per_side=t["fee_per_side"], slippage=t["slippage"],
                  max_position_pct=t.get("max_position_pct"))


def histories(symbols: list[str], refresh: bool = False) -> dict[str, dict]:
    all_data = {s: load_daily(s, refresh) for s in symbols}
    core = {s: all_data[s] for s in symbols if s in ("BTC/EUR", "ETH/EUR")} or all_data
    return {"D1": core, "D2": all_data}


def warm_start(data: dict) -> pd.Timestamp:
    return max(d.index[0] for d in data.values()) + pd.Timedelta(days=260)   # SMA250 + vol window


def evaluate(t: dict, cand: dict, hist: dict) -> dict:
    out = {}
    for name, data in hist.items():
        st = stats(simulate(data, params_from(t, **cand), start=warm_start(data)))
        out[name] = {k: st[k] for k in ("cagr_pct", "max_dd_pct", "sharpe", "win_years_pct", "worst_year_pct",
                                        "trades_per_year")}
    out["score"] = min(out[n]["sharpe"] for n in hist)
    return out


def key(c: dict) -> str:
    return f"SMA {'/'.join(map(str, c['lookbacks']))} · volatilnost {c['vol_target']:.0%} · pas {c['rebalance_band']:.0%}"


def neighbours(c: dict) -> list[dict]:
    out = []
    for field, values in GRID.items():
        vals = list(values)
        cur = tuple(c[field]) if field == "lookbacks" else c[field]
        if cur not in vals:
            continue
        i = vals.index(cur)
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                n = dict(c)
                n[field] = vals[j]
                out.append(n)
    return out


def ok_vs(best: dict, cur: dict, hist: dict) -> tuple[bool, list[str]]:
    why = []
    if best["score"] - cur["score"] < RULES["min_sharpe_gain"]:
        why.append(f"Sharpe izboljšan le za {best['score'] - cur['score']:+.2f} (potrebno +{RULES['min_sharpe_gain']:.2f})")
    for n in hist:
        if (best[n]["win_years_pct"] or 0) < (cur[n]["win_years_pct"] or 0):
            why.append(f"{n}: manj dobičkonosnih let ({best[n]['win_years_pct']:.0f} % < {cur[n]['win_years_pct']:.0f} %)")
        if best[n]["max_dd_pct"] < cur[n]["max_dd_pct"] - RULES["max_dd_worse"]:
            why.append(f"{n}: večji padec ({best[n]['max_dd_pct']:.1f} % proti {cur[n]['max_dd_pct']:.1f} %)")
    return not why, why


def walk_forward(t: dict, data: dict, cands: list[dict], years: list[int]) -> dict:
    """Each year: choose on all data before it (score = Sharpe), measure that year."""
    cur = {"lookbacks": tuple(t["lookbacks"]), "vol_target": t["vol_target"], "rebalance_band": t["rebalance_band"]}
    rows = []
    for y in years:
        start_y = pd.Timestamp(f"{y}-01-01", tz="UTC")
        end_y = pd.Timestamp(f"{y + 1}-01-01", tz="UTC")
        train = {s: d[d.index < start_y] for s, d in data.items()}
        if min(len(d) for d in train.values()) < 600:
            continue
        best, best_s = cur, -9.0
        for c in cands:
            s = stats(simulate(train, params_from(t, **c), start=warm_start(train)))["sharpe"]
            if s > best_s:
                best, best_s = c, s
        test = {s: d[d.index < end_y] for s, d in data.items()}

        def year_ret(c):
            eq = simulate(test, params_from(t, **c), start=start_y)["equity"]
            return (eq.iloc[-1] / eq.iloc[0] - 1) * 100 if len(eq) > 1 else 0.0

        rows.append({"year": y, "chosen": key(best), "chosen_pct": year_ret(best), "current_pct": year_ret(cur)})
    diff = [r["chosen_pct"] - r["current_pct"] for r in rows]
    return {"years": rows, "avg_gain_pp": sum(diff) / len(diff) if diff else None,
            "better_years": sum(d > 0 for d in diff), "n_years": len(diff)}


def run(cfg: dict, refresh: bool = False, with_walk_forward: bool = True) -> dict:
    t = cfg["trend"]
    hist = histories(t["symbols"], refresh)
    cands = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    current = {"lookbacks": tuple(t["lookbacks"]), "vol_target": t["vol_target"], "rebalance_band": t["rebalance_band"]}
    if current not in cands:
        cands.append(current)
    results = {key(c): {"params": c, **evaluate(t, c, hist)} for c in cands}
    cur = results[key(current)]
    ranked = sorted(results.values(), key=lambda r: r["score"], reverse=True)
    best = ranked[0]
    ok, why = ok_vs(best, cur, hist)
    if ok and best["params"] != current:
        nb = [results[key(n)] for n in neighbours(best["params"]) if key(n) in results]
        share = sum(n["score"] > cur["score"] for n in nb) / len(nb) if nb else 0
        if share < RULES["neighbour_share"]:
            ok = False
            why.append(f"le {share:.0%} sosednjih nastavitev je boljših od trenutne (osamljen vrh = verjetno naključje)")
    proposal = None
    if ok and best["params"] != current:
        proposal = {f"trend.{k}": (list(v) if isinstance(v, tuple) else v)
                    for k, v in best["params"].items() if v != current[k]}
    out = {
        "generated": datetime.now(timezone.utc).isoformat(),
        "histories": {n: f"{', '.join(d)} od {warm_start(d).date()}" for n, d in hist.items()},
        "rules": RULES,
        "tested": len(results),
        "current": {"name": key(current), **{k: v for k, v in cur.items() if k != "params"}},
        "best": {"name": key(best["params"]), **{k: v for k, v in best.items() if k != "params"}},
        "top5": [{"name": key(r["params"]), "score": r["score"], "D1": r["D1"], "D2": r["D2"]} for r in ranked[:5]],
        "proposal": proposal,
        "decision": ("predlog spremembe" if proposal else
                     "trenutne nastavitve ostanejo" + (": " + "; ".join(why) if why else " (so že najboljše)")),
    }
    if with_walk_forward:
        y1 = hist["D1"]
        last = max(d.index[-1] for d in y1.values()).year
        out["walk_forward"] = walk_forward(t, y1, cands, list(range(2021, last + 1)))
    return out


def apply_proposal(config_path: str, proposal: dict) -> None:
    import settings
    settings.write_config_values(config_path, proposal)


def main() -> None:
    ap = argparse.ArgumentParser(description="Tedenski test parametrov trend agenta B6")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--out", default="trend_state/optimization.json")
    ap.add_argument("--refresh", action="store_true", help="ponovno prenesi dnevne sveče")
    ap.add_argument("--no-walk-forward", action="store_true")
    ap.add_argument("--apply", metavar="OPTIMIZATION_JSON", help="zapiši predlog iz datoteke v config.yaml")
    args = ap.parse_args()
    if args.apply:
        res = json.loads(Path(args.apply).read_text(encoding="utf-8"))
        if not res.get("proposal"):
            print("Ni predloga.")
            return
        apply_proposal(args.config, res["proposal"])
        print("Zapisano v", args.config, ":", res["proposal"])
        return
    cfg = load_config(args.config)
    res = run(cfg, refresh=args.refresh, with_walk_forward=not args.no_walk_forward)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"Preizkušenih {res['tested']} nastavitev. Trenutno: {res['current']['name']} (Sharpe {res['current']['score']:.2f}). "
          f"Najboljše: {res['best']['name']} (Sharpe {res['best']['score']:.2f}).")
    print("Odločitev:", res["decision"])
    wf = res.get("walk_forward")
    if wf and wf["n_years"]:
        print(f"Preizkus naprej: izbira na preteklih podatkih je bila boljša v {wf['better_years']} od {wf['n_years']} let, "
              f"povprečno {wf['avg_gain_pp']:+.1f} odstotne točke na leto.")


if __name__ == "__main__":
    main()
