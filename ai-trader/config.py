"""Beállítások környezeti változókból, induláskori ellenőrzéssel.

Minden kockázati határ itt van, és kódban érvényesül: a nyelvi modell nem írhatja felül.
Hibás vagy veszélyes érték esetén a szolgáltatás el sem indul (ConfigError).
"""
from __future__ import annotations

import os
import json
from urllib.parse import quote_plus
from dataclasses import dataclass, field, replace

LIVE_CONFIRM_PHRASE = "I_UNDERSTAND_REAL_MONEY"

def _gnews(q: str) -> str:
    """Google News RSS-keresés az elmúlt egy napra."""
    return f"https://news.google.com/rss/search?q={quote_plus(q + ' when:1d')}&hl=en-US&gl=US&ceid=US:en"


DEFAULT_FEEDS = [
    # Donald Trump: a szavai a legnagyobb piacmozgatók. Az ezzel kezdődő ("Trump") források percenként frissülnek,
    # és a piaci vonatkozású posztok azonnal riasztást és döntési kört indítanak.
    ("Trump – Truth Social posztok", "https://www.trumpstruth.org/feed"),
    ("Trump – piaci hírek (Google News)",
     "https://news.google.com/rss/search?q=Trump+(tariff+OR+tariffs+OR+Fed+OR+China+OR+stocks+OR+oil+OR+crypto+OR+sanctions"
     "+OR+%22executive+order%22)+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("Trump – Fehér Ház rendeletek", "https://www.whitehouse.gov/presidential-actions/feed/"),
    ("Trump – Fehér Ház hírek", "https://www.whitehouse.gov/news/feed/"),
    # RADAR: mindenki és minden, ami árfolyamot mozgathat. Kulcsszavasan, azonnal értékelve (nem vár az AI-ra);
    # piaci vonatkozású friss hírnél riasztás és döntési kör. 2 percenként frissül.
    ("Radar – Elon Musk", _gnews('"Elon Musk" (Tesla OR Dogecoin OR crypto OR bitcoin OR X OR SpaceX OR xAI OR tweet OR post)')),
    ("Radar – Fed és jegybankok", _gnews('Powell OR Lagarde OR "Bank of Japan" OR Ueda OR Bessent OR "rate decision" OR FOMC')),
    ("Radar – világpolitika", _gnews('(Xi Jinping OR Putin OR Zelensky OR Netanyahu OR Khamenei OR "Kim Jong Un" OR Modi) '
                                     '(sanctions OR war OR missile OR deal OR tariffs OR ceasefire OR oil OR strike)')),
    ("Radar – milliárdosok és befektetők", _gnews('"Warren Buffett" OR "Michael Saylor" OR "Bill Ackman" OR "Cathie Wood" OR '
                                                  '"Michael Burry" OR "Jamie Dimon" OR "Larry Fink" OR "Ray Dalio" OR "Peter Thiel"')),
    ("Radar – tech-vezérek", _gnews('"Jensen Huang" OR "Tim Cook" OR Zuckerberg OR "Sam Altman" OR Nadella OR "Sundar Pichai"')),
    ("Radar – kripto-szereplők", _gnews('Vitalik OR "Changpeng Zhao" OR "Brian Armstrong" OR "Justin Sun" OR "Paolo Ardoino" OR '
                                       '"SEC crypto" OR "crypto bill" OR "stablecoin law"')),
    ("Radar – streamerek és influenszerek", _gnews('(MrBeast OR "Kai Cenat" OR IShowSpeed OR "Adin Ross" OR xQc OR "Logan Paul" '
                                                  'OR "Andrew Tate" OR "Kim Kardashian" OR Drake) (coin OR token OR crypto OR memecoin)')),
    ("Radar – memecoin-láz", _gnews('memecoin OR "meme coin" (surge OR soars OR rally OR launch OR rug OR "all-time high")')),
    ("Radar – katasztrófák (GDACS)", "https://www.gdacs.org/xml/rss.xml"),
    ("Radar – földrengések (USGS)", "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_week.atom"),
    # A világ legnagyobb hír- és pénzügyi portáljai (RSS). Bármelyik kieshet: a hibát a
    # felület forrásonként mutatja, és a többi forrás tovább dolgozik.
    ("Bloomberg Markets", "https://feeds.bloomberg.com/markets/news.rss"),
    ("Bloomberg Economics", "https://feeds.bloomberg.com/economics/news.rss"),
    ("Financial Times", "https://www.ft.com/markets?format=rss"),
    ("Wall Street Journal", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("New York Times", "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml"),
    ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("The Guardian", "https://www.theguardian.com/uk/business/rss"),
    ("The Economist", "https://www.economist.com/finance-and-economics/rss.xml"),
    ("Reuters (Google News)", "https://news.google.com/rss/search?q=site:reuters.com+markets+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("AP (Google News)", "https://news.google.com/rss/search?q=site:apnews.com+economy+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("Investing.com", "https://www.investing.com/rss/news_25.rss"),
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("The Block", "https://www.theblock.co/rss.xml"),
    ("Decrypt", "https://decrypt.co/feed"),
]

TIMEFRAME_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600, "12h": 43200, "1d": 86400,
}


class ConfigError(Exception):
    pass


def _str(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


def _bool(name: str, default: bool) -> bool:
    raw = _str(name)
    if not raw:
        return default
    low = raw.lower()
    if low in ("1", "true", "yes", "on", "igen"):
        return True
    if low in ("0", "false", "no", "off", "nem"):
        return False
    raise ConfigError(f"{name}={raw!r}: igen/nem (true/false) értéket várok")


def _num(name: str, default: float, lo: float, hi: float) -> float:
    raw = _str(name)
    if not raw:
        return default
    try:
        v = float(raw.replace(",", "."))
    except ValueError as e:
        raise ConfigError(f"{name}={raw!r}: számot várok") from e
    if not (lo <= v <= hi):
        raise ConfigError(f"{name}={raw}: a megengedett tartomány {lo}..{hi}")
    return v


def _int(name: str, default: int, lo: int, hi: int) -> int:
    v = _num(name, default, lo, hi)
    if v != int(v):
        raise ConfigError(f"{name}: egész számot várok")
    return int(v)


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    v = _str(name, default).lower()
    if v not in allowed:
        raise ConfigError(f"{name}={v!r}: lehetséges értékek: {', '.join(allowed)}")
    return v


def _symbols(raw: str) -> list[str]:
    out: list[str] = []
    for part in raw.split(","):
        s = part.strip().upper()
        if not s:
            continue
        if "/" not in s:
            raise ConfigError(f"SYMBOLS: {s!r} formátuma BÁZIS/KVÓTA legyen, pl. BTC/USDT")
        base, quote = s.split("/", 1)
        if not base.isalnum() or not quote.replace(":", "").isalnum():
            raise ConfigError(f"SYMBOLS: érvénytelen piac {s!r}")
        if s not in out:
            out.append(s)
    if not out:
        raise ConfigError("SYMBOLS: legalább egy piac kell")
    if len(out) > 20:
        raise ConfigError("SYMBOLS: legfeljebb 20 kitűzött kriptopiac")
    quotes = {s.split("/")[1] for s in out}
    if len(quotes) != 1:
        raise ConfigError("SYMBOLS: minden piac ugyanabban a kvótában legyen (pl. mind USDT)")
    return out


def _watchlist(raw: str) -> list[str]:
    from universe import normalize
    out: list[str] = []
    if raw.strip().lower() in ("none", "-", "off"):
        return out
    for part in raw.split(","):
        if not part.strip():
            continue
        sym = normalize(part)
        if not sym or "/" in sym:
            raise ConfigError(f"WATCHLIST: érvénytelen ticker {part!r} (Yahoo-formátum: TSLA, GC=F, EURUSD=X)")
        if sym not in out:
            out.append(sym)
    return out


def _gemini_key() -> str:
    """GEMINI_API_KEY, GEMINI_API_KEY_2, GEMINI_API_KEY_3, ... (a Railway/böngésző néha számot fűz a névhez) vagy GOOGLE_API_KEY."""
    import re
    names = sorted((n for n in os.environ if re.fullmatch(r"GEMINI_API_KEY(_\d+)?", n)),
                   key=lambda n: (n != "GEMINI_API_KEY", n))
    for n in names + ["GOOGLE_API_KEY"]:
        v = _str(n)
        if v:
            return v
    return ""


def _feeds(raw: str) -> list[tuple[str, str]]:
    if not raw:
        return list(DEFAULT_FEEDS)
    out = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if "|" not in item:
            raise ConfigError("NEWS_FEEDS: elemenként 'Név|https://...' formátum kell")
        name, url = item.split("|", 1)
        if not url.startswith("https://"):
            raise ConfigError(f"NEWS_FEEDS: csak https forrás engedélyezett ({name})")
        out.append((name.strip(), url.strip()))
    return out


@dataclass(frozen=True)
class Settings:
    # működés
    trading_mode: str                 # paper | live
    control_mode: str                 # auto | approve | manual (indulási érték; a felületen váltható)
    exchange: str                     # ccxt azonosító: binance, kraken, ...
    data_exchange: str
    exchange_sandbox: bool
    symbols: list[str]                # kitűzött kripto (ccxt): BTC/USDT, ...
    watchlist: list[str]              # kitűzött egyéb (Yahoo): TSLA, AAPL, GC=F, ...
    asset_classes: list[str]
    focus_size: int
    scan_minutes: int
    scan_full_hours: int
    all_listed: bool
    autonomy_hours: int
    quote: str
    decision_tf: str
    context_tfs: list[str]
    allow_short: bool
    # kockázat (kódban érvényesül)
    paper_start_equity: float
    risk_per_trade: float
    max_position_pct: float
    max_open_positions: int
    max_exposure_pct: float
    daily_loss_limit: float
    kill_drawdown: float
    min_confidence: float
    max_order_usd: float
    min_reward_risk: float
    fee_rate: float
    slippage: float
    trail_atr: float
    emergency_exit: bool
    loss_cooldown_bars: int
    # AI
    ai_enabled: bool
    model_decision: str
    model_triage: str
    model_chat: str
    effort_decision: str
    effort_triage: str
    effort_chat: str
    ai_daily_budget_usd: float
    claude_fallbacks: bool
    ai_provider: str
    gemini_key: str
    gemini_models: list[str]
    gemini_min_interval: float
    frugal: bool
    web_search_tool: str
    # ütemezés
    sentinel_seconds: int
    market_seconds: int
    news_seconds: int
    search_minutes: int
    decision_min_gap_minutes: int
    decision_max_per_hour: int
    decision_heartbeat_minutes: int
    proposal_ttl_minutes: int
    # villámriasztó
    crash_z: float
    crash_drop_pct: float
    pump_z: float
    # egyéb
    feeds: list[tuple[str, str]] = field(default_factory=list)
    db_path: str = "/data/ai_trader.db"
    tz: str = "Europe/Budapest"
    loops: bool = True
    app_password: str = ""
    app_auth: bool = False
    telegram_token: str = ""
    telegram_chat_id: str = ""
    ntfy_topic: str = ""
    exchange_api_key: str = ""
    exchange_api_secret: str = ""
    exchange_password: str = ""
    alpaca_key: str = ""
    alpaca_secret: str = ""
    alpaca_paper: bool = True
    # kilépés: fix célár helyett követő stop (a visszateszt szerint a nyerők futni hagyása hozza a profitot)
    take_profit_r: float = 20.0   # a célár a kockázat ennyiszerese: 20R = gyakorlatilag nincs fix cél
    max_correlation: float = 0.8  # ennél jobban együtt mozgó papírból nem nyit másodikat (pl. V + MA); 1 = kikapcsolva
    stop_atr: float = 4.0         # kezdő stop távolsága a szabálymag belépéseinél (ATR)
    emergency_atr: float = 2.0    # riasztásra csak ekkora (napi ATR-ben mért) ellenirányú mozgásnál van vészkiszállás
    breakeven_atr: float = 4.0    # ennyi ATR nyereségnél kerül a stop nullszaldóra
    # a chat külön AI-ja (alapból kulcs nélküli, ingyenes, OpenAI-kompatibilis végpont), hogy a Gemini-keret a döntéseké maradjon
    chat_ai: bool = True
    chat_ai_url: str = "https://text.pollinations.ai/openai"
    chat_ai_model: str = "openai-fast"
    chat_ai_key: str = ""
    # memecoin-sniper: papírpénz, külön számla (a fő bot számaitól elkülönítve)
    sniper: bool = True
    sniper_start_usd: float = 1000.0
    sniper_size_usd: float = 50.0
    sniper_max_open: int = 5
    sniper_seconds: int = 30
    sniper_chains: tuple = ("solana", "base", "ethereum", "bsc")
    # --- risk_limits.json (kemény limitek; az LLM nem írhatja felül) ---
    allowed_symbols: list[str] = field(default_factory=list)   # üres = nincs szűkítés
    max_trades_per_day: int = 0                                 # 0 = nincs korlát
    weekly_loss_limit: float = 0.0                              # 0 = nincs korlát
    min_edge_cost_ratio: float = 0.0                            # várható nyereség / körös költség minimuma
    llm_veto_on_error: bool = True                              # az AI-szűrő hibájakor a jel elutasítva
    decision_mode: str = "filter"                               # filter: szabálymag + AI-vétó; ai: az AI dönt
    demo_min_days: int = 90
    demo_min_trades: int = 30
    demo_max_drawdown: float = 0.15
    limits_version: str = ""

    @property
    def is_live(self) -> bool:
        return self.trading_mode == "live"

    def public_summary(self) -> dict:
        """A felületnek mutatható beállítások (titkok nélkül)."""
        return {
            "trading_mode": self.trading_mode,
            "exchange": self.exchange,
            "data_exchange": self.data_exchange,
            "sandbox": self.exchange_sandbox,
            "symbols": self.symbols,
            "watchlist": self.watchlist,
            "asset_classes": self.asset_classes,
            "focus_size": self.focus_size,
            "scan_minutes": self.scan_minutes,
            "all_listed": self.all_listed,
            "autonomy_hours": self.autonomy_hours,
            "alpaca": bool(self.alpaca_key),
            "decision_tf": self.decision_tf,
            "context_tfs": self.context_tfs,
            "allow_short": self.allow_short,
            "risk_per_trade": self.risk_per_trade,
            "max_position_pct": self.max_position_pct,
            "max_open_positions": self.max_open_positions,
            "max_exposure_pct": self.max_exposure_pct,
            "daily_loss_limit": self.daily_loss_limit,
            "kill_drawdown": self.kill_drawdown,
            "min_confidence": self.min_confidence,
            "max_order_usd": self.max_order_usd,
            "ai_enabled": self.ai_enabled,
            "models": {"decision": self.model_decision, "triage": self.model_triage, "chat": self.model_chat},
            "ai_daily_budget_usd": self.ai_daily_budget_usd,
            "ai_provider": self.ai_provider,
            "decision_mode": self.decision_mode,
            "allowed_symbols": self.allowed_symbols,
            "max_trades_per_day": self.max_trades_per_day,
            "weekly_loss_limit": self.weekly_loss_limit,
            "min_edge_cost_ratio": self.min_edge_cost_ratio,
            "limits_version": self.limits_version,
            "feeds": [n for n, _ in self.feeds],
        }


def exchange_symbol(sym: str) -> str:
    """"BTCUSDT" → "BTC/USDT" (ccxt-forma); a Yahoo-tickerek (TSLA, GC=F) változatlanok."""
    s = sym.strip().upper()
    if "/" in s:
        return s
    for q in ("USDT", "USDC", "BUSD", "FDUSD"):
        if s.endswith(q) and len(s) > len(q):
            return f"{s[:-len(q)]}/{q}"
    return s


def apply_risk_limits(s: "Settings", path: str) -> "Settings":
    """A risk_limits.json a kockázat plafonja: a környezeti változók ennél csak szigorúbbak lehetnek."""
    if not path or not os.path.exists(path):
        return s
    try:
        with open(path, encoding="utf-8") as f:
            L = json.load(f)
        ps, ll, cm, lf, de = (L.get("position_sizing") or {}), (L.get("loss_limits") or {}), (L.get("cost_model") or {}), \
            (L.get("llm_filter") or {}), (L.get("demo_evaluation") or {})
        pct = lambda v, d: float(v) / 100.0 if v is not None else d  # noqa: E731
        allowed = [exchange_symbol(x) for x in L.get("allowed_symbols") or []]
        tfs = [t for t in (L.get("signal_timeframes") or []) if t in TIMEFRAME_SECONDS]
        if int(L.get("max_leverage", 1)) != 1:
            raise ConfigError("risk_limits.json: max_leverage csak 1 lehet (a bot spot, tőkeáttét nélkül)")
        updates = dict(
            allowed_symbols=allowed,
            max_trades_per_day=int(L.get("max_trades_per_day") or 0),
            max_open_positions=min(s.max_open_positions, int(L.get("max_open_positions") or s.max_open_positions)),
            risk_per_trade=min(s.risk_per_trade, pct(ps.get("max_risk_per_trade_pct"), s.risk_per_trade)),
            max_position_pct=min(s.max_position_pct, pct(ps.get("max_position_pct_of_equity"), s.max_position_pct)),
            daily_loss_limit=min(s.daily_loss_limit, pct(ll.get("max_daily_loss_pct"), s.daily_loss_limit)),
            weekly_loss_limit=pct(ll.get("max_weekly_loss_pct"), 0.0),
            kill_drawdown=min(s.kill_drawdown, pct(ll.get("kill_switch_drawdown_pct"), s.kill_drawdown)),
            fee_rate=max(s.fee_rate, pct(cm.get("assumed_fee_pct_per_side"), s.fee_rate)),
            slippage=max(s.slippage, pct(cm.get("assumed_slippage_pct"), s.slippage)),
            min_edge_cost_ratio=float(cm.get("min_expected_edge_vs_cost_ratio") or 0.0),
            llm_veto_on_error=str(lf.get("default_on_error_or_timeout", "VETO")).upper() == "VETO",
            demo_min_days=int(de.get("min_days") or 90),
            demo_min_trades=int(de.get("min_closed_trades") or 30),
            demo_max_drawdown=pct((de.get("go_live_only_if") or {}).get("max_drawdown_pct_below"), 0.15),
            limits_version=str(L.get("version", "")),
            allow_short=s.allow_short and not s.is_live,  # élesben 1x spot: short nincs; papíron ALLOW_SHORT-tal szabad
        )
        if tfs and not os.environ.get("DECISION_TIMEFRAME"):
            updates["decision_tf"] = tfs[0]
            updates["context_tfs"] = list(dict.fromkeys([t for t in s.context_tfs + tfs[1:] if t != tfs[0]]))
    except (ValueError, TypeError, KeyError) as e:
        raise ConfigError(f"risk_limits.json hibás: {e}") from e
    if updates["max_position_pct"] > s.max_exposure_pct:
        updates["max_position_pct"] = s.max_exposure_pct
    return replace(s, **updates)


def load_settings() -> Settings:
    trading_mode = _choice("TRADING_MODE", "paper", ("paper", "live"))
    exchange = _str("EXCHANGE", "binance").lower()
    if not exchange.replace("_", "").isalnum():
        raise ConfigError("EXCHANGE: érvénytelen tőzsdeazonosító")
    data_exchange = _str("DATA_EXCHANGE", exchange).lower()
    symbols = _symbols(_str("SYMBOLS", "BTC/USDT,ETH/USDT"))
    watchlist = _watchlist(_str("WATCHLIST", "TSLA,AAPL,NVDA,SPY,GC=F"))
    classes = [c.strip().lower() for c in _str("ASSET_CLASSES", "stock,etf,future,forex,crypto").split(",") if c.strip()]
    for c in classes:
        if c not in ("stock", "etf", "future", "forex", "crypto"):
            raise ConfigError(f"ASSET_CLASSES: ismeretlen eszközosztály {c!r}")

    decision_tf = _str("DECISION_TIMEFRAME", "1d")  # a trendkövetés bizonyítékai hosszabb időtávon szólnak
    if decision_tf not in TIMEFRAME_SECONDS:
        raise ConfigError(f"DECISION_TIMEFRAME: lehetséges értékek: {', '.join(TIMEFRAME_SECONDS)}")
    context_tfs = [t.strip() for t in _str("CONTEXT_TIMEFRAMES", "4h,1h").split(",") if t.strip()]
    for t in context_tfs:
        if t not in TIMEFRAME_SECONDS:
            raise ConfigError(f"CONTEXT_TIMEFRAMES: ismeretlen idősík {t!r}")
    context_tfs = [t for t in context_tfs if t != decision_tf]

    api_key = _str("EXCHANGE_API_KEY")
    api_secret = _str("EXCHANGE_API_SECRET")
    alpaca_key, alpaca_secret = _str("ALPACA_API_KEY"), _str("ALPACA_API_SECRET")
    if trading_mode == "live":
        if _str("LIVE_TRADING_CONFIRM") != LIVE_CONFIRM_PHRASE:
            raise ConfigError(
                f"Éles kereskedéshez a LIVE_TRADING_CONFIRM változó értéke pontosan "
                f"{LIVE_CONFIRM_PHRASE} legyen. Addig a bot nem indul élesben."
            )
        if not (api_key and api_secret) and not (alpaca_key and alpaca_secret):
            raise ConfigError("Éles módhoz tőzsdei kulcs kell: EXCHANGE_API_KEY/SECRET (kripto) és/vagy "
                              "ALPACA_API_KEY/SECRET (amerikai részvények, ETF-ek)")

    gkey = _gemini_key()
    has_claude = bool(_str("ANTHROPIC_API_KEY") or _str("ANTHROPIC_AUTH_TOKEN"))
    provider_choice = _choice("AI_PROVIDER", "auto", ("auto", "anthropic", "gemini"))
    # Takarékos üzemmód: az ingyenes Gemini-keret kicsi, ezért ritkább AI-hívás (felülírható a változókkal)
    frugal = bool(gkey) and (provider_choice == "gemini" or (provider_choice == "auto" and not has_claude))
    s = Settings(
        trading_mode=trading_mode,
        control_mode=_choice("CONTROL_MODE", "auto", ("auto", "approve", "manual")),
        exchange=exchange,
        data_exchange=data_exchange,
        exchange_sandbox=_bool("EXCHANGE_SANDBOX", False),
        symbols=symbols,
        watchlist=watchlist,
        asset_classes=classes,
        focus_size=_int("FOCUS_SIZE", 16, 4, 40),
        scan_minutes=_int("SCAN_MINUTES", 60, 0, 1440),
        scan_full_hours=_int("SCAN_FULL_HOURS", 6, 1, 168),
        all_listed=_bool("ALL_LISTED", True),
        autonomy_hours=_int("AUTONOMY_HOURS", 12 if frugal else 6, 0, 168),
        quote=symbols[0].split("/")[1].split(":")[0],
        decision_tf=decision_tf,
        context_tfs=context_tfs,
        allow_short=_bool("ALLOW_SHORT", False),
        paper_start_equity=_num("PAPER_START_EQUITY", 10_000, 100, 100_000_000),
        risk_per_trade=_num("RISK_PER_TRADE", 0.02, 0.001, 0.05),
        max_position_pct=_num("MAX_POSITION_PCT", 0.25, 0.01, 1.0),
        max_open_positions=_int("MAX_OPEN_POSITIONS", 5, 1, 20),
        max_exposure_pct=_num("MAX_EXPOSURE_PCT", 0.8, 0.05, 1.0),
        daily_loss_limit=_num("DAILY_LOSS_LIMIT", 0.03, 0.005, 0.2),
        kill_drawdown=_num("KILL_DRAWDOWN", 0.15, 0.02, 0.5),
        min_confidence=_num("MIN_CONFIDENCE", 0.6, 0.5, 0.95),
        max_order_usd=_num("MAX_ORDER_USD", 1_000 if trading_mode == "live" else 1_000_000, 5, 10_000_000),
        min_reward_risk=_num("MIN_REWARD_RISK", 1.3, 0.5, 10),
        fee_rate=_num("FEE_RATE", 0.001, 0, 0.01),
        slippage=_num("SLIPPAGE_RATE", 0.0005, 0, 0.02),
        trail_atr=_num("TRAIL_ATR", 4.0, 0.5, 10),
        emergency_exit=_bool("EMERGENCY_EXIT", True),
        loss_cooldown_bars=_int("LOSS_COOLDOWN_BARS", 2, 0, 100),
        ai_enabled=_bool("AI_ENABLED", True),
        model_decision=_str("CLAUDE_MODEL", "claude-opus-5-5"),
        model_triage=_str("CLAUDE_TRIAGE_MODEL", _str("CLAUDE_MODEL", "claude-opus-5-5")),
        model_chat=_str("CLAUDE_CHAT_MODEL", _str("CLAUDE_MODEL", "claude-opus-5-5")),
        effort_decision=_choice("CLAUDE_DECISION_EFFORT", "medium", ("low", "medium", "high", "xhigh", "max")),
        effort_triage=_choice("CLAUDE_TRIAGE_EFFORT", "low", ("low", "medium", "high")),
        effort_chat=_choice("CLAUDE_CHAT_EFFORT", "medium", ("low", "medium", "high", "xhigh")),
        ai_daily_budget_usd=_num("AI_DAILY_BUDGET_USD", 8, 0, 1000),
        claude_fallbacks=_bool("CLAUDE_FALLBACKS", True),
        ai_provider=_choice("AI_PROVIDER", "auto", ("auto", "anthropic", "gemini")),
        gemini_key=gkey,
        gemini_models=[m.strip() for m in _str("GEMINI_MODELS").split(",") if m.strip()],
        gemini_min_interval=_num("GEMINI_MIN_INTERVAL", 13.0, 0, 120),
        frugal=frugal,
        web_search_tool=_str("CLAUDE_WEB_SEARCH_TOOL", "web_search_20260209"),
        sentinel_seconds=_int("SENTINEL_SECONDS", 20, 5, 600),
        market_seconds=_int("MARKET_SECONDS", 60, 10, 3600),
        news_seconds=_int("NEWS_SECONDS", 60, 30, 3600),
        search_minutes=_int("SEARCH_MINUTES", 180 if frugal else 60, 0, 1440),
        decision_min_gap_minutes=_int("DECISION_MIN_GAP_MINUTES", 10, 1, 1440),
        decision_max_per_hour=_int("DECISION_MAX_PER_HOUR", 2 if frugal else 4, 1, 60),
        decision_heartbeat_minutes=_int("DECISION_HEARTBEAT_MINUTES", 120 if frugal else 60, 5, 1440),
        proposal_ttl_minutes=_int("PROPOSAL_TTL_MINUTES", 30, 1, 1440),
        crash_z=_num("CRASH_Z", 3.5, 1.5, 20),
        crash_drop_pct=_num("CRASH_DROP_PCT", 0.03, 0.005, 0.5),
        pump_z=_num("PUMP_Z", 3.5, 1.5, 20),
        feeds=_feeds(_str("NEWS_FEEDS")),
        db_path=_str("DB_PATH", "/data/ai_trader.db"),
        tz=_str("TZ_NAME", "Europe/Budapest"),
        loops=_bool("LOOPS", True),
        app_password=_str("APP_PASSWORD"),
        app_auth=_bool("APP_AUTH", False),
        chat_ai=_bool("CHAT_AI", True),
        sniper=_bool("SNIPER", True),
        sniper_start_usd=_num("SNIPER_START_USD", 1000.0, 100.0, 1_000_000.0),
        sniper_size_usd=_num("SNIPER_SIZE_USD", 50.0, 5.0, 100_000.0),
        sniper_max_open=_int("SNIPER_MAX_OPEN", 5, 1, 30),
        sniper_seconds=_int("SNIPER_SECONDS", 30, 15, 600),
        sniper_chains=tuple(c.strip() for c in _str("SNIPER_CHAINS", "solana,base,ethereum,bsc").split(",")
                            if c.strip() in ("solana", "base", "ethereum", "bsc")) or ("solana",),
        take_profit_r=_num("TAKE_PROFIT_R", 20.0, 1.0, 100.0),
        max_correlation=_num("MAX_CORRELATION", 0.8, 0.3, 1.0),
        stop_atr=_num("STOP_ATR", 4.0, 1.0, 5.0),
        emergency_atr=_num("EMERGENCY_ATR", 2.0, 0.1, 10.0),
        breakeven_atr=_num("BREAKEVEN_ATR", _num("TRAIL_ATR", 4.0, 0.5, 10), 0.5, 20),
        chat_ai_url=_str("CHAT_AI_URL", "https://text.pollinations.ai/openai"),
        chat_ai_model=_str("CHAT_AI_MODEL", "openai-fast"),
        chat_ai_key=_str("CHAT_AI_KEY") or _str("POLLINATIONS_TOKEN"),
        telegram_token=_str("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_str("TELEGRAM_CHAT_ID"),
        ntfy_topic=_str("NTFY_TOPIC"),
        exchange_api_key=api_key,
        exchange_api_secret=api_secret,
        exchange_password=_str("EXCHANGE_PASSWORD"),
        alpaca_key=alpaca_key,
        alpaca_secret=alpaca_secret,
        alpaca_paper=_bool("ALPACA_PAPER", True),
    )
    s = apply_risk_limits(s, _str("RISK_LIMITS_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                   "knowledge", "risk_limits.json")))
    s = replace(s, decision_mode=_choice("DECISION_MODE", "filter", ("filter", "ai")))
    if s.allow_short and s.is_live:
        raise ConfigError("ALLOW_SHORT élesben nem támogatott (spot számlán nincs short)")
    if s.max_position_pct > s.max_exposure_pct:
        raise ConfigError("MAX_POSITION_PCT nem lehet nagyobb, mint MAX_EXPOSURE_PCT")
    return s
