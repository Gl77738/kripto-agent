"""B6 trend agent (paper): one decision per day, real public prices, simulated money.

Rule (the same functions as the backtest in trend_daily.py):
    signal per coin = average of [close > SMA50, close > SMA100, close > SMA200]   -> 0, 1/3, 2/3, 1
    size            = signal x min(1, 40 % / realised volatility 30 d) x equity / k,
                      capped at max_position_pct of equity (default 1/5)
Runs once after the daily close (00:00 UTC). Trades at the current ask / bid with
slippage and fees, only when a position changes sign or its size moves >25 %.
Claude writes a short weekly review (Mondays) into reviews/<year>-W<week>.md; it never
places or changes trades. TREND_REPORT.md shows the current state (readable on GitHub, also on a phone).

    python trend_agent.py                 # one daily run (safe to repeat: skips a day already done)
    python trend_agent.py --report-only   # rebuild report + dashboard from the database
    python trend_agent.py --review-input  # data + instructions for a weekly review written in Claude Code
    python trend_agent.py --save-review pregled.md   # store that review (no API key needed)
Real trading is not implemented.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from trend_daily import Params, target_weights
from utils import iso, load_config, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, symbol TEXT, side TEXT, qty REAL, price REAL,
    value_eur REAL, fee_eur REAL, weight_before REAL, weight_after REAL, reason TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, symbol TEXT, close REAL,
    sma50 REAL, sma100 REAL, sma200 REAL, signal REAL, vol REAL, target REAL, current REAL, action TEXT
);
CREATE TABLE IF NOT EXISTS daily (
    day TEXT PRIMARY KEY, equity REAL, cash REAL, positions TEXT, prices TEXT, bh_equity REAL
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, model TEXT, text TEXT,
    input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, error TEXT
);
CREATE TABLE IF NOT EXISTS errors (id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, symbol TEXT, message TEXT);
"""


# ---------------------------------------------------------------- storage
class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def get(self, key, default=None):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def set(self, key, value):
        self.db.execute("INSERT INTO meta VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value, default=str)))

    def insert(self, table, **f):
        self.db.execute(f"INSERT INTO {table} ({', '.join(f)}) VALUES ({', '.join('?' * len(f))})", tuple(f.values()))

    def rows(self, sql, *a):
        return [dict(r) for r in self.db.execute(sql, a)]


PARAM_INFO = [  # key, label, how to read it
    ("symbols", "Kovanci", "kovanci, s katerimi agent trguje"),
    ("start_capital", "Začetni kapital (EUR)", "navidezni vložek ob začetku"),
    ("max_position_pct", "Največ na pozicijo", "en kovanec največ ta delež kapitala"),
    ("lookbacks", "Drseča povprečja (dni)", "signal = delež povprečij, nad katerimi je zaprtje"),
    ("vol_target", "Ciljna volatilnost", "manjša pozicija, ko je trg nemiren; nikoli vzvod"),
    ("vol_lookback", "Okno volatilnosti (dni)", "iz koliko dni se meri volatilnost"),
    ("rebalance_band", "Pas za popravek velikosti", "velikost se popravi šele ob spremembi nad tem deležem"),
    ("fee_per_side", "Provizija na stran", "Kraken taker; v simulaciji pri vsakem nakupu in prodaji"),
    ("slippage", "Zdrs na stran", "slabša cena izvedbe od knjige naročil"),
]


def param_snapshot(t: dict) -> dict:
    return {k: t.get(k) for k, _, _ in PARAM_INFO}


def trend_params(t: dict) -> Params:
    return Params(name="B6", lookbacks=tuple(t["lookbacks"]), vol_target=t["vol_target"],
                  vol_lookback=t["vol_lookback"], max_scale=1.0, rebalance_band=t["rebalance_band"],
                  fee_per_side=t["fee_per_side"], slippage=t["slippage"],
                  max_position_pct=t.get("max_position_pct"))


# ---------------------------------------------------------------- one daily run
def daily_run(cfg: dict, store: Store, market, now: datetime | None = None, force: bool = False) -> dict:
    """market: object with daily(symbol) -> closed daily OHLCV DataFrame, book(symbol) -> dict(bid, ask),
    min_order(symbol) -> dict. Returns a summary of what happened."""
    t = cfg["trend"]
    now = now or utc_now()
    syms = t["symbols"]
    k = len(syms)
    p = trend_params(t)
    cost = t["fee_per_side"]
    slip = t["slippage"]

    if store.get("cash") is None:
        store.set("cash", float(t["start_capital"]))
        store.set("start_capital", float(t["start_capital"]))
        store.set("positions", {s: 0.0 for s in syms})
        store.set("started", iso(now))

    frames = {s: market.daily(s) for s in syms}
    day = min(f.index[-1] for f in frames.values()).date().isoformat()   # last CLOSED daily candle
    if store.get("last_day") == day and not force:
        return {"skipped": True, "day": day}

    books = {s: market.book(s) for s in syms}
    mids = {s: (books[s]["bid"] + books[s]["ask"]) / 2 for s in syms}
    cash = float(store.get("cash"))
    pos = {s: float(store.get("positions", {}).get(s, 0.0)) for s in syms}
    equity = cash + sum(pos[s] * mids[s] for s in syms)

    if store.get("bh_start") is None:                       # buy & hold benchmark from day one
        store.set("bh_start", {s: books[s]["ask"] * (1 + slip) for s in syms})
        store.set("bh_capital", equity)

    summary = {"skipped": False, "day": day, "trades": [], "decisions": []}
    sells_first = []
    plan = []
    for s in syms:
        df = frames[s]
        w = target_weights(df, p)
        tgt_w = float(w.iloc[-1]) if pd.notna(w.iloc[-1]) else 0.0
        c = df["close"]
        smas = {n: float(c.rolling(n).mean().iloc[-1]) for n in (50, 100, 200)}
        vol = float((c / c.shift(1)).apply(math.log).rolling(t["vol_lookback"]).std().iloc[-1] * math.sqrt(365))
        sig = sum(c.iloc[-1] > smas[n] for n in t["lookbacks"]) / len(t["lookbacks"])
        cur_val = pos[s] * mids[s]
        cur_w = cur_val / (equity / k) if equity > 0 else 0.0
        tgt_val = tgt_w * equity / k
        cap = t.get("max_position_pct")
        if cap is not None:
            tgt_val = min(tgt_val, cap * equity)             # one position at most 1/5 of equity
        flip = (tgt_val > 0) != (cur_val > 0)
        drift = abs(tgt_val - cur_val) > t["rebalance_band"] * max(abs(cur_val), 1e-12)
        action = "drži" if cur_val > 0 else "v gotovini"
        if flip or drift:
            action = "nakup" if tgt_val > cur_val else "prodaja"
        rec = {"symbol": s, "close": float(c.iloc[-1]), "smas": smas, "signal": sig, "vol": vol,
               "target": tgt_val / (equity / k) if equity > 0 else 0.0, "current": cur_w, "action": action, "tgt_val": tgt_val, "cur_val": cur_val}
        store.insert("decisions", day=day, symbol=s, close=rec["close"], sma50=smas[50], sma100=smas[100],
                     sma200=smas[200], signal=sig, vol=vol, target=rec["target"], current=cur_w, action=action)
        summary["decisions"].append({k2: v for k2, v in rec.items() if k2 not in ("tgt_val", "cur_val")})
        if action == "prodaja":
            sells_first.append(rec)
        elif action == "nakup":
            plan.append(rec)

    def reason(rec):
        above = [str(n) for n in t["lookbacks"] if rec["close"] > rec["smas"][n]]
        trend = f"nad SMA {', '.join(above)}" if above else "pod vsemi povprečji"
        return (f"{trend}; signal {rec['signal']:.2f}, volatilnost {rec['vol'] * 100:.0f} %, "
                f"cilj {rec['tgt_val'] / equity * 100:.0f} % kapitala")

    for rec in sells_first + plan:                           # sell before buying, so cash is there
        s = rec["symbol"]
        delta_val = rec["tgt_val"] - pos[s] * mids[s]
        lim = market.min_order(s)
        if delta_val < 0:
            price = books[s]["bid"] * (1 - slip)
            qty = min(pos[s], -delta_val / mids[s])
            if rec["tgt_val"] <= 0:
                qty = pos[s]                                  # signal 0 -> close completely
        else:
            price = books[s]["ask"] * (1 + slip)
            qty = min(delta_val / price, cash / (price * (1 + cost)))   # value incl. spread never over the cap
        if qty <= 0 or qty < lim.get("min_amount", 0) or qty * price < lim.get("min_cost", 0):
            continue
        value = qty * price
        fee = value * cost
        before = pos[s] * mids[s] / (equity / k)
        if delta_val < 0:
            pos[s] -= qty
            cash += value - fee
            side = "prodaja"
        else:
            pos[s] += qty
            cash -= value + fee
            side = "nakup"
        after = pos[s] * mids[s] / (equity / k)
        store.insert("trades", time=iso(now), symbol=s, side=side, qty=qty, price=price, value_eur=value,
                     fee_eur=fee, weight_before=before, weight_after=after, reason=reason(rec))
        summary["trades"].append({"symbol": s, "side": side, "qty": qty, "price": price, "value": value})

    equity = cash + sum(pos[s] * mids[s] for s in syms)
    bh0 = store.get("bh_start")
    bh_cap = store.get("bh_capital")
    bh_eq = sum(bh_cap / k / (1 + cost) / bh0[s] * books[s]["bid"] for s in syms)
    store.set("cash", cash)
    store.set("positions", pos)
    store.set("last_day", day)
    store.set("last_run", iso(now))
    snap = param_snapshot(t)
    prev = store.get("params")
    if prev != snap:
        hist = store.get("param_history") or []
        changes = {k: [None if prev is None else prev.get(k), v] for k, v in snap.items()
                   if prev is None or prev.get(k) != v}
        hist.append({"day": day, "changes": changes})
        store.set("param_history", hist[-50:])
        store.set("params", snap)
    store.db.execute("INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?,?)",
                     (day, equity, cash, json.dumps(pos), json.dumps(mids), bh_eq))
    summary.update(equity=equity, cash=cash, bh_equity=bh_eq)
    return summary


# ---------------------------------------------------------------- Claude weekly review
def review_due(store: Store, now: datetime) -> bool:
    last = store.rows("SELECT time FROM reviews WHERE error IS NULL ORDER BY id DESC LIMIT 1")
    if not last:
        return True
    age = (now - datetime.fromisoformat(last[0]["time"])).days
    return age >= 7 or (now.weekday() == 0 and age >= 6)


def review_input(store: Store, cfg: dict) -> dict:
    daily = store.rows("SELECT * FROM daily ORDER BY day")
    start = store.get("start_capital")
    last = daily[-1]
    week = daily[-8] if len(daily) >= 8 else daily[0]
    peak = max(d["equity"] for d in daily)
    dec = store.rows("SELECT * FROM decisions WHERE day=? ORDER BY symbol", last["day"])
    trades = store.rows("SELECT time, symbol, side, value_eur, reason FROM trades ORDER BY id DESC LIMIT 20")
    return {
        "pravila_agenta": (f"Dolgo ali gotovina, brez vzvoda. Signal = delež povprečij SMA "
                           f"{'/'.join(map(str, cfg['trend']['lookbacks']))}, nad katerimi je zaprtje; velikost "
                           f"po volatilnosti (cilj {cfg['trend']['vol_target'] * 100:.0f} %), največ "
                           f"{cfg['trend'].get('max_position_pct', 1) * 100:.0f} % kapitala na kovanec."),
        "dan": last["day"],
        "kapital_eur": round(last["equity"], 2), "zacetni_kapital_eur": start,
        "donos_od_zacetka_pct": round((last["equity"] / start - 1) * 100, 2),
        "kupi_in_drzi_pct": round((last["bh_equity"] / store.get("bh_capital") - 1) * 100, 2),
        "sprememba_v_tednu_pct": round((last["equity"] / week["equity"] - 1) * 100, 2),
        "padec_od_vrha_pct": round((last["equity"] / peak - 1) * 100, 2),
        "gotovina_eur": round(last["cash"], 2),
        "kovanci": [{
            "simbol": d["symbol"], "zaprtje": round(d["close"], 4),
            "nad_sma50": d["close"] > d["sma50"], "nad_sma100": d["close"] > d["sma100"],
            "nad_sma200": d["close"] > d["sma200"],
            "oddaljenost_od_sma50_pct": round((d["close"] / d["sma50"] - 1) * 100, 1),
            "oddaljenost_od_sma100_pct": round((d["close"] / d["sma100"] - 1) * 100, 1),
            "oddaljenost_od_sma200_pct": round((d["close"] / d["sma200"] - 1) * 100, 1),
            "volatilnost_letna_pct": round(d["vol"] * 100, 1),
            "ciljni_delez_kapitala_pct": round(d["target"] * 100 / len(dec)),
            "trenutni_delez_kapitala_pct": round(d["current"] * 100 / len(dec)),
        } for d in dec],
        "zadnji_posli": trades,
    }


def write_review(store: Store, cfg: dict, client=None, now: datetime | None = None,
                 out_dir: Path | None = None) -> str | None:
    llm = cfg["trend"]["review"]
    now = now or utc_now()
    system = (Path(__file__).parent / "prompts" / "weekly_review.txt").read_text(encoding="utf-8")
    data = review_input(store, cfg)
    in_tok = out_tok = 0
    try:
        if client is None:
            import anthropic
            client = anthropic.Anthropic(timeout=60, max_retries=1)
        msg = client.beta.messages.create(
            model=llm["model"], max_tokens=llm["max_tokens"], system=system,
            output_config={"effort": llm.get("effort", "low")},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[{"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
        )
        in_tok = getattr(msg.usage, "input_tokens", 0) or 0
        out_tok = getattr(msg.usage, "output_tokens", 0) or 0
        if msg.stop_reason == "refusal":
            raise RuntimeError("model je zavrnil zahtevo")
        text = "\n".join(b.text for b in msg.content if getattr(b, "type", None) == "text").strip()
        if not text:
            raise RuntimeError("prazen odgovor")
        err = None
    except Exception as e:  # noqa: BLE001 - a failed review never affects trading
        text, err = None, f"{type(e).__name__}: {str(e)[:300]}"
    price_in, price_out = llm["price_input_per_mtok"], llm["price_output_per_mtok"]
    return store_review(store, data, text, now, out_dir, model=llm["model"], error=err, input_tokens=in_tok,
                        output_tokens=out_tok, cost_usd=in_tok / 1e6 * price_in + out_tok / 1e6 * price_out)


def store_review(store: Store, data: dict, text: str | None, now: datetime, out_dir: Path | None,
                 model: str, error: str | None = None, input_tokens: int = 0, output_tokens: int = 0,
                 cost_usd: float = 0.0) -> str | None:
    """Save a review in the database and as reviews/<year>-W<week>.md (readable on a phone)."""
    if text and out_dir is not None:
        y, w, _ = now.isocalendar()
        rdir = out_dir / "reviews"
        rdir.mkdir(exist_ok=True)
        head = (f"# Tedenski pregled {y}-W{w:02d}\n\n{now:%d. %m. %Y} · kapital {num(data['kapital_eur'])} EUR · "
                f"donos {num(data['donos_od_zacetka_pct'])} % · kupi in drži {num(data['kupi_in_drzi_pct'])} %\n\n")
        (rdir / f"{y}-W{w:02d}.md").write_text(head + text + "\n", encoding="utf-8")
    store.insert("reviews", time=iso(now), model=model, text=text, input_tokens=input_tokens,
                 output_tokens=output_tokens, cost_usd=cost_usd, error=error)
    return text


# ---------------------------------------------------------------- reports
def _next_daily(now: datetime, hour: int, minute: int) -> datetime:
    nxt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return nxt if nxt > now else nxt + pd.Timedelta(days=1)


def _next_weekly(now: datetime, weekday: int, hour: int, minute: int, tz: str = "UTC") -> datetime:
    from zoneinfo import ZoneInfo
    local = now.astimezone(ZoneInfo(tz))
    nxt = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    nxt += pd.Timedelta(days=(weekday - local.weekday()) % 7)
    if nxt <= local:
        nxt += pd.Timedelta(days=7)
    return nxt.astimezone(timezone.utc)


def schedule(cfg: dict, now: datetime | None = None) -> dict:
    """Next planned runs (GitHub may start a scheduled run some minutes late)."""
    now = now or utc_now()
    repo = os.getenv("GITHUB_REPOSITORY") or cfg["trend"].get("github_repo", "")
    base = f"https://github.com/{repo}" if repo else ""
    return {
        "next_run": iso(_next_daily(now, 0, 17)),
        "next_review": iso(_next_weekly(now, 0, 7, 40, "Europe/Ljubljana")),
        "next_optimization": iso(_next_weekly(now, 6, 2, 23)),
        "run_url": f"{base}/actions/workflows/trend-agent.yml" if base else "",
        "optimize_url": f"{base}/actions/workflows/trend-optimize.yml" if base else "",
        "pulls_url": f"{base}/pulls" if base else "",
        "state_url": f"{base}/tree/trend-state" if base else "",
    }


def state_dict(store: Store, cfg: dict, out_dir: Path | None = None) -> dict:
    t = cfg["trend"]
    daily = store.rows("SELECT * FROM daily ORDER BY day")
    start = store.get("start_capital") or t["start_capital"]
    last = daily[-1] if daily else None
    peak, mdd = 0.0, 0.0
    for e in (d["equity"] for d in daily):
        peak = max(peak, e)
        mdd = max(mdd, 1 - e / peak if peak else 0)
    decisions = store.rows("SELECT * FROM decisions WHERE day=? ORDER BY symbol", last["day"]) if last else []
    positions = json.loads(last["positions"]) if last else {}
    prices = json.loads(last["prices"]) if last else {}
    opt = None
    if out_dir is not None and (out_dir / "optimization.json").exists():
        try:
            opt = json.loads((out_dir / "optimization.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            opt = None
    snap = param_snapshot(t)
    return {
        "ok": True, "agent": "B6", "generated": iso(utc_now()), "started": store.get("started"),
        "last_run": store.get("last_run"), "last_day": store.get("last_day"),
        "symbols": t["symbols"],
        "schedule": schedule(cfg),
        "platform": {
            "mode": "simulacija",
            "exchange": cfg.get("exchange", "kraken"),
            "market_data": "javne cene (branje, brez ključa)",
            "account_connected": False,
            "real_trading": False,
            "text": f"{cfg.get('exchange', 'kraken').capitalize()}: samo javne cene. Trgovalni račun ni povezan, "
                    "pravo trgovanje je v kodi onemogočeno.",
        },
        "params": {**snap, "review_model": t["review"]["model"]},
        "param_info": [{"key": k, "label": lbl, "help": h, "value": snap[k]} for k, lbl, h in PARAM_INFO],
        "param_history": list(reversed(store.get("param_history") or [])),
        "optimization": opt,
        "metrics": {
            "start_capital": start,
            "equity": last["equity"] if last else start,
            "cash": last["cash"] if last else start,
            "return_pct": ((last["equity"] / start - 1) * 100) if last else 0.0,
            "bh_return_pct": ((last["bh_equity"] / store.get("bh_capital") - 1) * 100) if last else 0.0,
            "max_drawdown_pct": mdd * 100,
            "n_trades": store.db.execute("SELECT COUNT(*) FROM trades").fetchone()[0],
            "fees": store.db.execute("SELECT COALESCE(SUM(fee_eur),0) FROM trades").fetchone()[0],
            "days": len(daily),
            "review_cost_usd": store.db.execute("SELECT COALESCE(SUM(cost_usd),0) FROM reviews").fetchone()[0],
        },
        "daily": [{"day": d["day"], "equity": d["equity"], "bh": d["bh_equity"]} for d in daily],
        "coins": [{
            "symbol": d["symbol"], "close": d["close"], "sma50": d["sma50"], "sma100": d["sma100"],
            "sma200": d["sma200"], "signal": d["signal"], "vol": d["vol"], "target": d["target"],
            "action": d["action"], "qty": positions.get(d["symbol"], 0.0),
            "value": positions.get(d["symbol"], 0.0) * prices.get(d["symbol"], d["close"]),
        } for d in decisions],
        "trades": store.rows("SELECT * FROM trades ORDER BY id DESC"),
        "reviews": store.rows("SELECT * FROM reviews ORDER BY id DESC LIMIT 12"),
        "errors": store.rows("SELECT * FROM errors ORDER BY id DESC LIMIT 20"),
    }


def num(x, d=2):
    if x is None:
        return "–"
    return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def local_time(s: str | None) -> str:
    if not s:
        return "–"
    from zoneinfo import ZoneInfo
    return datetime.fromisoformat(s).astimezone(ZoneInfo("Europe/Ljubljana")).strftime("%d. %m. %Y ob %H:%M")


def fmt_param(v) -> str:
    if isinstance(v, list):
        return ", ".join(map(str, v))
    if isinstance(v, float) and v < 1:
        return f"{num(v * 100, 2 if v < 0.01 else 0)} %"
    return str(v)


def _mermaid_chart(daily: list[dict]) -> list[str]:
    pts = daily[:: max(1, len(daily) // 60)]
    if pts[-1] is not daily[-1]:
        pts.append(daily[-1])
    vals = [d["equity"] for d in pts] + [d["bh"] for d in pts]
    lo, hi = min(vals), max(vals)
    pad = max(1.0, (hi - lo) * 0.1)
    labels = ", ".join(f'"{d["day"][5:]}"' for d in pts)
    return ["```mermaid", "xychart-beta", '    title "Kapital (EUR): agent (1. črta) in kupi in drži (2. črta)"',
            f"    x-axis [{labels}]", f"    y-axis \"EUR\" {lo - pad:.0f} --> {hi + pad:.0f}",
            f"    line [{', '.join(f'{d['equity']:.2f}' for d in pts)}]",
            f"    line [{', '.join(f'{d['bh']:.2f}' for d in pts)}]", "```"]


def markdown_report(st: dict) -> str:
    m, sc, pf = st["metrics"], st["schedule"], st["platform"]
    run_age = None
    if st["last_run"]:
        run_age = (utc_now() - datetime.fromisoformat(st["last_run"])).total_seconds() / 3600
    status = "🟢 deluje" if run_age is not None and run_age < 30 else "🔴 zagon zamuja ali še ni bil izveden"
    L = [
        "# Trend agent B6: nadzorna plošča", "",
        f"**Stanje:** {status} · **način:** {pf['mode']} · **platforma:** {pf['text']}", "",
        "## Zagoni", "", "| | |", "|---|---|",
        f"| Zadnji zagon | {local_time(st['last_run'])} (dnevna sveča {st['last_day'] or '–'}) |",
        f"| Naslednji zagon | {local_time(sc['next_run'])} (vsak dan, GitHub lahko zamudi nekaj minut) |",
        f"| Naslednji tedenski pregled | {local_time(sc['next_review'])} |",
        f"| Naslednji preizkus parametrov | {local_time(sc['next_optimization'])} |",
    ]
    if sc["run_url"]:
        L.append(f"| Ročni zagon | [▶ Zaženi agenta]({sc['run_url']}) → gumb *Run workflow* |")
    L += [
        "", "## Vrednost", "", "| | |", "|---|---|",
        f"| Začetna vrednost | **{num(m['start_capital'])} EUR** ({local_time(st['started'])}) |",
        f"| Trenutna vrednost | **{num(m['equity'])} EUR** |",
        f"| Donos agenta | {num(m['return_pct'])} % |",
        f"| Kupi in drži (isti kovanci, isti dan) | {num(m['bh_return_pct'])} % |",
        f"| Največji padec od vrha | {num(m['max_drawdown_pct'])} % |",
        f"| V gotovini | {num(m['cash'])} EUR |",
        f"| Posli / provizije | {m['n_trades']} / {num(m['fees'])} EUR |",
    ]
    if len(st["daily"]) >= 2:
        L += [""] + _mermaid_chart(st["daily"])
    L += ["", "## Trenutno stanje kovancev", "",
          "| Kovanec | Zaprtje (EUR) | SMA50 | SMA100 | SMA200 | Volatilnost | Cilj | Pozicija | Odločitev |",
          "|---|---|---|---|---|---|---|---|---|"]
    k = max(1, len(st["coins"]))
    for c in st["coins"]:
        rel = lambda n: f"{'✅' if c['close'] > c[n] else '❌'} {num((c['close'] / c[n] - 1) * 100, 1)} %"  # noqa: E731
        L.append(f"| {c['symbol']} | {num(c['close'])} | {rel('sma50')} | {rel('sma100')} | {rel('sma200')} | "
                 f"{num(c['vol'] * 100, 0)} % | {num(c['target'] * 100 / k, 0)} % kapitala | {num(c['value'])} EUR | "
                 f"{c['action']} |")
    L += ["", f"## Vsi posli ({m['n_trades']})", ""]
    if st["trades"]:
        L += ["| Čas | Kovanec | Smer | Količina | Cena (EUR) | Vrednost | Provizija | Razlog |",
              "|---|---|---|---|---|---|---|---|"]
        for tr in st["trades"]:
            L.append(f"| {local_time(tr['time'])} | {tr['symbol']} | {tr['side']} | {tr['qty']:.6g} | {num(tr['price'])} | "
                     f"{num(tr['value_eur'])} EUR | {num(tr['fee_eur'], 3)} EUR | {tr['reason']} |")
    else:
        L.append("Še ni poslov. Agent kupi, ko je zaprtje kovanca nad vsaj enim od drsečih povprečij.")
    if st["reviews"] and st["reviews"][0]["text"]:
        r = st["reviews"][0]
        L += ["", f"## Zadnji tedenski pregled (Claude, {r['time'][:10]})", "", r["text"]]
    if st.get("review_files"):
        L += ["", "Vsi pregledi: " + " · ".join(f"[{f[:-3]}](reviews/{f})" for f in st["review_files"])]
    L += ["", "## Parametri trgovanja", "", "| Parameter | Vrednost | Pomen |", "|---|---|---|"]
    for p in st["param_info"]:
        L.append(f"| {p['label']} | **{fmt_param(p['value'])}** | {p['help']} |")
    L.append(f"| Model za tedenski pregled | {st['params']['review_model']} | Claude piše pregled, ne trguje |")
    if st["param_history"]:
        L += ["", "Spremembe parametrov:", ""]
        for h in st["param_history"][:10]:
            ch = "; ".join(f"{kk}: {fmt_param(a) if a is not None else 'začetek'} → {fmt_param(b)}"
                           for kk, (a, b) in h["changes"].items())
            L.append(f"- {h['day']}: {ch}")
    L += ["", "## Izboljševanje parametrov", ""]
    o = st.get("optimization")
    if o:
        cur, best = o["current"], o["best"]
        L += [f"Zadnji preizkus: {local_time(o['generated'])}, preizkušenih {o['tested']} nastavitev na "
              f"{'; '.join(o['histories'].values())}.", "",
              "| | Trenutno | Najboljše |", "|---|---|---|",
              f"| Nastavitev | {cur['name']} | {best['name']} |",
              f"| Sharpe (slabši od obeh obdobij) | {num(cur['score'])} | {num(best['score'])} |",
              f"| Letni donos 2018– | {num(cur['D1']['cagr_pct'], 1)} % | {num(best['D1']['cagr_pct'], 1)} % |",
              f"| Največji padec 2018– | {num(cur['D1']['max_dd_pct'], 1)} % | {num(best['D1']['max_dd_pct'], 1)} % |",
              f"| Leta v plusu 2018– | {num(cur['D1']['win_years_pct'], 0)} % | {num(best['D1']['win_years_pct'], 0)} % |",
              "", f"**Odločitev:** {o['decision']}."]
        wf = o.get("walk_forward")
        if wf and wf.get("n_years"):
            L.append(f"Preizkus naprej v času: izbira najboljših nastavitev na preteklih podatkih bi bila boljša v "
                     f"{wf['better_years']} od {wf['n_years']} let (povprečno {num(wf['avg_gain_pp'], 1)} odstotne točke "
                     "na leto), zato se nastavitve spremenijo le ob jasni in robustni izboljšavi.")
        if o.get("proposal") and sc["pulls_url"]:
            L.append(f"Predlog čaka na tvojo potrditev: [odprti zahtevki]({sc['pulls_url']}). "
                     "Potrdi z *Merge*, zavrni z *Close*; brez potrditve se nič ne spremeni.")
    else:
        L.append("Prvi preizkus parametrov se izvede v nedeljo.")
    L += ["", "---", f"Posnetek {local_time(st['generated'])}. Celotna nadzorna plošča z grafom: "
          "`trend_dashboard.html` (prenesi in odpri v brskalniku).", ""]
    return "\n".join(L)


def export_html(st: dict, out: Path) -> None:
    page = (Path(__file__).parent / "static" / "trend_dashboard.html").read_text(encoding="utf-8")
    data = json.dumps(st, default=str, ensure_ascii=False).replace("</", "<\\/")
    out.write_text(page.replace("/*__EMBED__*/", f"window.__STATE__ = {data};", 1), encoding="utf-8")


def write_reports(store: Store, cfg: dict, out_dir: Path) -> dict:
    st = state_dict(store, cfg, out_dir)
    rdir = out_dir / "reviews"
    st["review_files"] = sorted((f.name for f in rdir.glob("*.md")), reverse=True) if rdir.exists() else []
    report = markdown_report(st)
    (out_dir / "TREND_REPORT.md").write_text(report, encoding="utf-8")
    (out_dir / "README.md").write_text(report, encoding="utf-8")      # shown on the branch page on GitHub
    export_html(st, out_dir / "trend_dashboard.html")
    return st


# ---------------------------------------------------------------- live market (public Kraken data)
class KrakenMarket:
    def __init__(self, exchange: str = "kraken"):
        from data import MarketData
        self.md = MarketData(exchange)

    def daily(self, symbol):
        return self.md.ohlcv(symbol, "1d", limit=720)

    def book(self, symbol):
        return self.md.order_book(symbol)

    def min_order(self, symbol):
        return self.md.min_order(symbol)


def main() -> int:
    ap = argparse.ArgumentParser(description="Trend agent B6 (simulacija, enkrat na dan)")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--state-dir", default="trend_state", help="mapa za trend.db, poročilo in preglede")
    ap.add_argument("--force", action="store_true", help="ponovi današnji zagon")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--review", action="store_true", help="napiši Claudov pregled zdaj (prek API-ja)")
    ap.add_argument("--review-input", action="store_true",
                    help="izpiši podatke za tedenski pregled (JSON) in navodila; nič ne spremeni")
    ap.add_argument("--save-review", metavar="DATOTEKA",
                    help="shrani pregled iz datoteke (Markdown), napisan zunaj agenta, npr. v Claude Code")
    ap.add_argument("--review-model", default="Claude Code (naročnina)")
    args = ap.parse_args()

    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    cfg = load_config(args.config)
    out = Path(args.state_dir)
    out.mkdir(parents=True, exist_ok=True)
    store = Store(str(out / cfg["trend"]["db_file"]))

    if args.review_input:                         # for a review written in Claude Code (subscription)
        prompt = (Path(__file__).parent / "prompts" / "weekly_review.txt").read_text(encoding="utf-8")
        print("=== NAVODILA ===\n" + prompt + "\n=== PODATKI (JSON) ===")
        print(json.dumps(review_input(store, cfg), ensure_ascii=False, indent=1, default=str))
        return 0
    if args.save_review:
        text = Path(args.save_review).read_text(encoding="utf-8").strip()
        if not text:
            print("Datoteka s pregledom je prazna.")
            return 1
        store_review(store, review_input(store, cfg), text, utc_now(), out, model=args.review_model)
        st = write_reports(store, cfg, out)
        print(f"Pregled shranjen v {out / 'reviews'}; poročilo osveženo ({st['last_day']}).")
        return 0

    if not args.report_only:
        try:
            res = daily_run(cfg, store, KrakenMarket(cfg["exchange"]), force=args.force)
        except Exception as e:  # noqa: BLE001
            store.insert("errors", time=iso(utc_now()), symbol=None, message=f"{type(e).__name__}: {e}"[:1000])
            write_reports(store, cfg, out)
            print(f"Napaka: {e}")
            return 1
        if res["skipped"]:
            print(f"Dan {res['day']} je že obdelan.")
        else:
            print(f"Dan {res['day']}: kapital {num(res['equity'])} EUR, kupi in drži {num(res['bh_equity'])} EUR, "
                  f"posli: {len(res['trades'])}")
            for d in res["decisions"]:
                print(f"  {d['symbol']:9s} signal {d['signal']:.2f}  cilj {d['target'] * 100:5.1f} %  {d['action']}")
        rv = cfg["trend"]["review"]
        if rv["enabled"] and os.getenv("ANTHROPIC_API_KEY") and (args.review or review_due(store, utc_now())):
            text = write_review(store, cfg, out_dir=out)
            print("Claudov pregled:", "zapisan" if text else "ni uspel (glej tabelo reviews)")
    st = write_reports(store, cfg, out)
    print(f"Poročilo: {out / 'TREND_REPORT.md'} · nadzorna plošča: {out / 'trend_dashboard.html'} · "
          f"donos {num(st['metrics']['return_pct'])} %")
    return 0


if __name__ == "__main__":
    sys.exit(main())
