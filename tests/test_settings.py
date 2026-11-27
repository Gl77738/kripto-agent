import json
import shutil
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import settings
from utils import load_config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cfg_file(tmp_path):
    p = tmp_path / "config.yaml"
    shutil.copyfile(ROOT / "config.yaml", p)
    shutil.copyfile(ROOT / "config.defaults.yaml", tmp_path / "config.defaults.yaml")
    return p


def test_write_keeps_comments_and_other_values(cfg_file):
    before = cfg_file.read_text(encoding="utf-8")
    settings.save(cfg_file, {"risk.cost_multiple": "2,5", "llm.enabled": False})
    after = cfg_file.read_text(encoding="utf-8")
    cfg = load_config(cfg_file)
    assert cfg["risk"]["cost_multiple"] == 2.5 and cfg["llm"]["enabled"] is False
    assert "# ustavi vstope do polnoči po UTC" in after          # comments survive
    assert len(after.splitlines()) == len(before.splitlines())
    assert (cfg_file.with_suffix(".yaml.bak")).read_text(encoding="utf-8") == before
    hist = settings.history(cfg_file)
    assert hist[0]["changes"][0]["key"] in ("risk.cost_multiple", "llm.enabled")


@pytest.mark.parametrize("changes", [
    {"risk.risk_per_trade": 0.5},            # far above the 2 % cap
    {"risk.max_position_pct": 2},            # would be leverage
    {"strategy.time_exit_bars": 3.5},        # must be an integer
    {"llm.model": "gpt-x"},
    {"strategy.rsi_min": 80, "strategy.rsi_max": 60},
    {"nope.key": 1},
])
def test_invalid_changes_are_rejected(cfg_file, changes):
    before = cfg_file.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        settings.save(cfg_file, changes)
    assert cfg_file.read_text(encoding="utf-8") == before


def test_riskier_flag(cfg_file):
    _, diff = settings.apply_changes(load_config(cfg_file), {"risk.cost_multiple": 2, "risk.max_drawdown": 0.05})
    flags = {d["key"]: d["riskier"] for d in diff}
    assert flags == {"risk.cost_multiple": True, "risk.max_drawdown": False}


def test_model_change_updates_prices(cfg_file):
    settings.save(cfg_file, {"llm.model": "claude-haiku-5-5"})
    cfg = load_config(cfg_file)
    assert cfg["llm"]["price_input_per_mtok"] == 0.1 and cfg["llm"]["price_output_per_mtok"] == 0.5


def test_reload_into_keeps_dict_identity(cfg_file):
    cfg = load_config(cfg_file)
    llm_ref = cfg["llm"]
    settings.save(cfg_file, {"strategy.target_atr": 3.0, "llm.effort": "medium"})
    changed = settings.reload_into(cfg, cfg_file)
    assert set(changed) >= {"strategy.target_atr", "llm.effort"}
    assert cfg["llm"] is llm_ref and llm_ref["effort"] == "medium"   # ClaudeFilter sees the change


def test_http_write_requires_local_page(cfg_file, tmp_path):
    from dashboard import make_handler
    cfg = load_config(cfg_file)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = srv.server_address[1]
    cfg["dashboard"]["port"] = port
    srv.RequestHandlerClass = make_handler(str(tmp_path / "x.db"), cfg, str(cfg_file))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/api/settings"

    def post(headers):
        req = urllib.request.Request(url, data=json.dumps({"changes": {"risk.cost_multiple": 2.8}}).encode(),
                                     headers={"Content-Type": "application/json", **headers}, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    assert post({}) == 403                                   # no custom header (e.g. a foreign site's form)
    assert post({"X-Kripto-Agent": "1", "Host": "evil.example"}) == 403
    assert post({"X-Kripto-Agent": "1"}) == 200
    assert load_config(cfg_file)["risk"]["cost_multiple"] == 2.8
    with urllib.request.urlopen(url) as r:
        data = json.loads(r.read())
    assert any(s["key"] == "risk.cost_multiple" and s["value"] == 2.8 for s in data["settings"])
    srv.shutdown()
