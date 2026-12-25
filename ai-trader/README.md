# AI Trader — Claude-vezérelt, 0–24 órás kereskedőbot minden piacra

Részvények (bármely tőzsdei cég: Tesla, Apple, Nvidia, Siemens, …), ETF-ek, határidős áruk (arany, ezüst, olaj,
földgáz, gabona, kávé, …), devizák, indexek (háttérként) és kripto. Önállóan dönt, de kézzel is irányítható. Figyeli a világ legnagyobb hírportáljait, folyamatosan keres
a weben, a gyertyákból és egy walk-forward előrejelzőből előre gondolkodik (bika / alap / medve
forgatókönyvek), és percre bontva figyeli a hirtelen zuhanást és kilövést. Webes alkalmazás (PWA,
telefonra telepíthető) vezérlőpulttal, grafikonnal, döntésnaplóval és chattel.

> **Őszintén:** nincs olyan bot, amely garantáltan pénzt termel. A rövid távú árfolyam nem jelezhető
> előre megbízhatóan; ez a rendszer a fegyelmezett kockázatkezelésre és egy kicsi, mérhető előnyre
> épít. Alapból **papíron** kereskedik valódi árfolyamokon. Valódi pénzt csak hónapokig tartó, pozitív
> papíreredmény után érdemes rábízni (lásd lent: „Mikor jöhet a valódi pénz”).

## Felépítés

| Modul | Feladat |
|---|---|
| `universe.py` | ~450 instrumentum (S&P 100, Nasdaq-100 és más nagy amerikai cégek, nagy külföldi cégek, ETF-ek, határidősök, devizák, indexek, kripto); futás közben bővül |
| `scanner.py` | Óránként rangsorolja a teljes univerzumot (lendület, trend, kitörés, szokatlan mozgás, hírek), és kiválasztja a fókuszlistát, amiről Claude dönt |
| `market.py` | Kripto: ccxt (Binance, Kraken, …). Minden más: Yahoo Finance (kulcs nélkül), USD-re váltva |
| `engine.py` | 0–24 órás ciklusok, döntés → kockázati kapu → végrehajtás, pozíciókezelés, vészfék |
| `brain.py` | Claude-döntés strukturált JSON-ban: akció, meggyőződés, stop, cél, 3 forgatókönyv, cáfoló feltétel, tanulságok. AI nélkül szabályalapú tartalék |
| `forecast.py` | Walk-forward logisztikus modell: emelkedés / zuhanás / kilövés valószínűsége, korábban nem látott adaton mért AUC-vel. Bővíthető (`FORECASTERS`) |
| `sentinel.py` | Villámriasztó 1 perces adatokból (szigmában mért esés/emelkedés + forgalom) |
| `news.py` | 19 nagy hírforrás RSS-e (Bloomberg, FT, WSJ, CNBC, NYT, BBC, Reuters, AP, Fed, CoinDesk, …), előszűrés, Claude-értékelés |
| `search.py` | Folyamatos webes keresés a Claude szerveroldali `web_search` eszközével |
| `risk.py` | Kódban rögzített kockázati szabályok; a modell nem írhatja felül |
| `broker.py` | Papír bróker; élesben ccxt (kripto: Binance, Kraken, …) és Alpaca (amerikai részvények, ETF-ek), idempotens megbízásokkal |
| `chat.py` | Chat a bottal, eszközökkel (portfólió, piac, hírek, elemzés, javaslat, zárás, webes keresés) |
| `gemini.py` | Google Gemini a Claude-kliens felületén (ingyenes alternatíva), modellváltással kifogyott keretnél |
| `llm.py` | Minden Claude-hívás: költségmérés, napi keret, hibaosztályozás, szerveroldali tartalékmodell |
| `app.py`, `static/` | Webes felület és API |
| `backtest.py` | A tartalékstratégia visszatesztje múltbeli adatokon |

## Hogyan lát mindent?

1. **Szkenner** (óránként, `SCAN_MINUTES`): a teljes univerzum napi adatai 20-as kötegekben (~2 mp), plusz a Yahoo napi
   mozgói (legaktívabb, legnagyobb emelkedő és eső nagy cégek), plusz a hírekben szereplő cégek. Rangsor és makrokép.
2. **Fókusz** (`FOCUS_SIZE`, alap 16): a kitűzött (`SYMBOLS`, `WATCHLIST`), a kézzel felvett, a nyitott pozíciós és a
   szkenner legjobbjai. Ezek kapnak órás gyertyát (2 év múlt), előrejelzőt, villámriasztót, és ezekről dönt Claude.
   Claude maga is kérhet új instrumentumot a fókuszba (`focus_requests`).
3. **Bármi felvehető**: a felület Szkenner fülén vagy a chatben név alapján (pl. „siemens”, „arany”, „toyota”).

A nem dolláros instrumentumokat (pl. SAP.DE euróban) a friss árfolyammal USD-re váltja. Zárt piacon nem nyit; a
részvények éjszakai/hétvégi árrését (gap) a stop a nyitáskor kezeli.

## Döntési modell (alapértelmezés: szabálymag + AI-szűrő)

A `knowledge/` mappa a kutatási jelentés két fájlja:
- `risk_limits.json`: kemény limitek; a kockázati modul olvassa, a környezeti változók csak szigoríthatnak rajta, az AI
  semmit nem írhat felül. Most: csak BTC/USDT és ETH/USDT kereskedhető (a szkenner továbbra is lát mindent), 4 órás jel napi
  szűrővel, max. 3 kötés/nap, max. 2 pozíció, 1% kockázat/kötés, 3% napi és 6% heti veszteséghatár, 15%-os vészfék, a várható
  nyereségnek a körös költség 3×-át fedeznie kell, tőkeáttét nincs.
- `trader_tudasbazis.md`: az AI-szűrő rendszerpromptja (és a chat kerete).

`DECISION_MODE=filter` (alap): a szabálymag (trendkövetés: kitörés emelkedő trendben, napi trend a 200 napos átlag felett)
ad belépési jelet, az AI csak ENGED / CSÖKKENT x% / VÉTÓ ítéletet hozhat; hibánál vagy időtúllépésnél vétó; ha nincs
Claude-kulcs, a szűrő kimarad és a szabálymag dönt. Jel nélkül
nincs AI-hívás. `DECISION_MODE=ai`: a korábbi mód, ahol az AI dönt.

**Demó-értékelés** (`/api/evaluation`, Áttekintés fül): 90 nap és 30 lezárt kötés után díjak után verje a BTC megtartását,
15% alatti visszaeséssel; különben nincs éles pénz. **Napi riport** 21:00 után a naplóba és értesítésbe (ntfy/Telegram).

## Önállóság és önfejlesztés

A bot nem csak végrehajt: `AUTONOMY_HOURS` (alap 6) óránként önértékelést végez (`autonomy.py`), ahol Claude átnézi a
saját teljesítményét (nyerési arány, átlagos R, forrásonkénti eredmény, utolsó kötések) és a piacot, majd:

- **felveszi a saját figyelőlistájára** a szkenner és a hírek alapján ígéretesnek ítélt instrumentumokat (a teljes
  ~11 000 papíros tőzsdei listából; max. 25, körönként max. 5, 14 nap után lejár, ha nem tartja újra);
- **hangolja a paramétereit** (min. meggyőződés, kockázat/kötés, max. pozíció, min. nyereség/kockázat, fókuszméret);
- **jegyzetet ír magának** arról, mi működik és mi nem; ez minden döntésnél visszakerül a promptba;
- **tanulságokat** rögzít.

**Keretek (kódban, a bot nem éri el):** a kockázatot a bot csak *szigoríthatja* a te beállításodhoz képest (a
`RISK_PER_TRADE`, `MAX_OPEN_POSITIONS`, `MIN_CONFIDENCE`, `MIN_REWARD_RISK` a plafon/padló). A vészféket (`KILL_DRAWDOWN`),
a napi veszteséghatárt, a megbízásonkénti maximumot, a papír/éles kapcsolót, az API-kulcsokat és a saját forráskódját
nem módosíthatja. Okai: egy veszteségsorozat után a bot a saját védelmét lazítaná, és egy hibás önmódosítás pénzzel
a háttérben gyorsan sokat veszíthetne. A plafonokat a Railway-en te emeled, ha akarod.

## AI-szolgáltató: Claude vagy Gemini (ingyenes)

- `ANTHROPIC_API_KEY` megadva → Claude (alap). Csak `GEMINI_API_KEY` megadva → Google Gemini. `AI_PROVIDER=gemini|anthropic|auto`
  kényszeríti a választást.
- **Ingyenes Gemini-kulcs:** aistudio.google.com → bejelentkezés Google-fiókkal → „Get API key”. Kártya nem kell.
- A Gemini ugyanazt tudja a boton belül (döntés, hírértékelés, háttérkeresés Google-kereséssel, chat eszközökkel), de
  korlátokkal: az ingyenes keret kicsi és modellenként külön számít, ezért a bot kifogyáskor a `GEMINI_MODELS` lista
  következő modelljére vált (alap: `gemini-flash-latest,gemini-3.8-flash,gemini-3.7-flash,gemini-3.5-flash,gemini-3.5-flash-lite`);
  ha mind kifogy, szünetet tart, és a szabályalapú stratégia dönt. A chatben a webes keresés kimarad (a Gemini nem engedi
  egyszerre a függvényhívást és a Google-keresést); a hírek és az óránkénti háttérkeresés megvan.
- A Google az ingyenes szint adatait felhasználhatja a modelljei fejlesztéséhez: ne tegyél bele olyat, amit nem szeretnél.
- A költségszámláló Geminivel 0 USD-t mutat (az ingyenes keret nem kerül pénzbe).

## Vezérlési módok

- **Auto:** a bot önállóan nyit és zár (a kockázati korlátokon belül).
- **Jóváhagyás:** az AI javasol, te egy gombbal jóváhagyod (értesítés Telegramon / ntfy-on).
- **Kézi:** csak tanácsot ad; te kereskedsz a felületről vagy a chatből.

A kockázatcsökkentő lépések (stop-loss, követő stop, vészkiszállás zuhanáskor) Auto és Jóváhagyás módban
azonnal futnak. A chat a kockázatot mindig csökkentheti, de új pozíciót csak javasolhat, mert azt
gombnyomással te hagyod jóvá (így egy hírbe rejtett utasítás sem nyithat pozíciót).

## Kockázati szabályok (alapértékek)

1% kockázat kötésenként, max. 25% egy pozíció, max. 80% teljes kitettség, max. 3 nyitott pozíció,
3% napi veszteség után aznap nincs új nyitás, 15% visszaesés a csúcsról → **vészfék** (minden zár,
új nyitás csak feloldás után). Kötelező stop, legalább 1,3-szoros nyereség/kockázat arány, legalább 0,6
meggyőződés, veszteség után 2 gyertya szünet az adott piacon. Élesben megbízásonként max. 1000 USD.

## Telepítés (Railway)

1. Új szolgáltatás ebből a repóból, *Root Directory* = `ai-trader`, kötet a `/data` útvonalra.
   **Európai régió** (a Binance amerikai IP-ről nem érhető el). **Csak 1 példány fusson.**
2. Változók:
   - `ANTHROPIC_API_KEY`: ettől AI-alapú a bot. Nélküle a szabályalapú stratégia dolgozik.
   - A felület alapból jelszó nélkül nyílik. Védelemhez: `APP_AUTH=on` és `APP_PASSWORD` (ajánlott éles pénz előtt).
   - opcionális: `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` és/vagy `NTFY_TOPIC` (értesítések).
3. Nyisd meg a szolgáltatás domainjét, és lépj be.

Helyben: `pip install -r requirements-dev.txt && pytest -q && uvicorn app:app --port 8080`
(`DB_PATH=./trader.db` mellett).

## Fontosabb változók

| Változó | Alap | Jelentés |
|---|---|---|
| `TRADING_MODE` | `paper` | `paper` vagy `live` |
| `CONTROL_MODE` | `auto` | indulási vezérlési mód (a felületen váltható) |
| `SYMBOLS` | `BTC/USDT,ETH/USDT` | kitűzött kriptopárok (ccxt) |
| `WATCHLIST` | `TSLA,AAPL,NVDA,SPY,GC=F` | kitűzött egyéb instrumentumok (Yahoo-ticker); `none` = nincs |
| `ASSET_CLASSES` | `stock,etf,future,forex,crypto` | engedélyezett eszközosztályok |
| `FOCUS_SIZE` / `SCAN_MINUTES` | `16` / `60` | a mélyen elemzett instrumentumok kiinduló száma, a szkenner gyakorisága |
| `ALL_LISTED` / `SCAN_FULL_HOURS` | `on` / `6` | a teljes tőzsdei lista (~11 000 részvény és ETF) betöltése, és hány óránként szkenneli végig |
| `AUTONOMY_HOURS` | `6` | önértékelés gyakorisága (0 = ki) |
| `EXCHANGE` / `DATA_EXCHANGE` | `binance` | ccxt-azonosító (pl. `kraken`) |
| `DECISION_TIMEFRAME` / `CONTEXT_TIMEFRAMES` | `1h` / `15m,4h,1d` | döntési és kiegészítő idősíkok |
| `CLAUDE_MODEL` | `claude-opus-5-5` | döntés; `CLAUDE_TRIAGE_MODEL`, `CLAUDE_CHAT_MODEL` külön is állítható |
| `AI_DAILY_BUDGET_USD` | `8` | napi AI-költségkeret; felette szabályalapú működés |
| `SEARCH_MINUTES` | `60` | webes keresés gyakorisága (0 = ki) |
| `RISK_PER_TRADE`, `MAX_POSITION_PCT`, `MAX_OPEN_POSITIONS`, `MAX_EXPOSURE_PCT`, `DAILY_LOSS_LIMIT`, `KILL_DRAWDOWN`, `MIN_CONFIDENCE`, `MIN_REWARD_RISK`, `MAX_ORDER_USD` | lásd fent | kockázati korlátok (hibás érték esetén a bot nem indul) |
| `CRASH_Z`, `CRASH_DROP_PCT`, `PUMP_Z` | `3.5`, `0.03`, `3.5` | villámriasztó küszöbök |
| `NEWS_FEEDS` | 19 forrás | `Név|https://…` vesszővel elválasztva |

**Költség:** Claude Opus 5.5-tel a napi AI-költség jellemzően 3–8 USD (óránkénti döntés, hírértékelés,
óránkénti webes keresés). Olcsóbban: `CLAUDE_TRIAGE_MODEL=claude-haiku-5-5` (a hírszűrés a költség
nagy része), `SEARCH_MINUTES=180`, vagy kisebb `AI_DAILY_BUDGET_USD`. A felületen látszik a napi
költés és célonkénti bontása. Refusal esetén a szerveroldali tartalékmodell (`fallbacks: "default"`)
fut le; kikapcsolás: `CLAUDE_FALLBACKS=off`.

## Éles kereskedés

- **Amerikai részvények és ETF-ek (Tesla, Apple, SPY, …):** Alpaca. `ALPACA_API_KEY`, `ALPACA_API_SECRET`; az
  `ALPACA_PAPER=on` (alap) az Alpaca ingyenes papírszámlájára küld: valódi bróker, valódi teljesülés, kockázat nélkül.
  Töredékrészvény is megy. Élesre: `ALPACA_PAPER=off`.
- **Kripto:** ccxt (Binance, Kraken, …), lásd lent.
- Határidős áruk, devizák és nem amerikai részvények élesben még nincsenek bekötve (bróker kell hozzájuk, pl.
  Interactive Brokers); papíron mind kereskedhető. Élesben a bot ezekre nem nyit, és megmondja, miért.

1. Kriptónál előbb a tőzsde teszthálózatán: `TRADING_MODE=live`, `EXCHANGE_SANDBOX=on`,
   `EXCHANGE_API_KEY`, `EXCHANGE_API_SECRET`, `LIVE_TRADING_CONFIRM=I_UNDERSTAND_REAL_MONEY`.
2. Az API-kulcsnak **ne legyen kifizetési (withdraw) joga**, és ha a tőzsde engedi, IP-hez legyen kötve.
3. Csak spot long. A stop-loss a tőzsdén is ül (ha a tőzsde támogatja), így a bot leállása alatt is véd.
4. Kezdd kicsiben: `MAX_ORDER_USD` alacsonyan, `CONTROL_MODE=approve`.

Az éles adaptert valódi pénz előtt a teszthálózaton ki kell próbálni; a papíros út teljes tesztlefedettségű,
az éles ccxt-hívásokat hamis tőzsdén nem lehet teljesen kipróbálni.

## Mikor jöhet a valódi pénz

Ha **legalább 3 hónap papírkereskedés és legalább 50 lezárt kötés** után:
- díjakkal együtt pozitív az átlagos R és a nettó eredmény,
- a legnagyobb visszaesés elfogadható,
- és a hozam (kockázattal korrigálva) jobb, mint a „vedd meg és tartsd”.

Ha nem teljesül, a stratégián kell változtatni, nem a pénzen. A Claude-döntések múltbeli adaton nem
tesztelhetők becsületesen (a modell ismeri a múltat), ezért a papírkereskedés az igazi mérce.

## Továbbfejlesztés

- Új előrejelző: osztály a `forecast.FORECASTERS`-ben (`predict(ohlcv) -> dict`).
- Új adatforrás a döntéshez: `Engine.build_context` bővítése (a séma és a prompt a `brain.py`-ban).
- Új tőzsde: elég az `EXCHANGE` változó (ccxt); futures/short élesben külön bróker kell.
- A modell saját tanulságai a `lessons` táblában gyűlnek, és minden döntésnél visszakerülnek.
