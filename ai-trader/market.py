"""Piaci adatok ccxt-n keresztül (kulcs nélküli, nyilvános végpontok).

A ccxt több mint 100 tőzsdét egységes felületen ér el (Binance, Kraken, Bybit, OKX, ...), így a
tőzsdeváltás egy környezeti változó. A Binance amerikai IP-ről 451-et ad: a szolgáltatás
európai régióban fusson, vagy DATA_EXCHANGE=kraken.
"""
from __future__ import annotations

import logging
import time

import ccxt.async_support as ccxt

from config import TIMEFRAME_SECONDS

log = logging.getLogger("market")


class MarketError(Exception):
    def __init__(self, msg: str, transient: bool = True):
        super().__init__(msg)
        self.transient = transient


def make_exchange(exchange_id: str, *, api_key: str = "", secret: str = "", password: str = "",
                  sandbox: bool = False):
    cls = getattr(ccxt, exchange_id, None)
    if cls is None:
        raise MarketError(f"a ccxt nem ismeri ezt a tőzsdét: {exchange_id}", transient=False)
    cfg: dict = {"enableRateLimit": True, "timeout": 15_000, "options": {"defaultType": "spot"}}
    if exchange_id == "binance":
        cfg["options"]["fetchMarkets"] = {"types": ["spot"]}  # csak spot: kevesebb kérés induláskor
    if api_key:
        cfg.update({"apiKey": api_key, "secret": secret})
        if password:
            cfg["password"] = password
    ex = cls(cfg)
    if sandbox:
        ex.set_sandbox_mode(True)
    return ex


async def guarded(coro, what: str):
    try:
        return await coro
    except ccxt.RateLimitExceeded as e:
        raise MarketError(f"{what}: a tőzsde kéréskorlátja (lassítok)") from e
    except ccxt.DDoSProtection as e:
        raise MarketError(f"{what}: a tőzsde ideiglenesen korlátoz") from e
    except ccxt.ExchangeNotAvailable as e:
        raise MarketError(f"{what}: a tőzsde nem érhető el ebből a régióból vagy most ({str(e)[:120]})") from e
    except ccxt.NetworkError as e:
        raise MarketError(f"{what}: hálózati hiba ({type(e).__name__})") from e
    except ccxt.BadSymbol as e:
        raise MarketError(f"{what}: ismeretlen piac", transient=False) from e
    except ccxt.ExchangeError as e:
        raise MarketError(f"{what}: tőzsdehiba ({str(e)[:160]})") from e


class Market:
    def __init__(self, exchange_id: str, exchange=None):
        self.exchange_id = exchange_id
        self.ex = exchange or make_exchange(exchange_id)
        self._loaded = False

    async def ensure_markets(self) -> None:
        if not self._loaded:
            await guarded(self.ex.load_markets(), "piaclista")
            self._loaded = True

    async def validate_symbols(self, symbols: list[str]) -> list[str]:
        await self.ensure_markets()
        return [s for s in symbols if s not in self.ex.markets]

    async def ohlcv(self, symbol: str, tf: str, limit: int = 500, closed_only: bool = True) -> list[list[float]]:
        rows = await guarded(self.ex.fetch_ohlcv(symbol, tf, limit=limit), f"{symbol} {tf} gyertyák")
        rows = [r[:6] for r in rows if r and all(x is not None for x in r[:6])]
        if closed_only and rows:
            tf_ms = TIMEFRAME_SECONDS[tf] * 1000
            if rows[-1][0] + tf_ms > time.time() * 1000:
                rows = rows[:-1]  # a még formálódó gyertya nem lezárt adat
        return rows

    async def history(self, symbol: str, tf: str, bars: int) -> list[list[float]]:
        """Hosszabb múlt lapozva (visszateszthez)."""
        tf_ms = TIMEFRAME_SECONDS[tf] * 1000
        since = int(time.time() * 1000) - bars * tf_ms
        out: list[list[float]] = []
        while len(out) < bars:
            rows = await guarded(self.ex.fetch_ohlcv(symbol, tf, since=since, limit=1000), f"{symbol} múlt")
            rows = [r[:6] for r in rows if r and r[0] >= since]
            if not rows:
                break
            out.extend(rows)
            since = rows[-1][0] + tf_ms
            if since > time.time() * 1000:
                break
        dedup = {r[0]: r for r in out}
        rows = [dedup[k] for k in sorted(dedup)]
        if rows and rows[-1][0] + tf_ms > time.time() * 1000:
            rows = rows[:-1]  # a még formálódó gyertya nem lezárt adat
        return rows[-bars:]

    async def tickers(self, symbols: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        if self.ex.has.get("fetchTickers"):
            data = await guarded(self.ex.fetch_tickers(symbols), "árfolyamok")
            for s in symbols:
                t = data.get(s)
                if t and t.get("last"):
                    out[s] = {"last": float(t["last"]), "ts": (t.get("timestamp") or time.time() * 1000) / 1000.0,
                              "bid": t.get("bid"), "ask": t.get("ask"), "change_24h": t.get("percentage")}
        else:
            for s in symbols:
                t = await guarded(self.ex.fetch_ticker(s), f"{s} árfolyam")
                if t and t.get("last"):
                    out[s] = {"last": float(t["last"]), "ts": (t.get("timestamp") or time.time() * 1000) / 1000.0,
                              "bid": t.get("bid"), "ask": t.get("ask"), "change_24h": t.get("percentage")}
        return out

    async def close(self) -> None:
        try:
            await self.ex.close()
        except Exception:  # bezáráskor a hiba már nem számít
            pass
