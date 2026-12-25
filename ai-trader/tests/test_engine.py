import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from app import build
from llm import LLM, LLMUnavailable, estimate_cost
from sentinel import Alert
from store import Store
from tests.conftest import FakeClient, FakeMarket, dec, decision_json, synth_candles, text_response


def run(coro):
    return asyncio.run(coro)


async def make(settings, handler=None, mode="auto"):
    market = FakeMarket(settings.symbols)
    client = FakeClient(handler) if handler else None
    store, llm, market, broker, engine, chat = build(settings, llm_client=client, market=market)
    if client is None:
        llm.enabled = False
        llm.disabled_reason = "teszt"
    engine.set_mode(mode, "teszt")
    await engine.start()
    await engine._market_step()
    await engine._sentinel_step()
    return engine, chat, market


def open_long_handler(stop_frac=0.97, tp_frac=1.06):
    def h(kw):
        ctx = json.loads(kw["messages"][0]["content"])
        price = ctx["markets"]["BTC/USDT"]["price"]
        return text_response(decision_json([
            dec("BTC/USDT", "OPEN_LONG", stop_loss=price * stop_frac, take_profit=price * tp_frac),
            dec("ETH/USDT"),
        ]))
    return h


def test_auto_mode_opens_and_stop_closes(settings):
    async def go():
        eng, _, market = await make(settings, open_long_handler())
        r = await eng.run_decision([{"reason": "manual", "urgent": True, "symbol": None, "detail": "", "ts": time.time()}])
        assert r["source"] == "ai"
        assert r["results"][0]["status"] == "executed", r["results"]
        pos = eng.store.open_positions()
        assert len(pos) == 1 and pos[0]["symbol"] == "BTC/USDT"
        cash_after_open = await eng.broker.cash()
        assert cash_after_open < settings.paper_start_equity
        # az ár a stop alá esik → a pozíciókezelő zár
        market.override_price["BTC/USDT"] = pos[0]["stop"] * 0.995
        await eng._sentinel_step()
        assert not eng.store.open_positions()
        closed = eng.store.closed_positions()[0]
        assert closed["pnl"] < 0 and "stop" in closed["reason"]
        # pénzmegmaradás: a veszteség = kezdőtőke - készpénz
        cash = await eng.broker.cash()
        assert cash == pytest.approx(settings.paper_start_equity + closed["pnl"], rel=1e-9)
        await eng.stop()
    run(go())


def test_approve_mode_waits_for_user(settings):
    async def go():
        eng, _, _ = await make(settings, open_long_handler(), mode="approve")
        r = await eng.run_decision([{"reason": "manual", "urgent": True, "symbol": None, "detail": "", "ts": time.time()}])
        assert r["results"][0]["status"] == "pending"
        assert not eng.store.open_positions()
        pid = r["results"][0]["id"]
        res = await eng.approve(pid, "teszt")
        assert res["status"] == "executed"
        assert len(eng.store.open_positions()) == 1
        again = await eng.approve(pid, "teszt")  # dupla kattintás: nincs második vétel
        assert again["status"] == "executed" and len(eng.store.open_positions()) == 1
        await eng.stop()
    run(go())


def test_manual_mode_only_advises(settings):
    async def go():
        eng, _, _ = await make(settings, open_long_handler(), mode="manual")
        r = await eng.run_decision([{"reason": "manual", "urgent": True, "symbol": None, "detail": "", "ts": time.time()}])
        assert r["results"][0]["status"] == "pending" and not eng.store.open_positions()
        await eng.stop()
    run(go())


def test_rules_fallback_without_ai(settings):
    async def go():
        eng, _, _ = await make(settings, None)
        r = await eng.run_decision([{"reason": "scheduled", "urgent": False, "symbol": None, "detail": "", "ts": time.time()}])
        assert r["source"] == "rules"
        assert len(r["decisions"]) == 2
        await eng.stop()
    run(go())


def test_sentinel_noise_never_touches_a_position(settings):
    """A percadat szigmája szerinti riasztás (0,6–1%) nem húzhatja szűkre a stopot és nem zárhat: ez vágta le a nyerőket."""
    async def go():
        eng, _, market = await make(settings, open_long_handler(stop_frac=0.9, tp_frac=1.3))
        await eng.run_decision([{"reason": "manual", "urgent": True, "symbol": None, "detail": "", "ts": time.time()}])
        pos = eng.store.open_positions()[0]
        eng.analysis["BTC/USDT"]["tf"]["atr"] = market.base["BTC/USDT"] * 0.03
        for sev in ("warn", "severe"):
            await eng._on_alert("BTC/USDT", Alert("crash", sev, -7.0, -0.015, 0.0, 4.0, "hirtelen esés"))
        after = eng.store.open_positions()
        assert after and after[0]["stop"] == pos["stop"]
        await eng._on_alert("BTC/USDT", Alert("crash", "severe", -20.0, -0.08, 0.0, 9.0, "összeomlás"))  # > 2×ATR
        assert not eng.store.open_positions()
        await eng.stop()
    run(go())


def test_sentinel_crash_exits_long(settings):
    settings = replace(settings, emergency_atr=0.5)

    async def go():
        eng, _, market = await make(settings, open_long_handler(stop_frac=0.9, tp_frac=1.3))
        await eng.run_decision([{"reason": "manual", "urgent": True, "symbol": None, "detail": "", "ts": time.time()}])
        assert eng.store.open_positions()
        rows = synth_candles(150, 60, market.base["BTC/USDT"], drift=0, vol=0.0005, seed=11)
        market.one_minute["BTC/USDT"] = rows
        eng._fetched_at.pop(("BTC/USDT", "1m"), None)
        market.override_price["BTC/USDT"] = rows[-1][4] * 0.94  # erős, hirtelen esés (a stop 10% alatt van)
        await eng._sentinel_step()
        assert not eng.store.open_positions(), eng.store.events()[-5:]
        assert any(e["kind"] == "sentinel" for e in eng.store.events())
        await eng.stop()
    run(go())


def test_kill_switch_closes_everything(settings):
    async def go():
        eng, _, market = await make(settings, open_long_handler(stop_frac=0.8, tp_frac=1.5))
        await eng.run_decision([{"reason": "manual", "urgent": True, "symbol": None, "detail": "", "ts": time.time()}])
        assert eng.store.open_positions()
        eng.store.set("peak_equity", settings.paper_start_equity * 2)  # mesterséges 50%-os visszaesés
        await eng._risk_watch()
        assert eng.halted and not eng.store.open_positions()
        v = await eng.submit({"symbol": "ETH/USDT", "action": "OPEN_LONG", "amount_usd": 100}, "manual")
        assert v["status"] == "blocked"
        eng.reset_kill_switch("teszt")
        assert not eng.halted
        await eng.stop()
    run(go())


def test_manual_order_and_partial_close(settings):
    async def go():
        eng, _, _ = await make(settings, None)
        r = await eng.submit({"symbol": "ETH/USDT", "action": "OPEN_LONG", "amount_usd": 500}, "manual")
        assert r["status"] == "executed", r
        pos = eng.store.open_positions()[0]
        assert pos["stop"] < pos["entry_price"]  # alapértelmezett stop
        r2 = await eng.submit({"symbol": "ETH/USDT", "action": "REDUCE", "reduce_pct": 0.5}, "manual")
        assert r2["status"] == "executed"
        left = eng.store.open_positions()[0]
        assert left["qty"] == pytest.approx(pos["qty"] / 2)
        r3 = await eng.submit({"symbol": "ETH/USDT", "action": "CLOSE"}, "manual")
        assert r3["status"] == "executed" and not eng.store.open_positions()
        await eng.stop()
    run(go())


def chat_handler(tool_name, tool_input):
    state = {"n": 0}

    def h(kw):
        state["n"] += 1
        if state["n"] == 1:
            block = SimpleNamespace(type="tool_use", id="t1", name=tool_name, input=tool_input)
            return text_response("", stop="tool_use", content=[block])
        return text_response("Kész.")
    return h


def test_chat_can_reduce_but_not_open_risk(settings):
    async def go():
        eng, chat, _ = await make(settings, None)
        await eng.submit({"symbol": "BTC/USDT", "action": "OPEN_LONG", "amount_usd": 500}, "manual")
        # chat: vétel → csak javaslat
        client = FakeClient(chat_handler("propose_trade", {"symbol": "ETH/USDT", "side": "long", "amount_usd": 300,
                                                            "stop_loss": None, "take_profit": None, "note": "x"}))
        eng.llm.client, eng.llm.enabled = client, True
        out = await chat.reply("vegyél ETH-t")
        assert out["proposals"] and out["proposals"][0]["status"] == "pending"
        assert len(eng.store.open_positions()) == 1
        # chat: zárás → azonnal
        eng.llm.client = FakeClient(chat_handler("close_position", {"symbol": "BTC/USDT", "fraction": 1.0}))
        await chat.reply("zárd a BTC-t")
        assert not eng.store.open_positions()
        hist = eng.store.chat_history()
        assert [m["role"] for m in hist] == ["user", "assistant", "user", "assistant"]
        await eng.stop()
    run(go())


def test_llm_budget_and_errors(tmp_path):
    store = Store(str(tmp_path / "l.db"))
    calls = {"n": 0}

    def h(kw):
        calls["n"] += 1
        return text_response('{"a": 1}')
    llm = LLM(store, True, 0.10, lambda: 0.0, client=FakeClient(h))
    res = run(llm.create(purpose="decision", model="claude-opus-5-5", system="s", messages=[{"role": "user", "content": "x"}],
                         max_tokens=100, output_schema={"type": "object"}))
    assert res.json() == {"a": 1}
    assert res.cost_usd == pytest.approx((1000 * 4 + 500 * 20) / 1e6)
    # háttérmunka a keret 75%-ánál megáll
    store.add_usage("x", "m", 0, 0, 0, 0, 0, 0.065)  # összesen 0,079 > 0,075 (a keret 75%-a)
    assert not llm.available("triage")[0]
    assert llm.available("decision")[0]
    store.add_usage("x", "m", 0, 0, 0, 0, 0, 0.03)
    with pytest.raises(LLMUnavailable):
        run(llm.create(purpose="decision", model="m", system="s", messages=[], max_tokens=10))

    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    rl = anthropic.RateLimitError("rl", response=httpx.Response(429, headers={"retry-after": "30"}, request=req), body=None)
    llm2 = LLM(Store(str(tmp_path / "l2.db")), True, 10, lambda: 0.0, client=FakeClient(lambda kw: rl))
    with pytest.raises(LLMUnavailable):
        run(llm2.create(purpose="chat", model="m", system="s", messages=[], max_tokens=10))
    assert not llm2.available("chat")[0]  # pihenő a retry-after ideig


def test_llm_pause_turn_continues(tmp_path):
    seq = [text_response("", stop="pause_turn"), text_response("vége")]
    llm = LLM(Store(str(tmp_path / "p.db")), True, 10, lambda: 0.0, client=FakeClient(lambda kw: seq.pop(0)))
    res = run(llm.create(purpose="search", model="claude-opus-5-5", system="s",
                         messages=[{"role": "user", "content": "x"}], max_tokens=10))
    assert res.text == "vége"


def test_fallbacks_only_on_supported_models(tmp_path):
    client = FakeClient(lambda kw: text_response("ok"))
    llm = LLM(Store(str(tmp_path / "f.db")), True, 10, lambda: 0.0, client=client)
    run(llm.create(purpose="chat", model="claude-opus-5-5", system="s", messages=[{"role": "user", "content": "x"}], max_tokens=10))
    run(llm.create(purpose="chat", model="claude-haiku-5-5", system="s", messages=[{"role": "user", "content": "x"}], max_tokens=10))
    assert client.messages.calls[0].get("fallbacks") == "default"
    assert "fallbacks" not in client.messages.calls[1]


def test_cost_estimate_includes_search():
    u = SimpleNamespace(input_tokens=0, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0,
                        server_tool_use=SimpleNamespace(web_search_requests=3))
    assert estimate_cost("claude-opus-5-5", u)[0] == pytest.approx(0.03)


def test_news_triage_ai_ignores_unknown_ids(settings):
    async def go():
        def h(kw):
            text = kw["messages"][0]["content"]
            ids = [int(x.split(",")[0]) for x in text.split('{"id": ')[1:]]
            items = [{"id": i, "assets": ["BTC", "FAKE"], "sentiment": -0.9, "impact": 0.9, "urgency": "breaking",
                      "rationale": "r"} for i in ids] + [{"id": 99999, "assets": [], "sentiment": 1, "impact": 1,
                                                          "urgency": "normal", "rationale": "kamu"}]
            return text_response(json.dumps({"items": items}))
        eng, _, _ = await make(settings, h)
        eng.store.add_news("u1", "Bloomberg", "Bitcoin plunges after exchange hack", "https://x", "", time.time(), 1.0)
        eng.store.add_news("u2", "BBC", "Weather is nice", None, "", time.time(), 0.0)
        urgent = await eng.news.triage()
        assert len(urgent) == 1 and urgent[0]["assets"] == ["BTC/USDT", "FAKE"]  # a bázis a kriptopárra képződik
        d = eng.news.digest()
        assert d and d[0]["impact"] == 0.9
        await eng.stop()
    run(go())


def test_sentinel_ignores_closed_market(settings):
    async def go():
        eng, _, market = await make(settings, None)
        rows = synth_candles(150, 60, market.base["BTC/USDT"], drift=0, vol=0.0005, seed=11)
        market.one_minute["BTC/USDT"] = rows
        eng._fetched_at.pop(("BTC/USDT", "1m"), None)
        market.override_price["BTC/USDT"] = rows[-1][4] * 0.94
        await eng._sentinel_step()
        assert eng.sentinel_state["BTC/USDT"]["alert"] is not None  # nyitott piacon riaszt
        eng._last_alert.clear()
        eng.prices["BTC/USDT"]["ts"] = time.time() - 3600
        orig = market.tickers

        async def stale(symbols):  # a zárt piac árfolyamának időbélyege régi marad
            out = await orig(symbols)
            for v in out.values():
                v["ts"] = time.time() - 3600
            return out
        market.tickers = stale
        await eng._sentinel_step()
        assert eng.sentinel_state["BTC/USDT"].get("closed") is True and eng.sentinel_state["BTC/USDT"]["alert"] is None
        await eng.stop()
    run(go())


def test_correlated_twin_is_not_opened(settings):
    async def go():
        eng, _, market = await make(settings)
        a = synth_candles(200, 86400, 100, drift=0.001, vol=0.02, seed=3)
        twin = [[r[0]] + [x * 2 for x in r[1:5]] + [r[5]] for r in a]
        tf = eng.s.decision_tf
        eng.candles[("BTC/USDT", tf)], eng.candles[("ETH/USDT", tf)] = a, twin
        held = [{"symbol": "BTC/USDT", "side": "long"}]
        assert "BTC/USDT" in eng._correlated_with("ETH/USDT", "long", held)
        assert eng._correlated_with("ETH/USDT", "short", held) is None      # ellenirány: fedezet, nem duplázás
        eng.candles[("ETH/USDT", tf)] = synth_candles(200, 86400, 100, drift=0.001, vol=0.02, seed=9)
        assert eng._correlated_with("ETH/USDT", "long", held) is None
        await eng.stop()
    run(go())
