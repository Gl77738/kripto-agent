"""Two agents on the same history: current settings (A) vs changed settings (B).

    python compare.py --set risk.fee_per_side=0.0016
    python compare.py --set strategy.target_atr=3.5 --set risk.cost_multiple=2.5 --days 365

Both run the same backtest code (rules, no Claude) in parallel on the same
candles, so the only difference is the setting you changed.
"""
from __future__ import annotations

import argparse
import json

import backtest
from report import num
from utils import load_config

ROWS = [
    ("Končni kapital (EUR)", "equity", 2),
    ("Donos %", "return_pct", 2),
    ("Posli", "n_closed", 0),
    ("Delež dobičkonosnih %", "win_rate", 1),
    ("Profit factor", "profit_factor", 2),
    ("Povprečen R", "avg_r", 2),
    ("Največji drawdown %", "max_drawdown_pct", 2),
    ("Provizije (EUR)", "fees", 2),
    ("Okolje primerno % časa", "env_suitable_pct", 1),
]


def fmt(m: dict, key: str, d: int) -> str:
    if key == "profit_factor" and m.get("profit_factor_inf"):
        return "∞"
    v = m.get(key)
    return "–" if v is None else num(v, d)


def table(a: dict, b: dict) -> str:
    lines = [f"{'':26s} {'A (trenutno)':>14s} {'B (spremenjeno)':>16s}"]
    for label, key, d in ROWS:
        lines.append(f"{label:26s} {fmt(a, key, d):>14s} {fmt(b, key, d):>16s}")
    for sym, r in a["buy_and_hold_pct"].items():
        lines.append(f"{'Kupi in drži ' + sym:26s} {num(r):>14s} {num(r):>16s}")
    return "\n".join(lines)


def periods_table(a: dict, b: dict) -> str:
    lines = [f"{'obdobje':10s} {'A %':>8s} {'A posli':>8s} {'B %':>8s} {'B posli':>8s}"]
    pb = {p["period"]: p for p in b.get("periods", [])}
    for p in a.get("periods", []):
        q = pb.get(p["period"], {})
        lines.append(f"{p['period']:10s} {p['return_pct']:+8.2f} {p['trades']:8d} "
                     f"{q.get('return_pct', float('nan')):+8.2f} {q.get('trades', 0):8d}")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Primerjava dveh agentov na isti zgodovini")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--set", action="append", required=True, metavar="KLJUČ=VREDNOST")
    ap.add_argument("--json", help="shrani rezultat v JSON")
    args = ap.parse_args()

    cfg_a = load_config(args.config)
    cfg_b = backtest.parse_set(cfg_a, args.set)
    print(f"A: trenutne nastavitve | B: {', '.join(args.set)} | obdobje {args.days} dni ...", flush=True)
    a, b = backtest.compare(cfg_a, cfg_b, args.days)
    print()
    print(table(a, b))
    print("\nPo četrtletjih:")
    print(periods_table(a, b))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"changes": args.set, "days": args.days, "a": a, "b": b}, f, ensure_ascii=False, indent=1, default=str)


if __name__ == "__main__":
    main()
