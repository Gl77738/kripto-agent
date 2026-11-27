from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from agent import Agent
from journal import Journal
from llm_filter import ClaudeFilter
from paper_executor import LiveExecutor, PaperExecutor

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
SIG = {"symbol": "BTC/EUR", "entry": 100.0, "stop": 98.5, "target": 102.5, "atr": 1.0,
       "reason": "test", "candle_time": "2026-01-01T11:45:00+00:00"}


def test_live_executor_disabled():
    with pytest.raises(NotImplementedError):
        LiveExecutor()


def test_pnl_with_fees_and_slippage(cfg):
    j = Journal(":memory:")
    ex = PaperExecutor(j, cfg)
    tid = ex.buy(SIG, 1.0, 100.0, T0, None, 1.0)
    p = j.open_trades()[0]
    assert p["entry_price"] == pytest.approx(100.05)
    assert p["entry_fee"] == pytest.approx(100.05 * 0.0026)
    assert ex.cash == pytest.approx(500 - 100.05 - 100.05 * 0.0026)
    pnl = ex.sell(p, 110.0, "time", "test", T0 + timedelta(hours=1), market=True)
    sell = 110 * (1 - 0.0005)
    expected = sell - sell * 0.0026 - (100.05 + 100.05 * 0.0026)
    assert pnl == pytest.approx(expected)
    t = j.closed_trades()[0]
    assert t["id"] == tid and t["pnl_eur"] == pytest.approx(expected)
    assert ex.cash == pytest.approx(500 + expected)


def test_stop_fills_at_stop_price_without_slippage(cfg):
    j = Journal(":memory:")
    ex = PaperExecutor(j, cfg)
    ex.buy(SIG, 1.0, 100.0, T0, None, 1.0)
    pnl = ex.sell(j.open_trades()[0], 98.5, "stop", "stop", T0, market=False)
    assert j.closed_trades()[0]["exit_price"] == 98.5
    assert j.closed_trades()[0]["r_multiple"] == pytest.approx(pnl / 1.5)


def test_gap_stop_through_agent(cfg):
    j = Journal(":memory:")
    agent = Agent(cfg, j)
    agent.ex.buy(SIG, 1.0, 100.0, T0, None, 1.0)
    idx = pd.DatetimeIndex([T0, T0 + timedelta(minutes=1)])
    c = pd.DataFrame({"open": [100.1, 96.0], "high": [100.3, 96.5], "low": [99.9, 95.0],
                      "close": [100.2, 96.2]}, index=idx)
    agent.check_intrabar("BTC/EUR", c, T0 + timedelta(minutes=2))
    t = j.closed_trades()[0]
    assert t["exit_price"] == 96.0 and "gap" in t["sell_reason"]


def test_restart_continues_from_db(cfg, tmp_path):
    path = str(tmp_path / "t.db")
    j = Journal(path)
    ex = PaperExecutor(j, cfg)
    ex.buy(SIG, 1.0, 100.0, T0, None, 1.0)
    cash = ex.cash
    j.close()
    j2 = Journal(path)
    ex2 = PaperExecutor(j2, cfg)
    assert ex2.cash == pytest.approx(cash) and len(ex2.open_positions()) == 1


# ---- LLM filter ------------------------------------------------------------
class FakeClient:
    def __init__(self, response=None, exc=None):
        self.response, self.exc = response, exc
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self.exc:
            raise self.exc
        return self.response


def msg(content, stop_reason="tool_use"):
    return SimpleNamespace(content=content, stop_reason=stop_reason,
                           usage=SimpleNamespace(input_tokens=1000, output_tokens=100))


def tool(inp):
    return SimpleNamespace(type="tool_use", name="submit_decision", input=inp)


@pytest.fixture
def llm_cfg(cfg):
    cfg["llm"]["enabled"] = True
    return cfg


def test_llm_reduce_is_clamped_by_code(llm_cfg):
    j = Journal(":memory:")
    fake = FakeClient(msg([tool({"decision": "reduce", "size_multiplier": 0.05, "confidence": 0.7,
                                 "reasons": ["RSI visok"], "risk_flags": []})]))
    d = ClaudeFilter(llm_cfg, j, client=fake).review({"x": 1}, "BTC/EUR", T0.isoformat())
    assert d["decision"] == "reduce" and d["final_multiplier"] == 0.25
    assert fake.kwargs["tool_choice"] == {"type": "auto"}
    row = j.db.execute("SELECT * FROM llm_calls").fetchone()
    assert row["input_tokens"] == 1000 and row["cost_usd"] == pytest.approx(1000 / 1e6 * 4 + 100 / 1e6 * 20)


@pytest.mark.parametrize("fake", [
    FakeClient(exc=TimeoutError("timeout")),
    FakeClient(msg([SimpleNamespace(type="text", text="ne vem")], "end_turn")),
    FakeClient(msg([tool({"decision": "maybe", "size_multiplier": 2, "confidence": 1,
                          "reasons": [], "risk_flags": []})])),
    FakeClient(msg([], "refusal")),
])
def test_llm_errors_mean_reject(llm_cfg, fake):
    j = Journal(":memory:")
    d = ClaudeFilter(llm_cfg, j, client=fake).review({}, "BTC/EUR", T0.isoformat())
    assert d["decision"] == "reject" and d["final_multiplier"] == 0.0
    assert j.db.execute("SELECT error FROM llm_calls").fetchone()["error"]


# ---- full decision cycle: signal -> risk -> Claude -> size -> fill --------
def cycle_frames():
    idx = pd.date_range("2026-01-01 09:30", periods=10, freq="15min", tz="UTC")
    f15 = pd.DataFrame({
        "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.3, "volume": 1.0,
        "ema20": 100.0, "ema50": 99.0, "ema200": 95.0, "ema50_slope_pct": 0.2, "rsi14": 55.0,
        "macd_hist": 0.1, "atr": 1.0, "atr_pct": 1.0, "ret_1_pct": 0.1, "ret_4_pct": 0.3, "ret_16_pct": 0.5,
        "vol_percentile": 0.5, "volume_ratio": 1.1, "dist_ema50_atr": 1.0,
    }, index=idx)
    f15.iloc[-1, f15.columns.get_loc("close")] = 101.0
    f15.iloc[-1, f15.columns.get_loc("high")] = 101.1
    f1h = f15.iloc[-2:].assign(close=101.0, ema50=100.0, ema50_slope_pct=0.3)
    f4h = f15.iloc[-2:].assign(close=101.0, ema200=90.0, ema50_slope_pct=0.1)
    return f15, f1h, f4h


BOOK = {"bid": 100.99, "ask": 101.0, "mid": 100.995, "spread_bps": 1.0, "depth_eur": 1e6, "imbalance": 0.1}


def approve(decision="approve", mult=1.0):
    return FakeClient(msg([tool({"decision": decision, "size_multiplier": mult, "confidence": 0.8,
                                 "reasons": ["trend usklajen"], "risk_flags": []})]))


def test_cycle_opens_trade_after_claude_approves(llm_cfg):
    j = Journal(":memory:")
    fake = approve()
    agent = Agent(llm_cfg, j, llm=ClaudeFilter(llm_cfg, j, client=fake))
    f15, f1h, f4h = cycle_frames()
    now = datetime(2026, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
    agent.on_15m_close("BTC/EUR", f15, f1h, f4h, BOOK, 101.0, 100.99, now, {"min_cost": 0.45})
    t = j.open_trades()[0]
    assert t["llm_decision"] == "approve" and t["qty"] > 0
    snap = fake.kwargs["messages"][0]["content"]
    assert "predlog_posla" in snap and "zadnji_posli" in snap
    s = j.db.execute("SELECT status FROM sim_signals").fetchone()["status"]
    assert s == "izveden"


def test_cycle_claude_reject_blocks_trade(llm_cfg):
    j = Journal(":memory:")
    agent = Agent(llm_cfg, j, llm=ClaudeFilter(llm_cfg, j, client=approve("reject", 0)))
    agent.on_15m_close("BTC/EUR", *cycle_frames(), BOOK, 101.0, 100.99, T0, {})
    assert j.open_trades() == []
    assert j.db.execute("SELECT status FROM sim_signals").fetchone()["status"] == "zavrnil Claude"


def test_cycle_without_llm_is_control_group(cfg):
    j = Journal(":memory:")
    agent = Agent(cfg, j)  # llm.enabled: false
    agent.on_15m_close("BTC/EUR", *cycle_frames(), BOOK, 101.0, 100.99, T0, {})
    assert j.open_trades()[0]["llm_decision"] == "izklopljen"


def test_max_drawdown_creates_stop_file(cfg, tmp_path):
    j = Journal(":memory:")
    stop = tmp_path / "STOP"
    agent = Agent(cfg, j, stop_file=str(stop))
    agent.ex.buy(SIG, 1.4, 100.0, T0, None, 1.0)
    agent.state(T0)                     # records peak equity
    agent.marks["BTC/EUR"] = 70.0       # -30 % on a 140 EUR position = -8.4 % of equity
    assert agent.enforce_max_drawdown({"BTC/EUR": 70.0}, T0)
    assert stop.exists() and j.open_trades() == []
