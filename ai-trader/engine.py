"""A motor: 0–24 órás ciklusok, döntés → kockázati kapu → végrehajtás, pozíciókezelés.

Ciklusok (mind önállóan felügyelve: egy hiba nem állítja le a többit, visszalépő újrapróbálással):
- market    (MARKET_SECONDS):   gyertyák, mutatók, előrejelzés; új lezárt gyertya → döntés
- sentinel  (SENTINEL_SECONDS): árfolyam, stop/cél/követő stop, villámriasztás, vészfék, tőkegörbe
- news      (NEWS_SECONDS):     RSS-hírek, Claude-értékelés; sürgős nagy hír → azonnali döntés
- search    (SEARCH_MINUTES):   Claude webes keresés, helyzetkép
- scan      (SCAN_MINUTES):     az univerzum rangsorolása → fókuszlista; SCAN_FULL_HOURS-ként a teljes tőzsdei lista (~10 000)
- listings  (naponta):          a hivatalos NASDAQ/NYSE-lista letöltése, az univerzum bővítése
- autonomy  (AUTONOMY_HOURS):   önértékelés: saját figyelőlista, paraméterhangolás (keretek közt), jegyzetek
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

import httpx

from brain import Brain, load_knowledge
from broker import BrokerError, BrokerUnknown, Fill, NothingToSell
from config import TIMEFRAME_SECONDS, Settings
from forecast import make_forecaster
from indicators import analyze, correlation
from market import Market, MarketError
from news import NewsWatcher
from notify import Notifier
from risk import ENTRY, MarketInfo, Portfolio, RiskGate, Verdict
from search import WebResearcher
from autonomy import Autonomy, Playbook
from scanner import SCAN_SLOTS, run_scan
from sentinel import assess
from store import Store
from universe import Universe, fetch_listed, normalize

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
                 brain: Brain | None = None, universe: Universe | None = None):
        self.s, self.store, self.market, self.broker, self.llm, self.notifier = s, store, market, broker, llm, notifier
        crypto_pins = list(s.symbols) if "crypto" in s.asset_classes else []
        self.universe = universe or Universe(s.asset_classes, crypto_pins)
        self.pinned = crypto_pins + list(s.watchlist)
        for w in s.watchlist:
            self.universe.add(w, source="kitűzött")
        for w in self.store.get("watch_extra", []) or []:
            try:
                self.universe.add(w, source="kézi")
            except ValueError:
                pass
        self.news = news or NewsWatcher(store, llm, s.feeds, self.universe.keywords, s.model_triage, s.effort_triage)
        self.researcher = researcher or WebResearcher(store, llm, s.model_chat, s.web_search_tool, lambda: self.focus)
        self.brain = brain or Brain(llm, s.model_decision, s.effort_decision, mode=s.decision_mode,
                                    knowledge=load_knowledge(), veto_on_error=s.llm_veto_on_error,
                                    decision_tf=s.decision_tf, tp_r=s.take_profit_r, stop_atr=s.stop_atr)
        self.playbook = Playbook(store, s)
        self.risk = RiskGate(s, overrides=self.playbook.values)
        self.autonomy = Autonomy(self)
        self._last_full_scan = float(store.get("last_full_scan", 0) or 0)
        cache = store.get("listed_cache")
        if cache and s.all_listed:
            self.universe.load_listed(cache["rows"], s.asset_classes)
        self.forecaster = make_forecaster("logit", horizon=6)
        self.tz = ZoneInfo(s.tz)
        self.last_scan: dict | None = self.store.get("last_scan")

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
        self._await_open: set[str] = set()  # belépési jel zárt piacon: nyitáskor soron kívül döntünk
        self._last_decision_ts = 0.0
        self._next_check_ts = 0.0
        self._last_alert: dict[tuple[str, str], tuple[float, str]] = {}
        self._last_equity_snap = 0.0
        self._last_triage = 0.0
        self._last_radar_trigger = 0.0
        self._cash_cache: tuple[float, float] = (0.0, 0.0)
        self.heartbeats: dict[str, float] = {}
        self.errors: dict[str, str] = {}
        self._tasks: list[asyncio.Task] = []
        self._bg: set[asyncio.Task] = set()
        self.started_at = time.time()
        self.sniper = None
        self.lab = None  # stratégia-verseny (lab.py), az app.build() állítja be  # memecoin-sniper (külön papírszámla); a build() köti be
        self.focus: list[str] = []
        self._set_focus(self.store.get("focus", []) or [], quiet=True)

    # =============================================================================== fókusz és univerzum
    @property
    def symbols(self) -> list[str]:
        """A most mélyen elemzett instrumentumok (fókuszlista)."""
        return self.focus

    def watch_extra(self) -> list[str]:
        return list(self.store.get("watch_extra", []) or [])

    def always_focus(self) -> list[str]:
        held = [p["symbol"] for p in self.store.open_positions()]
        req = self.store.get("claude_focus") or {}
        claude = req.get("symbols", []) if time.time() - req.get("ts", 0) < 6 * 3600 else []
        out: list[str] = []
        for x in held + self.pinned + self.watch_extra() + list(self.autonomy.ai_watch()) + claude:
            if x not in out:
                out.append(x)
        return out

    def _set_focus(self, wanted: list[str], quiet: bool = False) -> None:
        new: list[str] = []
        for x in self.always_focus() + list(wanted):
            if x not in new and self.universe.get(x) is not None:
                new.append(x)
        limit = max(self.playbook.get("focus_size") + 6, len(self.always_focus()) + SCAN_SLOTS)
        held = {p["symbol"] for p in self.store.open_positions()}
        new = [x for x in new if x in held][:limit] + [x for x in new if x not in held]
        new = new[:max(limit, len(held))]
        removed = [x for x in self.focus if x not in new]
        for sym in removed:
            self.analysis.pop(sym, None)
            self._fc_cache.pop(sym, None)
            self.sentinel_state.pop(sym, None)
            for k in [k for k in self.candles if k[0] == sym]:
                self.candles.pop(k, None)
                self._fetched_at.pop(k, None)
        added = [x for x in new if x not in self.focus]
        self.focus = new
        self.store.set("focus", new)
        if (added or removed) and not quiet:
            self.store.event("info", "focus", f"fókusz: +{', '.join(added) or '–'} / −{', '.join(removed) or '–'}")

    def tradable_reason(self, symbol: str) -> str | None:
        """None, ha az instrumentum kereskedhető; különben az ok."""
        it = self.universe.get(symbol)
        if it is None:
            return f"{symbol} nincs a figyelt instrumentumok között (add hozzá a figyelőlistához)"
        if not it["tradable"]:
            return f"{symbol} index: közvetlenül nem kereskedhető (használj ETF-et vagy határidőst)"
        if it["kind"] not in self.s.asset_classes and it["kind"] != "crypto":
            return f"{symbol}: a(z) {it['kind']} eszközosztály ki van kapcsolva (ASSET_CLASSES)"
        ok, why = self.broker.supports(symbol) if hasattr(self.broker, "supports") else (True, "")
        return None if ok else why

    async def add_watch(self, raw: str, who: str) -> dict:
        sym = normalize(raw)
        if not sym:
            raise ValueError("érvénytelen ticker")
        if "/" not in sym:
            missing = await self.market.validate_symbols([sym])
            if missing:
                raise ValueError(f"{sym}: nincs ilyen instrumentum (Yahoo-formátum: TSLA, SAP.DE, GC=F, EURUSD=X)")
        name = (self.market.meta(sym) if hasattr(self.market, "meta") else {}).get("name") or ""
        self.universe.add(sym, name, source="kézi")
        extra = self.watch_extra()
        if sym not in extra:
            self.store.set("watch_extra", extra + [sym])
        self._set_focus([sym] + self.focus)
        self.store.event("info", "watch", f"figyelőlistára került: {sym} {name} ({who})", sym)
        try:  # azonnali adat és elemzés, hogy ne kelljen a következő körre várni
            await self._market_symbol(sym)
            self.prices.update(await self.market.tickers([sym]))
        except (MarketError, ValueError) as e:
            log.warning("%s első adatletöltése sikertelen: %s", sym, e)
        return self.universe.get(sym)

    def remove_watch(self, sym: str, who: str) -> None:
        self.store.set("watch_extra", [x for x in self.watch_extra() if x != sym])
        self.store.event("info", "watch", f"lekerült a figyelőlistáról: {sym} ({who})", sym)
        self._set_focus([x for x in self.focus if x != sym])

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
        now_l = dt.datetime.now(self.tz)
        day_key, week_key = now_l.strftime("%Y-%m-%d"), now_l.strftime("%G-W%V")
        btc = self.price("BTC/USDT") or self.price("BTC-USD")
        if self.store.get("day_key") != day_key:
            self.store.set("day_key", day_key)
            self.store.set("day_start_equity", equity)
            self.store.set("day_start_btc", btc)
        if self.store.get("week_key") != week_key:
            self.store.set("week_key", week_key)
            self.store.set("week_start_equity", equity)
        if not self.store.get("demo_start") and btc:
            self.store.set("demo_start", {"ts": time.time(), "equity": equity, "btc": btc})  # a demó-értékelés kezdőpontja
        peak = max(float(self.store.get("peak_equity", equity) or equity), equity)
        self.store.set("peak_equity", peak)
        return Portfolio(equity=equity, cash=cash, exposure=exposure, positions=positions,
                         day_start_equity=float(self.store.get("day_start_equity", equity) or equity),
                         peak_equity=peak, halted=self.halted, paused=self.paused,
                         week_start_equity=float(self.store.get("week_start_equity", equity) or equity),
                         entries_today=self.store.entries_since(self.day_start()))

    def market_info(self, symbol: str) -> MarketInfo:
        p = self.prices.get(symbol) or {}
        a = (self.analysis.get(symbol) or {}).get("tf") or {}
        return MarketInfo(price=p.get("last") or 0.0, price_ts=p.get("ts") or 0.0, atr=a.get("atr"),
                          min_notional=self.min_notional.get(symbol, 10.0))

    def _market_closed(self, symbol: str) -> bool:
        """Nincs friss árfolyam: ugyanaz a határ, amelynél a kockázati kapu elutasítaná a nyitást."""
        return time.time() - ((self.prices.get(symbol) or {}).get("ts") or 0.0) > 300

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
            missing = await self.market.validate_symbols(self.pinned)
            if missing:
                self.pinned = [x for x in self.pinned if x not in missing]
                held = {p["symbol"] for p in self.store.open_positions()}
                for m in missing:
                    if m not in held:
                        self.universe.remove(m)
                self._set_focus(self.focus, quiet=True)
                self.store.event("error", "config", f"ezek az instrumentumok nem érhetők el ({self.market.exchange_id}): {', '.join(missing)}")
        except MarketError as e:
            self.store.event("warn", "market", f"a piaclista most nem tölthető le: {e}; a ciklus újrapróbálja")
        await self.broker.start()
        for o in self.store.orders_with_status("pending"):
            # leállás a küldés közben: élesben egyeztetni kell, papíron nem jött létre
            self.store.update_order(o["client_id"], status="unknown" if self.broker.is_live else "failed",
                                    error="újraindulás küldés közben")
        self._set_focus(self.focus, quiet=True)
        self.store.event("info", "start", f"elindult: {self.s.trading_mode} mód, {self.broker.name}, vezérlés: {self.mode}, "
                                          f"AI: {self.llm.provider if self.llm.enabled else 'ki – ' + self.llm.disabled_reason}")
        if not self.s.loops:
            return
        loops = [("market", self._market_step, self.s.market_seconds),
                 ("sentinel", self._sentinel_step, self.s.sentinel_seconds),
                 ("news", self._news_step, self.s.news_seconds)]
        if self.s.search_minutes > 0:
            loops.append(("search", self._search_step, self.s.search_minutes * 60))
        if self.s.scan_minutes > 0 and hasattr(self.market, "daily"):
            loops.append(("scan", self._scan_step, self.s.scan_minutes * 60))
        if self.s.all_listed and hasattr(self.market, "daily"):
            loops.append(("listings", self._listings_step, 6 * 3600))
        if self.s.autonomy_hours > 0:
            loops.append(("autonomy", self._autonomy_step, self.s.autonomy_hours * 3600))
        if self.broker.is_live:
            loops.append(("reconcile", self._reconcile_step, 60))
        if self.sniper is not None:
            loops.append(("sniper", self.sniper.step, self.s.sniper_seconds))
        if self.lab is not None:
            loops.append(("lab", self.lab.tick, 1800))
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
        if name == "scan":
            await asyncio.sleep(45)  # előbb töltődjön le a tőzsdei lista
        if name == "autonomy":
            await asyncio.sleep(420)  # legyen előbb szkennelés, hír és webes kép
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
        for sym in list(self.symbols):
            try:
                await self._market_symbol(sym)
            except MarketError as e:
                failed.append(f"{sym}: {e}")
                if not e.transient and sym not in {p["symbol"] for p in self.store.open_positions()}:
                    self.store.event("warn", "market", f"{sym} kikerül a fókuszból: {e}", sym)
                    self.universe.remove(sym)
                    self._set_focus([x for x in self.focus if x != sym])
        if failed and len(failed) == len(self.symbols):
            raise MarketError("; ".join(failed)[:400])
        if failed:
            log.warning("piaci adat hiba: %s", "; ".join(failed))

    async def _market_symbol(self, sym: str) -> None:
        tf = self.s.decision_tf
        tf_s = TIMEFRAME_SECONDS[tf]
        key = (sym, tf)
        if sym not in self.min_notional:
            try:
                self.min_notional[sym] = await self.broker.min_notional(sym)
            except BrokerError:
                self.min_notional[sym] = 10.0
        refresh = min(tf_s, 300) if "/" in sym else min(tf_s, 600)  # a Yahoo-t kíméljük
        if self._due(key, refresh) or key not in self.candles:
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
        watch = list(dict.fromkeys(self.symbols + [p["symbol"] for p in self.store.open_positions()]))
        self.prices.update({k: v for k, v in (await self.market.tickers(watch)).items()})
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
            tick_ts = (self.prices.get(sym) or {}).get("ts") or 0
            if time.time() - tick_ts > 600:
                # zárt (vagy késő) piac: az utolsó kereskedés óta nincs új adat, a "zuhanás" csak adatműtermék lenne
                self.sentinel_state[sym] = {"ready": False, "closed": True, "alert": None, "ts": time.time()}
                continue
            alert, stats = assess(self.candles.get((sym, "1m"), []), price or 0.0,
                                  self.s.crash_z, self.s.crash_drop_pct, self.s.pump_z)
            self.sentinel_state[sym] = {**stats, "alert": alert.__dict__ if alert else None, "ts": time.time()}
            if alert:
                await self._on_alert(sym, alert)
        opened = sorted(s for s in self._await_open if not self._market_closed(s))
        if opened:
            self._await_open.difference_update(opened)
            self.trigger("open", True, None, "kinyitott a piac, jelre váró papírok: " + ", ".join(opened))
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
        now_l = dt.datetime.now(self.tz)
        if now_l.hour >= 21 and self.store.get("report_day") != now_l.strftime("%Y-%m-%d"):
            self.store.set("report_day", now_l.strftime("%Y-%m-%d"))
            txt = self.daily_report(pf)
            self.store.event("info", "report", txt)
            self.notify(txt)

    def daily_report(self, pf) -> str:
        """Napi magyar összesítő a benchmarkkal (BTC megtartása) — a tudásbázis 7. pontja szerint."""
        start = pf.day_start_equity or pf.equity
        pnl = pf.equity - start
        btc0, btc = self.store.get("day_start_btc"), self.price("BTC/USDT") or self.price("BTC-USD")
        bench = f"{(btc / btc0 - 1):+.2%}" if btc0 and btc else "nincs adat"
        closed_today = self.store.closed_since(self.day_start())
        all_closed = self.store.closed_positions(500)
        wins = [c for c in all_closed if (c["pnl"] or 0) > 0]
        dd = pf.equity / pf.peak_equity - 1 if pf.peak_equity else 0
        lines = [f"📊 Napi összesítő ({dt.datetime.now(self.tz):%Y.%m.%d})",
                 f"Tőke: {start:,.2f} → {pf.equity:,.2f} USD ({pnl:+,.2f}, {pnl / start:+.2%}) díjak után".replace(",", " "),
                 f"Ugyanez idő alatt a BTC megtartása: {bench}",
                 f"Ma lezárt kötés: {len(closed_today)} · Nyerési arány összesen: "
                 + (f"{len(wins) / len(all_closed):.0%} ({len(all_closed)} kötésből)" if all_closed else "még nincs lezárt kötés"),
                 f"Visszaesés a csúcstól (drawdown): {dd:.1%}"]
        flt = self.store.events_since(self.day_start(), "filter")
        if flt:
            lines.append("Az AI-szűrő ma:")
            lines += [f"• {e['message']}" for e in flt[-6:]]
        return "\n".join(lines)

    def evaluation(self) -> dict:
        """Demó-értékelés a kill-kritérium szerint: van-e alapja éles pénznek."""
        s = self.s
        st = self.store.get("demo_start") or {}
        if not st:
            return {"status": "folyamatban", "reason": "még nincs kezdőpont (az első árfolyam után indul)"}
        days = (time.time() - st["ts"]) / 86400
        closed = [c for c in self.store.closed_positions(5000) if (c.get("closed_at") or 0) >= st["ts"]]
        eq_rows = self.store.equity_series(st["ts"])
        eq_now = eq_rows[-1]["equity"] if eq_rows else st["equity"]
        peak, mdd = st["equity"], 0.0
        for r in eq_rows:
            peak = max(peak, r["equity"])
            mdd = min(mdd, r["equity"] / peak - 1)
        ret = eq_now / st["equity"] - 1 if st["equity"] else 0
        btc = self.price("BTC/USDT") or self.price("BTC-USD")
        bench = btc / st["btc"] - 1 if btc and st.get("btc") else None
        checks = {
            "napok": {"value": round(days, 1), "need": s.demo_min_days, "ok": days >= s.demo_min_days},
            "lezart_kotesek": {"value": len(closed), "need": s.demo_min_trades, "ok": len(closed) >= s.demo_min_trades},
            "hozam_vs_btc": {"value": round(ret, 4), "bench": round(bench, 4) if bench is not None else None,
                             "ok": bench is not None and ret > bench},
            "max_drawdown": {"value": round(mdd, 4), "limit": -s.demo_max_drawdown, "ok": -mdd < s.demo_max_drawdown},
        }
        enough = checks["napok"]["ok"] and checks["lezart_kotesek"]["ok"]
        if not checks["max_drawdown"]["ok"]:
            status, why = "megbukott", "a visszaesés átlépte a határt: nincs éles pénz, újratervezés"
        elif not enough:
            status, why = "folyamatban", f"még {max(0, s.demo_min_days - days):.0f} nap és/vagy {max(0, s.demo_min_trades - len(closed))} lezárt kötés kell"
        elif checks["hozam_vs_btc"]["ok"]:
            status, why = "átment", "díjak után veri a BTC megtartását elfogadható visszaeséssel; élesben is csak elveszíthető összeggel"
        else:
            status, why = "megbukott", "díjak után nem veri a BTC megtartását: nincs éles pénz, újratervezés"
        return {"status": status, "reason": why, "since": st["ts"], "checks": checks}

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
                if hw - entry >= self.s.breakeven_atr * atr and stop < entry:
                    new_stop = entry * (1 + 2 * self.s.fee_rate)  # nullszaldó
                trail = hw - self.s.trail_atr * atr
                if hw - entry >= 2 * atr and trail > max(stop, new_stop or 0) + 0.25 * atr:
                    new_stop = trail
            else:
                if entry - lw >= self.s.breakeven_atr * atr and stop > entry:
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
            # Csak valódi összeomlásnál lépünk ki soron kívül: ha a 15 perces mozgás a döntési idősík ATR-jének
            # emergency_atr-szorosa. A percadatból számolt szigma egy nyugodt papírnál 0,6%-ra is riaszt, és az erre
            # adott stopszűkítés/kilépés a napi trendek nyerőit vágta le (visszateszt 2019–26: +13%/év helyett +5%).
            # A kisebb mozgás ellen a 20 mp-enként ellenőrzött sima és követő stop véd.
            move = abs(alert.drop15 if alert.kind == "crash" else alert.rise15) * price
            if alert.severity == "severe" and move >= self.s.emergency_atr * atr:
                await self.submit({"symbol": sym, "action": "CLOSE", "thesis": f"vészkiszállás: {alert.message}"}, "sentinel")
        if not repeat:
            self.trigger(alert.kind, True, sym, alert.message)

    # =============================================================================== hírek, keresés
    async def _news_step(self) -> None:
        added = await self.news.fetch_all()
        for item in self.news.trump_fast()[:3]:
            # Trump: azonnali riasztás és döntési kör (a kockázati szűrő látja a hírt), nem vár a ritkított AI-értékelésre
            self.store.event("critical", "trump", f"🇺🇸 Trump ({item['source']}): {item['title'][:300]}", None,
                             {"assets": item.get("assets")})
            self.notify(f"🇺🇸 Trump: {item['title'][:300]}", key=f"trump{item['id']}", min_gap_s=3600, urgent=True)
            self.trigger("news", True, None, f"Trump: {item['title'][:200]}")
        radar = self.news.radar_fast()
        for item in radar[:3]:
            # Radar: piacmozgató személyek (Musk, Powell, Xi, Saylor...) és katasztrófák, a háttérben, csendben;
            # csak a friss, piaci vonatkozású jelzés jut el riasztásig és döntési körig
            self.store.event("critical" if item["impact"] >= 0.8 else "warn", "radar",
                             f"📡 {item['who']}: {item['title'][:300]}", None, {"assets": item.get("assets")})
            self.notify(f"📡 {item['who']}: {item['title'][:300]}", key=f"radar{item['id']}", min_gap_s=3600,
                        urgent=item["impact"] >= 0.8)
        if radar and time.time() - self._last_radar_trigger >= 900:
            # radar miatt legfeljebb 15 percenként indul külön döntési kör (AI-keret, zajszűrés)
            self._last_radar_trigger = time.time()
            self.trigger("news", True, None, f"Radar – {radar[0]['who']}: {radar[0]['title'][:200]}")
        urgent = []
        if time.time() - self._last_triage >= (1200 if self.s.frugal else 0):  # takarékos módban 20 percenként
            urgent = await self.news.triage()
            self._last_triage = time.time()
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

    async def _listings_step(self) -> None:
        cache = self.store.get("listed_cache")
        if cache and time.time() - cache["ts"] < 20 * 3600:
            return
        async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0 (compatible; ai-trader/1.0)"}) as c:
            rows = await fetch_listed(c)
        self.store.set("listed_cache", {"ts": time.time(), "rows": rows})
        n = self.universe.load_listed(rows, self.s.asset_classes)
        self.store.event("info", "listings", f"tőzsdei lista frissítve: {len(rows)} papír, {n} új az univerzumban "
                                              f"(összesen {len(self.universe.items)})")

    async def _autonomy_step(self) -> None:
        await self.autonomy.cycle("ütemezett")

    async def _scan_step(self, force_full: bool = False) -> None:
        has_listed = any(it.get("tier") == "listed" for it in self.universe.items.values())
        full = has_listed and (force_full or time.time() - self._last_full_scan >= self.s.scan_full_hours * 3600)
        # a szabálymag csak longot nyit: shortjelölt ne vigyen el fókuszhelyet (ALLOW_SHORT a kézi és AI-döntésekre szól)
        shorts = self.s.allow_short and self.s.decision_mode == "ai"
        res = await run_scan(self.market, self.universe, self.news.mentions(12), self.always_focus(),
                             self.playbook.get("focus_size"), shorts, full=full)
        if full and not res.get("partial"):
            self._last_full_scan = time.time()
            self.store.set("last_full_scan", self._last_full_scan)
        self.last_scan = res
        self.store.set("last_scan", res)
        before = set(self.focus)
        self._set_focus(res["focus"])
        added = [x for x in self.focus if x not in before]
        self.store.event("info", "scan", f"szkenner{' (teljes lista)' if res.get('full') else ''}: {res['scanned']} instrumentum, "
                                         f"{res['seconds']} mp; új a fókuszban: {', '.join(added) or '–'}"
                                         + (f". Figyelem: {res['partial']}" if res.get("partial") else ""),
                         None, {"discovered": res["discovered"][:20]})
        if added:
            self.trigger("scan", False, None, "új instrumentumok a fókuszban: " + ", ".join(added))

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
        why = (self.last_scan or {}).get("why", {})
        for sym in self.symbols:
            a = self.analysis.get(sym)
            if not a:
                continue
            it = self.universe.get(sym) or {}
            tick = self.prices.get(sym) or {}
            fc = a["forecast"]
            fc_compact = {"available": fc.get("available"), "horizon_bars": fc.get("horizon_bars"),
                          "range_1sigma": fc.get("range_1sigma"), "reason": fc.get("reason"),
                          "targets": {k: {x: v.get(x) for x in ("p", "base_rate", "quality")} for k, v in (fc.get("targets") or {}).items()}}
            markets[sym] = {"name": it.get("name"), "kind": it.get("kind"),
                            "market_open": bool(tick.get("ts") and now - tick["ts"] < 1800),
                            "tradable_reason": self.tradable_reason(sym),
                            "why_in_focus": why.get(sym), "tf": a["tf"], "context": a["context"], "forecast": fc_compact,
                            "sentinel": {k: v for k, v in (self.sentinel_state.get(sym) or {}).items() if k in ("z5", "drop15", "alert")},
                            "price": tick.get("last"), "change_24h_pct": tick.get("change_24h")}
        scan = self.last_scan or {}
        scan_view = [{k: r.get(k) for k in ("symbol", "name", "kind", "price", "ret_1d", "ret_20d", "ret_60d", "trend_up",
                                             "breakout", "breakdown", "unusual_z", "score", "bias")} for r in (scan.get("top") or [])[:25]]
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
            "limits": {**{k: v for k, v in self.playbook.values().items() if k != "focus_size"},
                       "max_position_pct": self.s.max_position_pct, "allow_short": self.s.allow_short,
                       "fee_rate": self.s.fee_rate},
            "markets": markets,
            "market_scan": {"age_min": int((now - scan["ts"]) / 60) if scan.get("ts") else None,
                            "scanned": scan.get("scanned"), "top": scan_view, "macro": scan.get("macro", {})},
            "news": self.news.digest(12, 20),
            "web_research": self.researcher.latest(8),
            "recent_decisions": recent,
            "closed_trades": closed,
            "lessons": [x["text"] for x in self.store.lessons(15)],
            "my_strategy_notes": self.playbook.notes(),
            "my_watchlist": {k: v["why"] for k, v in self.autonomy.ai_watch().items()},
        }

    async def run_decision(self, triggers: list[dict]) -> dict:
        async with self._decision_lock:
            ctx = await self.build_context(triggers)
            data, meta = await self.brain.decide(ctx, list(ctx["markets"].keys()) or self.symbols)
            reqs = [x for x in (normalize(r) for r in data.get("focus_requests", [])) if x][:6]
            if reqs:
                ok = [r for r in reqs if self.universe.get(r) is not None]
                for r in reqs:
                    if r not in ok and "/" not in r:
                        try:
                            if not await self.market.validate_symbols([r]):
                                self.universe.add(r, (self.market.meta(r) if hasattr(self.market, "meta") else {}).get("name", ""),
                                                  source="AI")
                                ok.append(r)
                        except MarketError:
                            pass
                self.store.set("claude_focus", {"ts": time.time(), "symbols": ok})
                self._set_focus(self.focus + ok)
            self._last_decision_ts = time.time()
            nxt = [d["next_check_minutes"] for d in data["decisions"] if d.get("next_check_minutes")]
            self._next_check_ts = time.time() + min(nxt) * 60 if nxt and meta["source"] == "ai" else 0.0
            did = self.store.add_decision(triggers, meta["source"], meta["model"], data["market_view"], data, meta["cost_usd"])
            for lesson in data.get("lessons", []):
                self.store.add_lesson(lesson)
            acts = [d for d in data["decisions"] if d["action"] != "HOLD"]
            label = {"ai": "AI", "filter": "szabálymag + AI-szűrő"}.get(meta["source"], "szabályalapú")
            no_ai = meta["source"] == "filter" and not meta.get("ai_configured", True)
            if no_ai:
                label = "szabálymag (AI-szűrő nélkül)"
            for v in ([] if no_ai else meta.get("verdicts", [])):
                word = {"ENGED": "engedte", "CSOKKENT": f"csökkentette ({v['reduce_pct']:.0f}%)", "VETO": "megvétózta"}[v["verdict"]]
                self.store.event("info", "filter", f"{v['symbol']}: az AI-szűrő {word} — {v['reason']}", v["symbol"])
            summary = ", ".join(f"{d['symbol']} {ACTION_HU[d['action']]}" for d in acts) or "minden piacon tartás"
            self.store.event("info", "decision", f"{label} döntés: {summary}", None,
                             {"decision_id": did, "note": meta["note"], "cost_usd": round(meta["cost_usd"], 4)})
            results = []
            for d in acts:
                if meta["source"] != "ai" and d["action"] in ENTRY and self._market_closed(d["symbol"]):
                    self._await_open.add(d["symbol"])  # nyitáskor azonnal új döntési kör indul (_sentinel_step)
                    results.append({"id": None, "status": "waiting", "reason": f"{d['symbol']}: zárt piac, nyitáskor újra döntök"})
                    continue
                results.append(await self.submit(d, "ai" if meta["source"] == "ai" else "rules", decision_id=did))
            return {"decision_id": did, "source": meta["source"], "market_view": data["market_view"],
                    "decisions": data["decisions"], "results": results, "note": meta["note"]}

    # =============================================================================== javaslat → végrehajtás
    def _correlated_with(self, sym: str, side: str, positions: list[dict]) -> str | None:
        """Azonos irányú, szinte együtt mozgó nyitott pozíció: ugyanarra a kockázatra dupla méret lenne."""
        tf = self.s.decision_tf
        mine = self.candles.get((sym, tf))
        if self.s.max_correlation >= 1 or not mine:
            return None
        for pos in positions:
            other = self.candles.get((pos["symbol"], tf))
            if pos["symbol"] == sym or pos["side"] != side or not other:
                continue
            c = correlation(mine, other, bucket_ms=max(TIMEFRAME_SECONDS[tf], 1) * 1000)
            if c is not None and c > self.s.max_correlation:
                return f"{sym}: szinte együtt mozog a nyitott {pos['symbol']} pozícióval (korreláció {c:.2f}); dupla kockázat lenne"
        return None

    async def evaluate(self, p: dict, source: str):
        pf = await self.portfolio(fresh_cash=True)
        action = p.get("action")
        if action in ENTRY:
            why = self.tradable_reason(p.get("symbol", ""))
            if why:
                return Verdict(False, why)
            if source in ("ai", "rules"):
                twin = self._correlated_with(p.get("symbol", ""), "long" if action == "OPEN_LONG" else "short", pf.positions)
                if twin:
                    return Verdict(False, twin)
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
