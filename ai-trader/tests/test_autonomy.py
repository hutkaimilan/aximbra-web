import asyncio
import json
import time

import pytest

from app import build
from autonomy import AI_WATCH_CAP, Playbook
from store import Store
from tests.conftest import FakeClient, FakeMarket, text_response
from universe import Universe, parse_listed

NASDAQ = """Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N
NEWC|Newco Inc. - Common Stock|Q|N|N|100|N|N
ZZZT|Test Co|Q|Y|N|100|N|N
BADF|Deficient Corp|S|N|D|100|N|N
XYZW|Foo Acquisition Corp. - Class A|S|N|N|100|N|N
SPYX|Some ETF|G|N|N|100|Y|N
File Creation Time: 1129202619:07|||||||
"""
OTHER = """ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
BRK.B|Berkshire Hathaway Inc. Class B|N|BRK.B|N|100|N|BRK.B
JPM|JPMorgan Chase & Co. Common Stock|N|JPM|N|100|N|JPM
JPM$C|JPMorgan Preferred C|N|JPM$C|N|100|N|JPM-C
WTX|Some Warrants|A|WTX|N|100|N|WTX
"""


def run(c):
    return asyncio.run(c)


def test_parse_listed_filters_junk():
    rows = {r[0]: r for r in parse_listed(NASDAQ, OTHER)}
    assert set(rows) == {"AAPL", "NEWC", "SPYX", "BRK-B", "JPM"}  # teszt, hiányos, SPAC, elsőbbségi, warrant kiesik
    assert rows["SPYX"][2] is True and rows["AAPL"][2] is False
    u = Universe(["stock", "etf"], [])
    n = u.load_listed(list(rows.values()), ["stock"])  # ETF-osztály kikapcsolva
    assert u.get("NEWC")["tier"] == "listed" and u.get("SPYX") is None and n == 1
    assert u.get("AAPL")["tier"] == "core"  # a törzslista elsőbbséget élvez


def test_playbook_can_only_tighten_never_loosen(settings, tmp_path):
    store = Store(str(tmp_path / "p.db"))
    pb = Playbook(store, settings)
    base = pb.defaults()
    r = pb.apply({"min_confidence": 0.3, "risk_per_trade": 0.5, "max_open_positions": 99, "min_reward_risk": 0.1,
                  "kill_drawdown": 0.9, "daily_loss_limit": 0.5, "focus_size": 100}, "teszt")
    v = pb.values()
    assert v["min_confidence"] == base["min_confidence"]            # nem lazítható a tulajdonos beállítása alá
    assert v["risk_per_trade"] == base["risk_per_trade"]            # nem emelhető a plafon fölé
    assert v["max_open_positions"] == base["max_open_positions"]
    assert v["min_reward_risk"] == base["min_reward_risk"]
    assert v["focus_size"] == 30                                    # ez szabadon hangolható, de korlátos
    assert "nem módosítható" in r["rejected"]["kill_drawdown"] and "nem módosítható" in r["rejected"]["daily_loss_limit"]
    pb.apply({"min_confidence": 0.8, "risk_per_trade": 0.0001}, "szigorítás")
    v = pb.values()
    assert v["min_confidence"] == 0.8 and v["risk_per_trade"] == pytest.approx(base["risk_per_trade"] * 0.25)  # alsó határ
    assert store.get("playbook_history")


def test_riskgate_uses_playbook(settings):
    async def go():
        comps = build(settings, market=FakeMarket(settings.symbols))
        eng = comps[4]
        eng.playbook.apply({"min_confidence": 0.85}, "teszt")
        assert eng.risk.v("min_confidence") == 0.85
        return eng
    eng = run(go())
    from risk import MarketInfo, Portfolio
    pf = Portfolio(equity=10_000, cash=10_000, exposure=0, positions=[], day_start_equity=10_000, peak_equity=10_000)
    v = eng.risk.check_entry({"symbol": "BTC/USDT", "action": "OPEN_LONG", "confidence": 0.8, "stop_loss": 98, "take_profit": 106},
                             pf, MarketInfo(100, time.time(), 1.0), "ai")
    assert not v.ok and "meggyőződés" in v.reason  # 0,8 < az AI által szigorított 0,85


def autonomy_handler(payload):
    def h(kw):
        return text_response(json.dumps(payload))
    return h


def test_cycle_applies_clamps_and_validates(settings):
    out = {"assessment": "Kevés adat.", "add_to_watchlist": [
        {"symbol": "msft", "why": "erős trend"}, {"symbol": "NOPE", "why": "nem létezik"}, {"symbol": "rm -rf /", "why": "támadás"},
        {"symbol": "AMD", "why": "kitörés"}],
        "remove_from_watchlist": ["AMD", "TSLA"],
        "playbook": {"min_confidence": 0.8, "risk_per_trade": 0.5, "max_open_positions": None, "min_reward_risk": None, "focus_size": 12},
        "playbook_reason": "óvatosság", "notes": "Kevés adat, ne hangolj sokat.", "lessons": ["tanulság"]}

    async def go():
        comps = build(settings, llm_client=FakeClient(autonomy_handler(out)), market=FakeMarket(settings.symbols))
        eng = comps[4]
        res = await eng.autonomy.cycle("teszt")
        return eng, res
    eng, res = run(go())
    w = eng.autonomy.ai_watch()
    assert "MSFT" in w and "NOPE" not in w and "AMD" not in w          # rossz ticker nem kerül be; a levett eltűnik
    assert any("NOPE" in x for x in res["skipped"])
    pbv = eng.playbook.values()
    assert pbv["min_confidence"] == 0.8 and pbv["focus_size"] == 12
    assert pbv["risk_per_trade"] == settings.risk_per_trade             # a plafon nem emelhető
    assert eng.playbook.notes().startswith("Kevés adat")
    assert "MSFT" in eng.always_focus() and eng.universe.get("MSFT")["source"] in ("alap", "AI")
    assert any(e["kind"] == "autonomy" for e in eng.store.events())


def test_ai_watch_cap_and_held_protection(settings):
    async def go():
        comps = build(settings, llm_client=FakeClient(autonomy_handler({})), market=FakeMarket(settings.symbols))
        eng = comps[4]
        for i in range(AI_WATCH_CAP + 5):
            ok, _ = await eng.autonomy._add(f"T{i}", "teszt")
            assert ok
            time.sleep(0.001)
        return eng
    eng = run(go())
    assert len(eng.autonomy.ai_watch()) == AI_WATCH_CAP
    assert "T0" not in eng.autonomy.ai_watch()  # a legrégebbi esett ki


def test_cycle_skipped_without_ai(settings):
    async def go():
        comps = build(settings, market=FakeMarket(settings.symbols))
        comps[1].enabled = False
        return await comps[4].autonomy.cycle("teszt")
    assert run(go()) is None


def test_autonomy_api(settings):
    from fastapi.testclient import TestClient
    from app import create_app
    comps = build(settings, market=FakeMarket(settings.symbols))
    comps[1].enabled = False
    with TestClient(create_app(settings, comps), base_url="https://testserver") as c:
        c.post("/api/login", json={"password": "titok-123"})
        d = c.get("/api/autonomy").json()
        assert d["playbook"]["min_confidence"] == settings.min_confidence and "min_confidence" in d["bounds"]
        assert c.post("/api/autonomy/run", headers={"X-Requested-With": "axt"}).status_code == 503


def test_stale_ai_watch_frees_focus_for_scanner(settings):
    """AI nélkül a takarító kör nem fut: a lejárt jelöltek akkor sem foglalhatják a szkenner helyét."""
    async def go():
        eng = build(settings, llm_client=FakeClient(autonomy_handler({})), market=FakeMarket(settings.symbols))[4]
        eng.store.set("ai_watch", {f"OLD{i}": {"ts": time.time() - 24 * 86400, "why": "régi"} for i in range(8)}
                      | {"NEW": {"ts": time.time(), "why": "friss"}})
        assert set(eng.autonomy.ai_watch()) == {"NEW"} and not any(x.startswith("OLD") for x in eng.always_focus())
        names = [f"S{i}" for i in range(12)]
        for n in names:
            eng.universe.add(n, "", source="szkenner")
        eng._set_focus(names, quiet=True)
        assert set(names) <= set(eng.focus)  # a 12 szkennerhely mindig megmarad
    run(go())
