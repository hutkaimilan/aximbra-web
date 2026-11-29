from fastapi.testclient import TestClient

from app import build, create_app
from tests.conftest import FakeMarket


def client_for(settings):
    comps = build(settings, market=FakeMarket(settings.symbols))
    comps[1].enabled = False
    return TestClient(create_app(settings, comps), base_url="https://testserver")


H = {"X-Requested-With": "axt"}


def test_login_required_and_csrf(settings):
    with client_for(settings) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/api/state").status_code == 401
        assert c.post("/api/login", json={"password": "rossz"}).status_code == 401
        assert c.post("/api/login", json={"password": "titok-123"}).status_code == 200
        assert c.get("/api/state").status_code == 200
        assert c.post("/api/pause").status_code == 403  # hiányzó fejléc
        assert c.post("/api/pause", headers=H).json() == {"paused": True}
        assert c.post("/api/mode", json={"mode": "yolo"}, headers=H).status_code == 422


def test_login_rate_limit(settings):
    with client_for(settings) as c:
        codes = [c.post("/api/login", json={"password": "x"}).status_code for _ in range(10)]
        assert codes[-1] == 429


def test_manual_order_via_api(settings):
    comps = build(settings, market=FakeMarket(settings.symbols))
    comps[1].enabled = False
    engine = comps[4]
    with TestClient(create_app(settings, comps), base_url="https://testserver") as c:
        c.post("/api/login", json={"password": "titok-123"})
        assert c.get("/api/state").json()["trading_mode"] == "paper"
        bad = c.post("/api/order", json={"symbol": "NOPE", "side": "long", "amount_usd": 100}, headers=H)
        assert bad.status_code == 400
        res = c.post("/api/order", json={"symbol": "BTC/USDT", "side": "long", "amount_usd": 100}, headers=H).json()
        assert res["status"] == "executed", res  # a friss árat a megbízás előtt lekéri
        c.portal.call(engine._market_step)
        st = c.get("/api/state").json()
        assert len(st["positions"]) == 1
        pid = engine.store.open_positions()[0]["id"]
        assert c.post(f"/api/positions/{pid}/close", json={"fraction": 1}, headers=H).json()["status"] == "executed"
        assert c.get("/api/candles", params={"symbol": "BTC/USDT"}).status_code == 200


def test_config_error_page(env):
    env.setenv("RISK_PER_TRADE", "9")
    with TestClient(create_app()) as c:
        assert c.get("/health").status_code == 500
        assert "hibás beállítás" in c.get("/").text


def test_no_password_by_default(env):
    env.delenv("APP_AUTH")
    from config import load_settings
    s = load_settings()
    with client_for(s) as c:
        assert c.get("/api/state").status_code == 200
        assert c.post("/api/pause").status_code == 403  # a CSRF-védelem marad
        assert c.post("/api/pause", headers=H).status_code == 200


def test_watchlist_search_and_scan(settings):
    comps = build(settings, market=FakeMarket(settings.symbols))
    comps[1].enabled = False
    engine = comps[4]
    with TestClient(create_app(settings, comps), base_url="https://testserver") as c:
        c.post("/api/login", json={"password": "titok-123"})
        assert c.post("/api/watchlist", json={"symbol": "NOPE"}, headers=H).status_code == 400
        assert c.post("/api/watchlist", json={"symbol": "tsla"}, headers=H).json()["symbol"] == "TSLA"
        assert "TSLA" in c.get("/api/state").json()["focus"]
        assert c.get("/api/search", params={"q": "tesla"}).json()[0]["symbol"] == "TSLA"
        r = c.post("/api/scan/run", headers=H).json()
        assert "TSLA" in r["focus"] and len(r["focus"]) > 3
        sc = c.get("/api/scan").json()["scan"]
        assert sc["scanned"] > 100 and sc["top"]
        assert "ANT" in sc["discovered"]  # a napi mozgók közül felfedezett új cég
        c.post("/api/watchlist/remove", json={"symbol": "TSLA"}, headers=H)
        assert "TSLA" not in engine.watch_extra()
