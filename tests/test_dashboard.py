import json
from datetime import datetime, timezone

from dashboard import build_state
from journal import Journal
from paper_executor import PaperExecutor

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
SIG = {"symbol": "BTC/EUR", "entry": 100.0, "stop": 98.5, "target": 102.5, "atr": 1.0, "reason": "t"}


def test_missing_db(cfg, tmp_path):
    s = build_state(str(tmp_path / "nope.db"), cfg)
    assert s["ok"] is False


def test_state_is_json_and_read_only(cfg, tmp_path):
    path = str(tmp_path / "p.db")
    j = Journal(path)
    ex = PaperExecutor(j, cfg)
    ex.buy(SIG, 1.0, 100.0, T0, None, 1.0)
    ex.sell(j.open_trades()[0], 102.5, "target", "cilj", T0, market=False)
    ex.buy(SIG, 1.0, 100.0, T0, None, 1.0)
    j.set("heartbeat", T0.isoformat())
    j.log_equity(T0, 500, 400, 0, 1)
    j.close()
    s = build_state(path, cfg)
    json.dumps(s, default=str)
    assert s["ok"] and s["metrics"]["n_closed"] == 1 and len(s["open_positions"]) == 1
    assert s["status"]["heartbeat_age_s"] > 0
