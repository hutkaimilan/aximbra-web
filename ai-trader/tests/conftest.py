import json
import math
import os
import random
import sys
import time
import zlib
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import load_settings  # noqa: E402


def synth_candles(n=600, tf_s=3600, start=100.0, drift=0.0005, vol=0.01, seed=1, end_ts=None):
    rnd = random.Random(seed)
    end_ts = end_ts or (int(time.time()) // tf_s) * tf_s - tf_s  # utolsó lezárt gyertya
    t0 = end_ts - (n - 1) * tf_s
    rows, p = [], start
    for i in range(n):
        o = p
        p = max(0.01, p * math.exp(drift + vol * rnd.gauss(0, 1)))
        h, l = max(o, p) * (1 + abs(rnd.gauss(0, vol / 3))), min(o, p) * (1 - abs(rnd.gauss(0, vol / 3)))
        rows.append([(t0 + i * tf_s) * 1000, o, h, l, p, 1000 + rnd.random() * 500])
    return rows


class FakeMarket:
    exchange_id = "fake"
    BAD = {"NOPE", "XXXX"}

    def __init__(self, symbols, price=100.0):
        self.symbols = list(symbols)
        self.base = {s: price * (i + 1) for i, s in enumerate(symbols)}
        self.override_price: dict[str, float] = {}
        self.one_minute: dict[str, list] = {}

    def _ensure(self, s):
        if s in self.BAD:
            from market import MarketError
            raise MarketError(f"{s}: nincs adat", transient=False)
        self.base.setdefault(s, 50.0 + (zlib.crc32(s.encode()) % 200))

    async def validate_symbols(self, symbols):
        return [s for s in symbols if s in self.BAD]

    def meta(self, symbol):
        return {"name": f"{symbol} Corp"}

    async def daily(self, symbols):
        out = {}
        for s in symbols:
            if s in self.BAD:
                continue
            self._ensure(s)
            rows = synth_candles(250, 86400, self.base[s], drift=0.002 if s in ("NVDA", "GC=F") else 0.0,
                                 seed=zlib.crc32(s.encode()) % 1000)
            out[s] = {"closes": [r[4] for r in rows], "price": rows[-1][4], "ts": time.time(), "currency": "USD", "type": "EQUITY"}
        return out

    async def movers(self, count=25):
        return [{"symbol": "ANT", "name": "Anthropic", "change_pct": 11.0, "screen": "most_actives", "currency": "USD"}]

    async def search(self, q):
        return [{"symbol": "TSLA", "name": "Tesla, Inc.", "type": "EQUITY", "exchange": "NASDAQ"}]

    async def ohlcv(self, symbol, tf, limit=500, closed_only=True):
        from config import TIMEFRAME_SECONDS
        self._ensure(symbol)
        if tf == "1m" and symbol in self.one_minute:
            return self.one_minute[symbol]
        rows = synth_candles(limit, TIMEFRAME_SECONDS[tf], self.base[symbol], seed=zlib.crc32(f"{symbol}{tf}".encode()) % 1000)
        return rows

    async def history(self, symbol, tf, bars):
        return await self.ohlcv(symbol, tf, min(bars, 1200))

    async def tickers(self, symbols):
        out = {}
        for s in symbols:
            if s in self.BAD:
                continue
            self._ensure(s)
            px = self.override_price.get(s, self.base[s])
            out[s] = {"last": px, "ts": time.time(), "bid": px, "ask": px, "change_24h": 0.0}
        return out

    async def close(self):
        pass


def text_response(text, stop="end_turn", model="claude-opus-5-5", content=None):
    return SimpleNamespace(
        content=content if content is not None else [SimpleNamespace(type="text", text=text)],
        stop_reason=stop, model=model, stop_details=None,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=500, cache_read_input_tokens=0,
                              cache_creation_input_tokens=0, server_tool_use=None))


class FakeMessages:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        r = self.handler(kw)
        if isinstance(r, Exception):
            raise r
        return r


class FakeClient:
    def __init__(self, handler):
        self.messages = FakeMessages(handler)
        self.beta = SimpleNamespace(messages=self.messages)


def decision_json(decisions, view="teszt"):
    return json.dumps({"market_view": view, "risk_regime": "normal", "decisions": decisions, "lessons": []})


def dec(symbol, action="HOLD", **kw):
    d = {"symbol": symbol, "action": action, "confidence": 0.8, "horizon_hours": 12, "stop_loss": None,
         "take_profit": None, "size_pct": None, "reduce_pct": None, "thesis": "teszt", "invalidation": "",
         "scenarios": [{"name": "bull", "probability": 0.5, "target_price": 110, "path": "fel"},
                       {"name": "bear", "probability": 0.5, "target_price": 90, "path": "le"}],
         "next_check_minutes": 60}
    d.update(kw)
    return d


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("TRADING_", "CONTROL_", "SYMBOLS", "ANTHROPIC_", "APP_PASSWORD", "LIVE_", "EXCHANGE")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("LOOPS", "off")
    monkeypatch.setenv("CHAT_AI", "off")
    monkeypatch.setenv("SYMBOLS", "BTC/USDT,ETH/USDT")
    monkeypatch.setenv("APP_PASSWORD", "titok-123")
    monkeypatch.setenv("APP_AUTH", "on")
    monkeypatch.setenv("WATCHLIST", "none")
    monkeypatch.setenv("DECISION_MODE", "ai")  # a régi tesztek az "AI dönt" üzemmódot vizsgálják; a szűrőt külön teszt
    return monkeypatch


@pytest.fixture
def settings(env):
    return load_settings()
