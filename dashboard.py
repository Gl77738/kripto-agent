"""Monitoring window: a small local web server that shows the agent's results live.

    python dashboard.py                    # paper.db, http://127.0.0.1:8050
    python dashboard.py --db backtest.db   # look at a backtest
    python dashboard.py --export stanje.html   # one self-contained file, no server
On a VPS keep host 127.0.0.1 and open it through an SSH tunnel:
    ssh -L 8050:127.0.0.1:8050 user@vps    then open http://localhost:8050

The database is opened read-only and the pages cannot trade. The settings page
(/nastavitve) can change config.yaml (validated, with hard bounds); a running
agent picks the change up within a minute.
Standard library only (plus the project's own modules).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import settings
from journal import Journal
from report import compute_metrics, current_marks, per_day
from utils import load_config, parse_iso, utc_now

ROOT = Path(__file__).parent
PAGE = ROOT / "static" / "dashboard.html"
SETTINGS_PAGE = ROOT / "static" / "settings.html"


class ReadOnlyJournal(Journal):
    """Journal opened with SQLite's read-only URI mode (never writes)."""

    def __init__(self, path: str):  # noqa: D401 - intentionally not calling super()
        self.path = path
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.db.row_factory = sqlite3.Row


def rows(j: Journal, sql: str, *args) -> list[dict]:
    try:
        return [dict(r) for r in j.db.execute(sql, args)]
    except sqlite3.OperationalError:
        return []


def build_state(db_path: str, cfg: dict) -> dict:
    if not Path(db_path).exists():
        return {"ok": False, "message": f"Baza {db_path} še ne obstaja. Zaženi python run_paper.py."}
    j = ReadOnlyJournal(db_path)
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(cfg.get("timezone", "Europe/Ljubljana"))
        marks = current_marks(j, cfg)
        m = compute_metrics(j, marks)
        if m["profit_factor"] == float("inf"):
            m["profit_factor"] = None
            m["profit_factor_inf"] = True

        now = utc_now()
        hb = parse_iso(j.get("heartbeat"))
        start, end = parse_iso(j.get("test_start")), parse_iso(j.get("test_end"))
        is_backtest = j.get("heartbeat") is None and j.get("finished") is not None
        progress = None
        if start and end:
            ref = parse_iso(j.get("finished")) or now
            progress = max(0.0, min(1.0, (ref - start) / (end - start)))

        opens = j.open_trades()
        for p in opens:
            mark = marks.get(p["symbol"], p["entry_price"])
            p["mark"] = mark
            p["unrealized_eur"] = (mark - p["entry_price"]) * p["qty"] - p["entry_fee"]
            p["unrealized_pct"] = (mark / p["entry_price"] - 1) * 100

        env_latest = rows(j, """
            SELECT e.* FROM sim_environment e
            JOIN (SELECT symbol, MAX(id) id FROM sim_environment GROUP BY symbol) x ON e.id = x.id
            ORDER BY e.symbol""")
        env_share = rows(j, "SELECT symbol, AVG(suitable) * 100 AS pct, COUNT(*) n FROM sim_environment GROUP BY symbol")

        stop_file = ROOT / cfg.get("stop_file", "STOP")
        return {
            "ok": True,
            "db": db_path,
            "mode": "backtest" if is_backtest else "paper",
            "now": now.isoformat(),
            "timezone": tz.key,
            "status": {
                "heartbeat": j.get("heartbeat"),
                "heartbeat_age_s": (now - hb).total_seconds() if hb else None,
                "test_start": j.get("test_start"), "test_end": j.get("test_end"),
                "finished": j.get("finished"), "halted": j.get("halted"),
                "stop_file": stop_file.exists(), "progress": progress,
            },
            "config": {
                "symbols": j.get("symbols") or cfg["symbols"],
                "llm_enabled": (j.get("config_snapshot") or cfg)["llm"]["enabled"] and not is_backtest,
                "model": cfg["llm"]["model"],
                "start_capital": m["start_capital"],
                "max_drawdown_pct": cfg["risk"]["max_drawdown"] * 100,
            },
            "metrics": m,
            "per_day": [{"day": d, "n": n, "pnl": p} for d, n, p in per_day(j, tz)],
            "equity": rows(j, "SELECT time, equity, drawdown FROM sim_equity ORDER BY time"),
            "open_positions": opens,
            "trades": rows(j, "SELECT * FROM sim_trades WHERE status='closed' ORDER BY id DESC LIMIT 200"),
            "signals": rows(j, "SELECT * FROM sim_signals ORDER BY id DESC LIMIT 100"),
            "environment": env_latest,
            "environment_share": env_share,
            "llm_calls": rows(j, "SELECT id, time, symbol, model, latency_ms, input_tokens, output_tokens, "
                                 "cost_usd, decision, response, error FROM llm_calls ORDER BY id DESC LIMIT 50"),
            "errors": rows(j, "SELECT * FROM errors ORDER BY id DESC LIMIT 50"),
        }
    finally:
        j.db.close()


def export_html(db_path: str, cfg: dict, out: str) -> str:
    """Write a self-contained snapshot of the dashboard (data embedded, no server needed)."""
    state = build_state(db_path, cfg)
    data = json.dumps(state, default=str, ensure_ascii=False).replace("</", "<\\/")
    html = PAGE.read_text(encoding="utf-8").replace("__REFRESH_S__", str(cfg["dashboard"]["refresh_s"]))
    html = html.replace("/*__EMBED__*/", f"window.__STATE__ = {data};", 1)
    tmp = Path(out).with_suffix(".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(out)  # atomic: a half-written file is never visible
    return out


class CompareJob:
    """One background comparison at a time: current settings (A) vs draft settings (B)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"status": "idle"}

    def start(self, cfg_a: dict, cfg_b: dict, diff: list, days: int) -> bool:
        with self.lock:
            if self.state.get("status") == "running":
                return False
            self.state = {"status": "running", "started": utc_now().isoformat(), "days": days, "diff": diff}
        threading.Thread(target=self._run, args=(cfg_a, cfg_b, days), daemon=True).start()
        return True

    def _run(self, cfg_a, cfg_b, days):
        import backtest
        try:
            a, b = backtest.compare(cfg_a, cfg_b, days)
            with self.lock:
                self.state.update(status="done", finished=utc_now().isoformat(), a=a, b=b)
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.state.update(status="error", message=f"{type(e).__name__}: {e}")

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.state)


def settings_state(config_path: str, db_path: str) -> dict:
    cfg = load_config(config_path)
    defaults_path = Path(config_path).with_name("config.defaults.yaml")
    defaults = load_config(defaults_path) if defaults_path.exists() else None
    running = None
    if Path(db_path).exists():
        j = ReadOnlyJournal(db_path)
        try:
            hb = parse_iso(j.get("heartbeat"))
            running = bool(hb and (utc_now() - hb).total_seconds() < 180 and not j.get("finished"))
        finally:
            j.db.close()
    return {
        "ok": True,
        "settings": settings.describe(cfg, defaults),
        "history": settings.history(config_path),
        "agent_running": running,
        "symbols": cfg["symbols"],
        "exchange": cfg["exchange"],
        "duration_days": cfg["duration_days"],
    }


def make_handler(db_path: str, cfg: dict, config_path: str = "config.yaml"):
    job = CompareJob()
    allowed_hosts = {f"127.0.0.1:{cfg['dashboard']['port']}", f"localhost:{cfg['dashboard']['port']}"}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, default=str, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _page(self, page: Path) -> None:
            html = page.read_text(encoding="utf-8").replace("__REFRESH_S__", str(cfg["dashboard"]["refresh_s"]))
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._page(PAGE)
            elif path in ("/nastavitve", "/settings"):
                self._page(SETTINGS_PAGE)
            elif path == "/api/state":
                try:
                    self._json(200, build_state(db_path, cfg))
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"ok": False, "message": f"Napaka pri branju baze: {e}"})
            elif path == "/api/settings":
                try:
                    self._json(200, settings_state(config_path, db_path))
                except Exception as e:  # noqa: BLE001
                    self._json(500, {"ok": False, "message": f"Napaka pri branju nastavitev: {e}"})
            elif path == "/api/compare":
                self._json(200, job.snapshot())
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):  # noqa: N802
            # Writes are accepted only from this page on this machine: the Host header must be
            # localhost (blocks DNS rebinding) and a custom header must be present (blocks
            # cross-site form posts, which cannot set custom headers).
            if self.headers.get("Host") not in allowed_hosts or self.headers.get("X-Kripto-Agent") != "1":
                return self._json(403, {"ok": False, "message": "Zavrnjeno: dovoljeno samo z lokalne strani."})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 100_000)) or b"{}")
            except (ValueError, json.JSONDecodeError):
                return self._json(400, {"ok": False, "message": "Neveljaven zahtevek."})
            path = self.path.split("?")[0]
            changes = body.get("changes") or {}
            if path == "/api/settings":
                try:
                    diff = settings.save(config_path, changes)
                    self._json(200, {"ok": True, "diff": diff})
                except ValueError as e:
                    self._json(400, {"ok": False, "message": str(e)})
            elif path == "/api/compare":
                try:
                    base = load_config(config_path)
                    draft, diff = settings.apply_changes(base, changes)
                except ValueError as e:
                    return self._json(400, {"ok": False, "message": str(e)})
                if not diff:
                    return self._json(400, {"ok": False, "message": "Ni sprememb za primerjavo."})
                days = int(body.get("days") or 365)
                days = max(30, min(days, 365))
                if not job.start(base, draft, diff, days):
                    return self._json(409, {"ok": False, "message": "Primerjava že teče."})
                self._json(200, {"ok": True})
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, *_):  # keep the terminal quiet
            pass

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser(description="Okno za spremljanje agenta")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--db", default=None)
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--export", metavar="DATOTEKA", help="zapiši samostojen posnetek HTML in končaj")
    args = ap.parse_args()
    cfg = load_config(args.config)
    db = args.db or cfg["db_path"]
    if args.export:
        print(f"Zapisano: {export_html(db, cfg, args.export)} (odpri v brskalniku)")
        return
    host = args.host or cfg["dashboard"]["host"]
    port = args.port or cfg["dashboard"]["port"]
    cfg["dashboard"]["port"] = port
    srv = ThreadingHTTPServer((host, port), make_handler(db, cfg, args.config))
    print(f"Nadzorna plošča: http://{host}:{port}   nastavitve: http://{host}:{port}/nastavitve")
    print(f"(baza {db}, Ctrl+C za izhod)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
