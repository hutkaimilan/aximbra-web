# AI Trader — Claude-vezérelt, 0–24 órás kereskedőbot

Önállóan dönt, de kézzel is irányítható. Figyeli a világ legnagyobb hírportáljait, folyamatosan keres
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
| `engine.py` | 0–24 órás ciklusok, döntés → kockázati kapu → végrehajtás, pozíciókezelés, vészfék |
| `brain.py` | Claude-döntés strukturált JSON-ban: akció, meggyőződés, stop, cél, 3 forgatókönyv, cáfoló feltétel, tanulságok. AI nélkül szabályalapú tartalék |
| `forecast.py` | Walk-forward logisztikus modell: emelkedés / zuhanás / kilövés valószínűsége, korábban nem látott adaton mért AUC-vel. Bővíthető (`FORECASTERS`) |
| `sentinel.py` | Villámriasztó 1 perces adatokból (szigmában mért esés/emelkedés + forgalom) |
| `news.py` | 19 nagy hírforrás RSS-e (Bloomberg, FT, WSJ, CNBC, NYT, BBC, Reuters, AP, Fed, CoinDesk, …), előszűrés, Claude-értékelés |
| `search.py` | Folyamatos webes keresés a Claude szerveroldali `web_search` eszközével |
| `risk.py` | Kódban rögzített kockázati szabályok; a modell nem írhatja felül |
| `broker.py` | Papír bróker és éles ccxt-bróker (Binance, Kraken és 100+ tőzsde), idempotens megbízásokkal |
| `chat.py` | Chat a bottal, eszközökkel (portfólió, piac, hírek, elemzés, javaslat, zárás, webes keresés) |
| `llm.py` | Minden Claude-hívás: költségmérés, napi keret, hibaosztályozás, szerveroldali tartalékmodell |
| `app.py`, `static/` | Webes felület és API |
| `backtest.py` | A tartalékstratégia visszatesztje múltbeli adatokon |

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
| `SYMBOLS` | `BTC/USDT,ETH/USDT,SOL/USDT,BNB/USDT,XRP/USDT` | figyelt piacok (azonos kvóta) |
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

## Éles kereskedés (Binance, Kraken, …)

1. Előbb a tőzsde teszthálózatán: `TRADING_MODE=live`, `EXCHANGE_SANDBOX=on`,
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
