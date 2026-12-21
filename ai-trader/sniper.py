"""Memecoin-sniper, papírpénzzel, külön számlán.

Folyamat (mint a pro sniper botoknál): ÚJ PÁR → SZERZŐDÉS → HOLDEREK → FEJLESZTŐ + LP → VÉTEL → ELADÁS.
- Jelöltek: a DexScreener friss tokenprofiljai és boostjai (Solana, Base, Ethereum, BSC), párjuk élő adataival.
- Szerződés/holderek/LP: GoPlus (EVM és Solana), Solanán RugCheck is. Ami nem ellenőrizhető, az elbukik.
- Vétel/eladás: papíron, de élethű költséggel: árhatás a pool likviditásából (konstans szorzatú AMM),
  DEX-díj, sniperbot-díj, késés/MEV-csúszás és gázdíj. Rug pull (likviditás kihúzva) esetén a pozíció a megmaradt
  likviditáson zárul, ami közel nulla is lehet.

Szándékosan külön számla: a memecoin-piac a legkockázatosabb szegmens, és az eredményét a fő bot (részvény, ETF,
áru, deviza, kripto) számaitól elkülönítve kell mérni. A valóságban az eredmény jellemzően rosszabb a papírnál
(MEV-botok, előrefutás, rejtett honeypotok), ezért a szűrők szigorúak, és van automatikus leállás.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

log = logging.getLogger("sniper")

DEX = "https://api.dexscreener.com"
GOPLUS = "https://api.gopluslabs.io/api/v1"
RUGCHECK = "https://api.rugcheck.xyz/v1"
GECKO = "https://api.geckoterminal.com/api/v2"
GECKO_NET = {"solana": "solana", "base": "base", "ethereum": "eth", "bsc": "bsc"}

# lánc → GoPlus azonosító, tipikus gázköltség egy swapra (USD)
CHAINS = {
    "solana": {"goplus": "solana", "gas": 0.03, "name": "Solana"},
    "base": {"goplus": "8453", "gas": 0.05, "name": "Base"},
    "ethereum": {"goplus": "1", "gas": 4.0, "name": "Ethereum"},
    "bsc": {"goplus": "56", "gas": 0.15, "name": "BSC"},
}
QUOTES = {"SOL", "WSOL", "WETH", "ETH", "USDC", "USDT", "WBNB", "BNB", "USD1"}
# bonding-curve indítóoldalak: ott még nincs valódi AMM-likviditás
DEX_SKIP = {"pumpfun", "moonshot", "launchlab", "boop", "believe", "letsbonk"}
DEAD = {"0x0000000000000000000000000000000000000000", "0x000000000000000000000000000000000000dead",
        "0xdead000000000000000042069420694206942069", "1nc1nerator11111111111111111111111111111111"}
STAGES = ["pair", "contract", "holders", "devlp", "buy", "sell"]
STAGE_NAMES = {"pair": "Új pár", "contract": "Szerződés", "holders": "Holderek", "devlp": "Fejlesztő + LP",
               "buy": "Vétel", "sell": "Eladás"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS snipes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, chain TEXT NOT NULL, token TEXT NOT NULL, pair TEXT NOT NULL,
  symbol TEXT NOT NULL, name TEXT, opened_at REAL NOT NULL, entry_price REAL NOT NULL, qty REAL NOT NULL,
  qty_left REAL NOT NULL, cost_usd REAL NOT NULL, proceeds_usd REAL NOT NULL DEFAULT 0, entry_liq REAL NOT NULL,
  entry_fdv REAL, peak_price REAL NOT NULL, last_price REAL, last_liq REAL, status TEXT NOT NULL,
  closed_at REAL, pnl REAL, reason TEXT, tp1_done INTEGER NOT NULL DEFAULT 0, url TEXT, meta TEXT);
CREATE INDEX IF NOT EXISTS snipes_status ON snipes(status);
CREATE TABLE IF NOT EXISTS snipe_tx (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, snipe_id INTEGER NOT NULL, side TEXT NOT NULL,
  usd REAL NOT NULL, price REAL NOT NULL, qty REAL NOT NULL, fdv REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS snipe_seen (
  key TEXT PRIMARY KEY, ts REAL NOT NULL, chain TEXT NOT NULL, token TEXT NOT NULL, symbol TEXT, name TEXT,
  stage TEXT NOT NULL, ok INTEGER NOT NULL, reason TEXT, hard INTEGER NOT NULL DEFAULT 0, data TEXT);
CREATE INDEX IF NOT EXISTS snipe_seen_ts ON snipe_seen(ts);
"""


@dataclass
class Cfg:
    start_usd: float = 1000.0
    size_usd: float = 50.0          # egy vétel mérete (a készpénz 10%-a, ha az kevesebb)
    max_open: int = 5
    max_new_per_day: int = 12
    chains: tuple = ("solana", "base", "ethereum", "bsc")
    # ÚJ PÁR szűrő
    min_liq: float = 30000.0        # 10k-s poolokban perceken belül átugrotta a stopot (3/3 vesztes)
    min_liq_eth: float = 40000.0    # Ethereumon a gáz miatt csak nagyobb poolokban van értelme
    max_liq: float = 5_000_000.0
    min_fdv: float = 30000.0
    max_fdv: float = 30_000_000.0
    max_fdv_liq: float = 25.0       # ennél vékonyabb likviditás a piaci értékhez képest: könnyen kidobható
    min_age_min: float = 30.0       # a leggyorsabb kihúzások az első fél órában jönnek
    max_age_h: float = 72.0
    min_buys_h1: int = 30
    min_sells_h1: int = 10
    # SZERZŐDÉS / HOLDEREK / LP
    max_tax: float = 0.05
    min_holders: int = 100
    max_top10: float = 0.30
    max_single: float = 0.10
    max_creator: float = 0.05
    min_lp_locked: float = 0.90
    # költségek
    dex_fee: float = 0.0025
    bot_fee: float = 0.01           # a sniperbotok (Banana Gun, Maestro...) díja
    slip: float = 0.02              # késés, MEV, előrefutás
    # kilépés
    stop: float = 0.70              # -30%
    tp1: float = 2.0                # 2× → a fele eladva ("ingyen" fut tovább)
    trail_from: float = 1.4         # 1,4× fölött követő stop
    trail: float = 0.75             # a csúcs 75%-a alatt eladás
    rug_liq: float = 0.35           # a belépéskori likviditás 35%-a alá esett: kihúzták
    stale_min: float = 90.0         # ennyi perc után, ha még +5% alatt van: kiszáll
    max_hold_h: float = 8.0
    kill_frac: float = 0.5          # a számla fele elveszett: leáll
    checks_per_step: int = 4
    recheck_min: float = 20.0
    extra: dict = field(default_factory=dict)


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# =================================================================================== tiszta függvények
def screen_pair(p: dict, now: float, c: Cfg) -> tuple[bool, str]:
    """ÚJ PÁR lépcső: likviditás, piaci érték, kor, aktivitás, lendület. (ok, ok/elutasítás oka)"""
    chain = p.get("chainId")
    if chain not in c.chains:
        return False, f"nem figyelt lánc ({chain})"
    if p.get("dexId") in DEX_SKIP:
        return False, "még bonding curve-ön van (nincs valódi likviditás)"
    q = ((p.get("quoteToken") or {}).get("symbol") or "").upper()
    if q not in QUOTES:
        return False, f"egzotikus párosítás ({q})"
    liq = _f((p.get("liquidity") or {}).get("usd"))
    fdv = _f(p.get("fdv") or p.get("marketCap"))
    min_liq = c.min_liq_eth if chain == "ethereum" else c.min_liq
    if liq < min_liq:
        return False, f"kevés likviditás (${liq:,.0f} < ${min_liq:,.0f})"
    if liq > c.max_liq:
        return False, "túl nagy, már nem korai"
    if not (c.min_fdv <= fdv <= c.max_fdv):
        return False, f"piaci érték a sávon kívül (${fdv:,.0f})"
    if fdv / liq > c.max_fdv_liq:
        return False, f"vékony likviditás a piaci értékhez képest ({fdv / liq:.0f}×)"
    created = _f(p.get("pairCreatedAt")) / 1000
    if not created:
        return False, "ismeretlen a pár kora"
    age_min = (now - created) / 60
    if age_min < c.min_age_min:
        return False, f"túl friss ({age_min:.0f} perc): még nincs ellenőrizhető adat"
    if age_min > c.max_age_h * 60:
        return False, f"már nem friss ({age_min / 60:.0f} óra)"
    tx = (p.get("txns") or {}).get("h1") or {}
    buys, sells = int(_f(tx.get("buys"))), int(_f(tx.get("sells")))
    if buys < c.min_buys_h1:
        return False, f"kevés vevő az elmúlt órában ({buys})"
    if sells < c.min_sells_h1:
        return False, f"alig van eladás ({sells}): honeypot gyanú"
    if buys < sells * 1.1:
        return False, f"az eladók vannak többen ({buys} vétel / {sells} eladás)"
    vol_h1 = _f((p.get("volume") or {}).get("h1"))
    if vol_h1 < 0.3 * liq:
        return False, f"gyenge forgalom (${vol_h1:,.0f}/óra)"
    ch = p.get("priceChange") or {}
    m5, h1 = _f(ch.get("m5")), _f(ch.get("h1"))
    if not (5 <= h1 <= 300):
        return False, f"nincs egészséges lendület (1 óra: {h1:+.0f}%)"
    if m5 < 0:
        return False, f"épp esik (5 perc: {m5:+.1f}%)"
    if m5 > 40:
        return False, f"túlfeszített gyertya (5 perc: {m5:+.0f}%): nem vesszük a csúcsot"
    return True, f"likviditás ${liq:,.0f}, piaci érték ${fdv:,.0f}, {age_min:.0f} perces, 1 óra {h1:+.0f}%, {buys}/{sells} vétel/eladás"


def _flag(d: dict, k: str) -> bool:
    return str(d.get(k, "0")) == "1"


def screen_evm(gp: dict | None, pair_addrs: set[str], c: Cfg) -> tuple[str, bool, str]:
    """SZERZŐDÉS → HOLDEREK → FEJLESZTŐ + LP (GoPlus). Visszaadja az utolsó elért lépcsőt."""
    if not gp:
        return "contract", False, "a biztonsági adat nem érhető el (nem ellenőrizhető = nem vesszük)"
    if not _flag(gp, "is_open_source"):
        return "contract", False, "a szerződés kódja nem nyilvános"
    for k, why in (("is_honeypot", "honeypot: nem lehet eladni"), ("cannot_sell_all", "nem adható el a teljes egyenleg"),
                   ("cannot_buy", "nem vehető"), ("hidden_owner", "rejtett tulajdonos"),
                   ("can_take_back_ownership", "a tulajdon visszavehető"), ("selfdestruct", "önmegsemmisítő kód"),
                   ("transfer_pausable", "az átutalás leállítható"), ("slippage_modifiable", "az adó menet közben állítható"),
                   ("personal_slippage_modifiable", "címenként állítható adó"), ("is_blacklisted", "feketelista a kódban"),
                   ("owner_change_balance", "a tulajdonos egyenleget írhat át"), ("is_proxy", "cserélhető (proxy) szerződés"),
                   ("trading_cooldown", "kereskedési várakozási idő a kódban"), ("external_call", "külső hívás a kódban")):
        if _flag(gp, k):
            return "contract", False, why
    owner = (gp.get("owner_address") or "").lower()
    if _flag(gp, "is_mintable") and owner and owner not in DEAD:
        return "contract", False, "új token verhető, és van tulajdonos"
    bt, st = gp.get("buy_tax"), gp.get("sell_tax")
    if bt in (None, "") or st in (None, ""):
        return "contract", False, "az adó nem ellenőrizhető"
    if _f(bt) > c.max_tax or _f(st) > c.max_tax:
        return "contract", False, f"magas adó (vétel {_f(bt):.0%}, eladás {_f(st):.0%})"
    # HOLDEREK
    hc = int(_f(gp.get("holder_count")))
    if hc < c.min_holders:
        return "holders", False, f"kevés holder ({hc})"
    holders = [h for h in gp.get("holders") or []
               if (h.get("address") or "").lower() not in DEAD and (h.get("address") or "").lower() not in pair_addrs
               and not int(_f(h.get("is_locked"))) and not int(_f(h.get("is_contract")))]
    if not holders:
        return "holders", False, "a holder-lista még nem elérhető"
    top10 = sum(_f(h.get("percent")) for h in holders[:10])
    single = max(_f(h.get("percent")) for h in holders)
    if single > c.max_single:
        return "holders", False, f"egy tárca túl sokat tart ({single:.0%})"
    if top10 > c.max_top10:
        return "holders", False, f"a top 10 tárca {top10:.0%}-ot tart"
    # FEJLESZTŐ + LP
    cp = _f(gp.get("creator_percent"))
    if cp > c.max_creator:
        return "devlp", False, f"a fejlesztőnél van a készlet {cp:.0%}-a"
    lps = gp.get("lp_holders") or []
    if not lps:
        return "devlp", False, "az LP zárolása nem ellenőrizhető"
    locked = sum(_f(h.get("percent")) for h in lps
                 if int(_f(h.get("is_locked"))) or (h.get("address") or "").lower() in DEAD
                 or any(w in (h.get("tag") or "").lower() for w in ("lock", "burn")))
    if locked < c.min_lp_locked:
        return "devlp", False, f"az LP csak {locked:.0%}-ban zárolt/elégetett: kihúzható"
    return "devlp", True, f"{hc} holder, top10 {top10:.0%}, adó {_f(bt):.0%}/{_f(st):.0%}, LP {locked:.0%} zárolt"


def screen_solana(gp: dict | None, rc: dict | None, c: Cfg) -> tuple[str, bool, str]:
    if not gp or not rc:
        return "contract", False, "a biztonsági adat nem érhető el (nem ellenőrizhető = nem vesszük)"
    for k, why in (("mintable", "új token verhető"), ("freezable", "a tárcák befagyaszthatók"),
                   ("balance_mutable_authority", "az egyenlegek átírhatók"), ("closable", "a token lezárható")):
        if str((gp.get(k) or {}).get("status", "0")) != "0":
            return "contract", False, why
    if str(gp.get("non_transferable", "0")) == "1":
        return "contract", False, "nem átruházható token"
    if gp.get("transfer_fee"):
        return "contract", False, "átutalási díj a tokenen"
    hook = gp.get("transfer_hook") or []
    if hook:
        return "contract", False, "átutalási hook a tokenen"
    risks = rc.get("risks") or []
    for r in risks:
        n = (r.get("name") or "").lower()
        if any(w in n for w in ("holder", "ownership", "insider")):
            return "holders", False, f"RugCheck: {r.get('name')}"
    for r in risks:
        if r.get("level") == "danger":
            stage = "devlp" if any(w in (r.get("name") or "").lower() for w in ("creator", "lp", "liquidity")) else "contract"
            return stage, False, f"RugCheck: {r.get('name')}"
    # a GoPlus Solanán csak a legnagyobb tárcákat számolja (megbízhatatlan holderszám): a holder-kockázatot a RugCheck adja
    lp = _f(rc.get("lpLockedPct"))
    if lp < c.min_lp_locked * 100:
        return "devlp", False, f"az LP csak {lp:.0f}%-ban zárolt: kihúzható"
    return "devlp", True, f"RugCheck pontszám {rc.get('score_normalised')}, LP {lp:.0f}% zárolt, nincs verési/fagyasztási jog"


def buy_fill(price: float, liq: float, size: float, chain: str, c: Cfg) -> tuple[float, float]:
    """Konstans szorzatú AMM: az átlagár a pool árfolyamánál (1 + méret / árfolyam-oldali tartalék)-szor rosszabb.
    Vissza: (kapott tokenmennyiség, tényleges átlagár)."""
    q = max(liq / 2, 1.0)
    eff = price * (1 + size / q) * (1 + c.dex_fee + c.bot_fee + c.slip)
    return size / eff, eff


def sell_fill(price: float, liq: float, qty: float, chain: str, c: Cfg) -> float:
    q = max(liq / 2, 0.0)
    gross = qty * price
    if q <= 1:
        return 0.0
    out = q * gross / (q + gross)  # konstans szorzat: a teljes kimenet a tartalékkal korlátos
    return max(0.0, out * (1 - c.dex_fee - c.bot_fee - c.slip) - CHAINS.get(chain, {}).get("gas", 0.1))


def exit_signal(pos: dict, price: float, liq: float, now: float, c: Cfg) -> tuple[float, str] | None:
    """(eladandó hányad a megmaradtból, ok) vagy None."""
    entry, peak = pos["entry_price"], max(pos["peak_price"], price)
    x = price / entry if entry else 0
    if liq < pos["entry_liq"] * c.rug_liq:
        return 1.0, f"RUG: a likviditást kihúzták (${liq:,.0f}, belépéskor ${pos['entry_liq']:,.0f})"
    if x <= c.stop:
        return 1.0, f"stop: {x - 1:+.0%}"
    if not pos["tp1_done"] and x >= c.tp1:
        return 0.5, f"célár: {x:.1f}× → a fele eladva, a többi ingyen fut"
    if peak / entry >= c.trail_from and price <= peak * c.trail:
        return 1.0, f"követő stop: a csúcs ({peak / entry:.2f}×) után {price / peak - 1:+.0%}"
    held_min = (now - pos["opened_at"]) / 60
    if held_min >= c.max_hold_h * 60:
        return 1.0, f"időkorlát ({c.max_hold_h:g} óra): {x - 1:+.0%}"
    if held_min >= c.stale_min and x < 1.05 and not pos["tp1_done"]:
        return 1.0, f"nem indult be {c.stale_min:.0f} perc alatt: {x - 1:+.0%}"
    return None


# =================================================================================== a sniper
class Sniper:
    def __init__(self, store, cfg: Cfg | None = None, notify: Callable | None = None,
                 client: httpx.AsyncClient | None = None, auto_fn: Callable[[], bool] | None = None):
        self.store, self.c = store, cfg or Cfg()
        # automata módban magától vesz; kézi módban a szűrőn átjutott tokenek ajánlatként várnak a gombnyomásra
        self.auto_fn = auto_fn or (lambda: True)
        self.picks: dict[str, dict] = {}
        self.notify = notify or (lambda *a, **k: None)
        self.http = client or httpx.AsyncClient(timeout=15, headers={"User-Agent": "ai-trader-sniper/1.0",
                                                                     "Accept": "application/json"})
        with store.transaction():
            for stmt in SCHEMA.strip().split(";"):
                if stmt.strip():
                    store._exec(stmt)
        if store.get("sniper_cash") is None:
            store.set("sniper_cash", self.c.start_usd)
            store.set("sniper_start", self.c.start_usd)
            store.set("sniper_since", time.time())
        self.last_step = 0.0
        self.last_error = ""
        self._backoff: dict[str, float] = {}
        self._gecko_i = 0
        self._lock = asyncio.Lock()   # lépés és törlés nem futhat egyszerre

    # ----------------------------------------------------------------------- állapot
    @property
    def enabled(self) -> bool:
        return bool(self.store.get("sniper_on", True)) and not self.store.get("sniper_stopped")

    def set_enabled(self, on: bool, who: str) -> None:
        self.store.set("sniper_on", bool(on))
        if on and self.store.get("sniper_stopped"):
            self.store.set("sniper_stopped", "")
        self.store.event("info", "sniper", f"sniper {'bekapcsolva' if on else 'kikapcsolva'} ({who})")

    @property
    def cash(self) -> float:
        return float(self.store.get("sniper_cash", self.c.start_usd))

    def _cash_add(self, x: float) -> None:
        self.store.set("sniper_cash", self.cash + x)

    def open_snipes(self) -> list[dict]:
        return self.store._all("SELECT * FROM snipes WHERE status='open' ORDER BY opened_at DESC")

    def mark_value(self, s: dict) -> float:
        px = s.get("last_price") or s["entry_price"]
        return s["qty_left"] * px * (1 - self.c.dex_fee - self.c.bot_fee - self.c.slip)

    def equity(self) -> float:
        return self.cash + sum(self.mark_value(s) for s in self.open_snipes())

    def stats(self) -> dict:
        closed = self.store._all("SELECT pnl FROM snipes WHERE status='closed'")
        wins = sum(1 for r in closed if (r["pnl"] or 0) > 0)
        gross_w = sum(r["pnl"] for r in closed if (r["pnl"] or 0) > 0)
        gross_l = -sum(r["pnl"] for r in closed if (r["pnl"] or 0) < 0)
        start = float(self.store.get("sniper_start", self.c.start_usd))
        eq = self.equity()
        return {"start": start, "equity": eq, "cash": self.cash, "mult": eq / start if start else 0,
                "closed": len(closed), "wins": wins, "losses": len(closed) - wins,
                "net": sum(r["pnl"] or 0 for r in closed), "profit_factor": (gross_w / gross_l) if gross_l else None,
                "open": len(self.open_snipes()), "since": self.store.get("sniper_since")}

    def state(self) -> dict:
        since = time.time() - 86400
        rows = self.store._all("SELECT stage, ok, COUNT(*) n FROM snipe_seen WHERE ts>=? GROUP BY stage, ok", (since,))
        funnel = {s: {"passed": 0, "rejected": 0} for s in STAGES}
        for r in rows:
            # aki a "devlp" lépcsőn átment, az minden korábbin is átment
            idx = STAGES.index(r["stage"]) if r["stage"] in STAGES else 0
            if r["ok"]:
                for s in STAGES[:idx + 1]:
                    funnel[s]["passed"] += r["n"]
            else:
                funnel[r["stage"]]["rejected"] += r["n"]
                for s in STAGES[:idx]:
                    funnel[s]["passed"] += r["n"]
        buys = self.store._one("SELECT COUNT(*) n FROM snipe_tx WHERE side='BUY' AND ts>=?", (since,))["n"]
        sells = self.store._one("SELECT COUNT(*) n FROM snipe_tx WHERE side='SELL' AND ts>=?", (since,))["n"]
        funnel["buy"]["passed"], funnel["sell"]["passed"] = buys, sells
        checked = self.store._one("SELECT COUNT(*) n FROM snipe_seen WHERE ts>=?", (since,))["n"]
        rejected = self.store._one("SELECT COUNT(*) n FROM snipe_seen WHERE ts>=? AND ok=0", (since,))["n"]
        opens = []
        for s in self.open_snipes():
            px = s.get("last_price") or s["entry_price"]
            opens.append({**{k: s[k] for k in ("id", "chain", "token", "symbol", "name", "opened_at", "entry_price",
                                               "cost_usd", "proceeds_usd", "entry_fdv", "url", "tp1_done", "last_liq")},
                          "price": px, "x": px / s["entry_price"], "value": self.mark_value(s),
                          "pnl": self.mark_value(s) + s["proceeds_usd"] - s["cost_usd"],
                          "fdv": (s["entry_fdv"] or 0) * px / s["entry_price"]})
        return {"enabled": self.enabled, "stopped": self.store.get("sniper_stopped") or "", "auto": bool(self.auto_fn()),
                "picks": self.live_picks(),
                "last_step": self.last_step, "error": self.last_error, "chains": list(self.c.chains),
                "stats": self.stats(), "funnel": funnel, "stage_names": STAGE_NAMES,
                "counts": {"checked": checked, "sniped": buys, "rejected": rejected},
                "open": opens,
                "candidates": self.store._all("SELECT chain, token, symbol, name, stage, ok, reason, ts FROM snipe_seen "
                                              "ORDER BY ts DESC LIMIT 30"),
                "tx": self.store._all("SELECT t.ts, t.side, t.usd, t.price, t.fdv, t.reason, s.symbol, s.chain, s.url "
                                      "FROM snipe_tx t JOIN snipes s ON s.id=t.snipe_id ORDER BY t.ts DESC LIMIT 50"),
                "closed": self.store._all("SELECT id, chain, symbol, opened_at, closed_at, cost_usd, proceeds_usd, pnl, "
                                          "reason, url FROM snipes WHERE status='closed' ORDER BY closed_at DESC LIMIT 30"),
                "rules": self.rules_text()}

    def rules_text(self) -> str:
        c = self.c
        return (f"Vétel: ${c.size_usd:g}/kötés (max a készpénz 10%-a), legfeljebb {c.max_open} nyitott, napi {c.max_new_per_day} új. "
                f"Szűrők: likviditás ≥ ${c.min_liq:,.0f} (ETH-on ${c.min_liq_eth:,.0f}), {c.min_age_min:g} perc–{c.max_age_h:g} óra "
                f"kor, nyilvános kód, nincs honeypot/verés/fagyasztás, adó ≤ {c.max_tax:.0%}, ≥ {c.min_holders} holder, top10 ≤ "
                f"{c.max_top10:.0%}, fejlesztő ≤ {c.max_creator:.0%}, LP ≥ {c.min_lp_locked:.0%} zárolt. Eladás: stop "
                f"{c.stop - 1:+.0%}, {c.tp1:g}×-nél a fele, {c.trail_from:g}× fölött követő stop a csúcs {c.trail:.0%}-án, "
                f"rug-figyelés, {c.max_hold_h:g} órás időkorlát. Költségek: DEX {c.dex_fee:.2%} + bot {c.bot_fee:.0%} + "
                f"csúszás {c.slip:.0%} + gáz. Leáll, ha a számla {c.kill_frac:.0%}-a elveszett.")

    def summary(self) -> str:
        st = self.stats()
        return (f"Memecoin-sniper (papír, külön számla): ${st['equity']:,.2f} (kezdő ${st['start']:,.0f}, {st['mult']:.2f}×), "
                f"{st['closed']} lezárt snipe ({st['wins']} nyerő / {st['losses']} vesztő), nettó {st['net']:+.2f} USD, "
                f"{st['open']} nyitott, {'fut' if self.enabled else 'áll'}")

    # ----------------------------------------------------------------------- HTTP
    async def _get(self, url: str, key: str) -> Any:
        if time.time() < self._backoff.get(key, 0):
            return None
        try:
            r = await self.http.get(url)
        except httpx.HTTPError as e:
            self.last_error = f"{key}: {type(e).__name__}"
            return None
        if r.status_code == 429:
            self._backoff[key] = time.time() + 60
            self.last_error = f"{key}: kéréskorlát, 60 mp szünet"
            return None
        if r.status_code >= 400:
            self.last_error = f"{key}: HTTP {r.status_code}"
            return None
        try:
            return r.json()
        except ValueError:
            return None

    async def _pairs_for_tokens(self, chain: str, tokens: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(tokens), 30):
            d = await self._get(f"{DEX}/tokens/v1/{chain}/{','.join(tokens[i:i + 30])}", "dex")
            if isinstance(d, list):
                out.extend(d)
        return out

    async def candidates(self) -> list[dict]:
        """A friss, aktív tokenek legjobb (legnagyobb likviditású, valódi AMM-) párja."""
        seen: dict[str, list[str]] = {}
        for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1", "/token-boosts/top/v1"):
            d = await self._get(DEX + path, "dexfeed")
            for x in d if isinstance(d, list) else []:
                ch, tok = x.get("chainId"), x.get("tokenAddress")
                if ch in self.c.chains and tok and tok not in seen.setdefault(ch, []):
                    seen[ch].append(tok)
        # GeckoTerminal: az épp felkapott poolok, körönként egy lánc (a kulcs nélküli keret szűk)
        if self.c.chains:
            ch = self.c.chains[self._gecko_i % len(self.c.chains)]
            self._gecko_i += 1
            d = await self._get(f"{GECKO}/networks/{GECKO_NET.get(ch, ch)}/trending_pools?duration=1h", "gecko")
            for p in (d or {}).get("data") or [] if isinstance(d, dict) else []:
                tid = (((p.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id") or ""
                tok = tid.split("_", 1)[1] if "_" in tid else ""
                if tok and tok not in seen.setdefault(ch, []):
                    seen[ch].append(tok)
        best: dict[str, dict] = {}
        for ch, toks in seen.items():
            for p in await self._pairs_for_tokens(ch, toks[:60]):
                if p.get("dexId") in DEX_SKIP:
                    continue
                tok = (p.get("baseToken") or {}).get("address")
                if not tok:
                    continue
                k = f"{ch}:{tok}"
                if k not in best or _f((p.get("liquidity") or {}).get("usd")) > _f((best[k].get("liquidity") or {}).get("usd")):
                    best[k] = p
        return list(best.values())

    async def security(self, chain: str, token: str, pair: dict) -> tuple[str, bool, str]:
        gid = CHAINS[chain]["goplus"]
        if chain == "solana":
            d = await self._get(f"{GOPLUS}/solana/token_security?contract_addresses={token}", "goplus")
            gp = next(iter(((d or {}).get("result") or {}).values()), None) if isinstance(d, dict) else None
            rc = await self._get(f"{RUGCHECK}/tokens/{token}/report/summary", "rugcheck")
            return screen_solana(gp, rc if isinstance(rc, dict) else None, self.c)
        d = await self._get(f"{GOPLUS}/token_security/{gid}?contract_addresses={token}", "goplus")
        res = ((d or {}).get("result") or {}) if isinstance(d, dict) else {}
        gp = res.get(token.lower()) or next(iter(res.values()), None)
        pairs = {(x.get("pair") or "").lower() for x in (gp or {}).get("dex") or []}
        pairs.add((pair.get("pairAddress") or "").lower())
        return screen_evm(gp, pairs, self.c)

    # ----------------------------------------------------------------------- lépés
    def _seen(self, key: str) -> dict | None:
        return self.store._one("SELECT * FROM snipe_seen WHERE key=?", (key,))

    def _record(self, p: dict, stage: str, ok: bool, reason: str, hard: bool = False) -> None:
        bt = p.get("baseToken") or {}
        self.store._exec("INSERT OR REPLACE INTO snipe_seen(key, ts, chain, token, symbol, name, stage, ok, reason, hard, data) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (f"{p.get('chainId')}:{bt.get('address')}", time.time(), p.get("chainId"), bt.get("address"),
                          bt.get("symbol"), bt.get("name"), stage, int(ok), reason[:300], int(hard),
                          json.dumps({"liq": (p.get("liquidity") or {}).get("usd"), "fdv": p.get("fdv"), "url": p.get("url")})))

    async def step(self) -> None:
        async with self._lock:
            await self._step()

    async def reset(self, who: str) -> dict:
        """Minden snipe, tranzakció és látott-lista törlése, a számla újra a kezdőösszeg."""
        async with self._lock:
            with self.store.transaction():
                n = self.store._one("SELECT COUNT(*) n FROM snipes")["n"]
                for t in ("snipes", "snipe_tx", "snipe_seen"):
                    self.store._exec(f"DELETE FROM {t}")
                self.store.set("sniper_cash", self.c.start_usd)
                self.store.set("sniper_start", self.c.start_usd)
                self.store.set("sniper_since", time.time())
                self.store.set("sniper_stopped", "")
            self.last_error = ""
            self._backoff.clear()
            self.picks.clear()
        msg = f"Sniper nullázva ({who}): {n} snipe törölve, új számla ${self.c.start_usd:,.0f}"
        self.store.event("info", "sniper", msg)
        log.info(msg)
        return {"deleted": n, "cash": self.c.start_usd}

    async def _step(self) -> None:
        self.last_step = time.time()
        await self.manage()
        if not self.enabled:
            return
        st = self.stats()
        if st["equity"] < st["start"] * self.c.kill_frac:
            reason = f"a számla {st['equity']:,.0f} USD-re esett (kezdő {st['start']:,.0f}): automatikus leállás"
            self.store.set("sniper_stopped", reason)
            self.store.event("critical", "sniper", reason)
            self.notify(f"🛑 Sniper leállt: {reason}", urgent=True, key="sniper_kill", min_gap_s=86400)
            return
        await self.scan()

    async def scan(self) -> None:
        now = time.time()
        pairs = await self.candidates()
        held = {s["token"] for s in self.open_snipes()}
        day_buys = self.store._one("SELECT COUNT(*) n FROM snipes WHERE opened_at>=?", (now - 86400,))["n"]
        checks = 0
        ranked = sorted(pairs, key=lambda p: -_f((p.get("volume") or {}).get("h1")))
        for p in ranked:
            bt = p.get("baseToken") or {}
            tok, chain = bt.get("address"), p.get("chainId")
            key = f"{chain}:{tok}"
            if tok in held:
                continue
            prev = self._seen(key)
            if prev and (prev["hard"] or prev["ok"] and prev["stage"] == "buy"
                         or now - prev["ts"] < self.c.recheck_min * 60):
                continue
            if self.store._one("SELECT id FROM snipes WHERE token=? AND opened_at>=?", (tok, now - 86400)):
                continue
            ok, why = screen_pair(p, now, self.c)
            if not ok:
                self._record(p, "pair", False, why)
                continue
            if checks >= self.c.checks_per_step:
                break  # a többi a következő körben (a biztonsági API-k kerete véges)
            checks += 1
            stage, ok, why2 = await self.security(chain, tok, p)
            hard = not ok and "nem érhető el" not in why2 and "még nem" not in why2 and stage != "holders"
            if not ok:
                self._record(p, stage, False, why2, hard=hard)
                continue
            if len(self.open_snipes()) >= self.c.max_open:
                self._record(p, "buy", False, f"átment minden szűrőn, de már {self.c.max_open} nyitott snipe van")
                continue
            if day_buys >= self.c.max_new_per_day:
                self._record(p, "buy", False, f"napi {self.c.max_new_per_day} vételi keret elfogyott")
                continue
            if not self.auto_fn():
                self._add_pick(key, p, f"{why} | {why2}")
                continue
            if self.buy(p, f"{why} | {why2}"):
                day_buys += 1
                held.add(tok)

    PICK_TTL_S = 15 * 60

    def _add_pick(self, key: str, p: dict, why: str) -> None:
        bt = p.get("baseToken") or {}
        self.picks[key] = {"key": key, "ts": time.time(), "pair": p, "why": why, "chain": p.get("chainId"),
                           "symbol": bt.get("symbol") or "?", "name": bt.get("name"), "url": p.get("url"),
                           "liq": _f((p.get("liquidity") or {}).get("usd")), "fdv": _f(p.get("fdv") or p.get("marketCap"))}
        self._record(p, "devlp", True, "kézi mód: minden szűrőn átment, a vételi gombra vár")
        msg = f"🟡 Sniper-ajánlat {bt.get('symbol')} ({CHAINS[p['chainId']]['name']}): kézi módban a te döntésedre vár"
        self.store.event("warn", "sniper", msg, bt.get("symbol"))
        self.notify(msg, key=f"snipepick{key}", min_gap_s=3600)

    def live_picks(self) -> list[dict]:
        now = time.time()
        for k in [k for k, v in self.picks.items() if now - v["ts"] > self.PICK_TTL_S]:
            del self.picks[k]
        return [{k: v for k, v in x.items() if k != "pair"} for x in sorted(self.picks.values(), key=lambda x: -x["ts"])]

    async def buy_pick(self, key: str) -> dict:
        """Kézi vétel egy ajánlatra: friss árral újra átengedjük a pár-szűrőn, aztán papírvétel."""
        async with self._lock:
            pick = self.picks.get(key)
            if not pick or time.time() - pick["ts"] > self.PICK_TTL_S:
                self.picks.pop(key, None)
                raise ValueError("ez az ajánlat már lejárt (15 perc), várd meg a következőt")
            if len(self.open_snipes()) >= self.c.max_open:
                raise ValueError(f"már {self.c.max_open} nyitott snipe van")
            old = pick["pair"]
            fresh = await self._get(f"{DEX}/latest/dex/pairs/{old['chainId']}/{old['pairAddress']}", "dex")
            pairs = (fresh.get("pairs") or []) if isinstance(fresh, dict) else []
            p = pairs[0] if pairs else None
            if not p:
                raise ValueError("nem kaptam friss árat a DexScreenertől, próbáld újra pár másodperc múlva")
            ok, why = screen_pair(p, time.time(), self.c)
            if not ok:
                self.picks.pop(key, None)
                raise ValueError(f"közben megváltozott a piac: {why}")
            if not self.buy(p, f"kézi vétel | {pick['why']}"):
                raise ValueError("nincs elég szabad készpénz a sniper-számlán")
            self.picks.pop(key, None)
            return {"ok": True, "symbol": pick["symbol"]}

    def sell_one(self, sid: int, reason: str = "kézi eladás") -> bool:
        s = next((x for x in self.open_snipes() if x["id"] == sid), None)
        if not s:
            return False
        self.sell(s, 1.0, s.get("last_price") or 0, s.get("last_liq") or 0, reason)
        return True

    def buy(self, p: dict, why: str) -> bool:
        chain = p["chainId"]
        bt = p.get("baseToken") or {}
        price, liq = _f(p.get("priceUsd")), _f((p.get("liquidity") or {}).get("usd"))
        size = min(self.c.size_usd, self.cash * 0.10)
        gas = CHAINS[chain]["gas"]
        if price <= 0 or size < 5 or size + gas > self.cash:
            self._record(p, "buy", False, "nincs elég szabad készpénz a sniper-számlán")
            return False
        qty, eff = buy_fill(price, liq, size, chain, self.c)
        cost = size + gas
        fdv = _f(p.get("fdv") or p.get("marketCap"))
        with self.store.transaction():
            cur = self.store._exec(
                "INSERT INTO snipes(chain, token, pair, symbol, name, opened_at, entry_price, qty, qty_left, cost_usd, "
                "entry_liq, entry_fdv, peak_price, last_price, last_liq, status, url, meta) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?)",
                (chain, bt.get("address"), p.get("pairAddress"), bt.get("symbol") or "?", bt.get("name"), time.time(),
                 eff, qty, qty, cost, liq, fdv * eff / price if price else fdv, eff, price, liq, p.get("url"),
                 json.dumps({"why": why, "pool_price": price}, ensure_ascii=False)))
            sid = cur.lastrowid
            self.store._exec("INSERT INTO snipe_tx(ts, snipe_id, side, usd, price, qty, fdv, reason) VALUES (?,?,?,?,?,?,?,?)",
                             (time.time(), sid, "BUY", cost, eff, qty, fdv, why[:300]))
            self._cash_add(-cost)
        self._record(p, "buy", True, why)
        msg = f"🎯 Snipe VÉTEL {bt.get('symbol')} ({CHAINS[chain]['name']}): ${cost:.2f}, piaci érték ${fdv:,.0f}"
        self.store.event("trade", "sniper", msg, bt.get("symbol"))
        self.notify(msg, key=f"snipebuy{sid}")
        return True

    async def manage(self) -> None:
        opens = self.open_snipes()
        if not opens:
            return
        by_chain: dict[str, list[dict]] = {}
        for s in opens:
            by_chain.setdefault(s["chain"], []).append(s)
        now = time.time()
        for chain, ss in by_chain.items():
            d = await self._get(f"{DEX}/latest/dex/pairs/{chain}/{','.join(s['pair'] for s in ss[:30])}", "dex")
            if not isinstance(d, dict):
                continue
            live = {(p.get("pairAddress") or "").lower(): p for p in d.get("pairs") or [] if p}
            for s in ss:
                p = live.get(s["pair"].lower())
                if p is None:
                    # a pár eltűnt (törölt pool): rugnak vesszük, ha a likviditás már korábban is zuhant
                    if (s.get("last_liq") or 0) < s["entry_liq"] * self.c.rug_liq:
                        self.sell(s, 1.0, s.get("last_price") or 0, 0.0, "RUG: a pool eltűnt")
                    continue
                price, liq = _f(p.get("priceUsd")), _f((p.get("liquidity") or {}).get("usd"))
                if price <= 0:
                    continue
                self.store._exec("UPDATE snipes SET last_price=?, last_liq=?, peak_price=MAX(peak_price, ?) WHERE id=?",
                                 (price, liq, price, s["id"]))
                s.update(last_price=price, last_liq=liq, peak_price=max(s["peak_price"], price))
                sig = exit_signal(s, price, liq, now, self.c)
                if sig:
                    self.sell(s, sig[0], price, liq, sig[1])

    def sell(self, s: dict, frac: float, price: float, liq: float, reason: str) -> None:
        qty = s["qty_left"] * frac
        if frac >= 0.999:
            qty = s["qty_left"]
        proceeds = sell_fill(price, liq, qty, s["chain"], self.c) if price > 0 else 0.0
        left = s["qty_left"] - qty
        full = left <= s["qty"] * 1e-9
        total_in = s["proceeds_usd"] + proceeds
        with self.store.transaction():
            self.store._exec("INSERT INTO snipe_tx(ts, snipe_id, side, usd, price, qty, fdv, reason) VALUES (?,?,?,?,?,?,?,?)",
                             (time.time(), s["id"], "SELL", proceeds, price, qty,
                              (s["entry_fdv"] or 0) * price / s["entry_price"] if s["entry_price"] else None, reason[:300]))
            if full:
                self.store._exec("UPDATE snipes SET qty_left=0, proceeds_usd=?, status='closed', closed_at=?, pnl=?, reason=? "
                                 "WHERE id=?", (total_in, time.time(), total_in - s["cost_usd"], reason[:300], s["id"]))
            else:
                self.store._exec("UPDATE snipes SET qty_left=?, proceeds_usd=?, tp1_done=1 WHERE id=?",
                                 (left, total_in, s["id"]))
            self._cash_add(proceeds)
        s.update(qty_left=0 if full else left, proceeds_usd=total_in, tp1_done=1)
        pnl = f", eredmény {total_in - s['cost_usd']:+.2f} USD" if full else ""
        msg = f"{'💰' if total_in > s['cost_usd'] or not full else '🔻'} Snipe ELADÁS {s['symbol']}: ${proceeds:.2f} ({reason}){pnl}"
        self.store.event("trade", "sniper", msg, s["symbol"])
        self.notify(msg, key=f"snipesell{s['id']}{int(frac * 100)}")

    def close_all(self, reason: str) -> int:
        """Kézi zárás a legutóbb látott áron (a következő lépés nélküli, azonnali papírzárás)."""
        n = 0
        for s in self.open_snipes():
            self.sell(s, 1.0, s.get("last_price") or 0, s.get("last_liq") or 0, reason)
            n += 1
        return n

    async def aclose(self) -> None:
        await self.http.aclose()

