"""Végrehajtás: papír (szimulált) és éles (ccxt: Binance, Kraken, ...) bróker közös felülettel.

Éles módban:
- minden megbízás egyedi, determinisztikus clientOrderId-t kap, és előbb a naplóba kerül;
- ha a tőzsde válasza elvész (hálózati hiba), a megbízás "ismeretlen" lesz, és az egyeztetés
  a tőzsdéről kérdezi le; vakon soha nem küldjük újra (nincs dupla vétel);
- a stop-loss a tőzsdén is ül (ha a tőzsde támogatja), így a bot leállása alatt is véd.
Az éles adaptert valódi pénz előtt a tőzsde teszthálózatán (EXCHANGE_SANDBOX=on) kell kipróbálni.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

import httpx

import ccxt.async_support as ccxt

from store import Store

log = logging.getLogger("broker")


class BrokerError(Exception):
    pass


class BrokerUnknown(BrokerError):
    """A megbízás sorsa ismeretlen (elveszett válasz). Egyeztetés kell, újraküldés tilos."""


class NothingToSell(BrokerError):
    """A számlán már nincs a pozíció mennyisége (pl. kézzel vagy a tőzsdei stop zárta)."""


@dataclass
class Fill:
    price: float
    qty: float
    fee: float
    order_id: str


class PaperBroker:
    is_live = False
    name = "paper"

    def supports(self, symbol: str) -> tuple[bool, str]:
        return True, ""

    def __init__(self, store: Store, start_equity: float, fee_rate: float, slippage: float):
        self.store, self.fee_rate, self.slippage = store, fee_rate, slippage
        if self.store.get("paper_cash") is None:
            self.store.set("paper_cash", start_equity)
            self.store.set("paper_start_equity", start_equity)

    async def start(self) -> None:
        return None

    async def cash(self) -> float:
        return float(self.store.get("paper_cash", 0.0))

    async def min_notional(self, symbol: str) -> float:
        return 10.0

    async def open(self, symbol: str, side: str, qty: float, ref_price: float, client_id: str) -> Fill:
        if qty <= 0 or ref_price <= 0:
            raise BrokerError("érvénytelen mennyiség vagy ár")
        px = ref_price * (1 + self.slippage) if side == "long" else ref_price * (1 - self.slippage)
        notional = qty * px
        fee = notional * self.fee_rate
        with self.store.transaction() as st:
            cash = float(st.get("paper_cash", 0.0))
            if notional + fee > cash + 1e-9:
                raise BrokerError(f"nincs elég fedezet ({cash:.2f} < {notional + fee:.2f})")
            st.set("paper_cash", cash - notional - fee)  # shortnál a névérték fedezetként zárolva
        return Fill(px, qty, fee, client_id)

    async def close(self, symbol: str, side: str, qty: float, ref_price: float, client_id: str,
                    entry_price: float) -> Fill:
        px = ref_price * (1 - self.slippage) if side == "long" else ref_price * (1 + self.slippage)
        fee = qty * px * self.fee_rate
        if side == "long":
            proceeds = qty * px - fee
        else:
            proceeds = qty * entry_price + (entry_price - px) * qty - fee
        with self.store.transaction() as st:
            st.set("paper_cash", float(st.get("paper_cash", 0.0)) + proceeds)
        return Fill(px, qty, fee, client_id)

    async def place_stop(self, symbol: str, qty: float, stop: float, client_id: str) -> str | None:
        return None  # papíron a stopot a villámriasztó ciklusa figyeli

    async def cancel_stop(self, symbol: str, order_id: str | None) -> None:
        return None

    async def find_order(self, symbol: str, client_id: str, since_ms: int) -> dict | None:
        return None

    async def order_status(self, symbol: str, order_id: str | None) -> dict | None:
        return None

    async def aclose(self) -> None:
        return None


class CcxtBroker:
    is_live = True

    def supports(self, symbol: str) -> tuple[bool, str]:
        return ("/" in symbol, "" if "/" in symbol else "a kriptotőzsde csak kriptopárt kezel")

    def __init__(self, exchange, quote: str, fee_rate: float):
        self.ex = exchange
        self.quote = quote
        self.fee_rate = fee_rate
        self.name = exchange.id

    async def start(self) -> None:
        try:
            await self.ex.load_markets()
            await self.ex.fetch_balance()  # kulcsellenőrzés induláskor
        except ccxt.AuthenticationError as e:
            raise BrokerError(f"a tőzsde elutasította az API-kulcsot: {str(e)[:160]}") from e
        except ccxt.BaseError as e:
            raise BrokerError(f"a tőzsde nem érhető el: {str(e)[:160]}") from e

    async def cash(self) -> float:
        bal = await self._call(self.ex.fetch_balance(), "egyenleg")
        return float((bal.get("free") or {}).get(self.quote) or 0.0)

    async def free_base(self, symbol: str) -> float:
        bal = await self._call(self.ex.fetch_balance(), "egyenleg")
        return float((bal.get("free") or {}).get(symbol.split("/")[0]) or 0.0)

    async def min_notional(self, symbol: str) -> float:
        m = self.ex.markets.get(symbol) or {}
        cost_min = ((m.get("limits") or {}).get("cost") or {}).get("min")
        return float(cost_min) if cost_min else 10.0

    async def open(self, symbol: str, side: str, qty: float, ref_price: float, client_id: str) -> Fill:
        if side != "long":
            raise BrokerError("éles módban csak long (spot) támogatott")
        amount = float(self.ex.amount_to_precision(symbol, qty))
        if amount <= 0:
            raise BrokerError("a mennyiség a tőzsde lépésköze alatt van")
        order = await self._place(symbol, "buy", amount, client_id)
        return await self.fill_from_order(symbol, order, ref_price)

    async def close(self, symbol: str, side: str, qty: float, ref_price: float, client_id: str,
                    entry_price: float) -> Fill:
        free = await self.free_base(symbol)
        amount = float(self.ex.amount_to_precision(symbol, min(qty, free)))
        if amount <= 0:
            raise NothingToSell(f"nincs eladható {symbol.split('/')[0]} a számlán")
        order = await self._place(symbol, "sell", amount, client_id)
        return await self.fill_from_order(symbol, order, ref_price)

    async def place_stop(self, symbol: str, qty: float, stop: float, client_id: str) -> str | None:
        if not self.ex.has.get("createStopLossOrder"):
            return None
        try:
            amount = float(self.ex.amount_to_precision(symbol, qty))
            price = float(self.ex.price_to_precision(symbol, stop))
            o = await self.ex.create_stop_loss_order(symbol, "market", "sell", amount, None, price,
                                                     {"clientOrderId": client_id})
            return str(o.get("id"))
        except ccxt.BaseError as e:
            log.warning("tőzsdei stop nem helyezhető el (%s): %s — a bot figyeli helyette", symbol, e)
            return None

    async def cancel_stop(self, symbol: str, order_id: str | None) -> None:
        if not order_id:
            return
        try:
            await self.ex.cancel_order(order_id, symbol)
        except ccxt.OrderNotFound:
            pass
        except ccxt.BaseError as e:
            log.warning("stop törlése sikertelen (%s %s): %s", symbol, order_id, e)

    async def order_status(self, symbol: str, order_id: str | None) -> dict | None:
        if not order_id:
            return None
        try:
            return await self.ex.fetch_order(order_id, symbol)
        except ccxt.BaseError as e:
            log.warning("megbízás lekérdezése sikertelen (%s %s): %s", symbol, order_id, e)
            return None

    async def find_order(self, symbol: str, client_id: str, since_ms: int) -> dict | None:
        """Elveszett válaszú megbízás keresése clientOrderId alapján."""
        for method in ("fetch_closed_orders", "fetch_open_orders", "fetch_orders"):
            if not self.ex.has.get(_camel(method)):
                continue
            try:
                orders = await getattr(self.ex, method)(symbol, since_ms)
            except ccxt.BaseError as e:
                log.warning("egyeztetés (%s): %s", method, e)
                continue
            for o in orders or []:
                if o.get("clientOrderId") == client_id:
                    return o
        return None

    async def _place(self, symbol: str, side: str, amount: float, client_id: str) -> dict:
        try:
            return await self.ex.create_order(symbol, "market", side, amount, None, {"clientOrderId": client_id})
        except ccxt.NetworkError as e:  # a RequestTimeout is ide tartozik
            raise BrokerUnknown(f"a megbízás válasza elveszett ({type(e).__name__})") from e
        except ccxt.InsufficientFunds as e:
            raise BrokerError("nincs elég fedezet a tőzsdén") from e
        except ccxt.InvalidOrder as e:
            raise BrokerError(f"a tőzsde elutasította a megbízást: {str(e)[:160]}") from e
        except ccxt.BaseError as e:
            raise BrokerError(f"tőzsdehiba: {str(e)[:160]}") from e

    async def fill_from_order(self, symbol: str, order: dict, ref_price: float) -> Fill:
        if order.get("average") is None or order.get("filled") is None:
            try:
                order = await self.ex.fetch_order(order["id"], symbol)
            except ccxt.BaseError:
                pass
        filled = float(order.get("filled") or order.get("amount") or 0.0)
        avg = float(order.get("average") or order.get("price") or ref_price)
        fee = 0.0
        base = symbol.split("/")[0]
        f = order.get("fee") or {}
        if f.get("cost") is not None:
            cost = float(f["cost"])
            if f.get("currency") == self.quote:
                fee = cost
            elif f.get("currency") == base:
                fee = cost * avg
                if order.get("side") == "buy":
                    filled = max(0.0, filled - cost)  # a díjat a vett mennyiségből vonták le
            else:
                fee = filled * avg * self.fee_rate
        else:
            fee = filled * avg * self.fee_rate
        if filled <= 0:
            raise BrokerError("a megbízás nem teljesült")
        return Fill(avg, filled, fee, str(order.get("id")))

    async def _call(self, coro, what: str):
        try:
            return await coro
        except ccxt.BaseError as e:
            raise BrokerError(f"{what}: {str(e)[:160]}") from e

    async def aclose(self) -> None:
        try:
            await self.ex.close()
        except Exception:
            pass


def _camel(snake: str) -> str:
    head, *rest = snake.split("_")
    return head + "".join(w.capitalize() for w in rest)


ALPACA_SYMBOL = re.compile(r"^[A-Z]{1,5}(-[A-Z])?$")


class AlpacaBroker:
    """Amerikai részvények és ETF-ek (Tesla, Apple, SPY, ...) az Alpaca REST API-ján. Töredékrészvény is.

    ALPACA_PAPER=on (alap) esetén az Alpaca ingyenes papírszámlájára megy: így valódi brókeren, kockázat
    nélkül próbálható ki az éles út. A megbízás idempotens (client_order_id), a válasz elvesztésekor egyeztet.
    """
    is_live = True
    name = "alpaca"

    def __init__(self, key: str, secret: str, paper: bool = True, client: httpx.AsyncClient | None = None,
                 fee_rate: float = 0.0, fill_timeout: float = 15.0):
        self.fill_timeout = fill_timeout
        self.base = "https://paper-api.alpaca.markets" if paper else "https://api.alpaca.markets"
        self.client = client or httpx.AsyncClient(timeout=15, headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        self.fee_rate = fee_rate

    @staticmethod
    def to_alpaca(symbol: str) -> str:
        return symbol.replace("-", ".")

    def supports(self, symbol: str) -> tuple[bool, str]:
        ok = bool(ALPACA_SYMBOL.match(symbol))
        return ok, "" if ok else "az Alpaca csak amerikai részvényt/ETF-et kezel"

    async def _req(self, method: str, path: str, **kw) -> dict | list | None:
        try:
            r = await self.client.request(method, self.base + path, **kw)
        except (httpx.TimeoutException, httpx.NetworkError) as e:
            if method == "POST":
                raise BrokerUnknown(f"Alpaca: a válasz elveszett ({type(e).__name__})") from e
            raise BrokerError(f"Alpaca nem érhető el ({type(e).__name__})") from e
        if r.status_code == 404:
            return None
        if r.status_code in (401, 403):
            raise BrokerError("Alpaca: elutasított kulcs vagy jogosultság")
        if r.status_code == 422 or r.status_code == 400:
            raise BrokerError(f"Alpaca elutasította: {r.text[:200]}")
        if r.status_code >= 500 and method == "POST":
            raise BrokerUnknown(f"Alpaca szerverhiba ({r.status_code}) megbízás közben")
        if r.status_code >= 400:
            raise BrokerError(f"Alpaca HTTP {r.status_code}: {r.text[:160]}")
        return r.json() if r.content else {}

    async def start(self) -> None:
        acct = await self._req("GET", "/v2/account")
        if not acct or acct.get("trading_blocked"):
            raise BrokerError("az Alpaca-számla nem kereskedhet")

    async def cash(self) -> float:
        acct = await self._req("GET", "/v2/account") or {}
        return float(acct.get("cash") or 0)

    async def min_notional(self, symbol: str) -> float:
        return 1.0

    async def _held(self, symbol: str) -> float:
        pos = await self._req("GET", f"/v2/positions/{self.to_alpaca(symbol)}")
        return float((pos or {}).get("qty") or 0)

    async def _order(self, symbol: str, side: str, qty: float, client_id: str) -> dict:
        body = {"symbol": self.to_alpaca(symbol), "qty": f"{qty:.6f}".rstrip("0").rstrip("."), "side": side,
                "type": "market", "time_in_force": "day", "client_order_id": client_id}
        o = await self._req("POST", "/v2/orders", json=body)
        deadline = time.time() + self.fill_timeout
        while o and o.get("status") not in ("filled", "canceled", "rejected", "expired") and time.time() < deadline:
            await asyncio.sleep(1)
            o = await self._req("GET", f"/v2/orders/{o['id']}") or o
        if not o or o.get("status") != "filled":
            if o and o.get("id") and o.get("status") not in ("canceled", "rejected", "expired"):
                await self._req("DELETE", f"/v2/orders/{o['id']}")
            if o and float(o.get("filled_qty") or 0) > 0:
                return o  # részteljesülés: a teljesült részt rögzítjük
            raise BrokerError(f"az Alpaca-megbízás nem teljesült ({(o or {}).get('status')}); zárt piac?")
        return o

    async def fill_from_order(self, symbol: str, o: dict, ref_price: float) -> Fill:
        qty = float(o.get("filled_qty") or 0)
        px = float(o.get("filled_avg_price") or ref_price)
        if qty <= 0:
            raise BrokerError("a megbízás nem teljesült")
        return Fill(px, qty, qty * px * self.fee_rate, str(o.get("id")))

    async def open(self, symbol: str, side: str, qty: float, ref_price: float, client_id: str) -> Fill:
        if side != "long":
            raise BrokerError("élesben csak long részvénypozíció támogatott")
        return await self.fill_from_order(symbol, await self._order(symbol, "buy", qty, client_id), ref_price)

    async def close(self, symbol: str, side: str, qty: float, ref_price: float, client_id: str, entry_price: float) -> Fill:
        held = await self._held(symbol)
        amount = min(qty, held)
        if amount <= 0:
            raise NothingToSell(f"nincs {symbol} a számlán")
        return await self.fill_from_order(symbol, await self._order(symbol, "sell", amount, client_id), ref_price)

    async def place_stop(self, symbol: str, qty: float, stop: float, client_id: str) -> str | None:
        body = {"symbol": self.to_alpaca(symbol), "qty": f"{qty:.6f}".rstrip("0").rstrip("."), "side": "sell",
                "type": "stop", "stop_price": f"{stop:.2f}", "time_in_force": "gtc", "client_order_id": client_id}
        try:
            o = await self._req("POST", "/v2/orders", json=body)
            return str(o.get("id")) if o else None
        except BrokerError as e:
            log.warning("Alpaca stop nem helyezhető el (%s): %s — a bot figyeli helyette", symbol, e)
            return None

    async def cancel_stop(self, symbol: str, order_id: str | None) -> None:
        if order_id:
            try:
                await self._req("DELETE", f"/v2/orders/{order_id}")
            except BrokerError as e:
                log.warning("Alpaca stop törlése sikertelen: %s", e)

    async def order_status(self, symbol: str, order_id: str | None) -> dict | None:
        if not order_id:
            return None
        try:
            o = await self._req("GET", f"/v2/orders/{order_id}")
        except BrokerError:
            return None
        if o and o.get("status") == "filled":
            o = {**o, "status": "closed", "filled": float(o.get("filled_qty") or 0)}
        return o

    async def find_order(self, symbol: str, client_id: str, since_ms: int) -> dict | None:
        o = await self._req("GET", "/v2/orders:by_client_order_id", params={"client_order_id": client_id})
        if o and float(o.get("filled_qty") or 0) > 0:
            return {**o, "status": "closed", "filled": float(o["filled_qty"])}
        return None

    async def aclose(self) -> None:
        await self.client.aclose()


class BrokerRouter:
    """Éles mód: minden instrumentum a hozzá illő brókerhez megy (kripto → ccxt, US részvény/ETF → Alpaca)."""
    is_live = True

    def __init__(self, brokers: list):
        self.brokers = brokers
        self.name = "+".join(b.name for b in brokers) or "nincs"

    def supports(self, symbol: str) -> tuple[bool, str]:
        reasons = []
        for b in self.brokers:
            ok, why = b.supports(symbol)
            if ok:
                return True, ""
            reasons.append(why)
        return False, "élesben ehhez nincs bróker beállítva (" + "; ".join(reasons or ["nincs éles bróker"]) + ")"

    def _b(self, symbol: str):
        for b in self.brokers:
            if b.supports(symbol)[0]:
                return b
        raise BrokerError(self.supports(symbol)[1])

    async def start(self) -> None:
        for b in self.brokers:
            await b.start()

    async def cash(self) -> float:
        total = 0.0
        for b in self.brokers:
            total += await b.cash()  # USDT ≈ USD
        return total

    async def min_notional(self, symbol: str) -> float:
        try:
            return await self._b(symbol).min_notional(symbol)
        except BrokerError:
            return 10.0

    async def open(self, symbol, side, qty, ref_price, client_id):
        return await self._b(symbol).open(symbol, side, qty, ref_price, client_id)

    async def close(self, symbol, side, qty, ref_price, client_id, entry_price):
        return await self._b(symbol).close(symbol, side, qty, ref_price, client_id, entry_price)

    async def place_stop(self, symbol, qty, stop, client_id):
        return await self._b(symbol).place_stop(symbol, qty, stop, client_id)

    async def cancel_stop(self, symbol, order_id):
        return await self._b(symbol).cancel_stop(symbol, order_id)

    async def order_status(self, symbol, order_id):
        return await self._b(symbol).order_status(symbol, order_id)

    async def find_order(self, symbol, client_id, since_ms):
        return await self._b(symbol).find_order(symbol, client_id, since_ms)

    async def fill_from_order(self, symbol, order, ref_price):
        return await self._b(symbol).fill_from_order(symbol, order, ref_price)

    async def aclose(self) -> None:
        for b in self.brokers:
            await b.aclose()
