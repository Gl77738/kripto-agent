"""Claude as a risk filter: approve / reduce / reject a rule-based signal.

Claude never opens a trade and never sets stop, target, size or leverage.
Any failure (timeout, refusal, missing or invalid tool call) means REJECT.

API notes: the current Claude models do not accept a forced tool_choice, so the
tool is offered with tool_choice "auto" plus strict schema validation, and the
system prompt tells the model to answer only with the tool. No tool call =
reject. Refusal fallbacks are enabled server-side; a refusal still rejects.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from risk import llm_multiplier

SYSTEM = (Path(__file__).parent / "prompts" / "filter_system.txt").read_text(encoding="utf-8").strip()


class Decision(BaseModel):
    decision: Literal["approve", "reduce", "reject"]
    size_multiplier: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    reasons: list[str] = Field(max_length=5)
    risk_flags: list[str] = Field(default_factory=list)


TOOL = {
    "name": "submit_decision",
    "description": "Oddaj odločitev filtra tveganja za predlagani posel.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "decision": {"type": "string", "enum": ["approve", "reduce", "reject"]},
            "size_multiplier": {"type": "number", "description": "0..1"},
            "confidence": {"type": "number", "description": "0..1"},
            "reasons": {"type": "array", "items": {"type": "string"},
                        "description": "največ 5 kratkih stavkov v slovenščini"},
            "risk_flags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["decision", "size_multiplier", "confidence", "reasons", "risk_flags"],
        "additionalProperties": False,
    },
}


def reject(reason: str) -> dict:
    return {"decision": "reject", "size_multiplier": 0.0, "confidence": 0.0,
            "reasons": [reason], "risk_flags": ["llm_error"], "final_multiplier": 0.0}


class ClaudeFilter:
    def __init__(self, cfg: dict, journal, client=None):
        self.cfg = cfg["llm"]
        self.j = journal
        if client is None:
            import anthropic  # imported lazily so tests and backtests need no key
            client = anthropic.Anthropic(timeout=self.cfg["timeout_s"], max_retries=1)
        self.client = client

    def cost_usd(self, in_tok: int, out_tok: int) -> float:
        return in_tok / 1e6 * self.cfg["price_input_per_mtok"] + out_tok / 1e6 * self.cfg["price_output_per_mtok"]

    def review(self, snapshot: dict, symbol: str, when_iso: str) -> dict:
        t0 = time.monotonic()
        in_tok = out_tok = 0
        raw = None
        try:
            msg = self.client.beta.messages.create(
                model=self.cfg["model"],
                max_tokens=self.cfg["max_tokens"],
                system=SYSTEM,
                tools=[TOOL],
                tool_choice={"type": "auto"},
                output_config={"effort": self.cfg.get("effort", "low")},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                messages=[{"role": "user", "content": json.dumps(snapshot, ensure_ascii=False)}],
                timeout=self.cfg["timeout_s"],
            )
            usage = getattr(msg, "usage", None)
            in_tok = getattr(usage, "input_tokens", 0) or 0
            out_tok = getattr(usage, "output_tokens", 0) or 0
            if msg.stop_reason == "refusal":
                raise RuntimeError("model je zavrnil zahtevo (refusal)")
            block = next((b for b in msg.content if getattr(b, "type", None) == "tool_use"
                          and b.name == "submit_decision"), None)
            if block is None:
                raise RuntimeError("odgovor ne vsebuje klica submit_decision")
            raw = block.input
            d = Decision.model_validate(raw).model_dump()
            d["final_multiplier"] = llm_multiplier(d["decision"], d["size_multiplier"])
            error = None
        except (ValidationError, Exception) as e:  # any failure => do not trade
            d = reject(f"LLM napaka: {type(e).__name__}: {str(e)[:200]}")
            error = str(e)[:500]
        latency = (time.monotonic() - t0) * 1000
        self.j.insert(
            "llm_calls", time=when_iso, symbol=symbol, model=self.cfg["model"], latency_ms=latency,
            input_tokens=in_tok, output_tokens=out_tok, cost_usd=self.cost_usd(in_tok, out_tok),
            decision=d["decision"], response=json.dumps(raw if raw is not None else d, ensure_ascii=False),
            error=error,
        )
        return d


def build_snapshot(sig: dict, regime: str, f15: dict, f1h: dict, f4h: dict, book: dict,
                   portfolio: dict, costs: dict, recent: list[dict]) -> dict:
    """Compact JSON input. No news, no 'top movers', no free-form memory."""
    from features import compact

    return {
        "predlog_posla": {k: round(sig[k], 6) for k in ("entry", "stop", "target")} | {
            "symbol": sig["symbol"], "razlog": sig["reason"],
            "potencial_pct": round((sig["target"] - sig["entry"]) / sig["entry"] * 100, 3),
            "tveganje_pct": round((sig["entry"] - sig["stop"]) / sig["entry"] * 100, 3),
        },
        "rezim": regime,
        "znacilke": {"15m": compact(f15), "1h": compact(f1h), "4h": compact(f4h)},
        "knjiga": {k: round(book[k], 3) for k in ("spread_bps", "depth_eur", "imbalance")},
        "portfelj": portfolio,
        "stroski": costs,
        "zadnji_posli": [
            {k: (round(v, 3) if isinstance(v, float) else v) for k, v in t.items()} for t in recent
        ],
    }
