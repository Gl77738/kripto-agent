import copy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import trend_agent as ta

ROOT = Path(__file__).resolve().parents[1]


class FakeMarket:
    def __init__(self, closes: dict[str, list[float]]):
        self.closes = closes

    def daily(self, symbol):
        c = pd.Series(self.closes[symbol], dtype=float)
        idx = pd.date_range(end="2026-11-27", periods=len(c), freq="D", tz="UTC")
        c.index = idx
        return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1.0})

    def book(self, symbol):
        p = self.closes[symbol][-1]
        return {"bid": p * 0.9995, "ask": p * 1.0005}

    def min_order(self, symbol):
        return {"min_amount": 0.0, "min_cost": 0.45}


@pytest.fixture
def tcfg():
    from utils import load_config
    c = copy.deepcopy(load_config(ROOT / "config.yaml"))
    c["trend"]["symbols"] = ["AAA/EUR", "BBB/EUR"]
    return c


def wavy_up(n=300, start=100.0):
    rng = np.random.default_rng(1)
    return list(start * np.exp(np.cumsum(0.003 + rng.normal(0, 0.02, n))))


NOW = datetime(2026, 11, 28, 0, 17, tzinfo=timezone.utc)


def test_first_run_buys_within_one_fifth_cap(tcfg, tmp_path):
    store = ta.Store(str(tmp_path / "t.db"))
    m = FakeMarket({"AAA/EUR": wavy_up(), "BBB/EUR": wavy_up(start=10)})
    res = ta.daily_run(tcfg, store, m, now=NOW)
    assert not res["skipped"] and res["trades"]
    for t in res["trades"]:
        assert t["side"] == "nakup"
        assert t["value"] <= 0.2 * 100 * 1.001            # at most 1/5 of 100 EUR
    assert store.get("cash") < 100
    assert res["equity"] == pytest.approx(100, abs=1.0)   # only fees and spread lost


def test_same_day_is_skipped(tcfg, tmp_path):
    store = ta.Store(str(tmp_path / "t.db"))
    m = FakeMarket({"AAA/EUR": wavy_up(), "BBB/EUR": wavy_up(start=10)})
    ta.daily_run(tcfg, store, m, now=NOW)
    assert ta.daily_run(tcfg, store, m, now=NOW)["skipped"]
    assert store.db.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 1


def test_downtrend_sells_to_cash(tcfg, tmp_path):
    store = ta.Store(str(tmp_path / "t.db"))
    up = {"AAA/EUR": wavy_up(), "BBB/EUR": wavy_up(start=10)}
    ta.daily_run(tcfg, store, FakeMarket(up), now=NOW)
    crash = {s: v + list(np.linspace(v[-1], v[-1] * 0.4, 60)) for s, v in up.items()}
    res = ta.daily_run(tcfg, store, FakeMarket(crash), now=NOW, force=True)
    assert any(t["side"] == "prodaja" for t in res["trades"])
    pos = store.get("positions")
    assert all(q == pytest.approx(0.0) for q in pos.values())
    assert store.get("cash") == pytest.approx(res["equity"])


def test_reports_and_weekly_review_file(tcfg, tmp_path):
    store = ta.Store(str(tmp_path / "t.db"))
    ta.daily_run(tcfg, store, FakeMarket({"AAA/EUR": wavy_up(), "BBB/EUR": wavy_up(start=10)}), now=NOW)

    class Client:
        def __init__(self):
            self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))
            self.kwargs = None

        def create(self, **kw):
            self.kwargs = kw
            return SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(input_tokens=900, output_tokens=300),
                                   content=[SimpleNamespace(type="text", text="## Stanje\nKapital 99,7 EUR.")])

    client = Client()
    text = ta.write_review(store, tcfg, client=client, now=NOW, out_dir=tmp_path)
    assert "Stanje" in text
    assert "pravila_agenta" in client.kwargs["messages"][0]["content"]
    assert (tmp_path / "reviews" / "2026-W48.md").exists()
    st = ta.write_reports(store, tcfg, tmp_path)
    report = (tmp_path / "TREND_REPORT.md").read_text(encoding="utf-8")
    assert "tedenski pregled (Claude" in report and "reviews/2026-W48.md" in report
    assert "window.__STATE__" in (tmp_path / "trend_dashboard.html").read_text(encoding="utf-8")
    assert st["metrics"]["review_cost_usd"] > 0


def test_failed_review_never_breaks(tcfg, tmp_path):
    store = ta.Store(str(tmp_path / "t.db"))
    ta.daily_run(tcfg, store, FakeMarket({"AAA/EUR": wavy_up(), "BBB/EUR": wavy_up(start=10)}), now=NOW)

    class Broken:
        beta = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: (_ for _ in ()).throw(TimeoutError("x"))))

    assert ta.write_review(store, tcfg, client=Broken(), now=NOW, out_dir=tmp_path) is None
    assert store.rows("SELECT error FROM reviews")[0]["error"]


def test_save_review_written_outside_the_agent(tcfg, tmp_path, monkeypatch, capsys):
    store = ta.Store(str(tmp_path / "trend.db"))
    ta.daily_run(tcfg, store, FakeMarket({"AAA/EUR": wavy_up(), "BBB/EUR": wavy_up(start=10)}), now=NOW)
    store.db.close()
    (tmp_path / "cfg.yaml").write_text(__import__("yaml").safe_dump(tcfg, allow_unicode=True), encoding="utf-8")
    review = tmp_path / "pregled.md"
    review.write_text("## Stanje\nAgent je v gotovini.", encoding="utf-8")
    base = ["trend_agent.py", "--config", str(tmp_path / "cfg.yaml"), "--state-dir", str(tmp_path)]
    monkeypatch.setattr("sys.argv", base + ["--review-input"])
    assert ta.main() == 0
    assert '"kapital_eur"' in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", base + ["--save-review", str(review)])
    assert ta.main() == 0
    files = list((tmp_path / "reviews").glob("*.md"))
    assert len(files) == 1 and "v gotovini" in files[0].read_text(encoding="utf-8")
    assert "Agent je v gotovini" in (tmp_path / "TREND_REPORT.md").read_text(encoding="utf-8")


def test_dashboard_sections(tcfg, tmp_path):
    store = ta.Store(str(tmp_path / "t.db"))
    ta.daily_run(tcfg, store, FakeMarket({"AAA/EUR": wavy_up(), "BBB/EUR": wavy_up(start=10)}), now=NOW)
    (tmp_path / "optimization.json").write_text(__import__("json").dumps({
        "generated": NOW.isoformat(), "tested": 48, "histories": {"D1": "x", "D2": "y"},
        "current": {"name": "A", "score": 0.9, "D1": {"cagr_pct": 17, "max_dd_pct": -29, "win_years_pct": 82}},
        "best": {"name": "A", "score": 0.9, "D1": {"cagr_pct": 17, "max_dd_pct": -29, "win_years_pct": 82}},
        "proposal": None, "decision": "trenutne nastavitve ostanejo"}), encoding="utf-8")
    ta.write_reports(store, tcfg, tmp_path)
    r = (tmp_path / "README.md").read_text(encoding="utf-8")
    for part in ("## Zagoni", "Naslednji zagon", "Zaženi agenta", "Začetna vrednost", "## Vsi posli",
                 "## Parametri trgovanja", "Trgovalni račun ni povezan", "## Izboljševanje parametrov",
                 "trenutne nastavitve ostanejo"):
        assert part in r, part
    assert "spremembe parametrov" in r.lower()        # first run records the starting parameters


def test_next_runs():
    s = ta.schedule({"trend": {"github_repo": "o/r"}}, now=datetime(2026, 11, 28, 16, 0, tzinfo=timezone.utc))
    assert s["next_run"].startswith("2026-11-29T00:17")
    assert s["next_review"].startswith("2026-11-30T06:40")       # Monday 07:40 in Ljubljana (CET)
    assert s["next_optimization"].startswith("2026-11-29T02:23")  # Sunday
    assert s["run_url"] == "https://github.com/o/r/actions/workflows/trend-agent.yml"
