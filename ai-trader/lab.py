"""Stratégia-verseny: 100 napos próbaidőszak.

Öt stratégia fut ugyanazon a 100 napon, párhuzamosan, mindegyik a saját papírszámláján, így ugyanazt
a piacot kapják, és az eredményük összehasonlítható. A kért 20 naponkénti váltás a "szakasz": minden
stratégiának van egy 20 napos szakasza, amikor ő az "aktív", és annak az eredménye külön is látszik.
A győztes a teljes 100 nap hozama alapján dől el.

  1. trend     – a fő bot: trendkövetés (20 napos kitörés, EMA200) + AI-szűrő, a saját 10 000 $-os számláján
  2. momentum  – idősoros momentum: a legerősebb 6 havi hozamú piacok, ha az éves hozam is pozitív; heti átsúlyozás
  3. revert    – visszarendeződés: RSI(2) < 10 emelkedő (SMA200 feletti) piacon, kiszállás az SMA5 fölött
  4. news      – AI-hír és Trump/hírradar: erős pozitív, AI által értékelt hírre vesz, ha a trend egyetért
  5. meme      – memecoin-vadász: a sniper külön számlája

Papírpénz. A szimulált stratégiák (2–4) díjjal és csúszással számolnak (oldalanként 0,15%).
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

log = logging.getLogger("lab")

DAY = 86400.0
TRIAL_DAYS = 100
PHASE_DAYS = 20
ORDER = ["trend", "momentum", "revert", "news", "meme"]
INFO = {
    "trend": ("Trendkövetés + AI-szűrő", "A fő bot: napi 20 napos kitörés, csak a 200 napos átlag felett; az AI vétózhat; "
              "követő stop 4×ATR. Minden piacon."),
    "momentum": ("Momentum", "A legerősebb 6 havi hozamú 5 piac, ha az éves hozam is pozitív. Hetente átsúlyoz; "
                 "-15% vészstop. (Moskowitz–Ooi–Pedersen: idősoros momentum.)"),
    "revert": ("Visszarendeződés", "Emelkedő piacon (SMA200 felett) vesz, ha az RSI(2) 10 alá esik; eladja, ha az ár az "
               "5 napos átlag fölé ér, vagy 10 nap után. Stop 2,5×ATR. (Connors RSI-2.)"),
    "news": ("AI-hír + Trump-radar", "Erős pozitív, AI által értékelt hírre vesz (hatás ≥ 0,6, hangulat ≥ +0,3), ha az ár "
             "az 50 napos átlag felett van; negatív hírre vagy 5 nap után kiszáll; piaci pánikhírre mindent zár."),
    "meme": ("Memecoin-vadász", "Friss DEX-párok Solanán, Base-en, ETH-on, BSC-n: szerződés-, holder-, LP-szűrő, "
             "stop -30%, 2×-nél fele el, követő stop. Saját 1000 $-os számla."),
}
UNIVERSE = ["SPY", "QQQ", "IWM", "TLT", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA",
            "GC=F", "CL=F", "EURUSD=X", "BTC/USDT", "ETH/USDT", "SOL/USDT"]
BENCH = {"BTC": "BTC/USDT", "SPY": "SPY"}
SIM = ("momentum", "revert", "news")
START_USD = 10_000.0
COST = 0.0015           # díj + csúszás oldalanként
WEIGHT = 0.18           # egy pozíció a számla 18%-a
MAX_POS = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS lab_books (strat TEXT PRIMARY KEY, cash REAL NOT NULL, start REAL NOT NULL);
CREATE TABLE IF NOT EXISTS lab_pos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, strat TEXT NOT NULL, symbol TEXT NOT NULL, qty REAL NOT NULL,
  entry REAL NOT NULL, stop REAL, high REAL, opened_at REAL NOT NULL, reason TEXT);
CREATE TABLE IF NOT EXISTS lab_trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT, strat TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
  ts REAL NOT NULL, price REAL NOT NULL, qty REAL NOT NULL, pnl REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS lab_equity (ts REAL NOT NULL, strat TEXT NOT NULL, equity REAL NOT NULL, ret REAL NOT NULL);
CREATE INDEX IF NOT EXISTS lab_equity_ts ON lab_equity(ts);
"""


# ============================================================================ indikátorok (tiszta függvények)
def sma(v: list[float], n: int) -> float | None:
    return sum(v[-n:]) / n if len(v) >= n else None


def ema(v: list[float], n: int) -> float | None:
    if len(v) < n:
        return None
    k, e = 2 / (n + 1), sum(v[:n]) / n
    for x in v[n:]:
        e = x * k + e * (1 - k)
    return e


def rsi(v: list[float], n: int = 2) -> float | None:
    if len(v) < n + 20:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = v[i] - v[i - 1]
        gains, losses = gains + max(d, 0), losses + max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(v)):
        d = v[i] - v[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def atr(rows: list[list[float]], n: int = 14) -> float | None:
    if len(rows) < n + 1:
        return None
    trs = [max(r[2] - r[3], abs(r[2] - p[4]), abs(r[3] - p[4])) for p, r in zip(rows[:-1], rows[1:])]
    return sum(trs[-n:]) / n


def ret(v: list[float], n: int) -> float | None:
    return v[-1] / v[-1 - n] - 1 if len(v) > n and v[-1 - n] > 0 else None


def momentum_pick(closes: dict[str, list[float]], k: int = MAX_POS) -> list[str]:
    """A legerősebb 6 havi hozamú piacok, amelyeknek az éves (ha nincs, a 6 havi) hozama pozitív."""
    scored = []
    for s, c in closes.items():
        r6 = ret(c, 126)
        r12 = ret(c, 252) if len(c) > 252 else r6
        if r6 is not None and r12 is not None and r6 > 0 and r12 > 0:
            scored.append((r6, s))
    return [s for _, s in sorted(scored, reverse=True)[:k]]


def revert_entry(c: list[float]) -> bool:
    s200, r2 = sma(c, 200), rsi(c, 2)
    return s200 is not None and r2 is not None and c[-1] > s200 and r2 < 10


def revert_exit(c: list[float]) -> bool:
    s5 = sma(c, 5)
    return s5 is not None and c[-1] > s5


def phase_of(start: float, now: float) -> tuple[int, float]:
    """(szakasz indexe 0..4, eltelt napok)."""
    days = max(0.0, (now - start) / DAY)
    return min(len(ORDER) - 1, int(days // PHASE_DAYS)), days


# ============================================================================ a verseny
@dataclass
class Feed:
    rows: list[list[float]]   # lezárt napi gyertyák
    price: float              # friss ár (a formálódó gyertya záróára)
    ts: float


class Lab:
    def __init__(self, store, market, notify: Callable | None = None,
                 main_equity: Callable[[], Awaitable[float]] | None = None,
                 meme_equity: Callable[[], float] | None = None,
                 news_fn: Callable[[], tuple[dict, bool]] | None = None):
        self.store, self.market = store, market
        self.notify = notify or (lambda *a, **k: None)
        self.main_equity, self.meme_equity, self.news_fn = main_equity, meme_equity, news_fn
        self.feeds: dict[str, Feed] = {}
        self.bad: dict[str, float] = {}       # ticker → eddig nem kérjük újra (nem elérhető)
        self.last_error = ""
        self._lock = asyncio.Lock()
        with store.transaction():
            for stmt in SCHEMA.strip().split(";"):
                if stmt.strip():
                    store._exec(stmt)

    # ------------------------------------------------------------------ indítás / állapot
    @property
    def start(self) -> float | None:
        return self.store.get("lab_start")

    async def begin(self, who: str) -> dict:
        """A 100 napos próbaidőszak (újra)indítása: minden szimulált számla 10 000 $-ról indul."""
        async with self._lock:
            main = await self._main_eq()
            meme = self._meme_eq()
            with self.store.transaction():
                for t in ("lab_books", "lab_pos", "lab_trades", "lab_equity"):
                    self.store._exec(f"DELETE FROM {t}")
                for s in SIM:
                    self.store._exec("INSERT INTO lab_books(strat, cash, start) VALUES (?,?,?)", (s, START_USD, START_USD))
                now = time.time()
                self.store.set("lab_start", now)
                self.store.set("lab_main_start", main)
                self.store.set("lab_meme_start", meme)
                self.store.set("lab_phase_seen", 0)
                self.store.set("lab_done", "")
                self.store.set("lab_bench_start", {})
                self.store.set("lab_mom_rebalance", 0)
            await self._refresh(list(BENCH.values()))
            self.store.set("lab_bench_start", {k: self.feeds[s].price for k, s in BENCH.items() if s in self.feeds})
            msg = (f"🏁 Stratégia-verseny indult ({who}): 100 nap, 5 stratégia párhuzamosan; 20 naponként új szakasz. "
                   f"1. szakasz: {INFO[ORDER[0]][0]}")
            self.store.event("info", "lab", msg)
            self.notify(msg, key="lab_start")
        await self.step()
        return {"ok": True, "start": self.start}

    async def _main_eq(self) -> float:
        try:
            return float(await self.main_equity()) if self.main_equity else 0.0
        except Exception as e:
            log.warning("fő számla értéke nem elérhető: %s", e)
            return float(self.store.get("lab_last_main") or 0.0)

    def _meme_eq(self) -> float:
        try:
            return float(self.meme_equity()) if self.meme_equity else 0.0
        except Exception:
            return 0.0

    # ------------------------------------------------------------------ adatok
    async def _refresh(self, symbols: list[str], max_new: int = 99) -> None:
        now, new = time.time(), 0
        for s in symbols:
            if now < self.bad.get(s, 0):
                continue
            f = self.feeds.get(s)
            if f and now - f.ts < 50 * 60:
                continue
            if not f:
                if new >= max_new:
                    continue
                new += 1
            try:
                rows = await self.market.ohlcv(s, "1d", 300, closed_only=False)
            except Exception as e:
                self.bad[s] = now + 6 * 3600
                log.info("verseny: %s nem elérhető (%s)", s, e)
                continue
            if len(rows) < 30:
                self.bad[s] = now + 6 * 3600
                continue
            last = rows[-1]
            forming = last[0] / 1000 + DAY > now
            closed = rows[:-1] if forming else rows
            self.feeds[s] = Feed(closed, float(last[4]), now)

    def price(self, s: str) -> float | None:
        f = self.feeds.get(s)
        return f.price if f and f.price > 0 and math.isfinite(f.price) else None

    # ------------------------------------------------------------------ számlák
    def book(self, strat: str) -> dict:
        return self.store._one("SELECT * FROM lab_books WHERE strat=?", (strat,)) or {"cash": START_USD, "start": START_USD}

    def positions(self, strat: str) -> list[dict]:
        return self.store._all("SELECT * FROM lab_pos WHERE strat=? ORDER BY opened_at", (strat,))

    def equity(self, strat: str) -> float:
        b = self.book(strat)
        return b["cash"] + sum(p["qty"] * (self.price(p["symbol"]) or p["entry"]) for p in self.positions(strat))

    def _buy(self, strat: str, s: str, reason: str, stop: float | None = None) -> bool:
        px = self.price(s)
        if not px or any(p["symbol"] == s for p in self.positions(strat)) or len(self.positions(strat)) >= MAX_POS:
            return False
        eq, b = self.equity(strat), self.book(strat)
        size = min(eq * WEIGHT, b["cash"] / (1 + COST))
        if size < 50:
            return False
        fill = px * (1 + COST)
        qty = size / fill
        with self.store.transaction():
            self.store._exec("UPDATE lab_books SET cash=cash-? WHERE strat=?", (qty * fill, strat))
            self.store._exec("INSERT INTO lab_pos(strat, symbol, qty, entry, stop, high, opened_at, reason) VALUES (?,?,?,?,?,?,?,?)",
                             (strat, s, qty, fill, stop, px, time.time(), reason[:200]))
            self.store._exec("INSERT INTO lab_trades(strat, symbol, side, ts, price, qty, pnl, reason) VALUES (?,?,?,?,?,?,?,?)",
                             (strat, s, "BUY", time.time(), fill, qty, None, reason[:200]))
        return True

    def _sell(self, strat: str, p: dict, reason: str) -> None:
        px = self.price(p["symbol"]) or p["entry"]
        fill = px * (1 - COST)
        pnl = (fill - p["entry"]) * p["qty"]
        with self.store.transaction():
            self.store._exec("UPDATE lab_books SET cash=cash+? WHERE strat=?", (p["qty"] * fill, strat))
            self.store._exec("DELETE FROM lab_pos WHERE id=?", (p["id"],))
            self.store._exec("INSERT INTO lab_trades(strat, symbol, side, ts, price, qty, pnl, reason) VALUES (?,?,?,?,?,?,?,?)",
                             (strat, p["symbol"], "SELL", time.time(), fill, p["qty"], pnl, reason[:200]))

    def _held_days(self, p: dict) -> float:
        return (time.time() - p["opened_at"]) / DAY

    def _exited_recently(self, strat: str, s: str, hours: float = 20) -> bool:
        return bool(self.store._one("SELECT id FROM lab_trades WHERE strat=? AND symbol=? AND side='SELL' AND ts>=?",
                                    (strat, s, time.time() - hours * 3600)))

    # ------------------------------------------------------------------ stratégiák
    def _momentum(self) -> None:
        closes = {s: [r[4] for r in self.feeds[s].rows] for s in UNIVERSE if s in self.feeds}
        held = {p["symbol"]: p for p in self.positions("momentum")}
        for s, p in held.items():  # vészstop minden körben
            px = self.price(s)
            if px and px <= p["entry"] * 0.85:
                self._sell("momentum", p, "vészstop -15%")
        if time.time() - float(self.store.get("lab_mom_rebalance") or 0) < 5 * DAY:
            return
        pick = momentum_pick(closes)
        for s, p in {q["symbol"]: q for q in self.positions("momentum")}.items():
            if s not in pick:
                self._sell("momentum", p, "kiesett a legerősebb 5 közül")
        for s in pick:
            self._buy("momentum", s, f"6 havi hozam {ret(closes[s], 126):+.0%}, a legerősebbek között")
        self.store.set("lab_mom_rebalance", time.time())

    def _revert(self) -> None:
        for p in self.positions("revert"):
            f = self.feeds.get(p["symbol"])
            px = self.price(p["symbol"])
            if not f or not px:
                continue
            c = [r[4] for r in f.rows]
            if p["stop"] and px <= p["stop"]:
                self._sell("revert", p, "stop (2,5×ATR)")
            elif revert_exit(c):
                self._sell("revert", p, "visszatért az 5 napos átlag fölé")
            elif self._held_days(p) >= 10:
                self._sell("revert", p, "10 napos időkorlát")
        for s in UNIVERSE:
            f = self.feeds.get(s)
            if not f or self._exited_recently("revert", s):
                continue
            c = [r[4] for r in f.rows]
            if revert_entry(c):
                a = atr(f.rows) or f.price * 0.02
                self._buy("revert", s, f"RSI(2) {rsi(c, 2):.0f} emelkedő trendben", stop=f.price - 2.5 * a)

    async def _news(self) -> None:
        if not self.news_fn:
            return
        mentions, riskoff = self.news_fn()
        if riskoff:
            for p in self.positions("news"):
                self._sell("news", p, "piaci pánikhír (radar/AI): minden zárva")
            return
        for p in self.positions("news"):
            m, px, f = mentions.get(p["symbol"]), self.price(p["symbol"]), self.feeds.get(p["symbol"])
            if not px:
                continue
            a = (atr(f.rows) if f else None) or px * 0.02
            if px > (p["high"] or 0):
                self.store._exec("UPDATE lab_pos SET high=? WHERE id=?", (px, p["id"]))
                p["high"] = px
            trail = (p["high"] or px) - 3 * a
            if m and m["sentiment"] <= -0.3 and m["impact"] >= 0.4:
                self._sell("news", p, f"negatív hír: {m['title'][:120]}")
            elif px <= max(p["stop"] or 0, trail):
                self._sell("news", p, "stop / követő stop")
            elif self._held_days(p) >= 5:
                self._sell("news", p, "5 napos időkorlát")
        cands = sorted(((m["impact"], s, m) for s, m in mentions.items()
                        if m["impact"] >= 0.6 and m["sentiment"] >= 0.3), reverse=True)[:6]
        await self._refresh([s for _, s, _ in cands], max_new=3)
        for _, s, m in cands:
            f = self.feeds.get(s)
            if not f or self._exited_recently("news", s, 48):
                continue
            c = [r[4] for r in f.rows]
            e50 = ema(c, 50)
            if e50 and f.price > e50:
                a = atr(f.rows) or f.price * 0.02
                self._buy("news", s, f"hír (hatás {m['impact']:.1f}, hangulat {m['sentiment']:+.1f}): {m['title'][:120]}",
                          stop=f.price - 2 * a)

    # ------------------------------------------------------------------ fő ciklus
    async def tick(self) -> None:
        """A motor ciklusa: első indításkor elindítja a 100 napos próbaidőt, utána fél óránként lép."""
        if not self.start:
            await self.begin("automatikus indulás")
        else:
            await self.step()

    async def step(self) -> None:
        if not self.start:
            return
        async with self._lock:
            held = {p["symbol"] for p in self.store._all("SELECT symbol FROM lab_pos")}
            await self._refresh(sorted(set(UNIVERSE) | held | set(BENCH.values())))
            errors = []
            for name, fn in (("momentum", self._momentum), ("revert", self._revert)):
                try:
                    fn()
                except Exception as e:  # egy stratégia hibája ne állítsa le a többit
                    errors.append(f"{name}: {e}")
                    log.exception("verseny: %s hiba", name)
            try:
                await self._news()
            except Exception as e:
                errors.append(f"news: {e}")
                log.exception("verseny: news hiba")
            self.last_error = "; ".join(errors)
            await self._snapshot()
            self._phase_check()

    def returns(self) -> dict[str, dict]:
        out = {}
        for s in SIM:
            b = self.book(s)
            eq = self.equity(s)
            out[s] = {"equity": eq, "start": b["start"], "ret": eq / b["start"] - 1}
        return out

    async def _snapshot(self) -> None:
        now = time.time()
        rows = self.returns()
        main, m0 = await self._main_eq(), float(self.store.get("lab_main_start") or 0)
        if main:
            self.store.set("lab_last_main", main)
        rows["trend"] = {"equity": main, "start": m0, "ret": main / m0 - 1 if m0 else 0.0}
        meme, me0 = self._meme_eq(), float(self.store.get("lab_meme_start") or 0)
        rows["meme"] = {"equity": meme, "start": me0, "ret": meme / me0 - 1 if me0 else 0.0}
        b0 = self.store.get("lab_bench_start") or {}
        for k, s in BENCH.items():
            if b0.get(k) and self.price(s):
                rows["bench_" + k] = {"equity": self.price(s), "start": b0[k], "ret": self.price(s) / b0[k] - 1}
        last = self.store._one("SELECT MAX(ts) t FROM lab_equity")["t"] or 0
        if now - last >= 55 * 60:
            with self.store.transaction():
                for k, r in rows.items():
                    self.store._exec("INSERT INTO lab_equity(ts, strat, equity, ret) VALUES (?,?,?,?)",
                                     (now, k, r["equity"], r["ret"]))
        self._last_rows = rows

    def _phase_check(self) -> None:
        idx, days = phase_of(self.start, time.time())
        seen = int(self.store.get("lab_phase_seen") or 0)
        if days >= TRIAL_DAYS and not self.store.get("lab_done"):
            board = self.board()
            win = board[0]
            msg = (f"🏆 Vége a 100 napos próbaidőnek. Győztes: {INFO[win['key']][0]} ({win['ret'] * 100:+.1f}%). "
                   + " · ".join(f"{INFO[b['key']][0]} {b['ret'] * 100:+.1f}%" for b in board[1:]))
            self.store.set("lab_done", win["key"])
            self.store.event("critical", "lab", msg)
            self.notify(msg, key="lab_done", urgent=True)
        elif idx > seen:
            self.store.set("lab_phase_seen", idx)
            msg = (f"🔄 Stratégia-verseny: {idx + 1}. szakasz ({idx * PHASE_DAYS + 1}–{(idx + 1) * PHASE_DAYS}. nap), aktív: "
                   f"{INFO[ORDER[idx]][0]}. Állás: " + " · ".join(f"{INFO[b['key']][0]} {b['ret'] * 100:+.1f}%" for b in self.board()))
            self.store.event("info", "lab", msg)
            self.notify(msg, key=f"lab_phase{idx}")

    def board(self) -> list[dict]:
        rows = getattr(self, "_last_rows", None) or {}
        out = [{"key": k, "ret": (rows.get(k) or {}).get("ret", 0.0)} for k in ORDER]
        return sorted(out, key=lambda r: -r["ret"])

    def _window_ret(self, key: str, i: int) -> dict:
        a = self.start + i * PHASE_DAYS * DAY
        b = a + PHASE_DAYS * DAY
        first = self.store._one("SELECT ret FROM lab_equity WHERE strat=? AND ts>=? AND ts<? ORDER BY ts LIMIT 1", (key, a, b))
        last = self.store._one("SELECT ret FROM lab_equity WHERE strat=? AND ts>=? AND ts<? ORDER BY ts DESC LIMIT 1", (key, a, b))
        if not first or not last:
            return {"from": a, "to": b, "ret": None}
        return {"from": a, "to": b, "ret": (1 + last["ret"]) / (1 + first["ret"]) - 1}

    def state(self) -> dict:
        if not self.start:
            return {"started": False, "info": {k: {"name": v[0], "desc": v[1]} for k, v in INFO.items()}, "order": ORDER}
        now = time.time()
        idx, days = phase_of(self.start, now)
        rows = getattr(self, "_last_rows", None) or {}
        strats = []
        for i, k in enumerate(ORDER):
            r = rows.get(k) or {}
            if k in SIM:
                trades = self.store._all("SELECT * FROM lab_trades WHERE strat=? ORDER BY ts DESC LIMIT 30", (k,))
                sells = [t for t in self.store._all("SELECT pnl FROM lab_trades WHERE strat=? AND side='SELL'", (k,))]
                opens = [{"symbol": p["symbol"], "entry": p["entry"], "price": self.price(p["symbol"]),
                          "pnl": ((self.price(p["symbol"]) or p["entry"]) - p["entry"]) * p["qty"], "since": p["opened_at"],
                          "reason": p["reason"]} for p in self.positions(k)]
                stats = {"closed": len(sells), "wins": sum(1 for t in sells if (t["pnl"] or 0) > 0)}
            else:
                trades, opens, stats = [], [], {}
            strats.append({"key": k, "name": INFO[k][0], "desc": INFO[k][1], "phase": i, "active": i == idx and days < TRIAL_DAYS,
                           "equity": r.get("equity"), "start": r.get("start"), "ret": r.get("ret"),
                           "window": self._window_ret(k, i), "open": opens, "trades": trades, **stats})
        curves = {}
        for row in self.store._all("SELECT ts, strat, ret FROM lab_equity WHERE ts>=? ORDER BY ts", (self.start,)):
            curves.setdefault(row["strat"], []).append([int(row["ts"]), round(row["ret"] * 100, 3)])
        bench = {k[6:]: v for k, v in rows.items() if k.startswith("bench_")}
        return {"started": True, "start": self.start, "now": now, "day": days, "days": TRIAL_DAYS, "phase_days": PHASE_DAYS,
                "phase": idx, "active": ORDER[idx] if days < TRIAL_DAYS else None, "done": self.store.get("lab_done") or "",
                "strategies": strats, "board": self.board(), "bench": bench, "curves": curves, "error": self.last_error,
                "universe": UNIVERSE, "loaded": sorted(self.feeds)}

    def summary(self) -> str:
        if not self.start:
            return "Stratégia-verseny: nem fut."
        idx, days = phase_of(self.start, time.time())
        return (f"Stratégia-verseny (100 nap, 5 stratégia párhuzamosan, papír): {days:.1f}. nap, aktív szakasz: "
                f"{INFO[ORDER[idx]][0]}. Állás: " + ", ".join(f"{INFO[b['key']][0]} {b['ret'] * 100:+.2f}%" for b in self.board()))
