"""Végrehajtás: papír (szimulált) és éles (ccxt: Binance, Kraken, ...) bróker közös felülettel.

Éles módban:
- minden megbízás egyedi, determinisztikus clientOrderId-t kap, és előbb a naplóba kerül;
- ha a tőzsde válasza elvész (hálózati hiba), a megbízás "ismeretlen" lesz, és az egyeztetés
  a tőzsdéről kérdezi le; vakon soha nem küldjük újra (nincs dupla vétel);
- a stop-loss a tőzsdén is ül (ha a tőzsde támogatja), így a bot leállása alatt is véd.
Az éles adaptert valódi pénz előtt a tőzsde teszthálózatán (EXCHANGE_SANDBOX=on) kell kipróbálni.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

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
