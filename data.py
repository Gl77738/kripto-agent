"""Market data from public exchange endpoints (no API key needed).

Only CLOSED candles are returned: the last candle an exchange sends is still
forming, so it is dropped.
"""
from __future__ import annotations

import time

import ccxt
import pandas as pd

from utils import TF_MINUTES

OHLCV_COLUMNS = ["ts", "open", "high", "low", "close", "volume"]


def make_exchange(exchange_id: str) -> ccxt.Exchange:
    ex = getattr(ccxt, exchange_id)({"enableRateLimit": True, "timeout": 20000})
    # ccxt ignores HTTPS_PROXY / CA env vars by default; honour them if set.
    ex.session.trust_env = True
    return ex


def retry(fn, *args, attempts: int = 3, base_delay: float = 2.0, **kwargs):
    """Call fn, retrying network/exchange errors up to `attempts` times."""
    last = None
    for i in range(attempts):
        try:
            return fn(*args, **kwargs)
        except (ccxt.NetworkError, ccxt.ExchangeError) as e:  # noqa: PERF203
            last = e
            if i < attempts - 1:
                time.sleep(base_delay * (2 ** i))
    raise last


def to_frame(rows: list[list]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=OHLCV_COLUMNS)
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.drop_duplicates("ts").sort_values("ts").set_index("ts")
    return df.astype(float)


def drop_unclosed(df: pd.DataFrame, timeframe: str, now_ms: float | None = None) -> pd.DataFrame:
    """Remove candles whose period has not ended yet."""
    if df.empty:
        return df
    now = pd.Timestamp(now_ms if now_ms is not None else time.time() * 1000, unit="ms", tz="UTC")
    tf = pd.Timedelta(minutes=TF_MINUTES[timeframe])
    return df[df.index + tf <= now]


class MarketData:
    def __init__(self, exchange_id: str = "kraken"):
        self.ex = make_exchange(exchange_id)
        self._markets_loaded = False

    def load_markets(self):
        if not self._markets_loaded:
            retry(self.ex.load_markets)
            self._markets_loaded = True
        return self.ex.markets

    def ohlcv(self, symbol: str, timeframe: str, limit: int = 720, since_ms: int | None = None) -> pd.DataFrame:
        self.load_markets()
        rows = retry(self.ex.fetch_ohlcv, symbol, timeframe, since=since_ms, limit=limit)
        return drop_unclosed(to_frame(rows), timeframe)

    def ohlcv_history(self, symbol: str, timeframe: str, days: float, page_limit: int = 1000) -> pd.DataFrame:
        """Paginate backwards-compatible: fetch from (now - days) forward."""
        self.load_markets()
        step = TF_MINUTES[timeframe] * 60_000
        since = int(time.time() * 1000 - days * 86_400_000)
        rows: list[list] = []
        while True:
            batch = retry(self.ex.fetch_ohlcv, symbol, timeframe, since=since, limit=page_limit)
            if not batch:
                # nothing yet (e.g. before the pair was listed): skip one page forward
                since += page_limit * step
                if since > time.time() * 1000 - step:
                    break
                continue
            rows.extend(batch)
            nxt = batch[-1][0] + step
            if nxt <= since or len(batch) < 2:
                break
            since = nxt
            if since > time.time() * 1000 - step:
                break
        return drop_unclosed(to_frame(rows), timeframe)

    def order_book(self, symbol: str, depth_pct: float = 0.5, limit: int = 500) -> dict:
        self.load_markets()
        ob = retry(self.ex.fetch_order_book, symbol, limit)
        return summarize_book(ob, depth_pct)

    def min_order(self, symbol: str) -> dict:
        limits = self.load_markets()[symbol].get("limits", {})
        return {
            "min_amount": (limits.get("amount") or {}).get("min") or 0.0,
            "min_cost": (limits.get("cost") or {}).get("min") or 0.0,
        }


def summarize_book(ob: dict, depth_pct: float = 0.5) -> dict:
    """Spread (bps), depth in quote currency within ±depth_pct of mid, imbalance."""
    bids, asks = ob["bids"], ob["asks"]
    bid, ask = bids[0][0], asks[0][0]
    mid = (bid + ask) / 2
    lo, hi = mid * (1 - depth_pct / 100), mid * (1 + depth_pct / 100)
    bid_eur = sum(p * q for p, q, *_ in bids if p >= lo)
    ask_eur = sum(p * q for p, q, *_ in asks if p <= hi)
    total = bid_eur + ask_eur
    return {
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "spread_bps": (ask - bid) / mid * 10_000,
        "depth_eur": min(bid_eur, ask_eur),
        "bid_depth_eur": bid_eur,
        "ask_depth_eur": ask_eur,
        "imbalance": (bid_eur - ask_eur) / total if total else 0.0,
    }
