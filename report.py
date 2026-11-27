"""Readable report (report.md) and trades.csv. Works during and after the test."""
from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from journal import Journal
from utils import load_config, parse_iso, utc_now


def fmt_time(s: str | None, tz: ZoneInfo) -> str:
    dt = parse_iso(s)
    return dt.astimezone(tz).strftime("%d.%m. %H:%M") if dt else ""


def num(x, d: int = 2) -> str:
    """Slovenian number format: 1.234,56"""
    if x is None:
        return "–"
    s = f"{x:,.{d}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def max_drawdown(equity: list[float]) -> float:
    peak, mdd = float("-inf"), 0.0
    for e in equity:
        peak = max(peak, e)
        if peak > 0:
            mdd = max(mdd, 1 - e / peak)
    return mdd


def compute_metrics(j: Journal, marks: dict[str, float] | None = None,
                    end_prices: dict[str, float] | None = None) -> dict:
    """All headline numbers from the journal. `marks` value open positions."""
    closed = j.closed_trades()
    opens = j.open_trades()
    start_cap = float(j.get("start_capital", 0) or 0)
    cash = float(j.get("cash", start_cap) or 0)
    marks = marks or {}
    open_value = sum(p["qty"] * marks.get(p["symbol"], p["entry_price"]) for p in opens)
    equity = cash + open_value

    wins = [t["pnl_eur"] for t in closed if t["pnl_eur"] > 0]
    losses = [t["pnl_eur"] for t in closed if t["pnl_eur"] <= 0]
    fees = sum((t["entry_fee"] or 0) + (t["exit_fee"] or 0) for t in closed) + sum(p["entry_fee"] for p in opens)
    durations = [
        (parse_iso(t["exit_time"]) - parse_iso(t["entry_time"])).total_seconds() / 60 for t in closed
    ]
    eq_rows = [r["equity"] for r in j.db.execute("SELECT equity FROM sim_equity ORDER BY time")]
    llm = j.db.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) cost, COALESCE(AVG(latency_ms),0) lat, "
        "SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) errs FROM llm_calls").fetchone()
    env = j.db.execute("SELECT COUNT(*) n, COALESCE(SUM(suitable),0) ok FROM sim_environment").fetchone()

    start_prices = j.get("start_prices") or {}
    bh = {}
    for sym, p0 in start_prices.items():
        p1 = (end_prices or {}).get(sym) or marks.get(sym)
        if p0 and p1:
            bh[sym] = (p1 / p0 - 1) * 100

    rs = [t["r_multiple"] for t in closed if t["r_multiple"] is not None]
    return {
        "start_capital": start_cap,
        "equity": equity,
        "cash": cash,
        "return_pct": (equity / start_cap - 1) * 100 if start_cap else 0.0,
        "n_closed": len(closed),
        "n_open": len(opens),
        "win_rate": len(wins) / len(closed) * 100 if closed else None,
        "profit_factor": (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else (None if not wins else float("inf")),
        "pnl_closed": sum(t["pnl_eur"] for t in closed),
        "avg_r": sum(rs) / len(rs) if rs else None,
        "max_drawdown_pct": max_drawdown(eq_rows + [equity]) * 100,
        "fees": fees,
        "avg_duration_min": sum(durations) / len(durations) if durations else None,
        "llm_calls": llm["n"],
        "llm_cost_usd": llm["cost"],
        "llm_avg_latency_ms": llm["lat"],
        "llm_errors": llm["errs"] or 0,
        "env_suitable_pct": env["ok"] / env["n"] * 100 if env["n"] else None,
        "buy_and_hold_pct": bh,
    }


def per_day(j: Journal, tz: ZoneInfo) -> list[tuple[str, int, float]]:
    days: dict[str, list[float]] = {}
    for t in j.closed_trades():
        d = parse_iso(t["exit_time"]).astimezone(tz).strftime("%d.%m.%Y")
        days.setdefault(d, []).append(t["pnl_eur"])
    return [(d, len(v), sum(v)) for d, v in days.items()]


def llm_text(t: dict) -> str:
    reasons = json.loads(t.get("llm_reasons") or "[]")
    return f"{t['llm_decision']}: {'; '.join(reasons)}" if reasons else (t.get("llm_decision") or "")


def write_trades_csv(j: Journal, path: str, tz: ZoneInfo) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["id", "simbol", "status", "cas_nakupa", "cena_nakupa", "kolicina", "provizija_nakup",
                    "cas_prodaje", "cena_prodaje", "provizija_prodaja", "pnl_eur", "pnl_pct",
                    "razlog_nakupa", "claude", "razlog_prodaje"])
        for t in j.closed_trades() + j.open_trades():
            w.writerow([
                t["id"], t["symbol"], t["status"], fmt_time(t["entry_time"], tz), t["entry_price"], t["qty"],
                round(t["entry_fee"], 4), fmt_time(t["exit_time"], tz), t["exit_price"],
                round(t["exit_fee"], 4) if t["exit_fee"] is not None else "",
                round(t["pnl_eur"], 4) if t["pnl_eur"] is not None else "",
                round(t["pnl_pct"], 3) if t["pnl_pct"] is not None else "",
                t["buy_reason"], llm_text(t), t["sell_reason"] or "odprto",
            ])


def render_markdown(j: Journal, m: dict, tz: ZoneInfo, title: str) -> str:
    start, end = parse_iso(j.get("test_start")), parse_iso(j.get("test_end"))
    L = [f"# {title}", ""]
    if start:
        L.append(f"Obdobje: {start.astimezone(tz):%d.%m.%Y %H:%M} – "
                 f"{(end or utc_now()).astimezone(tz):%d.%m.%Y %H:%M} ({tz.key})  ")
    L.append(f"Ustvarjeno: {datetime.now(tz):%d.%m.%Y %H:%M}")
    L += ["", "## 1. Povzetek", "", "| Metrika | Vrednost |", "|---|---|"]
    pf = m["profit_factor"]
    rows = [
        ("Začetni kapital", f"{num(m['start_capital'])} EUR"),
        ("Končni kapital", f"{num(m['equity'])} EUR"),
        ("Donos", f"{num(m['return_pct'])} %"),
        ("Posli (zaprti / odprti)", f"{m['n_closed']} / {m['n_open']}"),
        ("Delež dobičkonosnih", f"{num(m['win_rate'], 1)} %" if m["win_rate"] is not None else "–"),
        ("Profit factor", "∞" if pf == float("inf") else num(pf)),
        ("Povprečen rezultat (R)", num(m["avg_r"])),
        ("Največji drawdown", f"{num(m['max_drawdown_pct'])} %"),
        ("Provizije skupaj", f"{num(m['fees'])} EUR"),
        ("Povprečno trajanje posla", f"{num(m['avg_duration_min'], 0)} min" if m["avg_duration_min"] else "–"),
        ("Klici Clauda / ocenjena cena", f"{m['llm_calls']} / {num(m['llm_cost_usd'], 3)} USD"),
        ("Delež časa, ko je bilo okolje primerno", f"{num(m['env_suitable_pct'], 1)} %" if m["env_suitable_pct"] is not None else "–"),
    ]
    for sym, r in m["buy_and_hold_pct"].items():
        rows.append((f"Kupi in drži {sym}", f"{num(r)} %"))
    L += [f"| {a} | {b} |" for a, b in rows]

    L += ["", "## 2. Posli po dnevih", ""]
    days = per_day(j, tz)
    if days:
        L += ["| Dan | Posli | P&L EUR |", "|---|---|---|"] + [f"| {d} | {n} | {num(p)} |" for d, n, p in days]
    else:
        L.append("Ni zaprtih poslov.")

    L += ["", "## 3. Vsi posli", ""]
    trades = j.closed_trades() + j.open_trades()
    if trades:
        L += ["| # | Simbol | Nakup | Cena nakupa | Prodaja | Cena prodaje | Količina | P&L EUR | P&L % | Razlog nakupa | Claude | Razlog prodaje |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for t in trades:
            L.append("| " + " | ".join([
                str(t["id"]), t["symbol"], fmt_time(t["entry_time"], tz), num(t["entry_price"], 4),
                fmt_time(t["exit_time"], tz) or "odprto", num(t["exit_price"], 4) if t["exit_price"] else "–",
                f"{t['qty']:.6g}", num(t["pnl_eur"]) if t["pnl_eur"] is not None else "–",
                num(t["pnl_pct"]) if t["pnl_pct"] is not None else "–",
                t["buy_reason"] or "", llm_text(t).replace("|", "/"), t["sell_reason"] or "odprto",
            ]) + " |")
    else:
        L.append("Ni poslov. Strategija trguje samo, ko je okolje primerno.")

    L += ["", "## 4. Signali, ki niso bili izvedeni", ""]
    sigs = [dict(r) for r in j.db.execute("SELECT * FROM sim_signals WHERE status != 'izveden' ORDER BY id")]
    if sigs:
        L += ["| Čas | Simbol | Status | Razlog | Signal |", "|---|---|---|---|---|"]
        for s in sigs:
            L.append(f"| {fmt_time(s['time'], tz)} | {s['symbol']} | {s['status']} | "
                     f"{(s['detail'] or '').replace('|', '/')} | {s['reason']} |")
    else:
        L.append("Ni zavrnjenih ali blokiranih signalov.")

    errs = j.db.execute("SELECT COUNT(*) FROM errors").fetchone()[0]
    L += ["", f"Napake v dnevniku: {errs}. Zadnji heartbeat: {fmt_time(j.get('heartbeat'), tz) or '–'}.", ""]
    return "\n".join(L)


def current_marks(j: Journal, cfg: dict) -> dict[str, float]:
    """Latest known close per symbol (from the environment log) for valuing open positions."""
    marks = {}
    for s in j.get("symbols") or cfg["symbols"]:
        r = j.db.execute("SELECT close FROM sim_environment WHERE symbol=? ORDER BY id DESC LIMIT 1", (s,)).fetchone()
        if r and r["close"]:
            marks[s] = r["close"]
    return marks


def main() -> None:
    ap = argparse.ArgumentParser(description="Poročilo simulacije")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--db", default=None)
    ap.add_argument("--out", default="report.md")
    ap.add_argument("--csv", default="trades.csv")
    args = ap.parse_args()
    cfg = load_config(args.config)
    tz = ZoneInfo(cfg.get("timezone", "Europe/Ljubljana"))
    j = Journal(args.db or cfg["db_path"])
    marks = current_marks(j, cfg)
    m = compute_metrics(j, marks)
    title = "Poročilo 7-dnevnega simulacijskega testa" if j.get("finished") else "Vmesno poročilo simulacije"
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(render_markdown(j, m, tz, title))
    write_trades_csv(j, args.csv, tz)
    print(f"Zapisano: {args.out}, {args.csv}  |  kapital {num(m['equity'])} EUR, donos {num(m['return_pct'])} %, "
          f"posli {m['n_closed']} zaprtih / {m['n_open']} odprtih")


if __name__ == "__main__":
    main()
