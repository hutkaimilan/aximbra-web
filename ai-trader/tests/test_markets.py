import asyncio
import json
import time

import httpx
import pytest

from broker import AlpacaBroker, BrokerError, BrokerRouter, NothingToSell, PaperBroker
from market import MarketError, YahooMarket, resample
from scanner import metrics, pick_focus, score
from tests.conftest import synth_candles
from universe import Universe, kind_of, normalize


def run(c):
    return asyncio.run(c)


def chart_json(symbol, rows, currency="USD"):
    return {"chart": {"result": [{
        "meta": {"currency": currency, "symbol": symbol, "regularMarketPrice": rows[-1][4], "regularMarketTime": int(time.time()),
                 "instrumentType": "EQUITY", "longName": f"{symbol} Inc."},
        "timestamp": [r[0] // 1000 for r in rows],
        "indicators": {"quote": [{"open": [r[1] for r in rows], "high": [r[2] for r in rows], "low": [r[3] for r in rows],
                                  "close": [r[4] for r in rows], "volume": [r[5] for r in rows]}]},
    }], "error": None}}


def yahoo_with(handler):
    return YahooMarket(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_yahoo_ohlcv_currency_and_closed_bar():
    rows = synth_candles(400, 3600, 100, seed=1, end_ts=(int(time.time()) // 3600) * 3600)  # utolsó = formálódó

    def h(req: httpx.Request):
        if "EURUSD=X" in req.url.path:
            return httpx.Response(200, json={"chart": {"result": [{"meta": {"regularMarketPrice": 1.1}}]}})
        return httpx.Response(200, json=chart_json("SAP.DE", rows, "EUR"))
    y = yahoo_with(h)
    out = run(y.ohlcv("SAP.DE", "1h", 1000))
    assert len(out) == 399  # a formálódó gyertya kimarad
    assert out[-1][4] == pytest.approx(rows[-2][4] * 1.1)  # EUR → USD
    assert y.meta["SAP.DE"]["currency"] == "EUR"


def test_yahoo_rate_limit_cooldown():
    calls = {"n": 0}

    def h(req):
        calls["n"] += 1
        return httpx.Response(429)
    y = yahoo_with(h)
    with pytest.raises(MarketError):
        run(y.ohlcv("AAPL", "1h", 100))
    with pytest.raises(MarketError):
        run(y.ohlcv("AAPL", "1h", 100))
    assert calls["n"] == 1  # a szünet alatt nem kérdez újra


def test_yahoo_unknown_symbol_is_permanent():
    y = yahoo_with(lambda req: httpx.Response(404))
    with pytest.raises(MarketError) as e:
        run(y.ohlcv("NOPE", "1h", 100))
    assert e.value.transient is False


def test_yahoo_spark_tickers_and_1m_cache():
    now = int(time.time())

    def h(req):
        syms = req.url.params["symbols"].split(",")
        return httpx.Response(200, json={"spark": {"result": [
            {"symbol": s, "response": [{"meta": {"currency": "USD", "regularMarketPrice": 10.0, "regularMarketTime": now,
                                                  "chartPreviousClose": 9.0},
                                         "timestamp": [now - 120, now - 60, now], "indicators": {"quote": [{"close": [9.8, 9.9, 10.0]}]}}]}
            for s in syms]}})
    y = yahoo_with(h)
    t = run(y.tickers([f"S{i}" for i in range(45)]))  # 3 köteg
    assert len(t) == 45 and t["S0"]["change_24h"] == pytest.approx(11.11, abs=0.01)
    assert len(y.cached_1m("S0")) == 2


def test_resample_to_4h():
    rows = [[i * 3_600_000, 1, 2 + i, 0.5, 1 + i, 10] for i in range(8)]
    out = resample(rows, 4, 4 * 3600)
    assert len(out) == 2 and out[0][2] == 5 and out[0][4] == 4 and out[0][5] == 40


def test_universe_kinds_and_keywords():
    u = Universe(["stock", "etf", "future", "forex", "crypto"], ["BTC/USDT"])
    assert len(u.items) > 350
    assert kind_of("GC=F") == "future" and kind_of("EURUSD=X") == "forex" and kind_of("^VIX") == "index"
    assert kind_of("BTC/USDT") == "crypto" and kind_of("SPY") == "etf" and kind_of("TSLA") == "stock"
    assert u.get("^GSPC")["tradable"] is False
    assert "tesla" in u.keywords()["TSLA"] and "bitcoin" in u.keywords()["BTC/USDT"]
    assert normalize(" tsla ") == "TSLA" and normalize("rm -rf /") is None


def test_scanner_ranks_and_diversifies():
    rows = []
    for i, sym in enumerate(["A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L"]):
        c = [r[4] for r in synth_candles(200, 86400, 100, drift=0.004 if sym in "ABC" else -0.001, vol=0.01, seed=i)]
        rows.append({"symbol": sym, "name": sym, "kind": "stock" if i < 10 else "future", "tradable": True, **metrics(c)})
    ranked = score(rows, {"K": {"impact": 0.9, "sentiment": 0.8}}, allow_short=False)
    top = [r["symbol"] for r in ranked[:4]]
    assert {"A", "B", "C"} & set(top)
    focus, why = pick_focus(ranked, ["Z"], 6)
    assert focus[0] == "Z" and len(focus) == 6 and "K" in focus  # a hír felhozza
    assert sum(1 for r in ranked if r["symbol"] in focus and r["kind"] == "stock") <= 9


class FakeAlpaca:
    def __init__(self, held=0.0, fill=True):
        self.held, self.fill, self.orders = held, fill, {}

    def __call__(self, req: httpx.Request):
        p = req.url.path
        if p == "/v2/account":
            return httpx.Response(200, json={"cash": "1000", "trading_blocked": False})
        if p.startswith("/v2/positions/"):
            return httpx.Response(200, json={"qty": str(self.held)}) if self.held else httpx.Response(404)
        if p == "/v2/orders" and req.method == "POST":
            b = json.loads(req.content)
            o = {"id": f"o{len(self.orders)}", "status": "filled" if self.fill else "accepted", "client_order_id": b["client_order_id"],
                 "filled_qty": b["qty"] if self.fill else "0", "filled_avg_price": "250.5", "symbol": b["symbol"]}
            self.orders[o["id"]] = o
            return httpx.Response(200, json=o)
        if p.startswith("/v2/orders/") and req.method == "GET":
            return httpx.Response(200, json=self.orders[p.rsplit("/", 1)[1]])
        if p.startswith("/v2/orders/") and req.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)


def test_alpaca_open_close_and_symbols():
    fa = FakeAlpaca(held=0.0)
    b = AlpacaBroker("k", "s", client=httpx.AsyncClient(transport=httpx.MockTransport(fa)))
    run(b.start())
    f = run(b.open("BRK-B", "long", 0.5, 250, "axt-p1"))
    assert f.qty == 0.5 and f.price == 250.5
    assert list(fa.orders.values())[0]["symbol"] == "BRK.B"  # Yahoo → Alpaca jelölés
    with pytest.raises(NothingToSell):
        run(b.close("TSLA", "long", 1, 250, "axt-x1-0", 240))
    assert b.supports("TSLA")[0] and not b.supports("GC=F")[0] and not b.supports("SAP.DE")[0]


def test_alpaca_unfilled_order_is_cancelled():
    fa = FakeAlpaca(fill=False)
    b = AlpacaBroker("k", "s", client=httpx.AsyncClient(transport=httpx.MockTransport(fa)), fill_timeout=0)
    with pytest.raises(BrokerError):
        run(b.open("AAPL", "long", 1, 200, "axt-p2"))  # zárt piacon nem teljesül: törli, nem hagyja lógva


def test_live_router_supports(tmp_path):
    from store import Store
    alp = AlpacaBroker("k", "s", client=httpx.AsyncClient(transport=httpx.MockTransport(FakeAlpaca())))
    r = BrokerRouter([alp])
    assert r.supports("TSLA")[0]
    ok, why = r.supports("BTC/USDT")
    assert not ok and "nincs bróker" in why or "Alpaca" in why
    assert PaperBroker(Store(str(tmp_path / "p.db")), 1000, 0.001, 0).supports("GC=F")[0]


def test_entry_ready_breakouts_come_first():
    row = lambda s, brk, up, rsi=60: {"symbol": s, "kind": "stock", "breakout": brk, "breakdown": False, "trend_up": up, "rsi": rsi,
                                      "bias": "long", "unusual_z": 0, "news": None}
    ranked = [row("HOT", True, True, 88), row("IDLE", False, True), row("READY", True, True)]
    assert pick_focus(ranked, ["PIN"], 3)[0] == ["PIN", "READY", "HOT"]
