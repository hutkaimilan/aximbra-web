"""AI Trader — webes alkalmazás (FastAPI) és a 0–24 órás motor indítása.

Indítás: uvicorn app:app --host 0.0.0.0 --port 8080
Belépés: alapból nincs jelszó. APP_AUTH=on esetén APP_PASSWORD (vagy a naplóba írt generált jelszó) kell.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from broker import AlpacaBroker, BrokerRouter, CcxtBroker, PaperBroker
from chat import Chat, e_state
from config import ConfigError, Settings, load_settings
from engine import Engine
from llm import LLM
from market import Market, MarketRouter, YahooMarket, make_exchange
from universe import normalize
from notify import Notifier
from store import Store

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # a hírletöltés minden kérése ne töltse a naplót
log = logging.getLogger("app")
HERE = os.path.dirname(os.path.abspath(__file__))
COOKIE = "axt_session"
SESSION_DAYS = 30


def build(s: Settings, store: Store | None = None, llm_client=None, market: Market | None = None, broker=None):
    store = store or Store(s.db_path)
    tz = ZoneInfo(s.tz)

    def day_start() -> float:
        return dt.datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    if llm_client is None:
        has_claude = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
        use_gemini = s.ai_provider == "gemini" or (s.ai_provider == "auto" and not has_claude and s.gemini_key)
        if use_gemini and s.gemini_key:
            from gemini import GeminiClient
            llm_client = GeminiClient(s.gemini_key, s.gemini_models or None, min_interval=s.gemini_min_interval)
    llm = LLM(store, s.ai_enabled, s.ai_daily_budget_usd, day_start, fallbacks=s.claude_fallbacks, client=llm_client)
    if market is None:
        crypto = None
        if "crypto" in s.asset_classes:
            same = s.is_live and s.exchange_sandbox and s.data_exchange == s.exchange
            crypto = Market(s.data_exchange, make_exchange(s.data_exchange, sandbox=same))
        market = MarketRouter(crypto, YahooMarket())
    if broker is None:
        if s.is_live:
            brokers = []
            if s.exchange_api_key:
                ex = make_exchange(s.exchange, api_key=s.exchange_api_key, secret=s.exchange_api_secret,
                                   password=s.exchange_password, sandbox=s.exchange_sandbox)
                brokers.append(CcxtBroker(ex, s.quote, s.fee_rate))
            if s.alpaca_key:
                brokers.append(AlpacaBroker(s.alpaca_key, s.alpaca_secret, s.alpaca_paper))
            broker = BrokerRouter(brokers)
        else:
            broker = PaperBroker(store, s.paper_start_equity, s.fee_rate, s.slippage)
    notifier = Notifier(s.telegram_token, s.telegram_chat_id, s.ntfy_topic)
    engine = Engine(s, store, market, broker, llm, notifier)
    if s.sniper:
        from sniper import Cfg, Sniper
        engine.sniper = Sniper(store, Cfg(start_usd=s.sniper_start_usd, size_usd=s.sniper_size_usd,
                                          max_open=s.sniper_max_open, chains=s.sniper_chains), engine.notify,
                               auto_fn=lambda: engine.mode == "auto")
    from lab import Lab

    async def _main_eq() -> float:
        return (await engine.portfolio()).equity

    def _news_fn() -> tuple[dict, bool]:
        # pánik: legalább 2 friss (2 órás), mindent érintő, erősen negatív, nagy hatású hír
        hot = [x for x in store.recent_news(time.time() - 2 * 3600, 300, triaged_only=True)
               if "ALL" in (x.get("assets") or []) and (x.get("impact") or 0) >= 0.8 and (x.get("sentiment") or 0) <= -0.5]
        return engine.news.mentions(24), len(hot) >= 2

    engine.lab = Lab(store, engine.market, engine.notify, main_equity=_main_eq,
                     meme_equity=(lambda: engine.sniper.stats()["equity"]) if engine.sniper else None, news_fn=_news_fn)
    chat_llm = None
    if s.chat_ai:
        # ingyenes AI-készlet: a beállított kulcsos szolgáltatók (Groq, Cerebras, Mistral, OpenRouter, GitHub) és a
        # kulcs nélküli Pollinations, átváltással. A chat és (tartalékként) az AI-szűrő is ezt használja.
        from ai_pool import build_pool
        chat_llm = LLM(store, True, s.ai_daily_budget_usd, day_start, fallbacks=False,
                       client=build_pool(pollinations_key=s.chat_ai_key, gemini_key=s.gemini_key))
        if engine.brain.llm is not chat_llm:
            engine.brain.fallback = chat_llm
    chat = Chat(engine, llm, s.model_chat, s.effort_chat, engine.researcher.tool(3),
                chat_llm=chat_llm, chat_model=s.chat_ai_model)
    return store, llm, market, broker, engine, chat


# ----------------------------------------------------------------------------------- hitelesítés
class Auth:
    def __init__(self, store: Store, password: str):
        self.secret = store.get("session_secret")
        if not self.secret:
            self.secret = secrets.token_hex(32)
            store.set("session_secret", self.secret)
        if password:
            self.password = password
            self.generated = False
        else:
            self.password = store.get("generated_password")
            if not self.password:
                self.password = secrets.token_urlsafe(12)
                store.set("generated_password", self.password)
            self.generated = True
        self._attempts: dict[str, deque] = defaultdict(deque)

    def check_password(self, given: str) -> bool:
        return hmac.compare_digest(hashlib.sha256(given.encode()).digest(), hashlib.sha256(self.password.encode()).digest())

    def token(self) -> str:
        issued = str(int(time.time()))
        sig = hmac.new(self.secret.encode(), issued.encode(), hashlib.sha256).hexdigest()
        return f"{issued}.{sig}"

    def valid(self, token: str | None) -> bool:
        if not token or "." not in token:
            return False
        issued, sig = token.split(".", 1)
        good = hmac.new(self.secret.encode(), issued.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, good):
            return False
        try:
            return time.time() - int(issued) < SESSION_DAYS * 86400
        except ValueError:
            return False

    def rate_ok(self, ip: str) -> bool:
        q = self._attempts[ip]
        now = time.time()
        while q and now - q[0] > 600:
            q.popleft()
        if len(q) >= 8:
            return False
        q.append(now)
        return True


def client_ip(req: Request) -> str:
    fwd = req.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd else (req.client.host if req.client else "?")


# ----------------------------------------------------------------------------------- kérések
class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class ModeIn(BaseModel):
    mode: str = Field(pattern="^(auto|approve|manual)$")


class SymbolIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=30)


class OrderIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=30)
    side: str = Field(pattern="^(long|short)$")
    amount_usd: float = Field(gt=0, le=10_000_000)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)


class CloseIn(BaseModel):
    fraction: float = Field(default=1.0, gt=0, le=1)


class PickIn(BaseModel):
    key: str = Field(min_length=3, max_length=120)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class RelayReply(BaseModel):
    id: int
    text: str = Field(min_length=1, max_length=20000)


RELAY_ONLINE_S = 300  # ennyi ideje kérdezett utoljára a Claude Code munkamenet → "elérhető"


def create_app(settings: Settings | None = None, components=None) -> FastAPI:
    state: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            s = settings or load_settings()
        except ConfigError as e:
            log.error("HIBÁS BEÁLLÍTÁS: %s", e)
            state["config_error"] = str(e)
            yield
            return
        store, llm, market, broker, engine, chat = components or build(s)
        auth = Auth(store, s.app_password)
        state.update(s=s, store=store, llm=llm, market=market, broker=broker, engine=engine, chat=chat, auth=auth,
                     relay_event=asyncio.Event())
        if s.app_auth and auth.generated:
            log.warning("Belépési jelszó (APP_PASSWORD nincs beállítva): %s", auth.password)
        try:
            await engine.start()
        except Exception as e:  # pl. elutasított tőzsdei kulcs: a felület mutassa, ne omoljon össze
            log.exception("a motor nem indult")
            state["start_error"] = str(e)
            store.event("critical", "start", f"a motor nem indult: {e}")
        try:
            yield
        finally:
            await engine.stop()
            await market.close()
            await broker.aclose()

    app = FastAPI(title="AI Trader", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
    build_id = (os.environ.get("RAILWAY_DEPLOYMENT_ID") or os.environ.get("RAILWAY_GIT_COMMIT_SHA")
                or str(int(time.time())))

    @app.middleware("http")
    async def no_cache(request: Request, call_next):
        # A telefon ne mentse el az oldalt: minden megnyitás a legfrissebb felületet kapja (és friss adatot).
        resp = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/api/") or path in ("/sw.js", "/manifest.json") or path.endswith(".html"):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            resp.headers["Pragma"] = "no-cache"
        return resp

    @app.get("/api/ai/check")
    async def ai_check():
        """A chat AI-láncának élő ellenőrzése egy apró kéréssel (nem kerül a chat előzményei közé)."""
        out = []
        if "chat" not in state:
            raise HTTPException(503, "a bot még indul")
        for llm_i, model in state["chat"].chain:
            ok, why = llm_i.available("chat")
            row = {"provider": llm_i.provider, "available": ok, "why": why}
            pool = getattr(llm_i.client, "messages", None)
            if hasattr(pool, "status"):
                row["pool"] = pool.status()
            if ok:
                t0 = time.time()
                try:
                    res = await llm_i.create(purpose="chat", model=model, system="Válaszolj egy szóval.",
                                             messages=[{"role": "user", "content": "Mondd: rendben"}], max_tokens=64)
                    row.update(ok=True, answer=res.text[:80], seconds=round(time.time() - t0, 1),
                               served_by=getattr(pool, "last_used", "") or llm_i.provider)
                except Exception as e:
                    row.update(ok=False, error=str(e)[:200], seconds=round(time.time() - t0, 1))
            out.append(row)
            if row.get("ok"):
                break  # elég az első működő: a többit nem terheljük
        return {"chain": out}

    @app.get("/api/version")
    async def version():
        return {"version": build_id}

    def need(req: Request, mutating: bool = False):
        if "config_error" in state:
            raise HTTPException(503, f"hibás beállítás: {state['config_error']}")
        if state["s"].app_auth and not state["auth"].valid(req.cookies.get(COOKIE)):
            raise HTTPException(401, "belépés szükséges")
        if mutating and req.headers.get("x-requested-with") != "axt":
            raise HTTPException(403, "hiányzó kérésfejléc")  # CSRF elleni védelem
        return state["engine"]

    @app.get("/health")
    async def health():
        if "config_error" in state:
            return JSONResponse({"ok": False, "error": state["config_error"]}, status_code=500)
        eng: Engine = state["engine"]
        return {"ok": True, "engine": eng.health(), "start_error": state.get("start_error")}

    @app.get("/", response_class=HTMLResponse)
    async def index():
        if "config_error" in state:
            return HTMLResponse(f"<h1>AI Trader: hibás beállítás</h1><p>{_esc(state['config_error'])}</p>", status_code=500)
        return FileResponse(os.path.join(HERE, "static", "index.html"))

    @app.get("/classic", response_class=HTMLResponse)
    async def classic():
        return FileResponse(os.path.join(HERE, "static", "classic.html"))

    @app.get("/manifest.json")
    async def manifest():
        return FileResponse(os.path.join(HERE, "static", "manifest.json"), media_type="application/manifest+json")

    @app.get("/sw.js")
    async def sw():
        return FileResponse(os.path.join(HERE, "static", "sw.js"), media_type="application/javascript")

    @app.post("/api/login")
    async def login(body: LoginIn, req: Request):
        if "config_error" in state:
            raise HTTPException(503, state["config_error"])
        auth: Auth = state["auth"]
        if not auth.rate_ok(client_ip(req)):
            raise HTTPException(429, "túl sok próbálkozás, várj 10 percet")
        if not auth.check_password(body.password):
            raise HTTPException(401, "hibás jelszó")
        resp = JSONResponse({"ok": True})
        resp.set_cookie(COOKIE, auth.token(), max_age=SESSION_DAYS * 86400, httponly=True, secure=True, samesite="strict")
        return resp

    @app.post("/api/logout")
    async def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE)
        return resp

    @app.get("/api/state")
    async def api_state(req: Request):
        eng: Engine = need(req)
        base = await e_state(eng)
        markets = {}
        for sym in eng.symbols:
            a = eng.analysis.get(sym) or {}
            tf = a.get("tf") or {}
            fc = (a.get("forecast") or {}).get("targets", {})
            it = eng.universe.get(sym) or {}
            tick = eng.prices.get(sym) or {}
            markets[sym] = {"name": it.get("name"), "kind": it.get("kind"), "price": eng.price(sym),
                            "change_24h": tick.get("change_24h"),
                            "open": bool(tick.get("ts") and time.time() - tick["ts"] < 1800),
                            "why": ((eng.last_scan or {}).get("why") or {}).get(sym),
                            "trend": tf.get("trend"), "rsi": tf.get("rsi"), "atr_pct": tf.get("atr_pct"),
                            "forecast": {k: {"p": v.get("p"), "base": v.get("base_rate"), "q": v.get("quality"),
                                             "auc": v.get("oos_auc")} for k, v in fc.items()},
                            "sentinel": eng.sentinel_state.get(sym)}
        eq = eng.store.equity_series(time.time() - 30 * 86400)
        closed = eng.store.closed_positions(200)
        wins = [c for c in closed if (c["pnl"] or 0) > 0]
        start_eq = eng.store.get("paper_start_equity") if not eng.broker.is_live else None
        return {**base, "settings": eng.s.public_summary(), "markets": markets, "health": eng.health(),
                "focus": eng.focus, "pinned": eng.pinned, "watch_extra": eng.watch_extra(),
                "universe_size": len(eng.universe.items),
                "start_error": state.get("start_error"),
                "equity_curve": [[int(x["ts"]), round(x["equity"], 2)] for x in eq[-2000:]],
                "stats": {"closed_trades": len(closed), "win_rate": round(len(wins) / len(closed), 3) if closed else None,
                          "realized_pnl": round(sum(c["pnl"] or 0 for c in closed), 2), "start_equity": start_eq},
                "proposals": eng.store.proposals(None, 30), "feeds": eng.news.health_report(),
                "last_decision": _decision_view(eng.store.last_decision(), eng.store)}

    @app.get("/api/candles")
    async def candles(req: Request, symbol: str, tf: str | None = None):
        eng: Engine = need(req)
        tf = tf or eng.s.decision_tf
        rows = eng.candles.get((symbol, tf))
        if rows is None:
            raise HTTPException(404, "nincs adat ehhez a piachoz/idősíkhoz")
        positions = [p for p in eng.store.open_positions() if p["symbol"] == symbol]
        recent = [p for p in eng.store.closed_positions(50) if p["symbol"] == symbol]
        return {"symbol": symbol, "tf": tf, "candles": rows[-400:], "analysis": eng.analysis.get(symbol),
                "open": positions, "closed": recent[:20], "price": eng.prices.get(symbol)}

    @app.get("/api/decisions")
    async def decisions(req: Request, limit: int = 20):
        eng: Engine = need(req)
        return [_decision_view(d, eng.store) for d in eng.store.decisions(max(1, min(limit, 100)))]

    @app.get("/api/news")
    async def news(req: Request, hours: int = 24):
        eng: Engine = need(req)
        items = eng.store.recent_news(time.time() - max(1, min(hours, 168)) * 3600, 200)
        return {"news": items, "search": eng.store.digests("search", 5), "feeds": eng.news.health_report()}

    @app.get("/api/radar")
    async def radar(req: Request, hours: int = 24):
        eng: Engine = need(req)
        feeds = [f for f in eng.news.health_report() if f["source"].startswith(("Radar", "Trump"))]
        return {"items": eng.news.radar_recent(max(1, min(hours, 72)), 40), "feeds": feeds,
                "watching": len(feeds)}

    @app.get("/api/events")
    async def events(req: Request, after: int = 0):
        eng: Engine = need(req)
        return eng.store.events(after=max(0, after), limit=200)

    @app.get("/api/positions")
    async def positions(req: Request):
        eng: Engine = need(req)
        return {"open": eng.store.open_positions(), "closed": eng.store.closed_positions(100)}

    @app.post("/api/mode")
    async def mode(body: ModeIn, req: Request):
        eng: Engine = need(req, True)
        eng.set_mode(body.mode, "felület")
        return {"mode": eng.mode}

    @app.post("/api/pause")
    async def pause(req: Request):
        eng: Engine = need(req, True)
        eng.set_paused(True, "felület")
        return {"paused": True}

    @app.post("/api/resume")
    async def resume(req: Request):
        eng: Engine = need(req, True)
        eng.set_paused(False, "felület")
        return {"paused": False}

    @app.get("/api/sniper")
    async def sniper_state(req: Request):
        eng: Engine = need(req)
        if eng.sniper is None:
            return {"available": False}
        return {"available": True, **eng.sniper.state()}

    @app.post("/api/sniper/toggle")
    async def sniper_toggle(req: Request):
        eng: Engine = need(req, True)
        if eng.sniper is None:
            raise HTTPException(404, "a sniper ki van kapcsolva (SNIPER=off)")
        eng.sniper.set_enabled(not eng.sniper.enabled, "felület")
        return {"enabled": eng.sniper.enabled}

    @app.post("/api/sniper/close_all")
    async def sniper_close_all(req: Request):
        eng: Engine = need(req, True)
        if eng.sniper is None:
            raise HTTPException(404, "a sniper ki van kapcsolva (SNIPER=off)")
        return {"closed": eng.sniper.close_all("kézi zárás a felületről")}

    @app.post("/api/sniper/buy")
    async def sniper_buy(body: PickIn, req: Request):
        eng: Engine = need(req, True)
        if eng.sniper is None:
            raise HTTPException(404, "a sniper ki van kapcsolva (SNIPER=off)")
        try:
            return await eng.sniper.buy_pick(body.key)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/api/sniper/sell/{sid}")
    async def sniper_sell(sid: int, req: Request):
        eng: Engine = need(req, True)
        if eng.sniper is None or not eng.sniper.sell_one(sid, "kézi eladás a felületről"):
            raise HTTPException(404, "nincs ilyen nyitott snipe")
        return {"ok": True}

    @app.get("/api/lab")
    async def lab_state(req: Request):
        eng: Engine = need(req)
        if eng.lab is None:
            return {"started": False, "available": False}
        return {"available": True, **eng.lab.state()}

    @app.post("/api/lab/restart")
    async def lab_restart(req: Request):
        eng: Engine = need(req, True)
        if eng.lab is None:
            raise HTTPException(404, "a stratégia-verseny nem érhető el")
        return await eng.lab.begin("felület (újraindítás)")

    @app.post("/api/sniper/reset")
    async def sniper_reset(req: Request):
        eng: Engine = need(req, True)
        if eng.sniper is None:
            raise HTTPException(404, "a sniper ki van kapcsolva (SNIPER=off)")
        return await eng.sniper.reset("felület")

    @app.post("/api/kill/reset")
    async def kill_reset(req: Request):
        eng: Engine = need(req, True)
        eng.reset_kill_switch("felület")
        return {"halted": False}

    @app.post("/api/analyze")
    async def analyze_now(req: Request):
        eng: Engine = need(req, True)
        eng.trigger("manual", True, None, "a felületről kérve")
        return {"queued": True}

    @app.post("/api/search")
    async def search_now(req: Request):
        eng: Engine = need(req, True)
        res = await eng.researcher.run(hours=6, purpose="chat")
        if res is None:
            raise HTTPException(503, "a webes keresés most nem érhető el (AI kikapcsolva, keret vagy hiba)")
        return res

    @app.post("/api/proposals/{pid}/approve")
    async def approve(pid: int, req: Request):
        eng: Engine = need(req, True)
        return await eng.approve(pid, "felület")

    @app.post("/api/proposals/{pid}/reject")
    async def reject(pid: int, req: Request):
        eng: Engine = need(req, True)
        return {"ok": eng.reject(pid, "felület")}

    @app.get("/api/evaluation")
    async def evaluation(req: Request):
        eng: Engine = need(req)
        return eng.evaluation()

    @app.get("/api/scan")
    async def scan(req: Request):
        eng: Engine = need(req)
        return {"scan": eng.last_scan, "focus": eng.focus, "pinned": eng.pinned, "watch_extra": eng.watch_extra(),
                "universe": len(eng.universe.items)}

    @app.post("/api/scan/run")
    async def scan_run(req: Request, full: bool = False):
        eng: Engine = need(req, True)
        try:
            await eng._scan_step(force_full=full)
        except Exception as e:  # a hiba a felületen jelenjen meg, ne 500-ként
            raise HTTPException(503, f"a szkenner most nem futott le: {e}") from e
        return {"ok": True, "focus": eng.focus}

    @app.get("/api/autonomy")
    async def autonomy_view(req: Request):
        eng: Engine = need(req)
        a = eng.autonomy
        return {"playbook": eng.playbook.values(), "defaults": eng.playbook.defaults(),
                "bounds": {k: list(v) for k, v in eng.playbook.bounds().items()}, "notes": eng.playbook.notes(),
                "history": (eng.store.get("playbook_history", []) or [])[-10:],
                "ai_watch": a.ai_watch(), "last": a.last, "hours": eng.s.autonomy_hours,
                "universe": len(eng.universe.items), "listed": sum(1 for i in eng.universe.items.values() if i.get("tier") == "listed"),
                "last_full_scan": eng.store.get("last_full_scan")}

    @app.post("/api/autonomy/run")
    async def autonomy_run(req: Request):
        eng: Engine = need(req, True)
        res = await eng.autonomy.cycle("kézi kérés")
        if res is None:
            raise HTTPException(503, "az önértékelés most nem futott (AI kikapcsolva, keret vagy hiba)")
        return res

    @app.get("/api/search")
    async def search(req: Request, q: str):
        eng: Engine = need(req)
        if not q.strip():
            return []
        local = [it for it in eng.universe.items.values()
                 if q.lower() in it["symbol"].lower() or q.lower() in (it.get("name") or "").lower()][:10]
        remote = []
        if hasattr(eng.market, "search"):
            try:
                remote = await eng.market.search(q.strip()[:60])
            except Exception:
                remote = []
        seen, out = set(), []
        for r in [{"symbol": x["symbol"], "name": x["name"], "type": x["kind"]} for x in local] + remote:
            if r["symbol"] not in seen:
                seen.add(r["symbol"])
                out.append(r)
        return out[:15]

    @app.post("/api/watchlist")
    async def watch_add(body: SymbolIn, req: Request):
        eng: Engine = need(req, True)
        try:
            return await eng.add_watch(body.symbol, "felület")
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/watchlist/remove")
    async def watch_remove(body: SymbolIn, req: Request):
        eng: Engine = need(req, True)
        eng.remove_watch(body.symbol.strip().upper(), "felület")
        return {"ok": True}

    @app.post("/api/order")
    async def order(body: OrderIn, req: Request):
        eng: Engine = need(req, True)
        sym = normalize(body.symbol)
        if not sym:
            raise HTTPException(400, "érvénytelen ticker")
        if eng.universe.get(sym) is None or sym not in eng.focus:
            try:
                await eng.add_watch(sym, "kézi megbízás")
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
        if sym not in eng.prices or time.time() - (eng.prices[sym].get("ts") or 0) > 60:
            try:
                eng.prices.update(await eng.market.tickers([sym]))
            except Exception:
                pass  # a kockázati kapu jelzi, ha nincs friss ár
        p = {"symbol": sym, "action": "OPEN_LONG" if body.side == "long" else "OPEN_SHORT",
             "amount_usd": body.amount_usd, "stop_loss": body.stop_loss, "take_profit": body.take_profit,
             "thesis": "kézi megbízás a felületről", "confidence": 1.0}
        return await eng.submit(p, "manual")

    @app.post("/api/positions/{pos_id}/close")
    async def close(pos_id: int, body: CloseIn, req: Request):
        eng: Engine = need(req, True)
        pos = eng.store.position(pos_id)
        if not pos or pos["status"] != "open":
            raise HTTPException(404, "nincs ilyen nyitott pozíció")
        p = {"symbol": pos["symbol"], "action": "CLOSE" if body.fraction >= 0.999 else "REDUCE",
             "reduce_pct": body.fraction, "thesis": "kézi zárás a felületről"}
        return await eng.submit(p, "manual")

    @app.get("/api/chat")
    async def chat_history(req: Request, after: int = 0):
        eng: Engine = need(req)
        return eng.store.chat_after(after) if after else eng.store.chat_history(60)

    def relay_token() -> str:
        return os.environ.get("RELAY_TOKEN", "").strip()

    def relay_online() -> bool:
        return bool(relay_token()) and time.time() - state.get("relay_last_poll", 0) < RELAY_ONLINE_S

    @app.get("/api/chat/status")
    async def chat_status(req: Request):
        need(req)
        return state["chat"].status()

    @app.post("/api/chat")
    async def chat(body: ChatIn, req: Request):
        eng: Engine = need(req, True)
        if relay_online():
            # a Claude Code munkamenet figyeli a sort: oda megy, és onnan jön a válasz
            cid = eng.store.add_chat("user", body.message.strip()[:4000], {"relay": "pending"})
            state["relay_event"].set()
            return {"relay": True, "id": cid, "text": None, "proposals": [], "tools": []}
        try:
            return await state["chat"].reply(body.message)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    def relay_auth(req: Request) -> Engine:
        tok = relay_token()
        if not tok:
            raise HTTPException(404, "a relé nincs bekapcsolva (RELAY_TOKEN)")
        if not hmac.compare_digest(req.headers.get("x-relay-token", ""), tok):
            raise HTTPException(403, "hibás relé-kulcs")
        if "config_error" in state:
            raise HTTPException(503, state["config_error"])
        return state["engine"]

    @app.get("/api/relay/status")
    async def relay_status():
        last = state.get("relay_last_poll", 0)
        return {"enabled": bool(relay_token()), "online": relay_online(), "last_poll_s": int(time.time() - last) if last else None}

    @app.get("/api/relay/next")
    async def relay_next(req: Request, wait: int = 50):
        """Hosszú lekérdezés a Claude Code munkamenetnek: visszaadja a megválaszolatlan üzeneteket (vagy üres listát)."""
        eng = relay_auth(req)
        deadline = time.time() + max(0, min(wait, 55))
        while True:
            state["relay_last_poll"] = time.time()
            pending = eng.store.relay_pending()
            if pending or time.time() >= deadline:
                break
            state["relay_event"].clear()
            try:
                await asyncio.wait_for(state["relay_event"].wait(), timeout=min(5, max(0.1, deadline - time.time())))
            except asyncio.TimeoutError:
                pass
        hist = [{"role": m["role"], "content": m["content"][:1500]} for m in eng.store.chat_history(12)
                if not (m.get("meta") or {}).get("relay") == "pending"]
        return {"messages": [{"id": m["id"], "ts": m["ts"], "content": m["content"]} for m in pending], "history": hist}

    @app.post("/api/relay/reply")
    async def relay_reply(body: RelayReply, req: Request):
        eng = relay_auth(req)
        state["relay_last_poll"] = time.time()
        eng.store.relay_done(body.id)
        rid = eng.store.add_chat("assistant", body.text, {"via": "claude-code", "reply_to": body.id})
        return {"ok": True, "id": rid}

    return app


def _decision_view(d: dict | None, store: Store) -> dict | None:
    if not d:
        return None
    raw = d.get("raw") or {}
    outcomes = {p["symbol"]: {"status": p["status"], "reason": p["reason"], "proposal_id": p["id"]}
                for p in store.proposals_for_decision(d["id"])}
    return {"id": d["id"], "ts": d["ts"], "source": d["source"], "model": d["model"], "market_view": d["market_view"],
            "risk_regime": raw.get("risk_regime"), "decisions": raw.get("decisions", []), "triggers": d.get("triggers"),
            "cost_usd": round(d.get("cost_usd") or 0, 4), "lessons": raw.get("lessons", []), "outcomes": outcomes}


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


app = create_app()
