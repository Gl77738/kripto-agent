"""Editable agent settings: schema, validation and comment-preserving writes to config.yaml.

Every editable value has hard bounds. Bounds are a safety net (no leverage, no
huge risk per trade); they are not a recommendation. `riskier` says which
direction of change increases risk, so the UI can warn about it.
"""
from __future__ import annotations

import copy
import json
import re
import shutil
from pathlib import Path

from utils import iso, load_config, utc_now

# key, label, group, type, min, max, step, unit, riskier ("up"/"down"/None), help
SCHEMA = [
    # Strategy
    ("strategy.pullback_lookback", "Okno za pullback", "Strategija", "int", 2, 30, 1, "sveč", None,
     "V koliko zadnjih 15m svečah se mora low dotakniti EMA20."),
    ("strategy.rsi_min", "RSI najmanj", "Strategija", "float", 20, 70, 1, "", "down",
     "Spodnja meja RSI14 za vstop."),
    ("strategy.rsi_max", "RSI največ", "Strategija", "float", 50, 90, 1, "", "up",
     "Zgornja meja RSI14 za vstop (višje = vstopi tudi v pregret trg)."),
    ("strategy.max_dist_ema50_atr", "Največja oddaljenost od EMA50", "Strategija", "float", 0.5, 6, 0.1, "ATR", "up",
     "Cena ne sme biti več kot toliko ATR nad EMA50."),
    ("strategy.stop_atr", "Stop", "Strategija", "float", 0.5, 5, 0.1, "ATR", None,
     "Razdalja stopa od vstopa."),
    ("strategy.target_atr", "Cilj", "Strategija", "float", 0.5, 10, 0.1, "ATR", None,
     "Razdalja cilja od vstopa."),
    ("strategy.breakeven_trigger_atr", "Premik stopa na breakeven pri", "Strategija", "float", 0.5, 10, 0.1, "ATR", None,
     "Ko je dobiček toliko ATR, se stop premakne na vstop + stroški."),
    ("strategy.time_exit_bars", "Časovni izhod po", "Strategija", "int", 2, 192, 1, "sveč 15m", None,
     "Zapri pozicijo po toliko svečah brez stopa ali cilja (16 = 4 ure)."),
    ("strategy.max_vol_percentile", "Največji percentil volatilnosti", "Strategija", "float", 0.5, 1.0, 0.01, "", "up",
     "Nad tem percentilom je trg prenemiren za vstop."),
    # Risk
    ("risk.start_capital", "Začetni kapital", "Tveganje", "float", 50, 1_000_000, 10, "EUR", None,
     "Velja samo za nov test (obstoječa baza obdrži svoj kapital)."),
    ("risk.risk_per_trade", "Tveganje na posel", "Tveganje", "float", 0.001, 0.02, 0.0005, "delež", "up",
     "Delež kapitala, ki ga izgubiš, če se sproži stop (0,005 = 0,5 %)."),
    ("risk.max_position_pct", "Največja pozicija", "Tveganje", "float", 0.05, 1.0, 0.05, "delež", "up",
     "Največja vrednost ene pozicije kot delež kapitala (brez vzvoda, največ 1,0)."),
    ("risk.max_open_positions", "Največ odprtih pozicij", "Tveganje", "int", 1, 5, 1, "", "up", ""),
    ("risk.max_trades_per_day", "Največ poslov na dan", "Tveganje", "int", 1, 30, 1, "", "up", ""),
    ("risk.min_minutes_between_entries_same_symbol", "Premor med vstopi v isti simbol", "Tveganje", "int", 0, 1440, 5,
     "min", "down", ""),
    ("risk.daily_loss_limit", "Dnevna meja izgube", "Tveganje", "float", 0.005, 0.1, 0.005, "delež", "up",
     "Ob tej dnevni izgubi se vstopi ustavijo do polnoči UTC."),
    ("risk.consecutive_losses_pause", "Premor po zaporednih izgubah", "Tveganje", "int", 1, 10, 1, "izgub", "up", ""),
    ("risk.pause_minutes", "Dolžina premora", "Tveganje", "int", 0, 1440, 10, "min", "down", ""),
    ("risk.max_drawdown", "Največji drawdown (kill switch)", "Tveganje", "float", 0.02, 0.3, 0.01, "delež", "up",
     "Ob tem padcu od vrha agent zapre vse in se ustavi."),
    # Costs / environment
    ("risk.cost_multiple", "Cilj mora pokriti stroške", "Stroški in okolje", "float", 1.0, 6, 0.1, "×", "down",
     "Kolikokrat mora potencial do cilja preseči stroške celotnega posla."),
    ("risk.fee_per_side", "Provizija na stran", "Stroški in okolje", "float", 0.0, 0.01, 0.0001, "delež", None,
     "Kraken taker 0,0026; maker 0,0016 (nižja stopnja). Vpiši svojo dejansko provizijo."),
    ("risk.slippage", "Zdrs na stran", "Stroški in okolje", "float", 0.0, 0.01, 0.0001, "delež", None, ""),
    ("risk.max_atr_pct", "Največji ATR (15m)", "Stroški in okolje", "float", 0.3, 5, 0.1, "%", "up",
     "Nad tem je trg kaotičen."),
    ("risk.max_spread_bps", "Največji spread", "Stroški in okolje", "float", 1, 50, 1, "bps", "up", ""),
    ("risk.min_depth_eur", "Najmanjša globina knjige", "Stroški in okolje", "float", 0, 5_000_000, 5000, "EUR", "down", ""),
    # Claude
    ("llm.enabled", "Claude filter vklopljen", "Claude", "bool", None, None, None, "", None,
     "Izklopljen = kontrolna skupina samo s pravili."),
    ("llm.model", "Model", "Claude", "choice", None, None, None, "", None,
     "Opus 5.5 $4/$20, Sonnet 5.5 $2/$10, Haiku 5.5 $0,10/$0,50 na milijon žetonov."),
    ("llm.effort", "Effort", "Claude", "choice", None, None, None, "", None, "Višji effort = dražji, počasnejši klici."),
    ("risk.max_llm_calls_per_day", "Največ klicev Clauda na dan", "Claude", "int", 0, 200, 1, "", None, ""),
]

CHOICES = {
    "llm.model": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
    "llm.effort": ["low", "medium", "high"],
}
MODEL_PRICES = {  # USD per million tokens (input, output)
    "claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
}

SPEC = {s[0]: dict(zip(["key", "label", "group", "type", "min", "max", "step", "unit", "riskier", "help"], s))
        for s in SCHEMA}


def get_path(cfg: dict, key: str):
    sec, name = key.split(".", 1)
    return cfg[sec][name]


def set_path(cfg: dict, key: str, value) -> None:
    sec, name = key.split(".", 1)
    cfg[sec][name] = value


def describe(cfg: dict, defaults: dict | None = None) -> list[dict]:
    out = []
    for key, spec in SPEC.items():
        d = dict(spec)
        d["value"] = get_path(cfg, key)
        d["default"] = get_path(defaults, key) if defaults else None
        if spec["type"] == "choice":
            d["choices"] = CHOICES[key]
        out.append(d)
    return out


def coerce(key: str, raw):
    spec = SPEC.get(key)
    if spec is None:
        raise ValueError(f"neznana nastavitev {key}")
    t = spec["type"]
    if t == "bool":
        if isinstance(raw, bool):
            return raw
        if str(raw).lower() in ("true", "1", "da", "yes"):
            return True
        if str(raw).lower() in ("false", "0", "ne", "no"):
            return False
        raise ValueError(f"{spec['label']}: pričakovano da/ne")
    if t == "choice":
        if raw not in CHOICES[key]:
            raise ValueError(f"{spec['label']}: dovoljeno {', '.join(CHOICES[key])}")
        return raw
    try:
        v = int(raw) if t == "int" else float(str(raw).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(f"{spec['label']}: ni število") from None
    if t == "int" and float(raw) != int(float(raw)):
        raise ValueError(f"{spec['label']}: mora biti celo število")
    if not (spec["min"] <= v <= spec["max"]):
        raise ValueError(f"{spec['label']}: dovoljeno {spec['min']} – {spec['max']}")
    return v


def apply_changes(cfg: dict, changes: dict) -> tuple[dict, list[dict]]:
    """Return (new_cfg, diff). Raises ValueError listing every invalid value."""
    new = copy.deepcopy(cfg)
    errors, diff = [], []
    for key, raw in changes.items():
        try:
            v = coerce(key, raw)
        except ValueError as e:
            errors.append(str(e))
            continue
        old = get_path(cfg, key)
        if v != old:
            set_path(new, key, v)
            spec = SPEC[key]
            riskier = (spec["riskier"] == "up" and v > old) or (spec["riskier"] == "down" and v < old)
            diff.append({"key": key, "label": spec["label"], "old": old, "new": v, "riskier": bool(riskier)})
    s = new["strategy"]
    if s["rsi_min"] >= s["rsi_max"]:
        errors.append("RSI najmanj mora biti manjši od RSI največ")
    if new["llm"]["model"] in MODEL_PRICES:
        new["llm"]["price_input_per_mtok"], new["llm"]["price_output_per_mtok"] = MODEL_PRICES[new["llm"]["model"]]
    if errors:
        raise ValueError("; ".join(errors))
    return new, diff


def _yaml_scalar(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(round(v, 10))
    return str(v)


def write_config_values(path: str | Path, values: dict) -> None:
    """Replace `key: value` lines inside their section, keeping comments and layout."""
    path = Path(path)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    section = None
    pending = dict(values)
    for i, line in enumerate(lines):
        m = re.match(r"^([A-Za-z_]\w*):\s*(#.*)?$", line.rstrip("\n"))
        if m:
            section = m.group(1)
            continue
        m = re.match(r"^(\s+)([A-Za-z_]\w*):(\s*)([^#\n]*?)(\s*#.*)?(\n?)$", line)
        if m and section:
            key = f"{section}.{m.group(2)}"
            if key in pending:
                indent, name, sp, _, comment, nl = m.groups()
                lines[i] = f"{indent}{name}:{sp or ' '}{_yaml_scalar(pending.pop(key))}{comment or ''}{nl}"
    if pending:
        raise ValueError(f"v config.yaml ni ključev: {', '.join(pending)}")
    shutil.copyfile(path, path.with_suffix(".yaml.bak"))
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(lines), encoding="utf-8")
    tmp.replace(path)


def save(path: str | Path, changes: dict) -> list[dict]:
    """Validate and persist changes; append them to config_changes.jsonl. Returns the diff."""
    cfg = load_config(path)
    new, diff = apply_changes(cfg, changes)
    if not diff:
        return []
    values = {d["key"]: d["new"] for d in diff}
    if "llm.model" in values:
        values["llm.price_input_per_mtok"] = new["llm"]["price_input_per_mtok"]
        values["llm.price_output_per_mtok"] = new["llm"]["price_output_per_mtok"]
    write_config_values(path, values)
    with open(Path(path).with_name("config_changes.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"time": iso(utc_now()), "changes": diff}, ensure_ascii=False, default=str) + "\n")
    return diff


def history(path: str | Path, limit: int = 50) -> list[dict]:
    p = Path(path).with_name("config_changes.jsonl")
    if not p.exists():
        return []
    rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows[-limit:][::-1]


RELOADABLE = ("strategy", "risk", "llm", "features")


def reload_into(cfg: dict, path: str | Path) -> list[str]:
    """Refresh reloadable sections of a running agent's cfg IN PLACE. Returns changed keys."""
    fresh = load_config(path)
    changed = []
    for sec in RELOADABLE:
        for k, v in fresh.get(sec, {}).items():
            if cfg[sec].get(k) != v:
                changed.append(f"{sec}.{k}")
        cfg[sec].clear()
        cfg[sec].update(fresh[sec])
    return changed
