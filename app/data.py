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

    def profile(self, symbol: str) -> dict:
        """{sector, industry} (either may be None) for a symbol."""
        return {"sector": None, "industry": None}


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


    def profile(self, symbol: str) -> dict:
        import yfinance as yf

        try:
            info = yf.Ticker(symbol).get_info() or {}
        except Exception as e:
            if "not found" in str(e).lower() or "404" in str(e):
                return {"sector": None, "industry": None}
            raise UpstreamError(f"Company details failed for {symbol}: {e}") from e
        return {"sector": info.get("sector"), "industry": info.get("industry")}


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


def profile(symbol: str) -> dict:
    """Sector and industry of a stock (cached a day). A BSE listing with no details borrows the NSE one's."""
    key = ("profile", symbol)
    hit = cache.get(key)
    if hit is None:
        hit = _provider.profile(symbol)
        if not (hit.get("sector") or hit.get("industry")) and symbol.endswith(".BO"):
            hit = _provider.profile(symbol[:-3] + ".NS")
        cache.set(key, hit, 86400)
    return hit


SAME_COMPANY_TOLERANCE = 0.02  # BSE and NSE closes of one company differ by far less than this


def _fill_from_nse(symbol: str, bse: list[dict], start: date, end: date) -> list[dict]:
    """Yahoo's BSE history often covers only a few recent weeks. Fill the missing days from the NSE listing,
    but only when both agree on the days they share (the same ticker can belong to another company).
    Filled candles are marked {"nse": True}."""
    try:
        nse = history(symbol[:-3] + ".NS", start, end)
    except UpstreamError as e:
        log.warning("%s", e)
        return bse
    by_date = {c["date"]: c for c in nse}
    gaps = sorted(abs(c["close"] - by_date[c["date"]]["close"]) / by_date[c["date"]]["close"]
                  for c in bse if c["date"] in by_date and by_date[c["date"]]["close"])
    if not gaps or gaps[len(gaps) // 2] > SAME_COMPANY_TOLERANCE:
        return bse
    have = {c["date"] for c in bse}
    filled = bse + [{**c, "nse": True} for c in nse if c["date"] not in have]
    return sorted(filled, key=lambda c: c["date"])


def history(symbol: str, start: date, end: date) -> list[dict]:
    key = ("hist", symbol, start, end)
    hit = cache.get(key)
    if hit is None:
        hit = _provider.history(symbol, start, end)
        if symbol.endswith(".BO"):
            hit = _fill_from_nse(symbol, hit, start, end)
        cache.set(key, hit, 600)
    return hit
