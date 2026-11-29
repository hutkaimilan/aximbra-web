"""A kereskedhető univerzum: részvények, ETF-ek, határidős áruk, devizák, indexek és kripto.

Adatforrás-azonosítók (Yahoo-stílus): részvény "AAPL", ETF "SPY", határidős "GC=F", deviza "EURUSD=X",
index "^GSPC" (csak háttérinformáció, közvetlenül nem kereskedhető). Kripto ccxt-n: "BTC/USDT".
A lista induláskor ellenőrződik (a megszűnt tickerek kiesnek), és futás közben bővül: a szkenner
piaci mozgói, a hírekben szereplő cégek és a kézzel hozzáadott bármely ticker is bekerül.
"""
from __future__ import annotations

import re

US_STOCKS = {
    # technológia
    "AAPL": "Apple", "MSFT": "Microsoft", "NVDA": "Nvidia", "GOOGL": "Alphabet Google", "AMZN": "Amazon",
    "META": "Meta Platforms Facebook", "TSLA": "Tesla", "AVGO": "Broadcom", "ORCL": "Oracle", "AMD": "AMD",
    "CRM": "Salesforce", "ADBE": "Adobe", "INTC": "Intel", "CSCO": "Cisco", "QCOM": "Qualcomm", "TXN": "Texas Instruments",
    "IBM": "IBM", "NOW": "ServiceNow", "INTU": "Intuit", "AMAT": "Applied Materials", "MU": "Micron", "LRCX": "Lam Research",
    "KLAC": "KLA", "ADI": "Analog Devices", "MRVL": "Marvell", "SNPS": "Synopsys", "CDNS": "Cadence", "PANW": "Palo Alto Networks",
    "CRWD": "CrowdStrike", "FTNT": "Fortinet", "ANET": "Arista", "PLTR": "Palantir", "SNOW": "Snowflake", "DDOG": "Datadog",
    "NET": "Cloudflare", "ZS": "Zscaler", "SHOP": "Shopify", "UBER": "Uber", "ABNB": "Airbnb", "NFLX": "Netflix",
    "PYPL": "PayPal", "SQ": "Block Square", "COIN": "Coinbase", "MSTR": "MicroStrategy Strategy", "HOOD": "Robinhood",
    "SMCI": "Super Micro", "DELL": "Dell", "HPQ": "HP Inc", "HPE": "Hewlett Packard Enterprise", "WDAY": "Workday",
    "TEAM": "Atlassian", "MDB": "MongoDB", "RBLX": "Roblox", "U": "Unity Software", "SPOT": "Spotify", "ARM": "Arm Holdings",
    "ON": "ON Semiconductor", "NXPI": "NXP", "MCHP": "Microchip", "WDC": "Western Digital", "STX": "Seagate", "APP": "AppLovin",
    "DASH": "DoorDash", "TTD": "Trade Desk", "ZM": "Zoom", "DOCU": "DocuSign", "OKTA": "Okta", "SNAP": "Snap", "PINS": "Pinterest",
    "EA": "Electronic Arts", "TTWO": "Take-Two", "ADSK": "Autodesk", "ANSS": "Ansys", "CTSH": "Cognizant", "ACN": "Accenture",
    "IONQ": "IonQ", "RGTI": "Rigetti", "SOFI": "SoFi", "AFRM": "Affirm", "RIVN": "Rivian", "LCID": "Lucid", "NIO": "NIO",
    # pénzügy
    "BRK-B": "Berkshire Hathaway", "JPM": "JPMorgan", "V": "Visa", "MA": "Mastercard", "BAC": "Bank of America",
    "WFC": "Wells Fargo", "GS": "Goldman Sachs", "MS": "Morgan Stanley", "C": "Citigroup", "AXP": "American Express",
    "SCHW": "Charles Schwab", "BLK": "BlackRock", "SPGI": "S&P Global", "MCO": "Moody's", "CB": "Chubb", "PGR": "Progressive",
    "MMC": "Marsh McLennan", "ICE": "Intercontinental Exchange", "CME": "CME Group", "USB": "US Bancorp", "PNC": "PNC",
    "TFC": "Truist", "COF": "Capital One", "BX": "Blackstone", "KKR": "KKR", "APO": "Apollo", "AIG": "AIG", "MET": "MetLife",
    "PRU": "Prudential", "ALL": "Allstate", "TRV": "Travelers",
    # egészségügy
    "LLY": "Eli Lilly", "UNH": "UnitedHealth", "JNJ": "Johnson & Johnson", "ABBV": "AbbVie", "MRK": "Merck", "PFE": "Pfizer",
    "TMO": "Thermo Fisher", "ABT": "Abbott", "DHR": "Danaher", "AMGN": "Amgen", "BMY": "Bristol-Myers", "GILD": "Gilead",
    "ISRG": "Intuitive Surgical", "VRTX": "Vertex", "REGN": "Regeneron", "MDT": "Medtronic", "SYK": "Stryker", "BSX": "Boston Scientific",
    "CVS": "CVS Health", "CI": "Cigna", "ELV": "Elevance", "HCA": "HCA Healthcare", "ZTS": "Zoetis", "MRNA": "Moderna",
    "BIIB": "Biogen", "HUM": "Humana", "DXCM": "Dexcom", "IDXX": "Idexx",
    # fogyasztás
    "WMT": "Walmart", "COST": "Costco", "HD": "Home Depot", "PG": "Procter & Gamble", "KO": "Coca-Cola", "PEP": "PepsiCo",
    "MCD": "McDonald's", "NKE": "Nike", "SBUX": "Starbucks", "LOW": "Lowe's", "TGT": "Target", "TJX": "TJX", "BKNG": "Booking",
    "DIS": "Disney", "CMCSA": "Comcast", "PM": "Philip Morris", "MO": "Altria", "MDLZ": "Mondelez", "CL": "Colgate",
    "EL": "Estee Lauder", "KHC": "Kraft Heinz", "GIS": "General Mills", "CMG": "Chipotle", "YUM": "Yum Brands", "LULU": "Lululemon",
    "ORLY": "O'Reilly", "AZO": "AutoZone", "MAR": "Marriott", "HLT": "Hilton", "F": "Ford", "GM": "General Motors",
    "EBAY": "eBay", "ETSY": "Etsy", "DG": "Dollar General", "DLTR": "Dollar Tree", "KR": "Kroger", "WBD": "Warner Bros Discovery",
    "PARA": "Paramount", "LVS": "Las Vegas Sands", "RCL": "Royal Caribbean", "CCL": "Carnival", "DAL": "Delta Air Lines",
    "UAL": "United Airlines", "AAL": "American Airlines", "LUV": "Southwest",
    # ipar, energia, nyersanyag, egyéb
    "XOM": "Exxon Mobil", "CVX": "Chevron", "COP": "ConocoPhillips", "SLB": "Schlumberger", "EOG": "EOG Resources",
    "OXY": "Occidental", "MPC": "Marathon Petroleum", "PSX": "Phillips 66", "VLO": "Valero", "HAL": "Halliburton",
    "KMI": "Kinder Morgan", "WMB": "Williams", "GE": "General Electric GE Aerospace", "CAT": "Caterpillar", "DE": "Deere",
    "HON": "Honeywell", "BA": "Boeing", "LMT": "Lockheed Martin", "RTX": "RTX Raytheon", "NOC": "Northrop Grumman",
    "GD": "General Dynamics", "UPS": "UPS", "FDX": "FedEx", "UNP": "Union Pacific", "CSX": "CSX", "NSC": "Norfolk Southern",
    "MMM": "3M", "EMR": "Emerson", "ETN": "Eaton", "ITW": "Illinois Tool Works", "PH": "Parker Hannifin", "WM": "Waste Management",
    "GEV": "GE Vernova", "VST": "Vistra", "CEG": "Constellation Energy", "NEE": "NextEra", "DUK": "Duke Energy", "SO": "Southern Company",
    "D": "Dominion", "AEP": "American Electric Power", "FCX": "Freeport-McMoRan", "NEM": "Newmont", "LIN": "Linde",
    "APD": "Air Products", "SHW": "Sherwin-Williams", "DOW": "Dow", "NUE": "Nucor", "AA": "Alcoa", "CLF": "Cleveland-Cliffs",
    "T": "AT&T", "VZ": "Verizon", "TMUS": "T-Mobile", "AMT": "American Tower", "PLD": "Prologis", "EQIX": "Equinix",
    "SPG": "Simon Property", "O": "Realty Income", "CCI": "Crown Castle", "MRVI": "Maravai", "ENPH": "Enphase", "FSLR": "First Solar",
    "OKLO": "Oklo", "SMR": "NuScale", "CCJ": "Cameco", "MP": "MP Materials", "ALB": "Albemarle", "RKLB": "Rocket Lab",
    "ASTS": "AST SpaceMobile", "JOBY": "Joby Aviation",
}

GLOBAL_ADRS = {
    "TSM": "TSMC Taiwan Semiconductor", "ASML": "ASML", "NVO": "Novo Nordisk", "SAP": "SAP", "TM": "Toyota", "BABA": "Alibaba",
    "SHEL": "Shell", "AZN": "AstraZeneca", "HSBC": "HSBC", "UL": "Unilever", "BP": "BP", "TTE": "TotalEnergies", "SONY": "Sony",
    "NVS": "Novartis", "RIO": "Rio Tinto", "BHP": "BHP", "PDD": "PDD Temu", "JD": "JD.com", "BIDU": "Baidu", "TCEHY": "Tencent",
    "MUFG": "Mitsubishi UFJ", "SMFG": "Sumitomo Mitsui", "HMC": "Honda", "SNY": "Sanofi", "GSK": "GSK", "BUD": "AB InBev",
    "DEO": "Diageo", "BTI": "British American Tobacco", "RY": "Royal Bank of Canada", "TD": "Toronto-Dominion", "ENB": "Enbridge",
    "CNQ": "Canadian Natural", "INFY": "Infosys", "HDB": "HDFC Bank", "IBN": "ICICI", "VALE": "Vale", "PBR": "Petrobras",
    "ITUB": "Itau", "MELI": "MercadoLibre", "NU": "Nu Holdings", "SE": "Sea Limited", "STLA": "Stellantis", "RACE": "Ferrari",
    "ING": "ING", "UBS": "UBS", "DB": "Deutsche Bank", "BCS": "Barclays", "SAN": "Santander", "ERIC": "Ericsson", "NOK": "Nokia",
    "SPOT": "Spotify", "LI": "Li Auto", "XPEV": "XPeng", "BYDDY": "BYD", "ARGX": "argenx", "CRH": "CRH",
}

ETFS = {
    "SPY": "S&P 500 ETF", "QQQ": "Nasdaq-100 ETF", "IWM": "Russell 2000 ETF", "DIA": "Dow Jones ETF", "VTI": "Total US Market",
    "XLK": "Technology sector", "XLF": "Financials sector", "XLE": "Energy sector", "XLV": "Health care sector",
    "XLI": "Industrials sector", "XLY": "Consumer discretionary", "XLP": "Consumer staples", "XLU": "Utilities sector",
    "XLB": "Materials sector", "XLRE": "Real estate sector", "XLC": "Communication services", "SMH": "Semiconductor ETF",
    "SOXX": "Semiconductor ETF iShares", "XBI": "Biotech ETF", "KRE": "Regional banks ETF", "ARKK": "ARK Innovation",
    "GLD": "Gold ETF", "SLV": "Silver ETF", "USO": "Oil ETF", "UNG": "Natural gas ETF", "GDX": "Gold miners ETF",
    "TLT": "20+ year Treasury ETF", "IEF": "7-10 year Treasury ETF", "HYG": "High yield bonds", "LQD": "Investment grade bonds",
    "EEM": "Emerging markets ETF", "EFA": "Developed markets ETF", "VGK": "Europe ETF", "EWJ": "Japan ETF", "FXI": "China large cap ETF",
    "KWEB": "China internet ETF", "EWZ": "Brazil ETF", "INDA": "India ETF", "EWG": "Germany ETF", "EWU": "UK ETF",
    "URA": "Uranium ETF", "LIT": "Lithium battery ETF", "ICLN": "Clean energy ETF", "TAN": "Solar ETF", "JETS": "Airlines ETF",
    "IBIT": "iShares Bitcoin ETF", "ETHA": "iShares Ethereum ETF", "UUP": "US dollar ETF", "VNQ": "Real estate ETF",
}

FUTURES = {
    "GC=F": "Gold (arany)", "SI=F": "Silver (ezüst)", "PL=F": "Platinum", "PA=F": "Palladium", "HG=F": "Copper (réz)",
    "CL=F": "Crude oil WTI (olaj)", "BZ=F": "Brent crude oil", "NG=F": "Natural gas (földgáz)", "RB=F": "Gasoline",
    "ZC=F": "Corn (kukorica)", "ZW=F": "Wheat (búza)", "ZS=F": "Soybeans (szója)", "KC=F": "Coffee (kávé)", "SB=F": "Sugar (cukor)",
    "CC=F": "Cocoa (kakaó)", "CT=F": "Cotton", "LE=F": "Live cattle", "ES=F": "S&P 500 futures", "NQ=F": "Nasdaq futures",
    "YM=F": "Dow futures", "RTY=F": "Russell futures", "ZN=F": "10-year Treasury note futures", "ZB=F": "Treasury bond futures",
}

FOREX = {
    "EURUSD=X": "Euro dollar EUR", "GBPUSD=X": "British pound GBP", "AUDUSD=X": "Australian dollar AUD",
    "NZDUSD=X": "New Zealand dollar NZD", "JPYUSD=X": "Japanese yen JPY", "CHFUSD=X": "Swiss franc CHF",
    "CADUSD=X": "Canadian dollar CAD", "CNYUSD=X": "Chinese yuan CNY", "HUFUSD=X": "Hungarian forint HUF",
    "MXNUSD=X": "Mexican peso", "SEKUSD=X": "Swedish krona", "NOKUSD=X": "Norwegian krone",
}

INDICES = {  # csak háttér: a piaci hangulat és kockázati rezsim leolvasásához
    "^GSPC": "S&P 500", "^NDX": "Nasdaq 100", "^DJI": "Dow Jones", "^RUT": "Russell 2000", "^VIX": "VIX volatility",
    "^TNX": "10-year Treasury yield", "DX-Y.NYB": "US dollar index", "^STOXX50E": "Euro Stoxx 50", "^GDAXI": "DAX",
    "^FTSE": "FTSE 100", "^N225": "Nikkei 225", "^HSI": "Hang Seng",
}

CRYPTO_YAHOO = {"BTC-USD": "Bitcoin", "ETH-USD": "Ethereum", "SOL-USD": "Solana", "XRP-USD": "XRP Ripple", "BNB-USD": "BNB",
                "DOGE-USD": "Dogecoin", "ADA-USD": "Cardano", "AVAX-USD": "Avalanche", "LINK-USD": "Chainlink"}

LISTED_URLS = ("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
               "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt")
_LISTED_SYM = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")
_BAD_NAME = re.compile(r"\b(warrants?|rights?|units?|preferred|subordinated|notes?|debentures?|acquisition corp\w*|blank check)\b", re.I)


def parse_listed(nasdaq_txt: str, other_txt: str) -> list[list]:
    """A hivatalos NASDAQ-listák (nasdaqlisted + otherlisted: NYSE, NYSE American, Arca, BATS) → [ticker, név, etf?].
    Kiszűri a teszt-, a hiányos pénzügyi állapotú, valamint a warrant/jog/elsőbbségi/egység értékpapírokat."""
    out: list[list] = []
    for i, line in enumerate(nasdaq_txt.splitlines()):
        p = line.split("|")
        if i == 0 or len(p) < 7 or p[0].startswith("File Creation"):
            continue
        sym, name, test, fin, etf = p[0].strip(), p[1].strip(), p[3].strip(), p[4].strip(), p[6].strip()
        if test != "N" or fin not in ("N", "") or not _LISTED_SYM.match(sym) or _BAD_NAME.search(name):
            continue
        out.append([sym.replace(".", "-"), name[:80], etf == "Y"])
    for i, line in enumerate(other_txt.splitlines()):
        p = line.split("|")
        if i == 0 or len(p) < 7 or p[0].startswith("File Creation"):
            continue
        sym, name, etf, test = p[0].strip(), p[1].strip(), p[4].strip(), p[6].strip()
        if test != "N" or not _LISTED_SYM.match(sym) or _BAD_NAME.search(name):
            continue
        out.append([sym.replace(".", "-"), name[:80], etf == "Y"])
    return out


async def fetch_listed(client) -> list[list]:
    texts = []
    for u in LISTED_URLS:
        r = await client.get(u, timeout=30)
        r.raise_for_status()
        texts.append(r.text)
    rows = parse_listed(*texts)
    if len(rows) < 2000:  # a letöltés sérült vagy csonka: ne írjuk felül vele a jó listát
        raise ValueError(f"gyanúsan rövid tőzsdei lista ({len(rows)})")
    return rows


KINDS = ("stock", "etf", "future", "forex", "crypto", "index")
YAHOO_RE = re.compile(r"^\^?[A-Z0-9][A-Z0-9.\-=]{0,20}$")       # TSLA, BRK-B, SAP.DE, GC=F, EURUSD=X, ^GSPC
PAIR_RE = re.compile(r"^[A-Z0-9]{2,15}/[A-Z0-9]{2,10}(:[A-Z0-9]{2,10})?$")  # BTC/USDT


def kind_of(symbol: str) -> str:
    s = symbol.upper()
    if "/" in s or s.endswith("-USD") or s.endswith("-USDT"):
        return "crypto"
    if s.startswith("^") or s == "DX-Y.NYB":
        return "index"
    if s.endswith("=F"):
        return "future"
    if s.endswith("=X"):
        return "forex"
    if s in ETFS:
        return "etf"
    return "stock"


def provider_of(symbol: str) -> str:
    return "ccxt" if "/" in symbol else "yahoo"


def normalize(symbol: str) -> str | None:
    s = (symbol or "").strip().upper()
    return s if (PAIR_RE.match(s) or YAHOO_RE.match(s)) else None


class Universe:
    """Instrumentumok nyilvántartása névvel és típussal; a hírekhez kulcsszavakat is ad."""

    def __init__(self, asset_classes: list[str], crypto_symbols: list[str]):
        self.items: dict[str, dict] = {}
        groups = {"stock": {**US_STOCKS, **GLOBAL_ADRS}, "etf": ETFS, "future": FUTURES, "forex": FOREX,
                  "index": INDICES, "crypto": CRYPTO_YAHOO}
        for kind, table in groups.items():
            if kind != "index" and kind not in asset_classes:
                continue
            for sym, name in table.items():
                self.add(sym, name, kind_of(sym) if kind != "etf" else "etf", source="alap", tier="core")
        names = {k.split("-")[0]: v for k, v in CRYPTO_YAHOO.items()}
        for s in crypto_symbols:
            base = s.split("/")[0]
            self.add(s, names.get(base, base), "crypto", source="alap", tier="core")

    def load_listed(self, rows: list[list], classes: list[str]) -> int:
        n = 0
        for sym, name, is_etf in rows:
            if sym in self.items or normalize(sym) is None:
                continue
            kind = "etf" if is_etf else "stock"
            if kind not in classes:
                continue
            self.add(sym, name, kind, source="lista", tier="listed")
            n += 1
        return n

    def add(self, symbol: str, name: str = "", kind: str | None = None, source: str = "kézi", currency: str = "USD",
            tier: str = "core") -> dict:
        sym = normalize(symbol)
        if not sym:
            raise ValueError(f"érvénytelen ticker: {symbol!r}")
        cur = self.items.get(sym)
        if cur:
            if name and not cur.get("name"):
                cur["name"] = name
            return cur
        item = {"symbol": sym, "name": name or sym, "kind": kind or kind_of(sym), "provider": provider_of(sym),
                "source": source, "currency": currency, "tier": tier}
        item["tradable"] = item["kind"] != "index"
        self.items[sym] = item
        return item

    def remove(self, symbol: str) -> None:
        self.items.pop(symbol, None)

    def get(self, symbol: str) -> dict | None:
        return self.items.get(symbol)

    def tradable(self) -> list[str]:
        return [s for s, it in self.items.items() if it["tradable"]]

    def by_provider(self, provider: str, tradable_only: bool = False) -> list[str]:
        return [s for s, it in self.items.items() if it["provider"] == provider and (it["tradable"] or not tradable_only)]

    def keywords(self) -> dict[str, list[str]]:
        """Hírszűréshez: ticker → keresőszavak (cégnév első szava, $TICKER, (TICKER))."""
        out: dict[str, list[str]] = {}
        for sym, it in self.items.items():
            if it.get("tier") == "listed":
                continue  # a 10 000 tagú teljes lista nem kerül a gyors hír-előszűrőbe; a hírértékelő modell nevezi meg a cégeket
            words = []
            base = sym.split("/")[0].split("-")[0].split("=")[0].replace("^", "")
            if len(base) >= 2:
                words += [f"${base.lower()}", f"({base.lower()})", f"{base.lower()}:"]
            name = (it.get("name") or "").strip()
            if name and name.upper() != sym:
                first = name.split()[0].lower().strip(",.")
                if it["kind"] in ("future", "forex", "crypto") and len(first) >= 3:
                    words.append(first)  # árunál/devizánál/kriptónál az első szó a lényeg (gold, crude, euro, bitcoin)
                elif len(first) >= 4 and first not in GENERIC_WORDS:
                    words.append(first)
                if " " in name and len(name) >= 8:
                    words.append(name.lower())
            out[sym] = list(dict.fromkeys(words))
        return out


GENERIC_WORDS = {"general", "american", "united", "first", "international", "global", "national", "royal", "british",
                 "canadian", "chinese", "japanese", "euro", "gold", "silver", "crude", "natural", "real", "live", "consumer",
                 "health", "total", "energy", "technology", "financials", "industrials", "materials", "utilities",
                 "semiconductor", "emerging", "developed", "high", "investment", "clean", "solar", "regional", "dollar",
                 "treasury", "swiss", "mexican", "swedish", "norwegian", "australian", "zealand", "hungarian", "block",
                 "progressive", "southern", "dominion", "target", "shell", "sea", "arm", "unity", "snap", "delta",
                 "block", "nu", "deere", "simon", "crown", "realty", "applied", "texas", "analog", "palo", "electronic",
                 "intuitive", "boston", "home", "dollar", "marriott", "union", "illinois", "parker", "waste", "air",
                 "first", "rocket", "joby"}
# A köznapi szóval egyező nevek (Target, Shell, Delta, ...) csak $TICKER vagy teljes név alapján illeszkednek, mert
# a "price target" típusú címek tévesen találnának. Ez csak előszűrés: a pontos besorolást a hírértékelő modell adja.
