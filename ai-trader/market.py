"""Piaci adatok ccxt-n keresztül (kulcs nélküli, nyilvános végpontok).

A ccxt több mint 100 tőzsdét egységes felületen ér el (Binance, Kraken, Bybit, OKX, ...), így a
tőzsdeváltás egy környezeti változó. A Binance amerikai IP-ről 451-et ad: a szolgáltatás
európai régióban fusson, vagy DATA_EXCHANGE=kraken.
"""
from __future__ import annotations

import asyncio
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


# =========================================================================================== Yahoo
YAHOO_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0 Safari/537.36")
SUBUNITS = {"GBp": ("GBP", 0.01), "GBX": ("GBP", 0.01), "ZAc": ("ZAR", 0.01), "ILA": ("ILS", 0.01),
            "USX": ("USD", 0.01), "USd": ("USD", 0.01)}  # USX: dollárcent (gabona-, kávé-, cukor-határidős)


def _yahoo_tf(tf: str, limit: int) -> tuple[str, str, int]:
    """(interval, range, összevonás) a kért idősíkhoz. A 4 órásat 1 órásból vonjuk össze (a Yahoo nem ad ilyet)."""
    if tf == "1m":
        return "1m", "1d" if limit <= 380 else "5d", 1
    if tf in ("3m", "5m"):
        return "5m", "5d" if limit <= 300 else "60d", 1
    if tf == "15m":
        return "15m", "10d" if limit <= 200 else "60d", 1
    if tf == "30m":
        return "30m", "60d", 1
    if tf == "1h":
        return "60m", "60d" if limit <= 300 else "730d", 1
    if tf in ("2h", "4h", "6h", "12h"):
        return "60m", "730d", TIMEFRAME_SECONDS[tf] // 3600
    return "1d", "2y" if limit <= 500 else "10y", 1


def resample(rows: list[list[float]], n: int, tf_s: int) -> list[list[float]]:
    if n <= 1:
        return rows
    out: list[list[float]] = []
    for r in rows:
        bucket = (r[0] // 1000 // tf_s) * tf_s * 1000
        if out and out[-1][0] == bucket:
            o = out[-1]
            o[2], o[3], o[4], o[5] = max(o[2], r[2]), min(o[3], r[3]), r[4], o[5] + r[5]
        else:
            out.append([bucket, r[1], r[2], r[3], r[4], r[5]])
    return out


class YahooMarket:
    """Részvények, ETF-ek, határidős áruk, devizák, indexek (és kripto) a Yahoo Finance nyilvános végpontjairól.

    Nem hivatalos API, kulcs nélkül: kéréskorlát ellen egyidejűségi korlát és 429 utáni szünet véd.
    Minden árat USD-ben ad vissza (a nem dolláros instrumentumokat a friss árfolyammal váltja át).
    """
    exchange_id = "yahoo"
    BASE = "https://query1.finance.yahoo.com"

    def __init__(self, client=None, concurrency: int = 4):
        import httpx
        self._httpx = httpx
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=True,
                                                  headers={"User-Agent": YAHOO_UA, "Accept": "application/json"})
        self._sem = asyncio.Semaphore(concurrency)
        self.cooldown_until = 0.0
        self.meta: dict[str, dict] = {}
        self.one_minute: dict[str, tuple[float, list[list[float]]]] = {}
        self._fx: dict[str, tuple[float, float]] = {}

    async def _get(self, path: str, params: dict) -> dict:
        if time.time() < self.cooldown_until:
            raise MarketError(f"Yahoo kéréskorlát: szünet még {int(self.cooldown_until - time.time())} mp")
        async with self._sem:
            try:
                r = await self.client.get(self.BASE + path, params=params)
            except self._httpx.HTTPError as e:
                raise MarketError(f"Yahoo hálózati hiba ({type(e).__name__})") from e
        if r.status_code == 429:
            self.cooldown_until = time.time() + 90
            raise MarketError("Yahoo kéréskorlát (429), 90 mp szünet")
        if r.status_code == 404:
            raise MarketError("ismeretlen instrumentum", transient=False)
        if r.status_code >= 400:
            raise MarketError(f"Yahoo HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            raise MarketError("Yahoo: érvénytelen válasz") from e

    async def fx(self, currency: str) -> float:
        if not currency or currency in ("USD", "USDT", "USDC"):
            return 1.0
        if currency in SUBUNITS:
            base, mult = SUBUNITS[currency]
            return (await self.fx(base)) * mult
        hit = self._fx.get(currency)
        if hit and time.time() - hit[0] < 900:
            return hit[1]
        data = await self._get(f"/v8/finance/chart/{currency}USD=X", {"interval": "1d", "range": "5d"})
        try:
            rate = float(data["chart"]["result"][0]["meta"]["regularMarketPrice"])
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise MarketError(f"nincs {currency}/USD árfolyam") from e
        self._fx[currency] = (time.time(), rate)
        return rate

    def _remember(self, sym: str, meta: dict) -> None:
        self.meta[sym] = {"currency": meta.get("currency"), "type": meta.get("instrumentType"),
                          "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
                          "name": meta.get("longName") or meta.get("shortName"),
                          "price": meta.get("regularMarketPrice"), "time": meta.get("regularMarketTime"),
                          "delay_min": meta.get("exchangeDataDelayedBy") or 0}

    async def ohlcv(self, symbol: str, tf: str, limit: int = 500, closed_only: bool = True) -> list[list[float]]:
        interval, rng, n = _yahoo_tf(tf, limit)
        fallbacks = {"730d": ["60d"], "60d": ["5d"], "10y": ["2y"]}.get(rng, [])
        for attempt in [rng] + fallbacks:
            try:
                data = await self._get(f"/v8/finance/chart/{symbol}", {"interval": interval, "range": attempt, "includePrePost": "false"})
                break
            except MarketError as e:
                # néhány instrumentumnál a hosszú intraday múlt nem érhető el: rövidebbel próbáljuk
                if e.transient or attempt == ([rng] + fallbacks)[-1]:
                    raise
        try:
            res = data["chart"]["result"][0]
        except (KeyError, IndexError, TypeError) as e:
            err = ((data.get("chart") or {}).get("error") or {}).get("description") if isinstance(data, dict) else None
            raise MarketError(f"{symbol}: {err or 'nincs adat'}", transient=False) from e
        meta = res.get("meta") or {}
        self._remember(symbol, meta)
        q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        mult = 1.0 if meta.get("instrumentType") == "INDEX" else await self.fx(meta.get("currency") or "USD")
        rows = []
        for i, ts in enumerate(res.get("timestamp") or []):
            o, h, l, c, v = (q.get(k, [None])[i] if i < len(q.get(k, [])) else None for k in ("open", "high", "low", "close", "volume"))
            if None in (o, h, l, c) or c <= 0:
                continue
            rows.append([int(ts) * 1000, o * mult, h * mult, l * mult, c * mult, float(v or 0)])
        tf_s = TIMEFRAME_SECONDS.get(tf, 3600)
        rows = resample(rows, n, tf_s)
        if closed_only and rows and rows[-1][0] + tf_s * 1000 > time.time() * 1000:
            rows = rows[:-1]
        return rows[-limit:]

    async def history(self, symbol: str, tf: str, bars: int) -> list[list[float]]:
        return await self.ohlcv(symbol, tf, max(bars, 301))

    async def spark(self, symbols: list[str], rng: str, interval: str) -> dict[str, dict]:
        """Sok instrumentum záróárai kevés kéréssel (20-asával)."""
        out: dict[str, dict] = {}

        async def batch(chunk: list[str]):
            try:
                data = await self._get("/v7/finance/spark", {"symbols": ",".join(chunk), "range": rng, "interval": interval})
            except MarketError as e:
                if not e.transient and len(chunk) > 1:  # egy hibás ticker ne vigye el a többit
                    for s in chunk:
                        await batch([s])
                    return
                raise
            for r in (data.get("spark") or {}).get("result") or []:
                try:
                    x = r["response"][0]
                except (KeyError, IndexError, TypeError):
                    continue
                meta = x.get("meta") or {}
                closes = ((x.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
                ts = x.get("timestamp") or []
                self._remember(r["symbol"], meta)
                out[r["symbol"]] = {"meta": meta, "ts": ts, "close": closes}

        chunks = [symbols[i:i + 20] for i in range(0, len(symbols), 20)]
        results = await asyncio.gather(*(batch(c) for c in chunks), return_exceptions=True)
        errors = [r for r in results if isinstance(r, Exception)]
        if errors and not out:
            raise errors[0] if isinstance(errors[0], MarketError) else MarketError(str(errors[0]))
        for sym, d in out.items():
            cur = d["meta"].get("currency") or "USD"
            if cur != "USD" and d["meta"].get("instrumentType") != "INDEX":  # indexpontot nem váltunk át
                try:
                    m = await self.fx(cur)
                except MarketError:
                    continue
                d["close"] = [c * m if c is not None else None for c in d["close"]]
                if d["meta"].get("regularMarketPrice"):
                    d["meta"]["regularMarketPrice"] *= m
        return out

    async def tickers(self, symbols: list[str]) -> dict[str, dict]:
        data = await self.spark(symbols, "1d", "1m")
        out = {}
        now = time.time()
        for sym, d in data.items():
            m = d["meta"]
            price = m.get("regularMarketPrice")
            if not price:
                continue
            delay = float(m.get("exchangeDataDelayedBy") or 0) * 60
            out[sym] = {"last": float(price), "ts": float(m.get("regularMarketTime") or 0) + delay, "bid": None, "ask": None,
                        "change_24h": _pct(price, m.get("chartPreviousClose") or m.get("previousClose"))}
            rows = [[int(t) * 1000, c, c, c, c, 0.0] for t, c in zip(d["ts"], d["close"]) if c]
            self.one_minute[sym] = (now, rows)
        return out

    def cached_1m(self, symbol: str, max_age: float = 90) -> list[list[float]] | None:
        hit = self.one_minute.get(symbol)
        if hit and time.time() - hit[0] < max_age:
            rows = hit[1]
            return rows[:-1] if rows else rows  # az utolsó perc még formálódik
        return None

    async def validate_symbols(self, symbols: list[str]) -> list[str]:
        if not symbols:
            return []
        data = await self.spark(symbols, "5d", "1d")
        return [s for s in symbols if s not in data]

    async def daily(self, symbols: list[str], rng: str = "1y") -> dict[str, dict]:
        data = await self.spark(symbols, rng, "1d")
        out = {}
        for sym, d in data.items():
            closes = [c for c in d["close"] if c]
            if len(closes) < 30:
                continue
            m = d["meta"]
            out[sym] = {"closes": closes, "price": m.get("regularMarketPrice") or closes[-1],
                        "ts": m.get("regularMarketTime"), "currency": m.get("currency"), "type": m.get("instrumentType")}
        return out

    async def liquidity(self, symbols: list[str]) -> dict[str, float]:
        """Átlagos napi forgalom dollárban (20 nap): a pennystockok és az illikvid papírok kiszűréséhez."""
        out: dict[str, float] = {}

        async def one(sym: str):
            try:
                data = await self._get(f"/v8/finance/chart/{sym}", {"interval": "1d", "range": "1mo"})
                res = data["chart"]["result"][0]
                q = res["indicators"]["quote"][0]
                dv = [c * v for c, v in zip(q.get("close") or [], q.get("volume") or []) if c and v]
                if dv:
                    cur = res["meta"].get("currency") or "USD"
                    out[sym] = sum(dv[-20:]) / len(dv[-20:]) * (await self.fx(cur))
            except (MarketError, KeyError, IndexError, TypeError):
                pass
        await asyncio.gather(*(one(s) for s in symbols))
        return out

    async def movers(self, count: int = 25) -> list[dict]:
        """A Yahoo előre definiált szűrői: a nap legaktívabb, legnagyobb emelkedő és eső részvényei."""
        out = []
        for scr in ("most_actives", "day_gainers", "day_losers"):
            try:
                data = await self._get("/v1/finance/screener/predefined/saved", {"scrIds": scr, "count": count})
                quotes = data["finance"]["result"][0]["quotes"]
            except (MarketError, KeyError, IndexError, TypeError):
                continue
            for q in quotes:
                if q.get("symbol") and (q.get("marketCap") or 0) >= 2e9:  # csak nagyobb, likvid cégek
                    out.append({"symbol": q["symbol"], "name": q.get("shortName") or q.get("longName") or "",
                                "change_pct": q.get("regularMarketChangePercent"), "screen": scr,
                                "currency": q.get("currency"), "market_cap": q.get("marketCap")})
        return out

    async def search(self, query: str, limit: int = 8) -> list[dict]:
        data = await self._get("/v1/finance/search", {"q": query[:60], "quotesCount": limit, "newsCount": 0})
        out = []
        for q in data.get("quotes") or []:
            if q.get("symbol") and q.get("quoteType") in ("EQUITY", "ETF", "FUTURE", "CURRENCY", "INDEX", "CRYPTOCURRENCY", "MUTUALFUND"):
                out.append({"symbol": q["symbol"], "name": q.get("longname") or q.get("shortname") or "",
                            "type": q.get("quoteType"), "exchange": q.get("exchDisp")})
        return out

    async def close(self) -> None:
        try:
            await self.client.aclose()
        except Exception:
            pass


def _pct(price, prev) -> float | None:
    try:
        return round((float(price) / float(prev) - 1) * 100, 2) if prev else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


# =========================================================================================== útválasztó
class MarketRouter:
    """Kripto ("BTC/USDT") → ccxt-tőzsde; minden más → Yahoo."""

    def __init__(self, crypto: Market | None, yahoo: YahooMarket):
        self.crypto, self.yahoo = crypto, yahoo
        self.exchange_id = f"{crypto.exchange_id}+yahoo" if crypto else "yahoo"

    def _m(self, symbol: str):
        if "/" in symbol:
            if not self.crypto:
                raise MarketError("nincs kriptotőzsde beállítva", transient=False)
            return self.crypto
        return self.yahoo

    async def validate_symbols(self, symbols: list[str]) -> list[str]:
        c = [s for s in symbols if "/" in s]
        y = [s for s in symbols if "/" not in s]
        missing = []
        if c and self.crypto:
            missing += await self.crypto.validate_symbols(c)
        if y:
            missing += await self.yahoo.validate_symbols(y)
        return missing

    async def ohlcv(self, symbol: str, tf: str, limit: int = 500, closed_only: bool = True):
        if tf == "1m" and "/" not in symbol:
            cached = self.yahoo.cached_1m(symbol)
            if cached is not None:
                return cached[-limit:]
        return await self._m(symbol).ohlcv(symbol, tf, limit, closed_only)

    async def history(self, symbol: str, tf: str, bars: int):
        return await self._m(symbol).history(symbol, tf, bars)

    async def tickers(self, symbols: list[str]) -> dict[str, dict]:
        c = [s for s in symbols if "/" in s]
        y = [s for s in symbols if "/" not in s]
        jobs = []
        if c and self.crypto:
            jobs.append(self.crypto.tickers(c))
        if y:
            jobs.append(self.yahoo.tickers(y))
        results = await asyncio.gather(*jobs, return_exceptions=True)
        out, errors = {}, []
        for r in results:
            if isinstance(r, Exception):
                errors.append(r)
            else:
                out.update(r)
        if errors and not out:
            raise errors[0] if isinstance(errors[0], MarketError) else MarketError(str(errors[0]))
        return out

    async def daily(self, symbols: list[str]) -> dict[str, dict]:
        y = [s for s in symbols if "/" not in s]
        out = await self.yahoo.daily(y) if y else {}
        for s in (x for x in symbols if "/" in x and self.crypto):
            try:
                rows = await self.crypto.ohlcv(s, "1d", 365, closed_only=False)
            except MarketError:
                continue
            if len(rows) >= 30:
                out[s] = {"closes": [r[4] for r in rows], "price": rows[-1][4], "ts": rows[-1][0] / 1000,
                          "currency": "USD", "type": "CRYPTOCURRENCY"}
        return out

    async def liquidity(self, symbols: list[str]) -> dict[str, float]:
        return await self.yahoo.liquidity([s for s in symbols if "/" not in s])

    async def movers(self, count: int = 25) -> list[dict]:
        return await self.yahoo.movers(count)

    async def search(self, query: str) -> list[dict]:
        return await self.yahoo.search(query)

    def meta(self, symbol: str) -> dict:
        return self.yahoo.meta.get(symbol, {})

    async def close(self) -> None:
        if self.crypto:
            await self.crypto.close()
        await self.yahoo.close()
