from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

import environment
import risk
import strategy

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def good_env(cfg):
    f15 = {"close": 100, "atr_pct": 1.0, "vol_percentile": 0.5}
    f1h = {"close": 101, "ema50": 100, "ema50_slope_pct": 0.3}
    f4h = {"close": 101, "ema200": 90, "ema50_slope_pct": 0.1}
    book = {"spread_bps": 2, "depth_eur": 100_000}
    return f15, f1h, f4h, book


# ---- environment ---------------------------------------------------------
def test_environment_suitable(cfg):
    ok, reasons = environment.evaluate(*good_env(cfg), {}, cfg)
    assert ok and reasons == []


@pytest.mark.parametrize("patch, text", [
    (("f1h", "ema50_slope_pct", -0.1), "1h trend"),
    (("f15", "atr_pct", 0.2), "premalo gibanja"),
    (("f15", "atr_pct", 2.0), "kaotičen"),
    (("f15", "vol_percentile", 0.95), "volatilnost"),
    (("book", "spread_bps", 15), "spread"),
    (("book", "depth_eur", 10_000), "plitva"),
])
def test_environment_each_condition(cfg, patch, text):
    f15, f1h, f4h, book = good_env(cfg)
    d = {"f15": f15, "f1h": f1h, "f4h": f4h, "book": book}
    d[patch[0]][patch[1]] = patch[2]
    ok, reasons = environment.evaluate(f15, f1h, f4h, book, {}, cfg)
    assert not ok and any(text in r for r in reasons)


def test_environment_4h_either_condition(cfg):
    f15, f1h, f4h, book = good_env(cfg)
    f4h.update(close=80, ema200=90, ema50_slope_pct=0.2)  # below EMA200 but slope up -> ok
    assert environment.evaluate(f15, f1h, f4h, book, {}, cfg)[0]
    f4h["ema50_slope_pct"] = -0.2
    assert not environment.evaluate(f15, f1h, f4h, book, {}, cfg)[0]


def test_environment_pause_and_daily_limit(cfg):
    ok, r = environment.evaluate(*good_env(cfg), {"paused_until": NOW, "daily_limit_hit": True}, cfg)
    assert not ok and len(r) == 2


# ---- entry ---------------------------------------------------------------
def entry_frame(rsi=55.0, last_close=101.0, dist=1.0, touched=True):
    idx = pd.date_range("2026-01-01", periods=10, freq="15min", tz="UTC")
    df = pd.DataFrame({
        "open": 100.0, "high": 100.5, "low": 100.2 if not touched else 99.5, "close": 100.3,
        "ema20": 100.0, "ema50": 99.0, "atr": 1.0, "atr_pct": 1.0, "rsi14": rsi, "dist_ema50_atr": dist,
    }, index=idx)
    df.iloc[-1, df.columns.get_loc("close")] = last_close
    df.iloc[-1, df.columns.get_loc("high")] = last_close + 0.1
    if not touched:
        df["low"] = 100.2
    return df


def test_entry_signal_fires(cfg):
    sig = strategy.entry_signal("BTC/EUR", entry_frame(), {"ema50_slope_pct": 0.3}, True, 101.0, cfg)
    assert sig["status"] == "ok"
    assert sig["stop"] == pytest.approx(101 - 1.5)
    assert sig["target"] == pytest.approx(101 + 2.5)
    assert "RSI 55.0" in sig["reason"]


@pytest.mark.parametrize("kwargs", [
    {"rsi": 75}, {"rsi": 40}, {"last_close": 100.4}, {"dist": 3.0}, {"touched": False},
])
def test_entry_signal_conditions(cfg, kwargs):
    assert strategy.entry_signal("X", entry_frame(**kwargs), {}, True, 101.0, cfg) is None


def test_entry_requires_environment(cfg):
    assert strategy.entry_signal("X", entry_frame(), {}, False, 101.0, cfg) is None


def test_entry_rejected_when_potential_below_costs(cfg):
    df = entry_frame()
    df["atr"] = 0.1  # 2.5 * 0.1 / 101 = 0.25 % < 3 * 0.62 %
    sig = strategy.entry_signal("X", df, {}, True, 101.0, cfg)
    assert sig["status"] == "rejected" and "premajhen potencial" in sig["reject_reason"]


# ---- exits ---------------------------------------------------------------
def pos(**kw):
    p = {"entry_price": 100.0, "stop": 98.5, "target": 102.5, "atr": 1.0, "breakeven": False}
    p.update(kw)
    return p


def test_stop_and_target_same_candle_counts_stop(cfg):
    price, kind, _ = strategy.intrabar_exit(pos(), 100, 103, 98, cfg)
    assert kind == "stop" and price == 98.5


def test_target_hit(cfg):
    price, kind, _ = strategy.intrabar_exit(pos(), 100, 103, 99, cfg)
    assert kind == "target" and price == 102.5


def test_stop_gap_fills_at_open(cfg):
    price, kind, reason = strategy.intrabar_exit(pos(), 97.0, 97.5, 96.0, cfg)
    assert kind == "stop" and price == 97.0 and "gap" in reason


def test_breakeven_move(cfg):
    p = pos()
    assert strategy.intrabar_exit(p, 100, 101.6, 99.9, cfg) is None
    assert p["breakeven"] and p["stop"] == pytest.approx(100 * 1.0062)
    price, kind, _ = strategy.intrabar_exit(p, 100.7, 100.8, 100.0, cfg)
    assert kind == "breakeven" and price == pytest.approx(100.62)


def test_time_exit_and_ema50_exit(cfg):
    bar = pd.Series({"close": 100.0, "ema50": 99.0})
    assert strategy.close_exit({}, bar, 16, cfg)[0] == "time"
    assert strategy.close_exit({}, bar, 3, cfg) is None
    assert strategy.close_exit({}, pd.Series({"close": 98.0, "ema50": 99.0}), 3, cfg)[0] == "ema50"


# ---- risk ----------------------------------------------------------------
def state(**kw):
    s = {"equity": 500.0, "peak_equity": 500.0, "day_start_equity": 500.0, "open_positions": [],
         "trades_today": 0, "paused_until": None, "last_entry_by_symbol": {}, "stop_file": False}
    s.update(kw)
    return s


@pytest.mark.parametrize("kw, text", [
    ({"stop_file": True}, "STOP"),
    ({"equity": 455.0, "peak_equity": 500.0, "day_start_equity": 455.0}, "drawdown"),
    ({"equity": 489.0}, "dnevna meja"),
    ({"paused_until": NOW + timedelta(minutes=5)}, "premor"),
    ({"open_positions": [{"symbol": "A"}, {"symbol": "B"}]}, "preveč odprtih"),
    ({"open_positions": [{"symbol": "BTC/EUR"}]}, "že odprta"),
    ({"trades_today": 8}, "dnevni limit"),
    ({"last_entry_by_symbol": {"BTC/EUR": NOW - timedelta(minutes=10)}}, "premalo časa"),
])
def test_can_open_limits(cfg, kw, text):
    ok, why = risk.can_open(state(**kw), "BTC/EUR", NOW, cfg)
    assert not ok and text in why


def test_can_open_ok(cfg):
    assert risk.can_open(state(), "BTC/EUR", NOW, cfg) == (True, None)


def test_position_size_risk_and_caps(cfg):
    qty, why = risk.position_size(500, 500, 100, 98.5, 1.0, {}, cfg)
    # risk 0.5 % of 500 = 2.5 EUR / 1.5 per unit = 1.667 units = 166.7 EUR > 30 % cap (150 EUR)
    assert why is None and qty == pytest.approx(1.5)
    qty, _ = risk.position_size(500, 500, 100, 90, 1.0, {}, cfg)
    assert qty == pytest.approx(0.25)  # 2.5 / 10
    qty, _ = risk.position_size(500, 500, 100, 90, 0.5, {}, cfg)
    assert qty == pytest.approx(0.125)


def test_position_size_min_order(cfg):
    qty, why = risk.position_size(500, 500, 100, 90, 1.0, {"min_amount": 1.0}, cfg)
    assert qty == 0 and "premajhna" in why
    qty, why = risk.position_size(500, 500, 100, 90, 1.0, {"min_cost": 50}, cfg)
    assert qty == 0 and "premajhna" in why


def test_consecutive_losses_pause(cfg):
    st = {}
    for _ in range(3):
        risk.after_close(st, -1.0, NOW, cfg)
    assert st["paused_until"] == NOW + timedelta(minutes=120)
    st2 = {"consecutive_losses": 2}
    risk.after_close(st2, 1.0, NOW, cfg)
    assert st2["consecutive_losses"] == 0


def test_llm_multiplier_set_by_code():
    assert risk.llm_multiplier("approve", 0.1) == 1.0
    assert risk.llm_multiplier("reduce", 0.1) == 0.25
    assert risk.llm_multiplier("reduce", 0.9) == 0.75
    assert risk.llm_multiplier("reject", 1.0) == 0.0
