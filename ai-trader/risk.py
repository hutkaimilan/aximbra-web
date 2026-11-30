"""Kockázati kapu: minden megbízás itt megy át, mielőtt a tőzsdére kerül.

A szabályok kódban vannak, a nyelvi modell nem írhatja felül őket. A modell javasol (irány,
stop, cél, meggyőződés); a méretet, a limiteket és a stop érvényességét ez a modul dönti el.
Elv: kockázatot csökkenteni mindig szabad, növelni csak a szabályokon belül.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from config import TIMEFRAME_SECONDS, Settings

ENTRY = {"OPEN_LONG", "OPEN_SHORT"}
MIN_NOTIONAL_DEFAULT = 10.0


@dataclass
class Portfolio:
    equity: float
    cash: float
    exposure: float                      # nyitott pozíciók névértéke
    positions: list[dict]
    day_start_equity: float
    peak_equity: float
    halted: bool = False
    paused: bool = False
    week_start_equity: float = 0.0
    entries_today: int = 0

    def position(self, symbol: str) -> dict | None:
        return next((p for p in self.positions if p["symbol"] == symbol), None)


@dataclass
class MarketInfo:
    price: float
    price_ts: float
    atr: float | None
    min_notional: float = MIN_NOTIONAL_DEFAULT


@dataclass
class Verdict:
    ok: bool
    reason: str = ""
    order: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


class RiskGate:
    def __init__(self, s: Settings, overrides=None):
        self.s = s
        self._overrides = overrides  # függvény: a szabályzat (playbook) effektív értékei; csak a keretben mozoghat

    def v(self, name: str):
        if self._overrides is not None:
            vals = self._overrides()
            if name in vals:
                return vals[name]
        return getattr(self.s, name)

    # --- állapotszintű őrök ------------------------------------------------------------
    def daily_loss_hit(self, pf: Portfolio) -> bool:
        return pf.day_start_equity > 0 and pf.equity / pf.day_start_equity - 1 <= -self.s.daily_loss_limit

    def weekly_loss_hit(self, pf: Portfolio) -> bool:
        return (self.s.weekly_loss_limit > 0 and pf.week_start_equity > 0
                and pf.equity / pf.week_start_equity - 1 <= -self.s.weekly_loss_limit)

    def kill_switch_hit(self, pf: Portfolio) -> bool:
        return pf.peak_equity > 0 and pf.equity / pf.peak_equity - 1 <= -self.s.kill_drawdown

    # --- belépés ---------------------------------------------------------------------------
    def check_entry(self, p: dict, pf: Portfolio, mi: MarketInfo, source: str,
                    last_loss_close_ts: float | None = None, now: float | None = None) -> Verdict:
        now = now or time.time()
        s = self.s
        sym, action = p.get("symbol"), p.get("action")
        side = "long" if action == "OPEN_LONG" else "short"
        if pf.halted:
            return Verdict(False, "a vészfék (max. visszaesés) aktív: új pozíció nem nyitható")
        if pf.paused:
            return Verdict(False, "a kereskedés szüneteltetve")
        if s.allowed_symbols and sym not in s.allowed_symbols:
            return Verdict(False, f"{sym}: csak az engedélyezett listán kereskedik ({', '.join(s.allowed_symbols)}; risk_limits.json)")
        if s.max_trades_per_day and pf.entries_today >= s.max_trades_per_day:
            return Verdict(False, f"elérte a napi kötéskorlátot ({s.max_trades_per_day}); a túlkereskedés megeszi a nyereséget")
        if self.weekly_loss_hit(pf):
            return Verdict(False, f"elérte a heti veszteségkorlátot ({s.weekly_loss_limit:.0%}); a héten nincs új nyitás")
        if side == "short" and not s.allow_short:
            return Verdict(False, "short nem engedélyezett (ALLOW_SHORT=off)")
        if pf.position(sym):
            return Verdict(False, f"{sym}: már van nyitott pozíció (módosítás: ADJUST/REDUCE)")
        if len(pf.positions) >= self.v("max_open_positions"):
            return Verdict(False, f"elérte a nyitott pozíciók számának korlátját ({self.v("max_open_positions")})")
        conf = _num(p.get("confidence"), 0.0)
        if source == "ai" and conf < self.v("min_confidence"):
            return Verdict(False, f"túl alacsony meggyőződés ({conf:.2f} < {self.v("min_confidence"):.2f})")
        price = mi.price
        if not price or price <= 0:
            return Verdict(False, "nincs érvényes árfolyam")
        if now - mi.price_ts > 300:
            return Verdict(False, f"a piac zárva vagy elavult az árfolyam ({int(now - mi.price_ts) // 60} perce nem frissült)")
        if self.daily_loss_hit(pf):
            return Verdict(False, f"elérte a napi veszteségkorlátot ({s.daily_loss_limit:.0%}); ma nincs új nyitás")
        if source == "ai" and last_loss_close_ts and s.loss_cooldown_bars > 0:
            cool = s.loss_cooldown_bars * TIMEFRAME_SECONDS[s.decision_tf]
            if now - last_loss_close_ts < cool:
                return Verdict(False, f"{sym}: veszteséges zárás után várakozás ({s.loss_cooldown_bars} gyertya)")

        notes: list[str] = []
        atr = mi.atr if mi.atr and mi.atr > 0 else price * 0.02
        stop = _num(p.get("stop_loss"), None)
        if stop is None:
            if source == "ai":
                return Verdict(False, "a javaslatból hiányzik a stop-loss")
            stop = price - 2 * atr if side == "long" else price + 2 * atr
            notes.append("alapértelmezett stop: 2×ATR")
        if (side == "long" and stop >= price) or (side == "short" and stop <= price):
            return Verdict(False, "a stop a rossz oldalon van")
        dist = abs(price - stop)
        lo, hi = 0.5 * atr, min(5 * atr, 0.25 * price)
        if dist < lo or dist > hi:
            dist = min(max(dist, lo), hi)
            stop = price - dist if side == "long" else price + dist
            notes.append(f"stop igazítva az ATR-sávba ({stop:.6g})")

        tp = _num(p.get("take_profit"), None)
        if tp is not None:
            if (side == "long" and tp <= price) or (side == "short" and tp >= price):
                return Verdict(False, "a célár a rossz oldalon van")
            rr = abs(tp - price) / dist
            if source == "ai" and rr < self.v("min_reward_risk"):
                return Verdict(False, f"gyenge nyereség/kockázat arány ({rr:.2f} < {self.v("min_reward_risk")})")
        else:
            tp = price + 2.5 * dist if side == "long" else price - 2.5 * dist
            notes.append("alapértelmezett cél: 2,5R")

        risk_usd = pf.equity * self.v("risk_per_trade")
        notional = risk_usd / dist * price
        caps = {
            "pozíciókorlát": pf.equity * s.max_position_pct,
            "teljes kitettség": pf.equity * s.max_exposure_pct - pf.exposure,
            "szabad készpénz": pf.cash / (1 + s.fee_rate + s.slippage),
            "megbízáskorlát": s.max_order_usd,
        }
        size_pct = _num(p.get("size_pct"), None)
        if size_pct is not None and 0 < size_pct <= 1:
            caps["javasolt méret"] = pf.equity * size_pct
        manual_usd = _num(p.get("amount_usd"), None)
        if manual_usd is not None and manual_usd > 0:
            caps["kért összeg"] = manual_usd
            notional = manual_usd  # kézi megbízásnál a kért összegből indulunk, a korlátok ugyanúgy érvényesek
        binding = min(caps, key=caps.get)
        if caps[binding] < notional:
            notional = caps[binding]
            notes.append(f"méret korlátozva: {binding}")
        scale = _num(p.get("size_scale"), 1.0)
        scale = min(max(scale, 0.0), 1.0)  # az AI-szűrő csak csökkenthet
        if scale < 1.0:
            notional *= scale
            notes.append(f"AI-szűrő: méret {scale:.0%}-ra csökkentve")
        if s.min_edge_cost_ratio > 0:
            round_trip = 2 * (s.fee_rate + s.slippage)
            edge = abs(tp - price) / price
            if edge < s.min_edge_cost_ratio * round_trip:
                return Verdict(False, f"a várható nyereség ({edge:.2%}) nem fedezi a költségek {s.min_edge_cost_ratio:g}×-át "
                                      f"({s.min_edge_cost_ratio * round_trip:.2%})")
        if notional < mi.min_notional:
            return Verdict(False, f"a megengedett méret ({notional:.2f}) a tőzsdei minimum ({mi.min_notional}) alatt")
        qty = notional / price
        return Verdict(True, "", {
            "symbol": sym, "side": side, "qty": qty, "notional": notional, "price": price,
            "stop": stop, "take_profit": tp, "risk_usd": qty * dist,
        }, notes)

    # --- zárás, csökkentés, módosítás (kockázatcsökkentés: mindig engedélyezett) ------------
    def check_exit(self, p: dict, pf: Portfolio) -> Verdict:
        pos = pf.position(p.get("symbol"))
        if not pos:
            return Verdict(False, f"{p.get('symbol')}: nincs nyitott pozíció")
        frac = 1.0
        if p.get("action") == "REDUCE":
            frac = _num(p.get("reduce_pct"), 0.5)
            if not 0 < frac <= 1:
                return Verdict(False, "a csökkentés aránya 0 és 1 közötti legyen")
        return Verdict(True, "", {"position_id": pos["id"], "fraction": frac})

    def check_adjust(self, p: dict, pf: Portfolio, mi: MarketInfo) -> Verdict:
        pos = pf.position(p.get("symbol"))
        if not pos:
            return Verdict(False, f"{p.get('symbol')}: nincs nyitott pozíció")
        changes: dict = {}
        notes: list[str] = []
        long = pos["side"] == "long"
        stop = _num(p.get("stop_loss"), None)
        if stop is not None:
            tighter = (stop > (pos["stop"] or 0)) if long else (stop < (pos["stop"] or float("inf")))
            valid_side = stop < mi.price * 0.999 if long else stop > mi.price * 1.001
            if tighter and valid_side:
                changes["stop"] = stop
            elif not tighter:
                notes.append("a stop csak szigorítható, lazítani nem engedem")
            else:
                notes.append("a kért stop az aktuális ár túloldalán lenne: helyette zárás javasolt")
        tp = _num(p.get("take_profit"), None)
        if tp is not None:
            if (long and tp > mi.price) or (not long and tp < mi.price):
                changes["take_profit"] = tp
            else:
                notes.append("a célár az aktuális ár rossz oldalán van")
        if not changes:
            return Verdict(False, "; ".join(notes) or "nincs érvényes módosítás", notes=notes)
        return Verdict(True, "", {"position_id": pos["id"], **changes}, notes)


def _num(v, default):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if f == f and f not in (float("inf"), float("-inf")) else default
