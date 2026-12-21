import asyncio
import json
import time

import httpx

from ai_pool import build_pool
from sniper import Cfg, Sniper, buy_fill, exit_signal, screen_evm, screen_pair, sell_fill
from store import Store

TOKEN = "0xabc0000000000000000000000000000000000001"
PAIR = "0xpair000000000000000000000000000000000001"


def pair(price=0.001, liq=50000.0, m5=3.0, h1=40.0, age_min=60, buys=100, sells=40, dex="uniswap"):
    return {"chainId": "base", "dexId": dex, "url": "https://dexscreener.com/base/x", "pairAddress": PAIR,
            "baseToken": {"address": TOKEN, "symbol": "TEST", "name": "Test"}, "quoteToken": {"symbol": "WETH"},
            "priceUsd": str(price), "liquidity": {"usd": liq}, "fdv": 500000.0,
            "pairCreatedAt": (time.time() - age_min * 60) * 1000, "txns": {"h1": {"buys": buys, "sells": sells}},
            "volume": {"h1": 30000.0}, "priceChange": {"m5": m5, "h1": h1}}


def goplus(**over):
    d = {"is_open_source": "1", "buy_tax": "0", "sell_tax": "0", "holder_count": "500", "owner_address": "",
         "holders": [{"address": f"0x{i:040x}", "percent": "0.02", "is_locked": 0, "is_contract": 0} for i in range(1, 11)],
         "creator_percent": "0.01", "dex": [{"pair": PAIR}],
         "lp_holders": [{"address": "0x000000000000000000000000000000000000dead", "percent": "1.0", "is_locked": 0}]}
    d.update(over)
    return d


def test_pair_screen_and_security_rules():
    now = time.time()
    c = Cfg()
    assert screen_pair(pair(), now, c)[0]
    assert not screen_pair(pair(dex="pumpfun"), now, c)[0]
    assert "likviditás" in screen_pair(pair(liq=5000), now, c)[1]
    assert "friss" in screen_pair(pair(age_min=3), now, c)[1]
    assert "honeypot" in screen_pair(pair(sells=2), now, c)[1]
    assert "csúcsot" in screen_pair(pair(m5=60), now, c)[1]
    assert screen_evm(goplus(), {PAIR}, c)[1]
    assert screen_evm(goplus(is_honeypot="1"), {PAIR}, c)[:2] == ("contract", False)
    assert screen_evm(goplus(sell_tax="0.2"), {PAIR}, c)[:2] == ("contract", False)
    whale = goplus(holders=[{"address": "0x1", "percent": "0.4", "is_locked": 0, "is_contract": 0}])
    assert screen_evm(whale, {PAIR}, c)[:2] == ("holders", False)
    rug = goplus(lp_holders=[{"address": "0xdev", "percent": "1.0", "is_locked": 0}])
    assert screen_evm(rug, {PAIR}, c)[:2] == ("devlp", False)
    assert screen_evm(None, {PAIR}, c)[1] is False  # nem ellenőrizhető = nem vesszük


def test_fills_include_price_impact_and_costs():
    c = Cfg()
    qty, eff = buy_fill(1.0, 20000, 100, "base", c)
    assert eff > 1.0 * (1 + 100 / 10000) and qty < 100
    assert sell_fill(1.0, 20000, qty, "base", c) < 100 * 0.96  # oda-vissza költség
    assert sell_fill(1.0, 0, qty, "base", c) == 0.0  # kihúzott likviditás: nincs mit eladni


def test_exit_rules():
    c = Cfg()
    pos = {"entry_price": 1.0, "peak_price": 1.0, "entry_liq": 50000, "tp1_done": 0, "opened_at": time.time()}
    assert exit_signal(pos, 0.65, 50000, time.time(), c)[0] == 1.0  # stop
    assert exit_signal(pos, 2.1, 50000, time.time(), c)[0] == 0.5  # célár: fele
    assert "RUG" in exit_signal(pos, 1.0, 10000, time.time(), c)[1]
    trail = {**pos, "peak_price": 3.0, "tp1_done": 1}
    assert "követő" in exit_signal(trail, 2.0, 50000, time.time(), c)[1]
    assert exit_signal(pos, 1.2, 50000, time.time(), c) is None


def test_full_cycle_buy_partial_trail_with_mocked_apis():
    state = {"price": 0.001, "liq": 50000.0}

    def handler(req):
        u = str(req.url)
        if "token-profiles" in u:
            return httpx.Response(200, json=[{"chainId": "base", "tokenAddress": TOKEN}])
        if "token-boosts" in u:
            return httpx.Response(200, json=[])
        if "/tokens/v1/base/" in u:
            return httpx.Response(200, json=[pair()])
        if "gopluslabs" in u:
            return httpx.Response(200, json={"code": 1, "result": {TOKEN: goplus()}})
        if "/latest/dex/pairs/base/" in u:
            return httpx.Response(200, json={"pairs": [{**pair(price=state["price"], liq=state["liq"])}]})
        return httpx.Response(404)

    store = Store(":memory:")
    sn = Sniper(store, Cfg(), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    asyncio.run(sn.step())
    opens = sn.open_snipes()
    assert len(opens) == 1 and opens[0]["symbol"] == "TEST"
    assert sn.cash < 1000 - 49  # $50 + gáz levonva
    st = sn.state()
    assert st["counts"]["sniped"] == 1 and st["funnel"]["devlp"]["passed"] >= 1
    entry = opens[0]["entry_price"]
    state["price"] = entry * 2.2  # 2,2× → a fele eladva
    asyncio.run(sn.manage())
    assert sn.open_snipes()[0]["tp1_done"] == 1
    state["price"] = entry * 3.0
    asyncio.run(sn.manage())
    state["price"] = entry * 2.0  # a 3× csúcs után -33% → követő stop
    asyncio.run(sn.manage())
    assert not sn.open_snipes()
    closed = store._all("SELECT * FROM snipes WHERE status='closed'")
    assert closed[0]["pnl"] > 0 and "követő" in closed[0]["reason"]
    # ugyanazt a tokent 24 órán belül nem vesszük újra
    asyncio.run(sn.scan())
    assert not sn.open_snipes()


def test_rug_pull_closes_near_zero():
    state = {"liq": 50000.0}

    def handler(req):
        u = str(req.url)
        if "token-profiles" in u:
            return httpx.Response(200, json=[{"chainId": "base", "tokenAddress": TOKEN}])
        if "token-boosts" in u:
            return httpx.Response(200, json=[])
        if "/tokens/v1/base/" in u:
            return httpx.Response(200, json=[pair()])
        if "gopluslabs" in u:
            return httpx.Response(200, json={"code": 1, "result": {TOKEN: goplus()}})
        if "/latest/dex/pairs/base/" in u:
            return httpx.Response(200, json={"pairs": [pair(price=0.0002, liq=state["liq"])]})
        return httpx.Response(404)

    sn = Sniper(Store(":memory:"), Cfg(), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    asyncio.run(sn.step())
    state["liq"] = 300.0
    asyncio.run(sn.manage())
    c = sn.store._all("SELECT * FROM snipes WHERE status='closed'")[0]
    assert "RUG" in c["reason"] and c["pnl"] < -40  # a maradék likviditáson zárul (~80% veszteség)


def test_kill_switch_stops_after_half_lost():
    sn = Sniper(Store(":memory:"), Cfg(), client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[]))))
    sn.store.set("sniper_cash", 400.0)
    asyncio.run(sn.step())
    assert not sn.enabled and "leállás" in sn.store.get("sniper_stopped")
    sn.set_enabled(True, "teszt")
    assert sn.enabled


def _answer(text):
    return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 1, "completion_tokens": 1}})


def test_pool_switches_provider_on_rate_limit_and_picks_model():
    calls = []

    def handler(req):
        u = str(req.url)
        calls.append(u)
        if "groq" in u and u.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "llama-9-70b-new"}]})
        if "groq" in u:
            body = json.loads(req.content)
            if body["model"] != "llama-9-70b-new":
                return httpx.Response(404, json={"error": {"message": "model not found"}})
            return _answer("groq válasz")
        if "mistral" in u:
            return httpx.Response(429, json={"error": {"message": "rate limit"}}, headers={"retry-after": "30"})
        return _answer("pollinations válasz")

    env = {"MISTRAL_API_KEY": "k1", "GROQ_API_KEY": "k2"}
    pool = build_pool(env, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert pool.names == ["groq", "mistral", "pollinations"]

    async def go():
        a = await pool.messages.create(messages=[{"role": "user", "content": "szia"}], max_tokens=100)
        return a
    r = asyncio.run(go())
    assert r.content[0].text == "groq válasz" and pool.messages.last_used == "groq"
    # a groq kiesik → a mistral keretre fut → a pollinations válaszol, a mistral pihen
    pool.messages.members[0].cool_until = time.time() + 600
    r2 = asyncio.run(go())
    assert r2.content[0].text == "pollinations válasz"
    assert pool.messages.members[1].ready_in() > 20


def test_pool_without_keys_is_pollinations_only():
    pool = build_pool({}, client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: _answer("ok"))))
    assert pool.names == ["pollinations"] and pool.provider == "freepool"


def test_reset_wipes_history_and_restores_wallet():
    store = Store(":memory:")
    sn = Sniper(store, Cfg(), client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[]))))
    store.set("sniper_cash", 400.0)
    store.set("sniper_stopped", "leállt")
    out = asyncio.run(sn.reset("teszt"))
    assert out["cash"] == 1000.0
    assert sn.cash == 1000.0 and sn.enabled and sn.stats()["closed"] == 0
    assert screen_pair(pair(liq=20000), time.time(), Cfg())[0] is False    # új alsó határ: 30k
    assert "friss" in screen_pair(pair(age_min=20), time.time(), Cfg())[1]  # új minimum kor: 30 perc


def test_manual_mode_makes_pick_instead_of_buying():
    from sniper import Sniper as S
    sn = S(Store(":memory:"), Cfg(), client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[]))),
           auto_fn=lambda: False)
    p = pair(liq=60000)
    p["chainId"] = "base"
    sn._add_pick("base:" + TOKEN, p, "teszt")
    assert sn.live_picks()[0]["symbol"] == "TEST" and "pair" not in sn.live_picks()[0]
    assert sn.state()["auto"] is False and sn.state()["picks"]
    assert sn.stats()["open"] == 0          # kézi módban nem vett magától
    sn.picks["base:" + TOKEN]["ts"] -= 3600  # lejárt ajánlat eltűnik
    assert sn.live_picks() == []


def test_radar_assess_people_and_disasters():
    from news import radar_assess
    assert radar_assess("Radar – Elon Musk", "Elon Musk's xAI launches new coin on Solana", [])[0] is True
    assert radar_assess("Radar – Elon Musk", "Tesla Teases a Swiss Rollout With a Snowy Driving Preview", [])[0] is None
    assert radar_assess("Radar – Fed és jegybankok", "Powell Homes Rewards Realtors, Staff With 13 Cars", [])[0] is None
    assert radar_assess("Radar – Fed és jegybankok", "Fed's Powell signals emergency rate cut", [])[0] is True
    ok, imp, _ = radar_assess("Radar – földrengések (USGS)", "M 7.6 - 30 km E of Tokyo, Japan", [])
    assert ok and imp >= 0.8
    assert radar_assess("Radar – katasztrófák (GDACS)", "Green earthquake (Magnitude 5.8M, Depth:10km) in Fiji", [])[0] is False
    assert radar_assess("Radar – katasztrófák (GDACS)", "Red tropical cyclone alert for Philippines", [])[0] is True
