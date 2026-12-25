"""Piacszkenner: a teljes univerzum (több száz részvény, ETF, áru, deviza, kripto) rangsorolása.

Claude nem tud óránként 400 instrumentumot mélyen elemezni (költség és figyelem), ezért két szint van:
1. a szkenner olcsó, átlátható mérőszámokkal rangsorol mindent (lendület, trend, kitörés, szokatlan mozgás,
   hírek), és kiválasztja a fókuszlistát;
2. a fókuszlista minden tagja teljes elemzést kap (órás gyertyák, előrejelző, villámriasztó), és ezekről
   dönt Claude. A nyitott pozíciók és a kitűzött instrumentumok mindig a fókuszban maradnak.
"""
from __future__ import annotations

import math
import time

import numpy as np

KIND_CAP = {"stock": 9, "etf": 3, "future": 3, "forex": 2, "crypto": 3}
SCAN_SLOTS = 12  # ennyi hely mindig a szkenner friss jelöltjeié, bármennyi a kitűzött / figyelt instrumentum


def entry_ready(r: dict) -> bool:
    """Közel áll a szabálymag belépéséhez: 20 napos kitörés emelkedő trendben, nem túlvetten (a pontos jelet a brain adja)."""
    return bool(r.get("breakout") and r.get("trend_up") and (r.get("rsi") or 50) < 80)


def _ret(c: np.ndarray, n: int) -> float | None:
    return float(c[-1] / c[-1 - n] - 1) if len(c) > n and c[-1 - n] > 0 else None


def _rsi(c: np.ndarray, n: int = 14) -> float | None:
    if len(c) <= n + 1:
        return None
    d = np.diff(c[-(n * 5):])
    up = np.clip(d, 0, None)
    dn = np.clip(-d, 0, None)
    au, ad = up[-n:].mean(), dn[-n:].mean()
    return 100.0 if ad == 0 else float(100 - 100 / (1 + au / ad))


def metrics(closes: list[float]) -> dict | None:
    c = np.asarray([x for x in closes if x and x > 0], dtype=float)
    if len(c) < 60:
        return None
    lr = np.diff(np.log(c))
    vol20 = float(np.std(lr[-20:])) or 1e-6
    sma50 = float(c[-50:].mean())
    sma100 = float(c[-100:].mean()) if len(c) >= 100 else None
    prev20 = c[-21:-1]
    m = {
        "price": float(c[-1]),
        "ret_1d": _ret(c, 1), "ret_5d": _ret(c, 5), "ret_20d": _ret(c, 20), "ret_60d": _ret(c, 60),
        "vol20": vol20,
        "unusual_z": (_ret(c, 1) or 0) / vol20,
        "trend_up": bool(c[-1] > sma50 and (sma100 is None or sma50 > sma100)),
        "trend_down": bool(c[-1] < sma50 and (sma100 is None or sma50 < sma100)),
        "breakout": bool(c[-1] >= prev20.max()),
        "breakdown": bool(c[-1] <= prev20.min()),
        "rsi": _rsi(c),
        "from_high": float(c[-1] / c[-126:].max() - 1),
    }
    return m


def _z(values: list[float | None]) -> list[float]:
    arr = np.array([v if v is not None and math.isfinite(v) else np.nan for v in values], dtype=float)
    mu, sd = np.nanmean(arr), np.nanstd(arr)
    if not math.isfinite(sd) or sd == 0:
        return [0.0] * len(values)
    return [float(np.clip((x - mu) / sd, -3, 3)) if math.isfinite(x) else 0.0 for x in arr]


def score(rows: list[dict], news: dict[str, dict], allow_short: bool) -> list[dict]:
    """Keresztmetszeti pontozás. A lendületet a volatilitáshoz mérjük (különben a legvadabb instrumentum nyerne)."""
    if not rows:
        return []
    z20 = _z([(r["ret_20d"] or 0) / (r["vol20"] * math.sqrt(20)) for r in rows])
    z60 = _z([(r["ret_60d"] or 0) / (r["vol20"] * math.sqrt(60)) if r["ret_60d"] is not None else None for r in rows])
    for r, a, b in zip(rows, z20, z60):
        n = news.get(r["symbol"]) or {}
        nb = float(n.get("impact", 0)) * float(n.get("sentiment", 0))
        rsi = r["rsi"] or 50
        long_s = 0.4 * a + 0.3 * b + 0.5 * r["breakout"] + 0.4 * r["trend_up"] + 1.2 * nb - 0.6 * (rsi > 80)
        short_s = -0.4 * a - 0.3 * b + 0.5 * r["breakdown"] + 0.4 * r["trend_down"] - 1.2 * nb - 0.6 * (rsi < 20)
        attention = min(abs(r["unusual_z"]), 6) / 3 + float(n.get("impact", 0))
        r["score_long"] = round(long_s, 3)
        r["score_short"] = round(short_s, 3)
        r["attention"] = round(attention, 3)
        best = max(long_s, short_s) if allow_short else long_s
        r["score"] = round(best + 0.35 * attention, 3)
        r["bias"] = "long" if (long_s >= short_s or not allow_short) else "short"
        r["news"] = n or None
    rows.sort(key=lambda x: x["score"], reverse=True)
    return rows


def pick_focus(ranked: list[dict], always: list[str], size: int) -> tuple[list[str], dict[str, str]]:
    focus: list[str] = []
    why: dict[str, str] = {}
    for s in always:
        if s not in focus:
            focus.append(s)
            why.setdefault(s, "kitűzött / nyitott pozíció")
    per_kind: dict[str, int] = {}
    # előbb a belépésre kész kitörések, aztán a többi; a sorrenden belül marad a pontszám szerinti rang
    for r in sorted(ranked, key=lambda x: not entry_ready(x)):
        if len(focus) >= size:
            break
        if r["symbol"] in focus or not r.get("tradable", True):
            continue
        k = r["kind"]
        if per_kind.get(k, 0) >= KIND_CAP.get(k, 3):
            continue  # sokféleség: ne legyen a fókusz csupa egyforma eszköz
        per_kind[k] = per_kind.get(k, 0) + 1
        focus.append(r["symbol"])
        reasons = []
        if r["breakout"]:
            reasons.append("20 napos csúcs")
        if r["breakdown"]:
            reasons.append("20 napos mélypont")
        if abs(r["unusual_z"]) >= 2:
            reasons.append(f"szokatlan napi mozgás ({r['unusual_z']:+.1f}σ)")
        if r.get("news"):
            reasons.append("hírben")
        if r["trend_up"] and r["bias"] == "long":
            reasons.append("emelkedő trend")
        why[r["symbol"]] = ", ".join(reasons) or "erős lendület"
    return focus, why


CHUNK = 400  # ennyi instrumentumot dolgozunk fel egyszerre (a nyers záróárakat utána eldobjuk: kevés memória)


async def run_scan(market, universe, news_by_symbol: dict[str, dict], always: list[str], focus_size: int,
                   allow_short: bool, full: bool = False, min_price: float = 3.0, min_dollar_volume: float = 10e6) -> dict:
    """full=False: a törzslista (kb. 450) + felfedezettek; full=True: a teljes tőzsdei lista (~10 000) is."""
    from market import MarketError
    t0 = time.time()
    discovered = []
    try:
        for m in await market.movers(25):
            if universe.get(m["symbol"]) is None and (m.get("currency") in (None, "USD")):
                universe.add(m["symbol"], m.get("name", ""), source="szkenner")
                discovered.append(m["symbol"])
    except Exception:  # a mozgók listája opcionális
        pass
    for sym in news_by_symbol:
        if universe.get(sym) is None:
            try:
                universe.add(sym, "", source="hír")
                discovered.append(sym)
            except ValueError:
                pass
    symbols = [s for s, it in universe.items.items() if full or it.get("tier") != "listed"]
    rows, macro, partial = [], {}, None
    for i in range(0, len(symbols), CHUNK):
        chunk = symbols[i:i + CHUNK]
        try:
            data = await market.daily(chunk)
        except MarketError as e:
            partial = f"a szkennelés {i}/{len(symbols)} instrumentumnál megszakadt: {e}"
            break
        for sym in chunk:
            d, it = data.get(sym), universe.get(sym)
            if not d or not it:
                if it and it["source"] in ("szkenner", "hír") and sym not in always:
                    universe.remove(sym)  # nem létező / adat nélküli felfedezett ticker
                continue
            m = metrics(d["closes"])
            if not m:
                continue
            if it["kind"] == "index":
                macro[sym] = {"name": it["name"], "price": round(m["price"], 4), "ret_5d": _r(m["ret_5d"]),
                              "ret_20d": _r(m["ret_20d"]), "trend": "fel" if m["trend_up"] else "le" if m["trend_down"] else "oldalaz"}
                continue
            if sym not in always and (m["price"] < min_price or m["vol20"] < 0.004):
                continue  # pennystock, ill. pénzpiaci jellegű, alig mozgó papír (a lendület-rangsort torzítaná)
            rows.append({"symbol": sym, "name": it["name"], "kind": it["kind"], "tradable": it["tradable"],
                         "tier": it.get("tier", "core"), **m})
    ranked = score(rows, news_by_symbol, allow_short)
    # likviditás-ellenőrzés a nem törzslistás jelöltekre (a lendület-rangsor egyébként a pennystockokat favorizálná)
    cand = [r["symbol"] for r in ranked[:80] if r["tier"] != "core" and r["symbol"] not in always][:50]
    if cand and hasattr(market, "liquidity"):
        liq = await market.liquidity(cand)
        illiquid = {c for c in cand if liq.get(c, 0) < min_dollar_volume}
        ranked = [r for r in ranked if r["symbol"] not in illiquid]
    focus, why = pick_focus(ranked, always, max(focus_size, len(dict.fromkeys(always)) + SCAN_SLOTS))
    compact = [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items() if k not in ("tradable",)}
               for r in ranked[:60]]
    return {"ts": time.time(), "seconds": round(time.time() - t0, 1), "scanned": len(rows), "universe": len(symbols),
            "full": full, "partial": partial, "discovered": discovered, "focus": focus, "why": why, "top": compact,
            "macro": macro}


def _r(x):
    return round(x, 4) if x is not None else None
