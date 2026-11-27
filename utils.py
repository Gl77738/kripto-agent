"""Shared helpers: config loading, time and cost utilities."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import yaml

TF_MINUTES = {"1m": 1, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}


def load_config(path: str | Path = "config.yaml") -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def round_trip_cost_pct(risk_cfg: dict) -> float:
    """Total cost of opening and closing a position, in percent."""
    return 2 * (risk_cfg["fee_per_side"] + risk_cfg["slippage"]) * 100


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
