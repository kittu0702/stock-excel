"""Price data behind a small interface so the source (Yahoo Finance today) can be swapped later."""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import date, timedelta

log = logging.getLogger(__name__)


class UpstreamError(Exception):
    """The data source failed (network, rate limit, unexpected response)."""


class PriceProvider:
    def search(self, q: str) -> list[dict]:
        """[{symbol, name, exchange}] for NSE (.NS) / BSE (.BO) stocks."""
        raise NotImplementedError

    def history(self, symbol: str, start: date, end: date) -> list[dict]:
        """Daily candles [{date: 'YYYY-MM-DD', high, low, close}] for start..end inclusive, oldest first."""
        raise NotImplementedError


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else round(f, 2)


class YFinanceProvider(PriceProvider):
    def search(self, q: str) -> list[dict]:
        import yfinance as yf

        try:
            s = yf.Search(q, max_results=20, news_count=0, lists_count=0, timeout=8, raise_errors=True)
            quotes = s.quotes or []
        except Exception as e:  # network / rate limit
            raise UpstreamError(f"Search failed: {e}") from e
        out = []
        for item in quotes:
            sym = str(item.get("symbol") or "")
            if not sym.endswith((".NS", ".BO")) or sym.startswith("0P"):
                continue
            if str(item.get("quoteType") or "EQUITY").upper() not in ("EQUITY", "ETF"):
                continue
            out.append({
                "symbol": sym,
                "name": item.get("longname") or item.get("shortname") or sym,
                "exchange": "BSE" if sym.endswith(".BO") else "NSE",
            })
        out.sort(key=lambda r: r["exchange"] != "NSE")  # NSE first
        return out[:10]

    def history(self, symbol: str, start: date, end: date) -> list[dict]:
        import yfinance as yf

        try:
            df = yf.Ticker(symbol).history(
                start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
                interval="1d", auto_adjust=False, raise_errors=True,
            )
        except Exception as e:
            msg = str(e).lower()
            if "delisted" in msg or "no data" in msg or "not found" in msg:
                return []
            raise UpstreamError(f"Price download failed for {symbol}: {e}") from e
        out = []
        for idx, row in df.iterrows():
            close, high, low = _num(row.get("Close")), _num(row.get("High")), _num(row.get("Low"))
            if close is None:
                continue
            out.append({"date": idx.date().isoformat(), "close": close,
                        "high": high if high is not None else close, "low": low if low is not None else close})
        return out


class TTLCache:
    def __init__(self):
        self._d: dict = {}
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            hit = self._d.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
            return None

    def set(self, key, value, ttl: float):
        with self._lock:
            self._d[key] = (time.monotonic() + ttl, value)

    def clear(self):
        with self._lock:
            self._d.clear()


cache = TTLCache()
_provider: PriceProvider = YFinanceProvider()


def set_provider(p: PriceProvider) -> None:
    global _provider
    _provider = p
    cache.clear()


def search(q: str) -> list[dict]:
    q = q.strip()
    if not q:
        return []
    key = ("search", q.lower())
    hit = cache.get(key)
    if hit is None:
        hit = _provider.search(q)
        cache.set(key, hit, 3600)
    return hit


def history(symbol: str, start: date, end: date) -> list[dict]:
    key = ("hist", symbol, start, end)
    hit = cache.get(key)
    if hit is None:
        hit = _provider.history(symbol, start, end)
        cache.set(key, hit, 600)
    return hit
