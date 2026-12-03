import { test } from 'node:test';
import assert from 'node:assert/strict';

import { buildFactsBlock, buildSystemPrompt } from './prompt.js';
import { emptyFacts, mergeFacts, looksLikeEmail, type CallFacts } from './llm.js';

function facts(over: Partial<CallFacts> = {}): CallFacts {
  return { ...emptyFacts(), ...over };
}

const turns = (n: number) =>
  Array.from({ length: n }, (_, i) => ({
    role: (i % 2 === 0 ? 'user' : 'assistant') as 'user' | 'assistant',
    content: i % 2 === 0 ? 'kerdes' : 'valasz',
  }));

test('nehany fordulo utan ott all, hogy a nev es a ceg hianyzik', () => {
  // Eles hivas, 2026-09-23: az agent vegigvitt egy teljes erdeklodest,
  // ajanlatot igert, es a hivas vegen nem tudtuk, ki hivott. A szabaly
  // ott volt a promptban, csak husz fordulo utan elhalvanyult.
  const block = buildFactsBlock(facts(), '+36301300242', turns(6));
  assert.match(block, /AMI MÉG HIÁNYZIK/);
  assert.match(block, /NEVE/);
  assert.match(block, /CÉG/);

  // A hianylista a prompt ELEJEN all, az "amit mar tudsz" elott.
  assert.ok(
    block.indexOf('AMI MÉG HIÁNYZIK') < block.indexOf('AMIT MÁR TUDSZ'),
    'a hianyzo adatok elol alljanak',
  );
});

test('ha mindketto megvan, a hianylista eltunik', () => {
  const block = buildFactsBlock(facts({ nev: 'Kovács Péter', ceg: 'Pelda Kft.' }), '', turns(6));
  assert.doesNotMatch(block, /AMI MÉG HIÁNYZIK/);
});

test('kulon jelzi, ha csak az egyik hianyzik', () => {
  const csakNev = buildFactsBlock(facts({ nev: 'Kovács Péter' }), '', turns(6));
  assert.match(csakNev, /AMI MÉG HIÁNYZIK/);
  assert.match(csakNev, /CÉG/);
  assert.doesNotMatch(csakNev, /a hívó NEVE/);

  const csakCeg = buildFactsBlock(facts({ ceg: 'Pelda Kft.' }), '', turns(6));
  assert.match(csakCeg, /a hívó NEVE/);
});

test('a hivasbol ismert szamot nem kell elkerni', () => {
  // Visszahivasnal a szamot a telefonhalozattol kapjuk. Elkerni azt, amit
  // mar tudunk, ugy hangzik, mintha nem figyeltunk volna.
  const block = buildFactsBlock(facts(), '+36301300242');
  assert.match(block, /\+36301300242/);
  assert.match(block, /nem ő mondta/);
});

test('ismeretlen hivoszambol nem lesz kitalalt adat', () => {
  const block = buildFactsBlock(facts(), '<ismeretlen>');
  assert.doesNotMatch(block, /Telefonszám \(a hívásból/);
});

test('a rendszerprompt kimondja, hogy nev nelkul nem igerunk ajanlatot', () => {
  const prompt = buildSystemPrompt(0, facts(), '+36301300242');
  assert.match(prompt, /A NEVET ÉS A CÉGET A HÍVÁS ALATT LEGFELJEBB EGYSZER KÉRDEZD MEG/);
  // ...es azt is, hogy a mar ismert szamot ne kerje el ujra.
  assert.match(prompt, /HA A TELEFONSZÁM MÁR MEGVAN/);
});

test('a sajat e-mail cimunket nem ajanlhatja fel a hivo cimekent', () => {
  // Teszthivas, 2026-09-24: az agent ketszer is felajanlotta, hogy az
  // ajanlatot az "aximbra kukac gmail pont com" cimre kuldi - a sajat
  // cimunkre -, es a hivonak kellett kijavitania.
  const prompt = buildSystemPrompt(0, facts(), '+36301300242');
  assert.match(prompt, /AZ AXIMBRA CÍME A MIÉNK, NEM A HÍVÓÉ/);
  assert.match(prompt, /NE ERŐSÍTS MEG OLYAN E-MAIL CÍMET/);
});

test('a kiejtesi pelda nem a sajat cimunk', () => {
  // Korabban a formazasi szabaly peldaja maga az AXIMBRA cime volt, es a
  // modell ezt hasznalta "a" cimkent, amikor cimet kellett mondania.
  const prompt = buildSystemPrompt(0, facts(), '');
  const rule = prompt.slice(prompt.indexOf('E-mail címet betűzve'));
  const firstLine = rule.slice(0, rule.indexOf('\n'));
  assert.doesNotMatch(firstLine, /aximbra/i, 'a pelda ne a sajat cimunk legyen');
});

test('a felismeres altal osszetort cim nem valik ismert tennye', () => {
  // Eles teszthivas: a hivo cime "kovacsopka kukac hu"-kent erkezett, es az
  // agent magabiztosan vissza is olvasta. Pont nelkuli domain nem letezhet.
  assert.equal(looksLikeEmail('kovacsopka@hu'), false);
  assert.equal(looksLikeEmail('kovacsopka kukac hu'), false);
  assert.equal(looksLikeEmail('@kovacsoptika.hu'), false);
  assert.equal(looksLikeEmail('petr@@kovacsoptika.hu'), false);
  assert.equal(looksLikeEmail('kovacs.peter@kovacsoptika.hu'), true);
  assert.equal(looksLikeEmail('sarah@bennett-design.co.uk'), true);

  // ...es a hibas cim tenyleg nem kerul be a tenyek koze.
  const merged = mergeFacts(facts(), { email: 'kovacsopka@hu', nev: 'Kovács Péter' });
  assert.equal(merged.email, null, 'a hasznalhatatlan cim nem lehet "mar tudjuk"');
  assert.equal(merged.nev, 'Kovács Péter', 'a tobbi adat viszont bekerul');

  const good = mergeFacts(facts(), { email: 'kovacs.peter@kovacsoptika.hu' });
  assert.equal(good.email, 'kovacs.peter@kovacsoptika.hu');
});

test('ha a szam megvan es ervenyes cim nincs, az SMS-utat ajanlja', () => {
  const block = buildFactsBlock(facts({ nev: 'K P', ceg: 'K Kft.' }), '+36301300242', turns(6));
  assert.match(block, /HA KÜLDENED KELL VALAMIT/);
  assert.match(block, /SMS/);
});

test('ervenyes cim mellett nem eroltetjuk az SMS-t', () => {
  const block = buildFactsBlock(
    facts({ nev: 'K P', ceg: 'K Kft.', email: 'k@pelda.hu' }),
    '+36301300242',
    turns(6),
  );
  assert.doesNotMatch(block, /HA KÜLDENED KELL VALAMIT/);
});

test('szam nelkul nincs mit SMS-ben kuldeni', () => {
  const block = buildFactsBlock(facts({ nev: 'K P', ceg: 'K Kft.' }), '<ismeretlen>', turns(6));
  assert.doesNotMatch(block, /HA KÜLDENED KELL VALAMIT/);
});

test('minden arnak van kimondott alakja, hogy ne kelljen atvaltania', () => {
  // Eles teszthivas, 2026-09-24: az arlista csak szamjeggyel allt, egy masik
  // szabaly meg azt mondta, betuvel kell kimondani. A modellnek menet kozben
  // kellett atvaltania, es a "szazotvenezer"-bol "szaztizenotezer" lett - egy
  // ar, ami sehol nem letezik. Azota mindket alak ott all: a szam a
  // gondolkodashoz, az idezojeles alak a kimondashoz.
  const prompt = buildSystemPrompt(0, facts(), '');
  const prices = prompt.slice(
    prompt.indexOf('## Árak és határidők'),
    prompt.indexOf('## Elérhetőség'),
  );
  assert.match(prices, /"százötvenezer és négyszázezer forint között"/);
  assert.match(prices, /"hatmillió és tizenötmillió forint között"/);
  assert.match(prices, /"kétszázkilencvenezer forint"/);
  assert.match(prices, /Számjegyet SOHA ne olvass fel/);
});

test('a telefonszamot nem olvassa vissza szamjegyenkent', () => {
  const prompt = buildSystemPrompt(0, facts(), '+36301300242');
  assert.match(prompt, /SOHA NE OLVASD VISSZA SZÁMJEGYENKÉNT/);
});

/* ------------------------------------------------------------------ */
/* A prompt sajat helyessege                                           */
/* ------------------------------------------------------------------ */

test('a szabalyok szamozasa folytonos', () => {
  // Ket kulonbozo szabaly futott "9."-kent, es a rajuk valo hivatkozas
  // igy ketertelmu volt.
  const prompt = buildSystemPrompt(0, facts(), '');
  const block = prompt.slice(
    prompt.indexOf('# AMIT SOHA NE CSINÁLJ'),
    prompt.indexOf('# A BESZÉLGETÉS MENETE'),
  );
  const numbers = [...block.matchAll(/^(\d+)\. /gm)].map((m) => Number(m[1]));
  assert.ok(numbers.length >= 15, 'legyen meg minden szabaly');
  numbers.forEach((n, i) => {
    assert.equal(n, i + 1, `a ${i + 1}. helyen "${n}." all - elcsuszott a szamozas`);
  });
});

test('nem igerunk olyan nyelvet, amit a vonal nem tud', () => {
  // A relay csak hu-HU es en-US <Language> elemet kap (server.ts ALL_LANGS).
  // A spanyolra valtas ervenytelen nyelvre mutatna es BONTANA a hivast -
  // a prompt megis ezt igerte, es az ugyfelnek is ezt mondta volna.
  const prompt = buildSystemPrompt(0, facts(), '');
  assert.doesNotMatch(prompt, /spanyol/i, 'a spanyol nyelv nincs bekotve');
});

test('az angol hivas sem a sajat cimunket adja a hivonak', () => {
  // Ugyanaz a hiba, mint a 16. szabalyban - csak az angol blokkban, ahol
  // kifejezetten utasitas volt ra.
  const en = buildSystemPrompt(0, facts(), '', 'en');
  const enBlock = en.slice(0, en.indexOf('# HOGYAN BESZÉLSZ'));
  assert.doesNotMatch(
    enBlock,
    /aximbra at gmail dot com/i,
    'ne a sajat cimunket mondassuk ki cimkent',
  );
});

test('az angol hivasnak is van kimondhato arlistaja', () => {
  // A magyar arlista kimondott magyar alakra allt at; anelkul egy angol
  // hivason nem lenne mibol arat mondani.
  const en = buildSystemPrompt(0, facts(), '', 'en');
  assert.match(en, /between one hundred fifty thousand and four hundred thousand forints/);
  assert.match(en, /between six and fifteen million forints/);
  assert.match(en, /two to three weeks/);
});

test('a prompt nem tartalmaz nem letezo arat peldakent', () => {
  // A javitas indoklasa maga is bekerult a promptba, benne azzal a hibas
  // arral, amit kerulni akartunk. A modell minden fordulonal elolvassa.
  const prompt = buildSystemPrompt(0, facts(), '');
  assert.doesNotMatch(prompt, /sztizenotezer|száztizenötezer/i);
});

/* ------------------------------------------------------------------ */
/* A nevkerdes idozitese                                               */
/* ------------------------------------------------------------------ */

test('az elso fordulokban nem surgeti a nevet', () => {
  // Eles hivas, 2026-09-24, 20:10: az agent a hivo LEGELSO mondataba vagott
  // bele ("Azt szeretnem megkerdezni, hogy az oldalon lathato...") azzal,
  // hogy "Elnezest, meg tudna mondani, kihez cimezzem". 55 masodperc, D
  // minosites, es a nev igy sem hangzott el - a hivo letette.
  // turns(1) = egy hivoi mondat, turns(2) = hivo + agent: itt meg csendben marad.
  assert.doesNotMatch(buildFactsBlock(facts(), '', turns(1)), /AMI MÉG HIÁNYZIK/);
  assert.doesNotMatch(buildFactsBlock(facts(), '', turns(2)), /AMI MÉG HIÁNYZIK/);
  // turns(3)-tol a hivo mar masodszor beszelt: innentol helyenvalo.
  assert.match(buildFactsBlock(facts(), '', turns(3)), /AMI MÉG HIÁNYZIK/);
});

test('nem kerdezi meg ketszer egymas utan', () => {
  // Ugyanabban az 55 masodperces hivasban ketszer hangzott el.
  const asked = [
    ...turns(4),
    { role: 'assistant' as const, content: 'Rendben. Kihez címezzem, és melyik cégnél?' },
    { role: 'user' as const, content: 'es mennyibe kerul?' },
  ];
  assert.doesNotMatch(buildFactsBlock(facts(), '', asked), /AMI MÉG HIÁNYZIK/);
});

test('egy hivasban egyszer kerdezi meg, akkor sem ujra, ha mar regen volt', () => {
  // Eles hivas, 2026-11-09: harmadszor is elhangzott a "Kihez cimezzem".
  const asked = [
    { role: 'assistant' as const, content: 'Kihez címezzem, és melyik cégnél?' },
    ...turns(6),
  ];
  assert.doesNotMatch(buildFactsBlock(facts(), '', asked), /AMI MÉG HIÁNYZIK/);
});

test('telefonos/foglalo agentre nem az ugyfelszolgalati arat mondja, es benne az ajanlat', () => {
  const prompt = buildSystemPrompt(0, facts(), '');
  assert.match(prompt, /TELEFONOS AGENT ÉS IDŐPONTFOGLALÁS/);
  assert.match(prompt, /SOHA ne mondd az ügyfélszolgálati agent árát/);
  // 2026-11-20: az első ügyfél ingyen, referenciáért; a következő 14-nek 40%.
  assert.match(prompt, /legelső ügyfelünk bármelyik agentet teljesen ingyen kapja meg, cserébe egy referenciáért/);
  assert.match(prompt, /következő tizennégy ügyfélnek/);
  assert.doesNotMatch(prompt, /első tizenöt ügyfelünknek/);
  assert.match(prompt, /LEGFELJEBB EGYSZER/);
  assert.match(prompt, /MÁR elmondta bármikor a hívásban/);
  assert.match(prompt, /egy első agent jellemzően két-három hét/);
  assert.match(prompt, /NAGYSÁGRENDET kér/);
  assert.match(prompt, /NEM a hívás vége/);
  assert.match(prompt, /MINDIG magázol/);
  assert.match(prompt, /te soha/);
});

/* ------------------------------------------------------------------ */
/* Arak: osszehasonlithatosag                                          */
/* ------------------------------------------------------------------ */

test('a legdragabb agent a tobb-agentes rendszer', () => {
  // Eles hivas, 2026-09-24, 20:10: a kerdesre ("a legdragabb agent milyen
  // arkategoriaban mozog?") az agent az ugyfelszolgalati agentet mondta
  // (masfel-negymillio) a tobb-agentes rendszer helyett (hat-tizenotmillio).
  // Az ok: az arlistabol kivettem minden szamjegyet, es ezzel elvettem azt
  // is, amivel a modell sorba tudta volna rendezni oket.
  const prompt = buildSystemPrompt(0, facts(), '');
  assert.match(prompt, /A LEGDRÁGÁBB a több-agentes rendszer/);
  assert.match(prompt, /nem az ügyfélszolgálati agent/);
  // A szam is ott van a gondolkodashoz, a kimondott alak az idezethez.
  assert.match(prompt, /6 000 000–15 000 000 Ft/);
  assert.match(prompt, /"hatmillió és tizenötmillió forint között"/);
});

test('minden ar-sorhoz tartozik kimondott alak', () => {
  const prompt = buildSystemPrompt(0, facts(), '');
  const block = prompt.slice(
    prompt.indexOf('Olcsótól a legdrágábbig'),
    prompt.indexOf('## Weboldal-készítés'),
  );
  const rows = block.split('\n').filter((l) => /^\d+\. /.test(l));
  assert.equal(rows.length, 14, 'mind a tizennegy arazott agent legyen bent');
  for (const row of rows) {
    assert.match(row, /Ft — "/, `hianyzik a kimondott alak: ${row.slice(0, 40)}`);
  }
});

test('a NIS2-agent nem vedelemkent van leirva', () => {
  // Biztonsagi terméknel a tulvallalas kartéritési per: nem vedunk, bizonyitunk.
  const hu = buildSystemPrompt(0, facts(), '');
  assert.match(hu, /NIS2-megfelelési agent — 600 000–2 000 000 Ft/);
  assert.match(hu, /NEM véd a támadások ellen/);

  const en = buildSystemPrompt(0, facts(), '', 'en');
  assert.match(en, /NIS2 compliance agent/);
  assert.match(en, /does NOT protect against attacks/);
});

test('az egyedi agentre nem mond arat', () => {
  // Egyedi munkara minden szam kitalalt lenne: az agent a felmeresre mutat.
  const hu = buildSystemPrompt(0, facts(), '');
  assert.match(hu, /EGYEDI AGENT[^\n]*NINCS fix ára/);
  assert.match(hu, /egy rövid felmérés után adunk rá ajánlatot/);
  // A tulajdonos kérése (2026-12-04): a szokatlan kérés kérdőjel, nem elutasítás.
  assert.match(hu, /hogy megoldható-e, azt a kollégám dönti el/);
  assert.doesNotMatch(hu, /ha nem reális, azt is megmondjuk/);
  // A tulajdonos kérése (2026-10-23): a felmérés hosszát percben soha nem mondjuk.
  assert.doesNotMatch(hu, /húsz ?perc|20 ?perc/i);
  assert.match(hu, /Árat vagy határidőt SOHA ne találj ki rá/);

  const en = buildSystemPrompt(0, facts(), '', 'en');
  assert.match(en, /Custom agent: there is NO fixed price/);
  assert.match(en, /Never invent a price or a timeline for it/);
  assert.doesNotMatch(en, /twenty.minute|20.minute/i);
});

test('az SMS-t egyszer ajanlja fel, utana nem kinalja ujra', () => {
  // Eles teszthivas, 2026-10-06: az agent ot mondaton belul haromszor
  // ajanlotta fel ugyanazt az SMS-t, minden valasza vegen.
  const elotte = buildFactsBlock(facts(), '+36301300242', turns(2));
  assert.match(elotte, /ajánld fel EGYSZER az SMS-t/);

  const utana = buildFactsBlock(facts(), '+36301300242', [
    ...turns(2),
    { role: 'assistant', content: 'Küldjem a részleteket SMS-ben erre a számra?' },
    { role: 'user', content: 'Mennyi ido, amig elindul?' },
  ]);
  assert.match(utana, /AZ SMS-T MÁR FELAJÁNLOTTAD/);
  assert.doesNotMatch(utana, /Küldjem inkább SMS-ben/);
});

test('a magyar prompt sehol nem tegez (a tiltolistan kivul)', () => {
  const p = buildSystemPrompt(0, undefined, '', 'hu', [])
    .split('\n')
    .filter((l) => !/^23\. |^Megszólítás:|^1\. MINDIG MAGÁZOL/.test(l))
    .join('\n');
  const found = p.match(/(?<![\p{L}])(nálatok|nektek|titeket|veletek|nálad|neked|beszéljétek|csináljátok|szeretnél)(?![\p{L}])/giu);
  assert.equal(found, null, `tegezo alak a promptban: ${found?.join(', ')}`);
});

test('arat csak akkor mond, ha kerdeztek; a "van meg kerdese" egyszer hangzik el', () => {
  const h1 = [
    { role: 'assistant' as const, content: 'Aximbra, jó napot!' },
    { role: 'user' as const, content: 'A számlafeldolgozás automatizálása miatt hívom.' },
  ];
  assert.match(buildFactsBlock(emptyFacts(), '', h1), /még NEM kérdezte az árat/);
  const h2 = [...h1, { role: 'user' as const, content: 'És ez mennyibe kerül?' }];
  assert.doesNotMatch(buildFactsBlock(emptyFacts(), '', h2), /még NEM kérdezte az árat/);
  const h3 = [...h2, { role: 'assistant' as const, content: 'Kétmillió forinttól. Van még kérdése, amiben segíthetek?' }];
  assert.match(buildFactsBlock(emptyFacts(), '', h3), /MÁR ELHANGZOTT/);
});

test('az idokeret vege elott a modell szolt, hogy zarjon le rendesen', () => {
  assert.doesNotMatch(buildSystemPrompt(0, emptyFacts(), '', 'hu', [], 200), /MINDJÁRT LEJÁR/);
  assert.match(buildSystemPrompt(0, emptyFacts(), '', 'hu', [], 50), /MINDJÁRT LEJÁR/);
  assert.match(buildSystemPrompt(0, emptyFacts(), '', 'en', [], 50), /TIME IS ALMOST UP/);
});
