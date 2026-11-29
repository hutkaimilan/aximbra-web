"""A motor: 0–24 órás ciklusok, döntés → kockázati kapu → végrehajtás, pozíciókezelés.

Ciklusok (mind önállóan felügyelve: egy hiba nem állítja le a többit, visszalépő újrapróbálással):
- market    (MARKET_SECONDS):   gyertyák, mutatók, előrejelzés; új lezárt gyertya → döntés
- sentinel  (SENTINEL_SECONDS): árfolyam, stop/cél/követő stop, villámriasztás, vészfék, tőkegörbe
- news      (NEWS_SECONDS):     RSS-hírek, Claude-értékelés; sürgős nagy hír → azonnali döntés
- search    (SEARCH_MINUTES):   Claude webes keresés, helyzetkép
- decision  (eseményre):        a döntéshozó futtatása, összevont kiváltó okokkal, korlátozott gyakorisággal
- reconcile (élesben, 60 mp):   elveszett válaszú megbízások egyeztetése a tőzsdével

Vezérlési módok: auto (önálló), approve (az AI javasol, te hagyod jóvá), manual (csak tanácsot ad).
Kockázatcsökkentő lépés (stop, vészkiszállás) auto és approve módban azonnal fut.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from zoneinfo import ZoneInfo

from brain import Brain
from broker import BrokerError, BrokerUnknown, Fill, NothingToSell
from config import TIMEFRAME_SECONDS, Settings
from forecast import make_forecaster
from indicators import analyze
from market import Market, MarketError
from news import NewsWatcher
from notify import Notifier
from risk import ENTRY, MarketInfo, Portfolio, RiskGate, Verdict
from search import WebResearcher
from sentinel import assess
from store import Store

log = logging.getLogger("engine")

ACTION_HU = {"OPEN_LONG": "vétel (long)", "OPEN_SHORT": "short nyitás", "CLOSE": "zárás", "REDUCE": "csökkentés",
             "ADJUST": "stop/cél módosítás", "HOLD": "tartás"}
RISK_REDUCING = {"CLOSE", "REDUCE", "ADJUST"}
HISTORY_BARS = 3000  # a döntési idősík múltja (órás gyertyánál ~4 hónap)


def fmt(x: float | None, nd: int = 2) -> str:
    if x is None:
        return "–"
    if abs(x) >= 100:
        return f"{x:,.{nd}f}".replace(",", " ")
    return f"{x:.6g}"


class Engine:
    def __init__(self, s: Settings, store: Store, market: Market, broker, llm, notifier: Notifier,
                 news: NewsWatcher | None = None, researcher: WebResearcher | None = None,
                 brain: Brain | None = None):
        self.s, self.store, self.market, self.broker, self.llm, self.notifier = s, store, market, broker, llm, notifier
        bases = [x.split("/")[0] for x in s.symbols]
        self.news = news or NewsWatcher(store, llm, s.feeds, bases, s.model_triage, s.effort_triage)
        self.researcher = researcher or WebResearcher(store, llm, s.model_chat, s.web_search_tool, bases)
        self.brain = brain or Brain(llm, s.model_decision, s.effort_decision, s.symbols)
        self.risk = RiskGate(s)
        self.forecaster = make_forecaster("logit", horizon=6)
        self.tz = ZoneInfo(s.tz)
        self.symbols = list(s.symbols)

        self.analysis: dict[str, dict] = {}
        self.candles: dict[tuple[str, str], list] = {}
        self._fetched_at: dict[tuple[str, str], float] = {}
        self._fc_cache: dict[str, tuple[int, dict]] = {}
        self.prices: dict[str, dict] = {}
        self.sentinel_state: dict[str, dict] = {}
        self.min_notional: dict[str, float] = {}
        self.trade_lock = asyncio.Lock()
        self._decision_lock = asyncio.Lock()
        self._trigger_event = asyncio.Event()
        self._triggers: list[dict] = []
        self._last_decision_ts = 0.0
        self._next_check_ts = 0.0
        self._last_alert: dict[tuple[str, str], tuple[float, str]] = {}
        self._last_equity_snap = 0.0
        self._cash_cache: tuple[float, float] = (0.0, 0.0)
        self.heartbeats: dict[str, float] = {}
        self.errors: dict[str, str] = {}
        self._tasks: list[asyncio.Task] = []
        self._bg: set[asyncio.Task] = set()
        self.started_at = time.time()

    # =============================================================================== állapot
    @property
    def mode(self) -> str:
        return self.store.get("control_mode", self.s.control_mode)

    def set_mode(self, mode: str, who: str) -> None:
        if mode not in ("auto", "approve", "manual"):
            raise ValueError("ismeretlen mód")
        self.store.set("control_mode", mode)
        self.store.event("info", "mode", f"vezérlési mód: {mode} ({who})")

    @property
    def paused(self) -> bool:
        return bool(self.store.get("paused", False))

    def set_paused(self, value: bool, who: str) -> None:
        self.store.set("paused", value)
        self.store.event("warn" if value else "info", "pause",
                         ("új nyitások szüneteltetve" if value else "kereskedés folytatva") + f" ({who})")

    @property
    def halted(self) -> bool:
        return bool(self.store.get("halted", False))

    def day_start(self) -> float:
        now = dt.datetime.now(self.tz)
        return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def price(self, symbol: str) -> float | None:
        p = self.prices.get(symbol)
        return p["last"] if p else None

    async def cash(self, fresh: bool = False) -> float:
        ts, val = self._cash_cache
        if self.broker.is_live and not fresh and time.time() - ts < 30:
            return val
        val = await self.broker.cash()
        self._cash_cache = (time.time(), val)
        return val

    def position_value(self, pos: dict, price: float | None) -> float:
        px = price or pos["entry_price"]
        if pos["side"] == "long":
            return pos["qty"] * px
        return pos["qty"] * pos["entry_price"] + (pos["entry_price"] - px) * pos["qty"]

    def unrealized(self, pos: dict, price: float | None) -> float:
        px = price or pos["entry_price"]
        sign = 1 if pos["side"] == "long" else -1
        return sign * (px - pos["entry_price"]) * pos["qty"]

    async def portfolio(self, fresh_cash: bool = False) -> Portfolio:
        positions = self.store.open_positions()
        cash = await self.cash(fresh_cash)
        exposure = sum(p["qty"] * (self.price(p["symbol"]) or p["entry_price"]) for p in positions)
        equity = cash + sum(self.position_value(p, self.price(p["symbol"])) for p in positions)
        day_key = dt.datetime.now(self.tz).strftime("%Y-%m-%d")
        if self.store.get("day_key") != day_key:
            self.store.set("day_key", day_key)
            self.store.set("day_start_equity", equity)
        peak = max(float(self.store.get("peak_equity", equity) or equity), equity)
        self.store.set("peak_equity", peak)
        return Portfolio(equity=equity, cash=cash, exposure=exposure, positions=positions,
                         day_start_equity=float(self.store.get("day_start_equity", equity) or equity),
                         peak_equity=peak, halted=self.halted, paused=self.paused)

    def market_info(self, symbol: str) -> MarketInfo:
        p = self.prices.get(symbol) or {}
        a = (self.analysis.get(symbol) or {}).get("tf") or {}
        return MarketInfo(price=p.get("last") or 0.0, price_ts=p.get("ts") or 0.0, atr=a.get("atr"),
                          min_notional=self.min_notional.get(symbol, 10.0))

    def notify(self, text: str, urgent: bool = False, key: str | None = None, min_gap_s: float = 0) -> None:
        """Értesítés háttérben: a hálózati késés ne tartsa fel a kereskedési zárat."""
        if not self.notifier.enabled:
            return
        try:
            t = asyncio.get_running_loop().create_task(self.notifier.send(text, key=key, min_gap_s=min_gap_s, urgent=urgent))
        except RuntimeError:
            return
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    # =============================================================================== indítás
    async def start(self) -> None:
        try:
            missing = await self.market.validate_symbols(self.symbols)
            if missing:
                self.symbols = [x for x in self.symbols if x not in missing]
                self.store.event("error", "config", f"ezek a piacok nem léteznek a {self.market.exchange_id} tőzsdén: {', '.join(missing)}")
        except MarketError as e:
            self.store.event("warn", "market", f"a piaclista most nem tölthető le: {e}; a ciklus újrapróbálja")
        await self.broker.start()
        for o in self.store.orders_with_status("pending"):
            # leállás a küldés közben: élesben egyeztetni kell, papíron nem jött létre
            self.store.update_order(o["client_id"], status="unknown" if self.broker.is_live else "failed",
                                    error="újraindulás küldés közben")
        for sym in self.symbols:
            try:
                self.min_notional[sym] = await self.broker.min_notional(sym)
            except BrokerError:
                self.min_notional[sym] = 10.0
        self.store.event("info", "start", f"elindult: {self.s.trading_mode} mód, {self.broker.name}, vezérlés: {self.mode}, "
                                          f"AI: {'be' if self.llm.enabled else 'ki – ' + self.llm.disabled_reason}")
        if not self.s.loops:
            return
        loops = [("market", self._market_step, self.s.market_seconds),
                 ("sentinel", self._sentinel_step, self.s.sentinel_seconds),
                 ("news", self._news_step, self.s.news_seconds)]
        if self.s.search_minutes > 0:
            loops.append(("search", self._search_step, self.s.search_minutes * 60))
        if self.broker.is_live:
            loops.append(("reconcile", self._reconcile_step, 60))
        for name, fn, every in loops:
            self._tasks.append(asyncio.create_task(self._supervise(name, fn, every), name=name))
        self._tasks.append(asyncio.create_task(self._decision_loop(), name="decision"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _supervise(self, name: str, fn, every: float) -> None:
        failures = 0
        if name == "search":
            await asyncio.sleep(90)  # induláskor előbb legyen piaci kép és hír
        while True:
            try:
                await fn()
                self.heartbeats[name] = time.time()
                self.errors.pop(name, None)
                failures = 0
                await asyncio.sleep(every)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # a ciklusnak túl kell élnie minden hibát
                failures += 1
                self.errors[name] = f"{type(e).__name__}: {str(e)[:200]}"
                log.exception("%s ciklus hiba", name)
                if failures in (1, 5, 20):
                    self.store.event("error", name, f"{name} ciklus hiba ({failures}×): {str(e)[:200]}")
                cap = 60 if name == "sentinel" else 600  # a stopokat figyelő ciklus ne álljon sokáig
                await asyncio.sleep(min(cap, every * min(2 ** failures, 16)))

    # =============================================================================== piac
    def _due(self, key: tuple[str, str], every: float) -> bool:
        return time.time() - self._fetched_at.get(key, 0) >= every

    async def _market_step(self) -> None:
        failed = []
        for sym in self.symbols:
            try:
                await self._market_symbol(sym)
            except MarketError as e:
                failed.append(f"{sym}: {e}")
        if failed and len(failed) == len(self.symbols):
            raise MarketError("; ".join(failed)[:400])
        if failed:
            log.warning("piaci adat hiba: %s", "; ".join(failed))

    async def _market_symbol(self, sym: str) -> None:
        tf = self.s.decision_tf
        tf_s = TIMEFRAME_SECONDS[tf]
        key = (sym, tf)
        if self._due(key, min(tf_s, 300)) or key not in self.candles:
            prev = self.candles.get(key)
            if prev is None:
                # induláskor hosszú múlt (lapozva): az előrejelző ettől lesz statisztikailag értékelhető
                try:
                    rows = await self.market.history(sym, tf, HISTORY_BARS)
                except MarketError as e:
                    log.warning("%s hosszú múlt nem tölthető le (%s), rövidebbel indulok", sym, e)
                    rows = await self.market.ohlcv(sym, tf, 1000)
            else:
                fresh = await self.market.ohlcv(sym, tf, 200)
                merged = {r[0]: r for r in prev}
                merged.update({r[0]: r for r in fresh})
                rows = [merged[k] for k in sorted(merged)][-HISTORY_BARS:]
            self._fetched_at[key] = time.time()
            if len(rows) < 60:
                self.store.event("warn", "market", f"{sym}: kevés gyertya ({len(rows)})", sym)
                return
            self.candles[key] = rows
            if prev is not None and rows[-1][0] != prev[-1][0]:
                self.trigger("candle", False, sym, f"új lezárt {tf} gyertya")
        for ctf in self.s.context_tfs:
            ck = (sym, ctf)
            if self._due(ck, max(300, min(TIMEFRAME_SECONDS[ctf] / 4, 1800))) or ck not in self.candles:
                try:
                    self.candles[ck] = await self.market.ohlcv(sym, ctf, 300)
                    self._fetched_at[ck] = time.time()
                except MarketError as e:
                    log.warning("%s %s: %s", sym, ctf, e)
        self._refresh_analysis(sym)

    def _refresh_analysis(self, sym: str) -> None:
        tf = self.s.decision_tf
        rows = self.candles.get((sym, tf))
        if not rows or len(rows) < 60:
            return
        main = analyze(rows[-500:])
        ctx = {}
        for ctf in self.s.context_tfs:
            r = self.candles.get((sym, ctf))
            if r and len(r) >= 60:
                try:
                    a = analyze(r)
                    ctx[ctf] = {k: a[k] for k in ("price", "trend", "rsi", "atr_pct", "ret", "breakout_up", "breakdown",
                                                  "squeeze", "volume_surge", "dist_ema200_atr", "support", "resistance")}
                except ValueError:
                    pass
        last_ts = rows[-1][0]
        cached = self._fc_cache.get(sym)
        if cached and cached[0] == last_ts:
            fc = cached[1]
        else:
            fc = self.forecaster.predict(rows)
            self._fc_cache[sym] = (last_ts, fc)
        self.analysis[sym] = {"tf": main, "context": ctx, "forecast": fc, "updated": time.time()}

    # =============================================================================== villámriasztó + pozíciók
    async def _sentinel_step(self) -> None:
        self.prices.update({k: v for k, v in (await self.market.tickers(self.symbols)).items()})
        for sym in self.symbols:
            key = (sym, "1m")
            if self._due(key, 55) or key not in self.candles:
                try:
                    self.candles[key] = await self.market.ohlcv(sym, "1m", 180)
                    self._fetched_at[key] = time.time()
                except MarketError as e:
                    log.warning("%s 1m: %s", sym, e)
        await self._manage_positions()
        for sym in self.symbols:
            price = self.price(sym)
            alert, stats = assess(self.candles.get((sym, "1m"), []), price or 0.0,
                                  self.s.crash_z, self.s.crash_drop_pct, self.s.pump_z)
            self.sentinel_state[sym] = {**stats, "alert": alert.__dict__ if alert else None, "ts": time.time()}
            if alert:
                await self._on_alert(sym, alert)
        n = self.store.expire_proposals()
        if n:
            self.store.event("info", "proposal", f"{n} jóvá nem hagyott javaslat lejárt")
        await self._risk_watch()

    async def _risk_watch(self) -> None:
        pf = await self.portfolio()
        if not self.halted and self.risk.kill_switch_hit(pf):
            self.store.set("halted", True)
            msg = (f"VÉSZFÉK: a tőke {pf.equity / pf.peak_equity - 1:.1%}-kal a csúcs alatt "
                   f"(korlát {self.s.kill_drawdown:.0%}). Minden pozíciót zárok, új nyitás nincs, amíg fel nem oldod.")
            self.store.event("critical", "kill", msg)
            self.notify("🛑 " + msg, urgent=True)
            for pos in pf.positions:
                await self.close_position(pos["id"], "vészfék")
        if time.time() - self._last_equity_snap >= 300:
            self._last_equity_snap = time.time()
            self.store.add_equity(pf.equity, pf.cash, pf.exposure)

    async def _manage_positions(self) -> None:
        for pos in self.store.open_positions():
            sym = pos["symbol"]
            price = self.price(sym)
            if not price:
                continue
            long = pos["side"] == "long"
            hw = max(pos["high_water"] or price, price)
            lw = min(pos["low_water"] or price, price)
            if hw != pos["high_water"] or lw != pos["low_water"]:
                self.store.update_position(pos["id"], high_water=hw, low_water=lw)
            stop, tp = pos["stop"], pos["take_profit"]
            if stop and ((long and price <= stop) or (not long and price >= stop)):
                await self.close_position(pos["id"], "stop-loss")
                continue
            if tp and ((long and price >= tp) or (not long and price <= tp)):
                await self.close_position(pos["id"], "célár")
                continue
            atr = ((self.analysis.get(sym) or {}).get("tf") or {}).get("atr")
            if not atr or not stop:
                continue
            entry = pos["entry_price"]
            new_stop = None
            if long:
                if hw - entry >= 1.5 * atr and stop < entry:
                    new_stop = entry * (1 + 2 * self.s.fee_rate)  # nullszaldó
                trail = hw - self.s.trail_atr * atr
                if hw - entry >= 2 * atr and trail > max(stop, new_stop or 0) + 0.25 * atr:
                    new_stop = trail
            else:
                if entry - lw >= 1.5 * atr and stop > entry:
                    new_stop = entry * (1 - 2 * self.s.fee_rate)
                trail = lw + self.s.trail_atr * atr
                if entry - lw >= 2 * atr and trail < min(stop, new_stop or float("inf")) - 0.25 * atr:
                    new_stop = trail
            if new_stop is not None:
                await self.update_stop(pos["id"], new_stop, "követő stop")

    async def _on_alert(self, sym: str, alert) -> None:
        key = (sym, alert.kind)
        last_ts, last_sev = self._last_alert.get(key, (0.0, ""))
        # az ismétlésszűrő csak az értesítésre és az új elemzésre vonatkozik; a védő lépésre soha
        repeat = time.time() - last_ts < 900 and not (alert.severity == "severe" and last_sev == "warn")
        if not repeat:
            self._last_alert[key] = (time.time(), alert.severity)
            icon = "📉" if alert.kind == "crash" else "🚀"
            self.store.event("critical" if alert.severity == "severe" else "warn", "sentinel", f"{icon} {sym}: {alert.message}",
                             sym, alert.__dict__)
            self.notify(f"{icon} {sym}: {alert.message}", urgent=alert.severity == "severe")
        pos = next((p for p in self.store.open_positions() if p["symbol"] == sym), None)
        against = pos and ((alert.kind == "crash" and pos["side"] == "long") or (alert.kind == "pump" and pos["side"] == "short"))
        if against:
            price = self.price(sym) or pos["entry_price"]
            atr = ((self.analysis.get(sym) or {}).get("tf") or {}).get("atr") or price * 0.01
            if alert.severity == "severe":
                await self.submit({"symbol": sym, "action": "CLOSE", "thesis": f"vészkiszállás: {alert.message}"}, "sentinel")
            else:
                tight = price - 1.0 * atr if pos["side"] == "long" else price + 1.0 * atr
                tighter = tight > (pos["stop"] or 0) if pos["side"] == "long" else tight < (pos["stop"] or float("inf"))
                if tighter:
                    await self.submit({"symbol": sym, "action": "ADJUST", "stop_loss": tight,
                                       "thesis": f"stop szigorítása villámriasztás miatt: {alert.message}"}, "sentinel")
        if not repeat:
            self.trigger(alert.kind, True, sym, alert.message)

    # =============================================================================== hírek, keresés
    async def _news_step(self) -> None:
        added = await self.news.fetch_all()
        urgent = await self.news.triage()
        if added:
            log.info("%s új hír", added)
        for item in urgent[:3]:
            self.store.event("warn", "news", f"⚡ fontos hír ({item['source']}): {item['title']}", None,
                             {"impact": item.get("impact"), "sentiment": item.get("sentiment"), "assets": item.get("assets")})
            self.notify(f"⚡ {item['source']}: {item['title']}", key=f"news{item['id']}", min_gap_s=3600)
        if urgent:
            self.trigger("news", True, None, urgent[0]["title"][:200])

    async def _search_step(self) -> None:
        res = await self.researcher.run(hours=max(2, self.s.search_minutes // 60 + 2))
        if res:
            self.store.event("info", "search", f"webes helyzetkép frissült ({len(res['sources'])} forrás)", None,
                             {"risk": res["data"].get("risk_level")})
            if res["data"].get("risk_level") == "high":
                self.trigger("web_risk", True, None, "a webes keresés magas kockázatot jelez")

    # =============================================================================== döntés
    def trigger(self, reason: str, urgent: bool, symbol: str | None = None, detail: str = "") -> None:
        self._triggers.append({"reason": reason, "urgent": urgent, "symbol": symbol, "detail": detail[:300], "ts": time.time()})
        self._trigger_event.set()

    def _next_due(self) -> float:
        hb = self._last_decision_ts + self.s.decision_heartbeat_minutes * 60
        if self._next_check_ts:
            hb = min(hb, max(self._next_check_ts, self._last_decision_ts + self.s.decision_min_gap_minutes * 60))
        return hb

    async def _decision_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                wait = max(1.0, self._next_due() - time.time())
                try:
                    await asyncio.wait_for(self._trigger_event.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    self._triggers.append({"reason": "scheduled", "urgent": False, "symbol": None, "detail": "", "ts": time.time()})
                self._trigger_event.clear()
                await asyncio.sleep(2)  # az egyszerre érkező okok összevonása
                triggers, self._triggers = self._triggers, []
                if not triggers:
                    continue
                warming = len(self.analysis) < len(self.symbols) and time.time() - self.started_at < 300
                if not self.analysis or warming:  # induláskor várjuk meg, hogy minden piac elemzése kész legyen
                    self._triggers = triggers + self._triggers
                    await asyncio.sleep(20)
                    self._trigger_event.set()
                    continue
                urgent = any(t["urgent"] for t in triggers)
                manual = any(t["reason"] == "manual" for t in triggers)
                gap = time.time() - self._last_decision_ts
                min_gap = self.s.decision_min_gap_minutes * 60
                if not urgent and not manual and gap < min_gap:
                    self._triggers = triggers + self._triggers
                    await asyncio.sleep(min_gap - gap)
                    self._trigger_event.set()
                    continue
                per_hour = self.store.decisions_since(time.time() - 3600)
                cap = self.s.decision_max_per_hour + (2 if urgent or manual else 0)
                if per_hour >= cap:
                    self.store.event("info", "decision", f"óránkénti döntéskorlát ({cap}) elérve; a következő órában folytatom")
                    self._triggers = [t for t in triggers if t["urgent"]][:5] + self._triggers
                    await asyncio.sleep(300)
                    self._trigger_event.set()
                    continue
                await self.run_decision(triggers)
                self.heartbeats["decision"] = time.time()
                self.errors.pop("decision", None)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.errors["decision"] = f"{type(e).__name__}: {str(e)[:200]}"
                log.exception("döntési ciklus hiba")
                self.store.event("error", "decision", f"döntési hiba: {str(e)[:200]}")
                await asyncio.sleep(60)

    async def build_context(self, triggers: list[dict]) -> dict:
        pf = await self.portfolio()
        now = time.time()
        positions = []
        for p in pf.positions:
            px = self.price(p["symbol"]) or p["entry_price"]
            risk0 = abs(p["entry_price"] - (p["initial_stop"] or p["stop"] or p["entry_price"])) or None
            positions.append({
                "symbol": p["symbol"], "side": p["side"], "qty": p["qty"], "entry": p["entry_price"], "price": px,
                "pnl_pct": round(self.unrealized(p, px) / (p["qty"] * p["entry_price"]), 4),
                "r_multiple": round((px - p["entry_price"]) * (1 if p["side"] == "long" else -1) / risk0, 2) if risk0 else None,
                "stop": p["stop"], "take_profit": p["take_profit"], "held_hours": round((now - p["opened_at"]) / 3600, 1),
            })
        markets = {}
        for sym in self.symbols:
            a = self.analysis.get(sym)
            if not a:
                continue
            markets[sym] = {"tf": a["tf"], "context": a["context"], "forecast": a["forecast"],
                            "sentinel": {k: v for k, v in (self.sentinel_state.get(sym) or {}).items() if k != "ts"},
                            "ticker": self.prices.get(sym)}
        recent = []
        for d in self.store.decisions(3):
            raw = d.get("raw") or {}
            recent.append({"age_min": int((now - d["ts"]) / 60), "source": d["source"], "view": (d.get("market_view") or "")[:400],
                           "actions": [{"s": x["symbol"], "a": x["action"], "c": x.get("confidence")}
                                       for x in raw.get("decisions", []) if x.get("action") != "HOLD"]})
        closed = []
        for c in self.store.closed_positions(10):
            closed.append({"symbol": c["symbol"], "side": c["side"], "pnl": round(c["pnl"] or 0, 2), "reason": c["reason"],
                           "days_ago": round((now - (c["closed_at"] or now)) / 86400, 1),
                           "r": (c.get("meta") or {}).get("r_multiple") if isinstance(c.get("meta"), dict) else None})
        return {
            "now_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "trading_mode": self.s.trading_mode, "control_mode": self.mode, "decision_timeframe": self.s.decision_tf,
            "triggers": [{k: t[k] for k in ("reason", "symbol", "detail")} for t in triggers][-10:],
            "portfolio": {"equity": round(pf.equity, 2), "cash": round(pf.cash, 2),
                          "exposure_pct": round(pf.exposure / pf.equity, 4) if pf.equity else 0,
                          "day_pnl_pct": round(pf.equity / pf.day_start_equity - 1, 4) if pf.day_start_equity else 0,
                          "drawdown_from_peak_pct": round(pf.equity / pf.peak_equity - 1, 4) if pf.peak_equity else 0,
                          "positions": positions, "paused": pf.paused, "halted": pf.halted},
            "limits": {"risk_per_trade": self.s.risk_per_trade, "max_open_positions": self.s.max_open_positions,
                       "max_position_pct": self.s.max_position_pct, "min_confidence": self.s.min_confidence,
                       "min_reward_risk": self.s.min_reward_risk, "allow_short": self.s.allow_short,
                       "fee_rate": self.s.fee_rate},
            "markets": markets,
            "news": self.news.digest(12, 20),
            "web_research": self.researcher.latest(8),
            "recent_decisions": recent,
            "closed_trades": closed,
            "lessons": [x["text"] for x in self.store.lessons(15)],
        }

    async def run_decision(self, triggers: list[dict]) -> dict:
        async with self._decision_lock:
            ctx = await self.build_context(triggers)
            data, meta = await self.brain.decide(ctx)
            self._last_decision_ts = time.time()
            nxt = [d["next_check_minutes"] for d in data["decisions"] if d.get("next_check_minutes")]
            self._next_check_ts = time.time() + min(nxt) * 60 if nxt and meta["source"] == "ai" else 0.0
            did = self.store.add_decision(triggers, meta["source"], meta["model"], data["market_view"], data, meta["cost_usd"])
            for lesson in data.get("lessons", []):
                self.store.add_lesson(lesson)
            acts = [d for d in data["decisions"] if d["action"] != "HOLD"]
            label = "AI" if meta["source"] == "ai" else "szabályalapú"
            summary = ", ".join(f"{d['symbol']} {ACTION_HU[d['action']]}" for d in acts) or "minden piacon tartás"
            self.store.event("info", "decision", f"{label} döntés: {summary}", None,
                             {"decision_id": did, "note": meta["note"], "cost_usd": round(meta["cost_usd"], 4)})
            results = []
            for d in acts:
                results.append(await self.submit(d, "ai" if meta["source"] == "ai" else "rules", decision_id=did))
            return {"decision_id": did, "source": meta["source"], "market_view": data["market_view"],
                    "decisions": data["decisions"], "results": results, "note": meta["note"]}

    # =============================================================================== javaslat → végrehajtás
    async def evaluate(self, p: dict, source: str):
        pf = await self.portfolio(fresh_cash=True)
        action = p.get("action")
        if action in ENTRY:
            last = self.store.last_closed(p.get("symbol", ""))
            loss_ts = last["closed_at"] if last and (last["pnl"] or 0) < 0 else None
            return self.risk.check_entry(p, pf, self.market_info(p.get("symbol", "")), "ai" if source in ("ai", "rules") else source,
                                         last_loss_close_ts=loss_ts)
        if action in ("CLOSE", "REDUCE"):
            return self.risk.check_exit(p, pf)
        if action == "ADJUST":
            return self.risk.check_adjust(p, pf, self.market_info(p.get("symbol", "")))
        return Verdict(False, f"ismeretlen művelet: {action}")

    async def submit(self, p: dict, source: str, decision_id: int | None = None) -> dict:
        """source: ai | rules | sentinel | chat | manual. Visszaadja a javaslat állapotát."""
        sym, action = p.get("symbol", ""), p.get("action", "")
        v = await self.evaluate(p, source)
        payload = {**p, "risk_notes": v.notes, "planned": v.order}
        if not v.ok:
            pid = self.store.add_proposal(source, sym, action, payload, "blocked", v.reason, decision_id)
            if source in ("manual", "chat"):
                self.store.event("warn", "risk", f"{sym} {ACTION_HU.get(action, action)} elutasítva: {v.reason}", sym)
            return {"id": pid, "status": "blocked", "reason": v.reason}
        mode = self.mode
        reducing = action in RISK_REDUCING
        execute_now = (
            source == "manual"
            or (source == "chat" and reducing)
            or (source in ("ai", "rules") and mode == "auto")
            or (source == "sentinel" and self.s.emergency_exit and mode in ("auto", "approve"))
        )
        ttl = time.time() + self.s.proposal_ttl_minutes * 60
        pid = self.store.add_proposal(source, sym, action, payload, "approved" if execute_now else "pending",
                                      None, decision_id, None if execute_now else ttl)
        if execute_now:
            return await self.execute(pid)
        txt = f"{sym}: {ACTION_HU.get(action, action)} — jóváhagyásra vár. {p.get('thesis', '')[:300]}"
        self.store.event("warn", "proposal", txt, sym, {"proposal_id": pid})
        self.notify("🟡 " + txt)
        return {"id": pid, "status": "pending"}

    async def approve(self, pid: int, who: str) -> dict:
        if not self.store.set_proposal_status(pid, "approved", f"jóváhagyta: {who}", only_from=("pending",)):
            prop = self.store.proposal(pid)
            return {"id": pid, "status": prop["status"] if prop else "missing", "reason": "már nem várakozik"}
        return await self.execute(pid)

    def reject(self, pid: int, who: str) -> bool:
        return self.store.set_proposal_status(pid, "rejected", f"elutasította: {who}", only_from=("pending",))

    async def execute(self, pid: int) -> dict:
        prop = self.store.proposal(pid)
        if not prop or prop["status"] != "approved":
            return {"id": pid, "status": prop["status"] if prop else "missing"}
        p = prop["payload"]
        async with self.trade_lock:
            v = await self.evaluate(p, prop["source"])  # friss ellenőrzés: az ár és a portfólió közben változhatott
            if not v.ok:
                self.store.set_proposal_status(pid, "blocked", v.reason)
                return {"id": pid, "status": "blocked", "reason": v.reason}
            try:
                action = p["action"]
                if action in ENTRY:
                    res = await self._open(v.order, pid, prop["source"], p.get("thesis", ""))
                elif action in ("CLOSE", "REDUCE"):
                    res = await self._close(v.order["position_id"], p.get("thesis") or ACTION_HU[action],
                                            v.order["fraction"])
                else:
                    res = await self._adjust(v.order, p.get("thesis", ""))
            except BrokerUnknown as e:
                self.store.set_proposal_status(pid, "unknown", str(e))
                self.store.event("critical", "order", f"{prop['symbol']}: {e}. Egyeztetem a tőzsdével.", prop["symbol"])
                self.notify(f"⚠️ {prop['symbol']}: {e}", urgent=True)
                return {"id": pid, "status": "unknown", "reason": str(e)}
            except BrokerError as e:
                self.store.set_proposal_status(pid, "failed", str(e))
                self.store.event("error", "order", f"{prop['symbol']}: a megbízás nem teljesült: {e}", prop["symbol"])
                return {"id": pid, "status": "failed", "reason": str(e)}
            self.store.set_proposal_status(pid, "executed")
            return {"id": pid, "status": "executed", **res}

    async def _open(self, order: dict, pid: int, source: str, thesis: str) -> dict:
        sym, side = order["symbol"], order["side"]
        cid = f"axt-p{pid}"
        if not self.store.add_order(cid, sym, "buy" if side == "long" else "sell", order["qty"], "entry"):
            raise BrokerError("ez a megbízás már elküldésre került")
        self.store.set(f"order_meta:{cid}", {"stop": order["stop"], "take_profit": order["take_profit"], "side": side,
                                             "proposal_id": pid, "source": source, "thesis": thesis[:500]})
        try:
            fill = await self.broker.open(sym, side, order["qty"], order["price"], cid)
        except BrokerUnknown:
            self.store.update_order(cid, status="unknown")
            raise
        except BrokerError as e:
            self.store.update_order(cid, status="failed", error=str(e)[:300])
            raise
        self.store.update_order(cid, status="filled", price=fill.price, fee=fill.fee, exchange_id=fill.order_id)
        pos_id = await self._record_open(sym, side, fill, order["stop"], order["take_profit"], pid, source, thesis)
        self.store.update_order(cid, position_id=pos_id)
        return {"position_id": pos_id, "price": fill.price, "qty": fill.qty}

    async def _record_open(self, sym, side, fill, stop, tp, pid, source, thesis) -> int:
        pos_id = self.store.open_position(symbol=sym, side=side, qty=fill.qty, entry_price=fill.price, stop=stop,
                                          take_profit=tp, fees=fill.fee, reason=thesis[:500], source=source,
                                          proposal_id=pid, meta={"exits": 0, "realized": 0.0, "orig_qty": fill.qty})
        if self.broker.is_live:
            oid = await self.broker.place_stop(sym, fill.qty, stop, f"axt-s{pos_id}-0")
            self.store.update_position(pos_id, stop_order_id=oid)
            if not oid:
                self.store.event("warn", "order", f"{sym}: a tőzsdei stop nem került fel, a bot figyeli helyette", sym)
        txt = (f"🟢 {sym} {'LONG' if side == 'long' else 'SHORT'} nyitva: {fill.qty:.6g} @ {fmt(fill.price)} "
               f"(stop {fmt(stop)}, cél {fmt(tp)}). {thesis[:200]}")
        self.store.event("trade", "open", txt, sym, {"position_id": pos_id})
        self.notify(txt)
        return pos_id

    async def close_position(self, pos_id: int, reason: str, fraction: float = 1.0) -> dict:
        """Kívülről hívható zárás (stop, cél, vészfék, kézi)."""
        async with self.trade_lock:
            try:
                return await self._close(pos_id, reason, fraction)
            except BrokerUnknown as e:
                self.store.event("critical", "order", f"zárás: {e}. Egyeztetem a tőzsdével.")
                self.notify(f"⚠️ zárás: {e}", urgent=True)
                return {"status": "unknown", "reason": str(e)}
            except BrokerError as e:
                self.store.event("error", "order", f"zárás sikertelen: {e}")
                return {"status": "failed", "reason": str(e)}

    async def _close(self, pos_id: int, reason: str, fraction: float) -> dict:
        pos = self.store.position(pos_id)
        if not pos or pos["status"] != "open":
            return {"status": "noop"}
        sym = pos["symbol"]
        meta = pos.get("meta") if isinstance(pos.get("meta"), dict) else {}
        k = int(meta.get("exits", 0))
        full = fraction >= 0.999
        qty = pos["qty"] if full else pos["qty"] * fraction
        price = self.price(sym) or pos["entry_price"]
        if self.broker.is_live and pos.get("stop_order_id"):
            so = await self.broker.order_status(sym, pos["stop_order_id"])
            if so and so.get("status") == "closed" and (so.get("filled") or 0) > 0:
                fill = await self.broker.fill_from_order(sym, so, price)  # a tőzsdei stop már lefutott
                return await self._record_close(pos, fill, "tőzsdei stop-loss", True, k)
            await self.broker.cancel_stop(sym, pos.get("stop_order_id"))
        # Zárásnál egy korábbi, tisztázatlan megbízás nem blokkolhat (különben a stop sem futna le):
        # élesben az eladás a szabad egyenlegre korlátozott, így dupla eladás nem lehetséges.
        side_word = "sell" if pos["side"] == "long" else "buy"
        cid = f"axt-x{pos_id}-{k}"
        while not self.store.add_order(cid, sym, side_word, qty, "exit", pos_id):
            k += 1
            cid = f"axt-x{pos_id}-{k}"
        try:
            fill = await self.broker.close(sym, pos["side"], qty, price, cid, pos["entry_price"])
        except NothingToSell as e:
            self.store.update_order(cid, status="failed", error=str(e)[:300])
            fill = Fill(price, pos["qty"], 0.0, "external")
            return await self._record_close(pos, fill, "a számlán már nincs (külső zárás)", True, k)
        except BrokerUnknown:
            self.store.update_order(cid, status="unknown")
            raise
        except BrokerError as e:
            self.store.update_order(cid, status="failed", error=str(e)[:300])
            if self.broker.is_live and pos.get("stop_order_id"):
                oid = await self.broker.place_stop(sym, pos["qty"], pos["stop"], f"axt-s{pos_id}-r{k}")
                self.store.update_position(pos_id, stop_order_id=oid)
            raise
        self.store.update_order(cid, status="filled", price=fill.price, fee=fill.fee, exchange_id=fill.order_id)
        return await self._record_close(pos, fill, reason, full, k)

    async def _record_close(self, pos: dict, fill, reason: str, full: bool, k: int) -> dict:
        meta = pos.get("meta") if isinstance(pos.get("meta"), dict) else {}
        orig = float(meta.get("orig_qty") or pos["qty"])
        entry_fee_share = pos["fees"] * (fill.qty / pos["qty"]) if pos["qty"] else 0.0
        sign = 1 if pos["side"] == "long" else -1
        pnl_leg = sign * (fill.price - pos["entry_price"]) * fill.qty - fill.fee - entry_fee_share
        realized = float(meta.get("realized", 0.0)) + pnl_leg
        risk0 = abs(pos["entry_price"] - (pos["initial_stop"] or pos["entry_price"])) * orig
        sym = pos["symbol"]
        if full or pos["qty"] - fill.qty <= pos["qty"] * 0.001:
            r_mult = round(realized / risk0, 2) if risk0 else None
            meta.update({"exits": k + 1, "realized": realized, "r_multiple": r_mult})
            self.store.update_position(pos["id"], status="closed", exit_price=fill.price, closed_at=time.time(),
                                       pnl=realized, fees=pos["fees"] - entry_fee_share + fill.fee + float(meta.get("exit_fees", 0)),
                                       meta=meta, reason=f"{pos['reason'] or ''} | zárás: {reason}"[:900])
            icon = "✅" if realized >= 0 else "🔻"
            txt = f"{icon} {sym} zárva ({reason}): {fmt(fill.price)}, eredmény {realized:+.2f} {self.s.quote}" + (
                f" ({r_mult:+.2f}R)" if r_mult is not None else "")
            self.store.event("trade", "close", txt, sym, {"position_id": pos["id"], "pnl": realized})
            self.notify(txt)
            return {"position_id": pos["id"], "closed": True, "pnl": realized, "price": fill.price}
        remaining = pos["qty"] - fill.qty
        meta.update({"exits": k + 1, "realized": realized, "exit_fees": float(meta.get("exit_fees", 0)) + fill.fee})
        self.store.update_position(pos["id"], qty=remaining, fees=pos["fees"] - entry_fee_share, meta=meta)
        if self.broker.is_live:
            oid = await self.broker.place_stop(sym, remaining, pos["stop"], f"axt-s{pos['id']}-{k + 1}")
            self.store.update_position(pos["id"], stop_order_id=oid)
        txt = f"✂️ {sym} részzárás ({reason}): {fill.qty:.6g} @ {fmt(fill.price)}, eredmény {pnl_leg:+.2f} {self.s.quote}"
        self.store.event("trade", "reduce", txt, sym, {"position_id": pos["id"]})
        self.notify(txt)
        return {"position_id": pos["id"], "closed": False, "pnl": pnl_leg, "price": fill.price}

    async def _adjust(self, order: dict, thesis: str) -> dict:
        pos_id = order["position_id"]
        changes = {}
        if "take_profit" in order:
            self.store.update_position(pos_id, take_profit=order["take_profit"])
            changes["take_profit"] = order["take_profit"]
        if "stop" in order:
            await self._set_stop(pos_id, order["stop"])
            changes["stop"] = order["stop"]
        pos = self.store.position(pos_id)
        self.store.event("trade", "adjust", f"🔧 {pos['symbol']}: " + ", ".join(
            f"{'stop' if k == 'stop' else 'cél'} → {fmt(v)}" for k, v in changes.items()) + (f". {thesis[:200]}" if thesis else ""),
            pos["symbol"])
        return {"position_id": pos_id, **changes}

    async def update_stop(self, pos_id: int, stop: float, reason: str) -> None:
        async with self.trade_lock:
            pos = self.store.position(pos_id)
            if not pos or pos["status"] != "open":
                return
            tighter = stop > (pos["stop"] or 0) if pos["side"] == "long" else stop < (pos["stop"] or float("inf"))
            if not tighter:
                return
            await self._set_stop(pos_id, stop)
            self.store.event("info", "stop", f"{pos['symbol']}: {reason} → {fmt(stop)}", pos["symbol"])

    async def _set_stop(self, pos_id: int, stop: float) -> None:
        pos = self.store.position(pos_id)
        if self.broker.is_live:
            await self.broker.cancel_stop(pos["symbol"], pos.get("stop_order_id"))
            n = int(time.time())
            oid = await self.broker.place_stop(pos["symbol"], pos["qty"], stop, f"axt-s{pos_id}-t{n}")
            self.store.update_position(pos_id, stop=stop, stop_order_id=oid)
        else:
            self.store.update_position(pos_id, stop=stop)

    # =============================================================================== egyeztetés (élesben)
    async def _reconcile_step(self) -> None:
        for o in self.store.orders_with_status("unknown"):
            found = await self.broker.find_order(o["symbol"], o["client_id"], int(o["created_at"] * 1000) - 60_000)
            if found and (found.get("status") == "closed" or (found.get("filled") or 0) > 0):
                self.store.update_order(o["client_id"], status="reconciled", exchange_id=str(found.get("id")))
                fill = await self.broker.fill_from_order(o["symbol"], found, found.get("average") or 0.0)
                async with self.trade_lock:
                    if o["purpose"] == "entry":
                        m = self.store.get(f"order_meta:{o['client_id']}", {})
                        await self._record_open(o["symbol"], m.get("side", "long"), fill, m.get("stop"), m.get("take_profit"),
                                                m.get("proposal_id"), m.get("source", "ai"), m.get("thesis", "(egyeztetett)"))
                        if m.get("proposal_id"):
                            self.store.set_proposal_status(int(m["proposal_id"]), "executed", "egyeztetés után")
                    elif o["purpose"] == "exit" and o["position_id"]:
                        pos = self.store.position(o["position_id"])
                        if pos and pos["status"] == "open":
                            k = int(o["client_id"].rsplit("-", 1)[-1])
                            await self._record_close(pos, fill, "egyeztetett zárás", fill.qty >= pos["qty"] * 0.999, k)
                self.store.event("warn", "reconcile", f"{o['symbol']}: a megbízás megtalálva és rögzítve ({o['client_id']})", o["symbol"])
            elif time.time() - o["created_at"] > 600:
                self.store.update_order(o["client_id"], status="failed", error="az egyeztetés nem találta: nem teljesült")
                self.store.event("warn", "reconcile", f"{o['symbol']}: a megbízás nem jött létre a tőzsdén ({o['client_id']})", o["symbol"])

    # =============================================================================== kezelés kívülről
    def reset_kill_switch(self, who: str) -> None:
        self.store.set("halted", False)
        eq = self.store.get("peak_equity")
        self.store.event("warn", "kill", f"vészfék feloldva ({who}); a csúcsértéket a mostani tőkére állítom")
        self.store.set("peak_equity_reset", eq)
        self.store.set("peak_equity", 0)

    def health(self) -> dict:
        now = time.time()
        expect = {"market": self.s.market_seconds, "sentinel": self.s.sentinel_seconds, "news": self.s.news_seconds}
        loops = {}
        for name, every in expect.items():
            hb = self.heartbeats.get(name)
            loops[name] = {"ok": bool(hb and now - hb < every * 3 + 60), "last": hb, "error": self.errors.get(name)}
        loops["decision"] = {"ok": "decision" not in self.errors, "last": self.heartbeats.get("decision"),
                             "error": self.errors.get("decision")}
        return {"uptime_s": int(now - self.started_at), "loops": loops,
                "ok": all(v["ok"] for k, v in loops.items() if k != "decision") or now - self.started_at < 180}
