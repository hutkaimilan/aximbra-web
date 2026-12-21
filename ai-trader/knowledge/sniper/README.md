# Memecoin-sniper tudástár (2026-12-21)

Forrásgyűjtés a sniper bot megépítéséhez: egyetemi kutatások, valós teljesítményadatok, neves emberek
véleménye, csalások és szabályozás, technikai háttér. A részletek és a linkek a jegyzetekben vannak.
Ez a mappa NEM kerül a döntési AI promptjába (az csak a `knowledge/trader_tudasbazis.md`-t tölti be).

| Fájl | Tartalom |
|------|----------|
| `academic_research.md` | ~45 tanulmány és kutatócsoport (Cornell IC3, UCL/Imperial, Sapienza, ETH, CMU/EPFL...) |
| `bot_performance_data.md` | Banana Gun, Photon, Trojan, Axiom...: díjak, bevétel, felhasználók; pump.fun-nyereségességi adatok |
| `famous_people_views.md` | Buffett, Munger, Cuban, Vitalik, Hayes, CZ, Murad...; TRUMP, MELANIA, LIBRA, HAWK, YZY ügyek |
| `scams_regulation.md` | botos csalások, hatósági figyelmeztetések (CFTC, ESMA, MNB), SEC/MiCA, magyar jog és adó |
| `technical_materials.md` | észlelés és végrehajtás (Jito, Flashbots, Base), biztonsági eszközök, API-k, nyílt forrású botok |

## Tervezési szabályok a kutatásból (ezekből épül a bot)

### 1. Ne versenyezzünk a 0. blokkért
- A 0. blokkos sniping fizetett, közeli infrastruktúra versenye: Solanán Yellowstone gRPC + Jito bundle,
  Ethereumon a Banana Gun nyerte az első bundle-ök ~88%-át (2023). A kis megvesztegetők lettek a kiszállási likviditás.
- Gafarov (2026, 200 443 pump.fun indítás): a korai vevőcsoportok másolása mind a 32 beállításban veszített
  (−4–11%/kötés). A lendületszabály költség előtt +5,4%, költség után +0,6%, 1 mp késéssel −9,9%.
  **Minden másodperc késés kb. −1 százalékpont kötésenként.**
- A Bitquery szerint (2025–26) a fejlesztők és a bundle-ök ≥579M USD-t vittek el, az összes sniper bot ~31,5M-t:
  a pénz a bennfenteseké. A pump.fun 2026-12-04 óta 1% anti-sniper díjat szed az első blokkban.
- **Következmény:** a felhőből 30 mp-es lekérdezéssel futó bot csak indítás utáni (perces–órás)
  lendületstratégiát játszhat, block-0 snipinget nem. A papírszimulációban kötelező a késés büntetése.

### 2. A szerződésszűrő nem elég
- A GoPlus és a Honeypot.is csak a pillanatnyi állapotot nézi. Egy 2026-os tanulmányban a GoPlus 138, a szerzők
  eszköze 1492 honeypotot talált. Kikerülési trükkök: késleltetett honeypot, proxy-csere, rejtett mint,
  hamis tulajdonos-lemondás, utólag emelt eladási adó.
- Solanán a rug főleg összehangolt eladás és bundle, nem rosszindulatú kód (Chen 2026: az új tokenek 76%-a rug,
  medián élettartam <1 óra). Egy pump.fun-modell későbbi adaton 0,46-os pontszámot hozott, ez véletlenszerű találgatás.
- **Következmény:** kell klaszter/bundle-szűrő (összekötött tárcák, a fejlesztő múltbeli rugjai, top-holder
  koncentráció), eladási szimuláció, és a pozíció alatt folyamatos likviditásfigyelés.

### 3. Az alapráták (ehhez mérjük a botot)
- A pump.fun tokenek 98,6%-a pump-and-dump vagy rug (Solidus 2025). A graduálás ~1%, 2026 közepén ~0,2–0,26%.
- A pump.fun-tárcák ~0,41%-a keresett ≥10 000 USD-t (2025-01). A „nyereséges” arány 30–73% között mozog
  módszertől függően; a nyerők többsége 1–500 USD-t keresett.
- A botok díja 0,75–1,5% kötésenként, nyereségtől függetlenül. Egyetlen retail sniper botnak sincs auditált,
  hosszú távú eredménye; a TikTok-videók egy-egy kiválasztott kötést mutatnak.

### 4. Papírszimuláció és mérés (a kill-kritérium alapja)
- Minden észlelt indítást naplózni kell, az elutasítottakat is.
- Belépés a mért késés + 1 blokk után, sosem az indulóáron.
- AMM / bonding-curve árhatás az ugyanabban a blokkban előbb kötők után; minden díj, tip és sikertelen tranzakció költsége.
- A kiszállást a kiszállás pillanatában kell újraszimulálni.
- **Összehasonlítás véletlen belépéssel** elkülönített (held-out) adaton. Ha nem veri, nincs edge.
- Kill-kritérium: ≥50 lezárt snipe után, ha a díjak utáni nettó negatív, vagy nem veri a véletlen belépést → leáll.
  A számla 50%-os vesztesége → azonnali leállás.
- Óvatosan a „+300%, 100% nyerési arány” visszatesztekkel: Gafarov megmutatja, hogyan jönnek ki ilyenek értékelési hibából.

### 5. Biztonság (ha valaha éles lesz)
- Kész „sniper bot” GitHub-repót privát kulccsal soha: sok a kulcslopó (RedLine Stealer, typosquat npm-csomagok).
  A `warp-id/solana-trading-bot` a referencia, a TauriccResearch-féle felfújt forkszámú repók gyanúsak.
- A botok is feltörhetők: Banana Gun (2024-09, ~3M USD), Maestro (2023-10), Unibot (2023-10), Solareum (2024-03).
- Külön, kis összegű tárca; a kulcs csak titkos változóban.

### 6. Jog és adó (Magyarország, 2026-12)
- A validálási kötelezettséget és a kapcsolódó bűncselekményeket a 2026. évi XXXVIII. törvény eltörölte (hatályos: 2026-08-07).
  Az első magyar MiCA-engedély: 2026-07-20.
- Kriptonyereség: 15% SZJA. A veszteség csak akkor számít később, ha az adott évben bevallották.
- USA: a SEC szerint a memecoin „digitális gyűjtői tárgy”, nem értékpapír (2026-03-17). A pump.fun elleni RICO-per folyik.
- Hatósági figyelmeztetések az AI-trading botokról és a finfluencerekről: CFTC (2024), ESMA/EBA/EIOPA (2025–26), MNB.

### 7. Mit mondanak a nagyok (röviden)
- Buffett/Munger: szerencsejáték („kaszinó egy templomhoz csatolva”). Cuban: „zenés székek”. Brandt: a következő
  zuhanásban a memecoinok járnak a legrosszabbul. López de Prado: a legtöbb visszateszt túlillesztett.
- A hírességek indításainál (TRUMP, LIBRA, HAWK, YZY) a tárcák 74–86%-a veszített, a nyereséget néhány tucat
  bennfentes/sniper vitte el. A LIBRA-ügyben Hayden Davis nyíltan bevallotta, hogy saját maga snipelte az indítást.
