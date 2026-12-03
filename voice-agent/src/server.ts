/**
 * AXIMBRA telefonos agent.
 *
 * Vegpontok:
 *   POST /twiml  - Twilio webhook. Eldonti, ki fogadja a hivast (routing.ts):
 *                  magyar szamnal a tulajdonos, kulonben az agent.
 *   POST /twiml/screen, /twiml/screen-done, /twiml/owner-done
 *                - az atkapcsolas lepesei: szures a tulajdonos telefonjan, es
 *                  az agent, ha nem fogadta.
 *   WS   /relay  - a beszelgetes maga. A Twilio ide kuldi a leiratot,
 *                  es innen varja a kimondando szoveget.
 *
 * A ConversationRelay-t hasznaljuk sajat hangfeldolgozas helyett: a Twilio
 * intezi a beszed-szoveg es szoveg-beszed atalakitast, a felbeszakitast es
 * a puffereles. Nekunk csak a "mit valaszoljon" resz marad.
 */

import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { WebSocketServer, type WebSocket } from 'ws';
import twilio from 'twilio';

import { env } from './env.js';
import { admitCall, callStarted, callEnded, maxCallSeconds, stats } from './limit.js';
import {
  replyStream,
  summarize,
  extractFacts,
  emptyFacts,
  mergeFacts,
  detectSpokenLang,
  type Turn,
  type CallFacts,
} from './llm.js';
import { sendMissedCall, sendSummary } from './email.js';
import { sendContactSms } from './sms.js';
import {
  FormalFilter,
  GOODBYE_SAID_RE,
  HOLD_MS,
  THANKS_SAID_RE,
  SentenceDropFilter,
  callbackWording,
  dropRules,
  polishReply,
  dropSentences,
  formalize,
  looksUnfinished,
} from './turn.js';

/**
 * A ConversationRelay "a hivo beszelni kezdett" jelzese (events="speaker-events").
 * A dokumentacio a nevet (clientSpeaking) adja meg, a pontos mezoket nem,
 * ezert turelmesen olvassuk: barhol a uzenetben, ki-/bekapcsolt ertekkel.
 */
export function isClientSpeakingStart(msg: Record<string, unknown>): boolean {
  const raw = JSON.stringify(msg);
  if (!/clientSpeaking/i.test(raw)) return false;
  return !/"(off|false|stop|stopped|end|ended)"|:\s*false/i.test(raw);
}

/**
 * A felolvasas tempoja (SSML prosody, Google/Amazon hangoknal). A
 * tulajdonos (2026-11-12): "hadar, hagyjon nagyobb szunetet a szavak
 * kozott - egy picivel tobbet". TTS_RATE pl. "92%"; ures = alapertelmezett.
 * A szoveg mondatonkent megy ki (SentenceDropFilter), igy minden darab
 * onallo, jol formalt SSML. Visszaallitas: a TTS_RATE torlese.
 */
const TTS_RATE = /^\d{2,3}%$/.test(process.env['TTS_RATE'] ?? '') ? process.env['TTS_RATE']! : '';

function withRate(text: string): string {
  if (!TTS_RATE || !text.trim()) return text;
  const safe = text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  return `<speak><prosody rate="${TTS_RATE}">${safe}</prosody></speak>`;
}

/** Ennyi csend utan mondunk egy rovid "Egy pillanat."-ot (ms). */
const FILLER_AFTER_MS = 2_000;
/**
 * Ha a fo modell eddig nem kezdett el valaszolni, a tartalek-modell is
 * elindul, PARHUZAMOSAN (ms). Amelyik elobb ad tokent, az beszel.
 *
 * Merve (szimulator, 2026-11-11): az elso token jellemzoen 0,5-2 s, de
 * fordulonkent 4-9 s is elofordul. A korabbi megoldas 7 s-ig varta a fo
 * modellt, csak utana kerdezte a tartalekot - az 8-10 s csend volt.
 */
const HEDGE_AFTER_MS = 2_500;
/**
 * Egy-egy modellkeres felso korlatja (ms). FIGYELEM: az OpenAI SDK ezt csak
 * a valasz FEJLECEIG meri - ha a szolgaltato a fejlecet elkuldi, de tokent
 * nem, ez nem old meg semmit. Ezert van a ket lenti, sajat hatarido.
 */
const PRIMARY_TIMEOUT_MS = 12_000;
const HEDGE_TIMEOUT_MS = 10_000;
/** Ha eddig EGYIK modell sem szolalt meg, feladjuk: a hivo a hibauzenetet hallja (ms). */
const NO_TOKEN_DEADLINE_MS = 11_000;
/** Egy teljes valasz felso korlatja, a megkezdett is (ms). */
const TURN_DEADLINE_MS = 30_000;
import { handleTestRoute, handleTestRelay, startTestCall } from './testAgent.js';
import {
  FAILURE_MESSAGE,
  FACTS_PROMPT,
  buildSystemPrompt,
  callbackGreeting,
  lines,
} from './prompt.js';
import { admitCallback, refundCallback, callbackStats } from './callback.js';
import {
  routeCall,
  isCallSid,
  isE164,
  ownerDialTwiml,
  screenTwiml,
  screenDoneTwiml,
  normalizeNumber,
  languageMenuTwiml,
  langFromDigits,
  languageSwitchMessage,
  takeAccepted,
  HANGUP_TWIML,
  type Lang,
} from './routing.js';
import { escapeXml } from './xml.js';
import { MarkerFilter, hangupDelayMs, stripMarker } from './hangup.js';

const cfg = env();

/* ------------------------------------------------------------------ */
/* TwiML                                                               */
/* ------------------------------------------------------------------ */

/**
 * Nyelvenkent a hang, egy helyen.
 *
 * A magyar a Railway valtozoibol jon, hogy kod nelkul cserelheto legyen; a
 * tobbi rogzitett. Egy uj nyelv igy egyetlen sor ide, nem szet-szort
 * elagazasok fel tucat fajlban - pontosan ez tette korabban konnyuve, hogy
 * a felolvasas es a felismeres eszrevetlenul szetcsusszon.
 */
interface VoiceCfg {
  language: string;
  ttsProvider: string;
  ttsVoice: string;
  sayVoice: string;
}

function voiceFor(lang: Lang): VoiceCfg {
  if (lang === 'en') {
    return {
      language: 'en-US',
      ttsProvider: 'Google',
      ttsVoice: 'en-US-Wavenet-F',
      sayVoice: 'Google.en-US-Wavenet-F',
    };
  }
  return {
    language: cfg.ttsLanguage,
    ttsProvider: cfg.ttsProvider,
    ttsVoice: cfg.ttsVoice,
    sayVoice: cfg.sayVoice,
  };
}

/**
 * Visszahivasnal ennyit varunk a felvevo "Hallo"-jara, mielott mi koszonnenk.
 * A tulajdonos kerese: legfeljebb fel masodperc csend lehet a felvetel utan.
 * A felvetel es a setup uzenet kozott mar eltelik ~0,2 s, a felolvasas
 * indulasa is visz idot, ezert itt csak 0,2 s marad a sajat varakozasra.
 */
const CALLBACK_GREET_DELAY_MS = 200;

/** A felkinalt nyelvek. A ConversationRelay mindegyiket deklaralja. */
const ALL_LANGS: Lang[] = ['hu', 'en'];

/**
 * @param greeting  Felulirja a koszonest. A visszahivasnal masra van szukseg,
 *                  mint a bejovo hivasnal: ott mi hivunk, ezert az elso
 *                  mondatnak azt is meg kell mondania, miert.
 */
function relayTwiml(
  host: string,
  lang: Lang,
  chosen: boolean,
  greeting?: string,
  /**
   * A MASIK fel szama, ha nem a Twilio `From` mezojebol jon.
   *
   * Bejovo hivasnal a `From` a hivo - kimeno hivasnal viszont MI vagyunk a
   * `From`, es a latogato a `To`. A relay setup uzenete ezt nem valogatja
   * szet, ezert a visszahivasnal itt adjuk at, kulonben a hivas vegen a
   * sajat szamunkat tekintenenk ugyfelnek: oda menne az SMS (a Twilio
   * "'To' and 'From' cannot be the same" hibaval el is utasitja), es az
   * osszefoglaloban sem az erdeklodo szama allna. Elesben pontosan ez
   * tortent az elso valodi erdeklodonel.
   */
  peer?: string,
): string {
  // A <Language> gyerekelemek nyelvenkent adjak meg a hangot es a
  // felismerest. Mindket nyelv mindig fel van veve, hogy a hivas kozbeni
  // nyelvvaltas ne ervenytelen konfiguraciora fusson; a `lang` csak azt
  // donti el, melyiken kezdunk.
  const start = voiceFor(lang);

  // A `language` attributum EGYSZERRE allitana a TTS-t es a felismerest,
  // ezert a ketto kulon van megadva - de MINDIG egyutt mozog.
  //
  // A nyelvet rendes esetben a hivo valasztotta ki gombnyomassal (lasd
  // languageMenuTwiml). Ilyenkor `chosen` igaz, es a hivas vegig azon a
  // nyelven megy: egy megnyomott gombot nem irhat felul se a hivoszam, se a
  // beszedfelismeres.
  //
  // Ha nem nyomott gombot, magyarul folytatjuk, es a beszedbol allunk at, ha
  // kell. Miert eppen magyarul? Mert a felismeres hibaja NEM szimmetrikus:
  //
  //   angol beszed, magyar felismero:
  //     "We hiv fix People Using Email Regularly" - az angol szavak
  //     atjonnek, a nyelv felismerheto marad.
  //   magyar beszed, angol felismero:
  //     "Hello. Hi. Amit Mondock." - ez mar semmilyen nyelvre nem hasonlit,
  //     es angolnak olvasva megis hihetonek tunik. Innen nincs ut vissza.
  //
  // Mindket <Language> mindig fel van veve, kulonben a hivas kozbeni valtas
  // ervenytelen nyelvre mutatna.
  return `<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <ConversationRelay
      url="wss://${escapeXml(host)}/relay?lang=${lang}${chosen ? '&amp;fix=1' : ''}${peer ? `&amp;peer=${encodeURIComponent(peer)}` : ''}${greeting ? '&amp;cb=1' : ''}"
${greeting ? '' : `      welcomeGreeting="${escapeXml(lines(lang).greeting)}"\n`}      ttsLanguage="${escapeXml(start.language)}"
      transcriptionLanguage="${escapeXml(start.language)}"
      hints="Aximbra,AI ügynökség,agent,automatizálás,e-mail rendező,érdeklődő minősítő,árajánlat,elérhetőség"
      ttsProvider="${escapeXml(start.ttsProvider)}"
      voice="${escapeXml(start.ttsVoice)}"
      interruptible="speech"
      interruptSensitivity="${escapeXml(process.env['INTERRUPT_SENSITIVITY'] ?? 'low')}"
      speechTimeout="${escapeXml(process.env['SPEECH_TIMEOUT'] ?? '1500')}"
      ignoreBackchannel="true"
      welcomeGreetingInterruptible="none"
${greeting ? '      events="speaker-events"\n' : ''}      reportInputDuringAgentSpeech="none">
${ALL_LANGS.map((l) => {
        const v = voiceFor(l);
        return `      <Language code="${escapeXml(v.language)}" ttsProvider="${escapeXml(v.ttsProvider)}" voice="${escapeXml(v.ttsVoice)}" />`;
      }).join('\n')}
    </ConversationRelay>
  </Connect>
</Response>`;
}

const REJECT_MESSAGES: Record<Lang, Record<'daily' | 'concurrent', string>> = {
  hu: {
    concurrent:
      'Köszönjük a hívást. Jelenleg minden vonalunk foglalt, kérjük, próbálja újra néhány perc múlva. Viszonthallásra!',
    daily:
      'Köszönjük a hívást. Most nem tudjuk fogadni, de a kollégánk ezen a számon visszahívja. Ha sürgős, írjon nekünk az aximbra kukac gmail pont com címre. Viszonthallásra!',
  },
  en: {
    concurrent:
      'Thank you for calling. All our lines are busy right now, please try again in a few minutes. Goodbye!',
    daily:
      "Thank you for calling. We cannot take your call right now, but a colleague will call you back on this number. If it is urgent, email us at aximbra at gmail dot com. Goodbye!",
  },
};

/**
 * Elutasito valasz.
 *
 * Szandekosan beszelunk, nem <Reject>-elunk: egy foglalt jelzes egy
 * marketingoldalon szereplo szamnal ugy hangzik, mintha a ceg nem letezne.
 */
function rejectTwiml(reason: 'daily' | 'concurrent', lang: Lang): string {
  const v = voiceFor(lang);
  const voice = v.sayVoice;
  const language = v.language;

  return `<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say voice="${escapeXml(voice)}" language="${escapeXml(language)}">${escapeXml(REJECT_MESSAGES[lang][reason])}</Say>
  <Hangup/>
</Response>`;
}

/**
 * Az agenthez kapcsolas, a napi es egyideju keret ellenorzesevel.
 *
 * A `lang` a hivoszambol jott tipp. Az elutasito uzenet hasznalja - ott ez az
 * egyetlen jel, es a mondat ugyis egyszer hangzik el. A BESZELGETES viszont
 * mindig magyarul indul, fuggetlenul a szamtol: lasd a relayTwiml-t.
 */
function agentTwiml(host: string, lang: Lang, from: string, forced: Lang | null): string {
  const verdict = admitCall();

  if (!verdict.allowed) {
    console.log(
      `[http] hivas elutasitva (${verdict.reason}) from=${from} ` +
        `${verdict.count}/${verdict.limit}`,
    );
    // A hivo azt hallja, hogy visszahivjuk: errol a tulajdonosnak tudnia kell.
    void sendMissedCall(from, verdict.reason);
    return rejectTwiml(verdict.reason, lang);
  }

  console.log(
    `[http] hivas elfogadva from=${from} ${verdict.count}/${verdict.limit}` +
      (forced ? ` nyelv=${forced} (sajat szam)` : ' -> nyelvvalaszto'),
  );

  // Kulon nyelvi szamon nincs mit valasztani: aki azt tarcsazta, mar
  // dontott. Mindenki mas a menuvel kezd.
  if (forced) return relayTwiml(host, forced, true);

  return languageMenuTwiml({
    host,
    voices: { hu: voiceFor('hu').sayVoice, en: voiceFor('en').sayVoice },
    timeoutSeconds: MENU_TIMEOUT_SECONDS,
  });
}

/**
 * Hany masodpercig var a menu gombnyomasra.
 *
 * Eleg hosszu ahhoz, hogy a masodik (angol) mondat is vegigmenjen, es a
 * hivo utana meg gondolkodhasson egy kicsit. Utana magyarul folytatjuk.
 */
const MENU_TIMEOUT_SECONDS = 6;

/** A Twilio altal hivott utvonalak. Mind alairt POST. */
const TWIML_PATHS = new Set([
  '/twiml',
  '/twiml/callback',
  '/twiml/amd',
  '/twiml/lang',
  '/twiml/screen',
  '/twiml/screen-done',
  '/twiml/owner-done',
]);

function twimlFor(
  path: string,
  params: URLSearchParams,
  query: URLSearchParams,
  host: string,
): string {
  const from = params.get('From') ?? '<ismeretlen>';

  switch (path) {
    case '/twiml': {
      const route = routeCall(params.get('From'), cfg.ownerPhone);
      const callSid = params.get('CallSid') ?? '';

      // Azonosito nelkul nem tudnank kovetni, fogadta-e a hivast - ilyenkor
      // inkabb az agent veszi fel, mint hogy a hivo elveszjen.
      if (route.to === 'owner' && isCallSid(callSid)) {
        console.log(`[http] atkapcsolas a tulajdonoshoz from=${from}`);
        return ownerDialTwiml({
          host,
          ownerPhone: cfg.ownerPhone,
          ringSeconds: cfg.ownerRingSeconds,
          callSid,
          calledNumber: params.get('To') ?? '',
        });
      }
      // A HIVOTT szam az egyetlen biztos nyelvi jel, ami a hivas elejen
      // rendelkezesre all: aki az angol szamot tarcsazza, angolul var
      // valaszt. Ha nincs kulon angol szam beallitva, magyarul indulunk, es
      // a hivo elso mondatabol allunk at (lasd relayTwiml).
      // Ha van kulon angol szam es azt tarcsaztak, a menu felesleges.
      const dialled = normalizeNumber(params.get('To'));
      const forced: Lang | null =
        cfg.englishPhone !== '' && dialled === cfg.englishPhone ? 'en' : null;

      return agentTwiml(host, route.to === 'agent' ? route.lang : 'hu', from, forced);
    }

    case '/twiml/lang': {
      // A nyelvvalaszto menu valasza. Gomb nelkul (idotullepes) magyarul
      // folytatjuk, de ugy, hogy a beszedfelismeres meg korrigalhat.
      const { lang, chosen } = langFromDigits(params.get('Digits'));
      console.log(
        `[http] nyelvvalasztas ${chosen ? `gomb=${params.get('Digits') ?? ''}` : 'nincs gomb'}` +
          ` -> ${lang} from=${from}`,
      );
      return relayTwiml(host, lang, chosen);
    }

    case '/twiml/callback': {
      // A latogato altal kert visszahivas. A napi keret mar a kereskor
      // elfogyott (lasd handleCallbackRequest), ezert itt NEM hivunk
      // `admitCall`-t - kulonben egyetlen visszahivas ketszer fogyna.
      const lang: Lang = query.get('lang') === 'en' ? 'en' : 'hu';

      // Uzenetrogzitore beszelni penzbe kerul es ertelmetlen. A Twilio
      // gepi hangpostat ismer fel (machineDetection), es azt itt kapjuk meg.
      const answeredBy = params.get('AnsweredBy') ?? '';
      if (answeredBy.startsWith('machine') || answeredBy === 'fax') {
        console.log(`[http] visszahivas: uzenetrogzito (${answeredBy}), bontas`);
        return HANGUP_TWIML;
      }

      // Kimeno hivas: a latogato a `To`, nem a `From`.
      const peer = normalizeNumber(params.get('To'));
      console.log(`[http] visszahivas fogadva nyelv=${lang} to=${peer || '<ismeretlen>'}`);
      return relayTwiml(host, lang, true, callbackGreeting(lang), peer);
    }

    case '/twiml/amd': {
      // Hatterben futo uzenetrogzito-felismeres eredmenye (asyncAmd). A
      // hivas ekkor mar folyik: ha gep vette fel, REST-tel bontjuk.
      const by = params.get('AnsweredBy') ?? '';
      const sid = params.get('CallSid') ?? '';
      console.log(`[http] visszahivas AMD: ${by || 'ismeretlen'} callSid=${sid}`);
      if ((by.startsWith('machine') || by === 'fax') && isCallSid(sid)) {
        void twilio(cfg.twilioAccountSid, cfg.twilioAuthToken)
          .calls(sid)
          .update({ status: 'completed' })
          .then(() => console.log(`[http] uzenetrogzito, bontva callSid=${sid}`))
          .catch((err: unknown) => console.error('[http] bontas sikertelen:', err));
      }
      return '<?xml version="1.0" encoding="UTF-8"?><Response/>';
    }

    case '/twiml/screen':
      return screenTwiml(host, query.get('parent') ?? '', cfg.sayVoice, cfg.ttsLanguage);

    case '/twiml/screen-done':
      return screenDoneTwiml(params.get('Digits') ?? '', query.get('parent') ?? '');

    case '/twiml/owner-done': {
      if (takeAccepted(params.get('CallSid') ?? '')) return HANGUP_TWIML;

      // A hivo letette, mig csengett: nincs kit az agenthez kapcsolni, es a
      // napi keretbol sem vonunk le erte.
      const status = params.get('CallStatus') ?? '';
      if (status === 'completed' || status === 'canceled') return HANGUP_TWIML;

      console.log(
        `[http] a tulajdonos nem fogadta (${params.get('DialCallStatus') ?? '?'}), ` +
          `agent veszi at from=${from}`,
      );
      // Ide csak magyar szamrol erkezo hivo jut el (a tulajdonoshoz csak
      // azokat kapcsoljuk), ezert magyarul veszi at az agent.
      return agentTwiml(host, 'hu', from, null);
    }

    default:
      return HANGUP_TWIML;
  }
}

/* ------------------------------------------------------------------ */
/* "Hivjon vissza"                                                      */
/* ------------------------------------------------------------------ */

/**
 * Eldonti, valaszolhatunk-e ennek az oldalnak, es ha igen, milyen fejleccel.
 *
 * Ismeretlen origin eseten NEM kuldunk `Access-Control-Allow-Origin`-t: a
 * bongeszo igy eldobja a valaszt. Ez nem allitja meg a curl-t - azt a
 * szamonkenti es a napi korlat allitja meg -, de megakadalyozza, hogy egy
 * idegen oldal a latogatoja neveben hivast inditson.
 */
function corsHeaders(origin: string | undefined): Record<string, string> {
  const clean = (origin ?? '').replace(/\/+$/, '');
  if (clean === '' || !cfg.siteOrigins.includes(clean)) return {};
  return {
    'access-control-allow-origin': clean,
    'access-control-allow-methods': 'POST, OPTIONS',
    'access-control-allow-headers': 'content-type',
    'access-control-max-age': '86400',
    vary: 'origin',
  };
}

interface CallbackReply {
  status: number;
  body: { ok: boolean; reason?: string };
}

/**
 * A latogato visszahivast kert.
 *
 * A sorrend szandekos: eloszor a keret (olcso, helyi ellenorzes), utana a
 * Twilio-hivas (halozat, penz). Ha a hivas inditasa elszall, visszaadjuk a
 * keretet - kulonben egy Twilio-kimaradas elhasznalna a napi tiz probalkozast
 * anelkul, hogy barki telefonja megcsordult volna.
 */
async function handleCallbackRequest(raw: string, host: string): Promise<CallbackReply> {
  if (!cfg.callbackEnabled) {
    return { status: 503, body: { ok: false, reason: 'disabled' } };
  }

  let phone = '';
  let lang: Lang = 'hu';
  try {
    const data = JSON.parse(raw) as { phone?: unknown; lang?: unknown };
    phone = typeof data.phone === 'string' ? data.phone : '';
    lang = data.lang === 'en' ? 'en' : 'hu';
  } catch {
    return { status: 400, body: { ok: false, reason: 'number' } };
  }

  // Hosszkorlat a normalizalas ELOTT: egy megabajtnyi "szam" ne is jusson el
  // a regexpig. (A body merete mar korlatozott, ez a mezore vonatkozik.)
  if (phone.length > 32) return { status: 400, body: { ok: false, reason: 'number' } };

  const verdict = admitCallback(phone, cfg.maxCallbacksPerDay);
  if (!verdict.ok) {
    console.log(`[callback] elutasitva (${verdict.reason})`);
    // A 429 a keret-jellegu elutasitasoke; a hibas szam 400.
    const status = verdict.reason === 'number' || verdict.reason === 'country' ? 400 : 429;
    return { status, body: { ok: false, reason: verdict.reason } };
  }

  // Ugyanabbol a napi keretbol megy, mint a bejovo hivas: egy visszahivas
  // ugyanolyan draga, es ugyanazt az egy relay-t foglalja.
  const seat = admitCall();
  if (!seat.allowed) {
    refundCallback(verdict.to);
    console.log(`[callback] elutasitva (hivaskeret: ${seat.reason})`);
    return { status: 429, body: { ok: false, reason: 'daily' } };
  }

  try {
    const client = twilio(cfg.twilioAccountSid, cfg.twilioAuthToken);
    const call = await client.calls.create({
      to: verdict.to,
      from: cfg.callbackFrom,
      url: `https://${host}/twiml/callback?lang=${lang}`,
      method: 'POST',
      timeLimit: maxCallSeconds(),
      // Huszonot masodperc utan a legtobb mobil hangpostara kapcsol; ennel
      // tovabb csengetni csak az uzenetrogzito eselyet noveli.
      timeout: 25,
      // Uzenetrogzitovel nem beszelgetunk - de a felismeres a HATTERBEN fut
      // (asyncAmd). A szinkron valtozat a felvetel utan masodpercekig
      // hallgatozott, mielott a TwiML-t lekerte: eles hivasban (2026-11-11)
      // a felvevo kb. 6 s csend utan hallotta a koszonest. Igy azonnal
      // koszonunk, es ha kiderul, hogy gep vette fel, a /twiml/amd bont.
      machineDetection: 'Enable',
      asyncAmd: 'true',
      asyncAmdStatusCallback: `https://${host}/twiml/amd`,
      asyncAmdStatusCallbackMethod: 'POST',
    });
    console.log(`[callback] hivas inditva to=${verdict.to} lang=${lang} sid=${call.sid}`);
    return { status: 202, body: { ok: true } };
  } catch (err) {
    // Nem tortent hivas: a keret jarjon vissza.
    refundCallback(verdict.to);
    console.error('[callback] a hivas inditasa nem sikerult:', err);
    return { status: 502, body: { ok: false, reason: 'failed' } };
  }
}

/* ------------------------------------------------------------------ */
/* Twilio signature                                                     */
/* ------------------------------------------------------------------ */

function validTwilioSignature(
  signature: string | undefined,
  url: string,
  params: URLSearchParams,
): boolean {
  if (!signature) return false;

  const sorted = [...params.keys()].sort();
  let payload = url;
  for (const key of sorted) {
    payload += key + (params.get(key) ?? '');
  }

  const expected = crypto
    .createHmac('sha1', cfg.twilioAuthToken)
    .update(Buffer.from(payload, 'utf8'))
    .digest('base64');

  const a = Buffer.from(signature);
  const b = Buffer.from(expected);
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

function readBody(req: http.IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    let data = '';
    let size = 0;
    req.on('data', (chunk: Buffer) => {
      size += chunk.length;
      if (size > 64 * 1024) {
        reject(new Error('tul nagy keres'));
        req.destroy();
        return;
      }
      data += chunk.toString('utf8');
    });
    req.on('end', () => resolve(data));
    req.on('error', reject);
  });
}

/* ------------------------------------------------------------------ */
/* HTTP                                                                 */
/* ------------------------------------------------------------------ */

const server = http.createServer((req, res) => {
  const rawUrl = req.url ?? '/';
  const path = rawUrl.split('?')[0]!;
  const query = new URLSearchParams(rawUrl.includes('?') ? rawUrl.slice(rawUrl.indexOf('?') + 1) : '');

  if (path.startsWith('/test')) {
    void (async () => {
      try {
        const form =
          req.method === 'POST' ? new URLSearchParams(await readBody(req)) : undefined;

        const out = await handleTestRoute(req.method ?? 'GET', path, query, form);
        if (!out) {
          res.writeHead(404, { 'content-type': 'text/plain' });
          res.end('not found');
          return;
        }
        res.writeHead(out.status, out.headers);
        res.end(out.body);
      } catch (err) {
        console.error('[test] utvonal hiba:', err);
        res.writeHead(500, { 'content-type': 'text/plain' });
        res.end('hiba');
      }
    })();
    return;
  }

  if (req.method === 'GET' && (path === '/health' || path === '/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(
      JSON.stringify({
        ok: true,
        ...stats(),
        // A gomb csak akkor jelenik meg a lapon, ha itt igaz - igy egy
        // hianyzo Twilio-valtozo nem egy mukodni latszo, de sose csorgo
        // urlapot eredmenyez.
        callback: cfg.callbackEnabled,
        callbacks: callbackStats(),
      }),
    );
    return;
  }

  if (path === '/callback') {
    const headers = corsHeaders(req.headers.origin);

    if (req.method === 'OPTIONS') {
      res.writeHead(Object.keys(headers).length > 0 ? 204 : 403, headers);
      res.end();
      return;
    }

    if (req.method !== 'POST') {
      res.writeHead(405, { 'content-type': 'application/json', ...headers });
      res.end(JSON.stringify({ ok: false, reason: 'method' }));
      return;
    }

    void (async () => {
      try {
        const host = cfg.publicHostname || req.headers.host || '';
        if (!host) {
          res.writeHead(500, { 'content-type': 'application/json', ...headers });
          res.end(JSON.stringify({ ok: false, reason: 'failed' }));
          return;
        }
        const out = await handleCallbackRequest(await readBody(req), host);
        res.writeHead(out.status, { 'content-type': 'application/json', ...headers });
        res.end(JSON.stringify(out.body));
      } catch (err) {
        console.error('[callback] utvonal hiba:', err);
        res.writeHead(500, { 'content-type': 'application/json', ...headers });
        res.end(JSON.stringify({ ok: false, reason: 'failed' }));
      }
    })();
    return;
  }

  if (req.method === 'POST' && TWIML_PATHS.has(path)) {
    void (async () => {
      try {
        const raw = await readBody(req);
        const params = new URLSearchParams(raw);

        const host = cfg.publicHostname || req.headers.host || '';
        if (!host) {
          res.writeHead(500, { 'content-type': 'text/plain' });
          res.end('nincs hostname');
          return;
        }

        if (cfg.validateSignature) {
          // A Twilio a teljes URL-t irja ala, a query stringgel egyutt - a
          // szuresi lepesek a hivas azonositojat ott viszik tovabb.
          const ok = validTwilioSignature(
            req.headers['x-twilio-signature'] as string | undefined,
            `https://${cfg.publicHostname}${rawUrl}`,
            params,
          );
          if (!ok) {
            console.warn(`[http] ervenytelen Twilio alairas (${path}), elutasitva`);
            res.writeHead(403, { 'content-type': 'text/plain' });
            res.end('forbidden');
            return;
          }
        }

        res.writeHead(200, { 'content-type': 'text/xml' });
        res.end(twimlFor(path, params, query, host));
      } catch (err) {
        console.error(`[http] ${path} hiba:`, err);
        res.writeHead(500, { 'content-type': 'text/xml' });
        res.end(
          `<?xml version="1.0" encoding="UTF-8"?><Response><Say voice="${escapeXml(cfg.sayVoice)}" language="${escapeXml(cfg.ttsLanguage)}">${escapeXml(FAILURE_MESSAGE)}</Say><Hangup/></Response>`,
        );
      }
    })();
    return;
  }

  res.writeHead(404, { 'content-type': 'text/plain' });
  res.end('not found');
});

/* ------------------------------------------------------------------ */
/* WebSocket                                                            */
/* ------------------------------------------------------------------ */

const wss = new WebSocketServer({ noServer: true });

server.on('upgrade', (req, socket, head) => {
  const rawUrl = req.url ?? '';
  const path = rawUrl.split('?')[0];

  if (path === '/test/relay') {
    const query = new URLSearchParams(
      rawUrl.includes('?') ? rawUrl.slice(rawUrl.indexOf('?') + 1) : '',
    );
    const runId = query.get('run') ?? '';

    if (!/^[0-9a-f]{16}$/.test(runId)) {
      socket.destroy();
      return;
    }

    wss.handleUpgrade(req, socket, head, (ws) => {
      handleTestRelay(ws, runId, query.get('scenario') ?? 'alap');
    });
    return;
  }

  if (path !== '/relay') {
    socket.destroy();
    return;
  }
  wss.handleUpgrade(req, socket, head, (ws) => {
    wss.emit('connection', ws, req);
  });
});

interface Session {
  history: Turn[];
  /**
   * A hivas NYELVE, ahogy eppen all. A hivoszambol indul, es a hivo elso
   * mondata utan atallhat - ezert nem konstans, es ezert kell mindenhol
   * innen olvasni, nem a belepeskori ertekbol.
   */
  lang: Lang;
  /**
   * Hany nyelvfelismeres futott mar le. Nem logikai jelzo: egy "Hallo"-bol
   * nem lehet nyelvet allapitani, es ha az elso probalkozas utan feladnank,
   * az ilyen hivas vegig a hivoszambol tippelt nyelven maradna.
   */
  langChecks: number;
  /**
   * Igaz, ha menet kozben nyelvet valtottunk, es a valtast kivalto hivoi
   * mondat meg nincs tisztazva: azt rossz nyelvu felismero irta at, tehat
   * nem tudjuk, mi hangzott el.
   */
  needsRepeat: boolean;
  /**
   * Eldontott nyelvvaltas, ami meg nem lepett eletbe, mert eppen beszelunk.
   * Mondat kozepen valtani hangot hallhatoan rosszabb, mint megvarni a
   * pont vegét.
   */
  pendingLang: Lang | null;
  from: string;
  callSid: string;
  startedAt: number;
  /** Meg fel nem dolgozott hivoi mondatok. Sosem dobunk el egyet sem. */
  queue: string[];
  /** Igaz, amig a feldolgozo ciklus fut. */
  draining: boolean;
  /** Igaz, amig egy valasz eppen kimenoben van (stream vagy TTS). */
  speaking: boolean;
  /** Az eppen futo modellhivas leallitasa felbeszakitaskor. */
  abort: AbortController | null;
  /** Amit az aktualis fordulobol mar kikuldtunk a Twilionak. */
  streamed: string;
  timer: NodeJS.Timeout | null;
  /** Elkoszones utan a bontas idozitoje; uj hivoi mondat leallitja. */
  hangup: NodeJS.Timeout | null;
  /** Befejezetlen hivoi mondat utan: ennyit varunk a folytatasra (turn.ts). */
  hold: NodeJS.Timeout | null;
  /** Visszahivas: elhangzott-e mar a koszonesunk. */
  greeted: boolean;
  /** Visszahivas: a koszones idozitoje (CALLBACK_GREET_DELAY_MS). */
  greetTimer: NodeJS.Timeout | null;
  closed: boolean;
  /** Amit a hivas soran mar megtudtunk a hivorol. */
  facts: CallFacts;
  /** Igaz, amig egy tenykinyeres fut: nem inditunk parhuzamosan masikat. */
  extracting: boolean;
}

wss.on('connection', (ws: WebSocket, req: http.IncomingMessage) => {
  callStarted();

  // A relayTwiml a hivoszambol tippelt nyelvet teszi az URL-be. Ez csak a
  // KEZDO ertek: amint a hivo megszolal, a `maybeSwitchLang` felulirhatja.
  const relayQuery = new URLSearchParams((req.url ?? '').split('?')[1] ?? '');
  const startLang: Lang = relayQuery.get('lang') === 'en' ? 'en' : 'hu';
  // `fix=1`: a hivo gombnyomassal valasztott nyelvet. Ezt semmi nem irhatja
  // felul - egy szandekos dontest felulbiralni rosszabb, mint barmi, amit a
  // felismeres nyerhetne vele.
  const langFixed = relayQuery.get('fix') === '1';
  // Visszahivasnal a TwiML adja at a latogato szamat, mert a setup uzenet
  // `from` mezojeben ilyenkor a SAJAT szamunk all. Ha megvan, az a
  // mervado, es a setup nem irhatja felul.
  const peerRaw = normalizeNumber(relayQuery.get('peer'));
  const peer = isE164(peerRaw) ? peerRaw : '';
  // `cb=1`: visszahivas. A Twilio a visszahivas sajat koszoneset mondta ki,
  // nem a bejovo hivaset - ha a rossz mondat kerul a tortenetbe, a modell
  // azt hiszi, meg be sem mutatkozott, es ujra megteszi.
  const isCallback = relayQuery.get('cb') === '1';
  // Fuggveny, nem valtozo: a nyelv menet kozben valtozhat, es egy elmentett
  // `lines(lang)` ettol csendben a regi nyelven maradna.
  const say = (): ReturnType<typeof lines> => lines(s.lang);

  const s: Session = {
    // A welcomeGreeting-et a Twilio mondja ki, nem mi. Ha nem tesszuk be a
    // tortenetbe, a modell nem tud rola, hogy mar koszontunk - es az elso
    // valaszaban ujra bemutatkozik. Pontosan ez tortent elesben.
    // Visszahivasnal a koszonest mi mondjuk ki, kesobb (lasd greetCallback),
    // ezert ott ures tortenettel indulunk.
    history: isCallback ? [] : [{ role: 'assistant', content: lines(startLang).greeting }],
    lang: startLang,
    langChecks: 0,
    needsRepeat: false,
    pendingLang: null,
    from: peer || '<ismeretlen>',
    callSid: '<ismeretlen>',
    startedAt: Date.now(),
    queue: [],
    draining: false,
    speaking: false,
    abort: null,
    streamed: '',
    timer: null,
    hangup: null,
    hold: null,
    greeted: !isCallback,
    greetTimer: null,
    closed: false,
    facts: emptyFacts(),
    extracting: false,
  };

  const send = (text: string, last = false): void => {
    if (ws.readyState !== ws.OPEN) return;
    ws.send(JSON.stringify({ type: 'text', token: withRate(text), last }));
  };

  /**
   * Nyelvvaltas a mar folo hivason.
   *
   * Csak olyan nyelvre szabad valtani, amelyik `<Language>` gyerekkent
   * szerepel a TwiML-ben - a relayTwiml mindkettot mindig felveszi.
   */
  const switchLang = (next: Lang): void => {
    if (next === s.lang || ws.readyState !== ws.OPEN) return;

    // Beszed kozben nem valtunk: a mar folyo mondat masik hangon fejezodne
    // be. A drain alkalmazza, amint a fordulo lezarult.
    if (s.speaking) {
      s.pendingLang = next;
      return;
    }

    s.lang = next;
    ws.send(languageSwitchMessage(next));
    // Amit a hivo eddig mondott, azt a MASIK nyelv felismeroje irta at, es
    // abbol nem lehet visszafejteni, mi hangzott el ("Hello. Hi. Amit
    // Mondock."). Nem talalgatunk: megkerjuk, hogy mondja ujra.
    s.needsRepeat = true;
    console.log(`[ws] nyelvvaltas -> ${next} callSid=${s.callSid}`);
  };

  /**
   * Magyarul indult a hivas gombnyomas nelkul - tenyleg magyarul beszel?
   *
   * Aki gombot nyomott, azt nem kerdojelezzuk meg: `langFixed` eseten ez a
   * fuggveny nem csinal semmit.
   *
   * HATTERBEN fut, a valaszra NEM varunk. Az elso valtozat megvarta, hogy
   * atjojjon a valasz, masfel masodperces korlattal - es eppen ezt nem
   * birta el egy valodi kor az OpenAI-hoz: a 2026-09-20-i fusttesztben
   * `APIConnectionTimeoutError` lett belole, valtas nelkul, es a hivas
   * vegig rossz nyelven ment. A ket hibaag nem egyenrangu: egy kesobb
   * megerkezo valtas egyetlen mondatba kerul, egy elmaradt valtas az egesz
   * hivasba. Ezert inkabb varunk rea egy fordulot, es adunk neki elegendo
   * idot.
   *
   * Addig probalkozik, amig hatarozott valaszt nem kap, de legfeljebb
   * LANG_CHECK_LIMIT-szer: egy "Hallo" mindket nyelven letezik, es ha az
   * elso probalkozas utan feladnank, az ilyen hivas vegig rossz nyelven
   * menne. A felso korlat azert kell, hogy egy vegig ertelmezhetetlen hivas
   * ne fizessen minden fordulora egy plusz modellhivast.
   *
   * Barmilyen hiba eseten marad a magyar, es megy tovabb a hivas: ez a
   * lepes soha nem allithatja meg es nem lassithatja a beszelgetest.
   */
  const LANG_CHECK_LIMIT = 3;
  const LANG_CHECK_TIMEOUT_MS = 6_000;

  const maybeSwitchLang = (utterance: string): void => {
    if (langFixed || s.langChecks >= LANG_CHECK_LIMIT) return;
    s.langChecks += 1;

    void (async () => {
      const startedAt = Date.now();
      try {
        const spoken = await detectSpokenLang(utterance, {
          timeoutMs: LANG_CHECK_TIMEOUT_MS,
        });
        // A valos idozites naplozva, mert az elso valtozat pont ezen bukott
        // el: masfel masodpercre volt beallitva, es nem fert bele.
        console.log(
          `[ws] nyelvfelismeres lang=${spoken ?? 'bizonytalan'} ` +
            `ido=${Date.now() - startedAt}ms callSid=${s.callSid}`,
        );
        if (!spoken || s.closed) return;
        s.langChecks = LANG_CHECK_LIMIT; // hatarozott valasz: tobbet nem kerdezunk
        switchLang(spoken);
      } catch (err) {
        // Nem hatasa a hivasra: a kovetkezo fordulo ujra probalkozik.
        console.warn('[ws] nyelvfelismeres nem jott vissza:', err);
      }
    })();
  };

  /**
   * Bontas, miutan az elkoszones elhangzott.
   *
   * A Twilio a szoveget menet kozben olvassa fel, igy a stream vege nem a
   * felolvasas vege: kivarjuk, amig a bucsu becslesunk szerint elhangzik.
   * A socket bezarasa lezarja a ConversationRelay-t, a TwiML-ben utana nincs
   * tobb utasitas, igy a Twilio leteszi a hivast - ugyanugy, mint az
   * idokorlatnal.
   *
   * Ha a hivo kozben meg mond valamit, a bontas elmarad (lasd 'prompt').
   */
  const scheduleHangup = (spoken: string): void => {
    if (s.hangup) clearTimeout(s.hangup);
    const wait = hangupDelayMs(spoken);
    console.log(`[ws] elkoszones, bontas ${wait}ms mulva callSid=${s.callSid}`);
    s.hangup = setTimeout(() => {
      s.hangup = null;
      if (s.closed || ws.readyState !== ws.OPEN) return;
      console.log(`[ws] bontas elkoszones utan callSid=${s.callSid}`);
      ws.close(1000, 'goodbye');
    }, wait);
  };

  /**
   * Visszahivas koszonese.
   *
   * Kimeno hivasnal az a termeszetes, hogy a felvevo szol elobb ("Hallo",
   * "Kovacs Peter"). Ha ezt egy masodpercen belul megteszi, arra koszonunk;
   * ha nem, mi koszonunk bele a csendbe. Korabban a Twilio a felvetel
   * pillanataban kimondta a koszonest, es a felvevo "Hallo"-ja belevagott.
   */
  const greetCallback = (why = 'csend'): void => {
    if (s.greeted || s.closed) return;
    s.greeted = true;
    console.log(`[ws] visszahivas koszones (${why}) callSid=${s.callSid}`);
    if (s.greetTimer) {
      clearTimeout(s.greetTimer);
      s.greetTimer = null;
    }
    const text = callbackGreeting(s.lang);
    send(text, true);
    s.history.push({ role: 'assistant', content: text });
  };

  /** Egy fordulo kimondasa, tokenenkent tovabbitva. */
  const speakReply = async (): Promise<void> => {
    const ac = new AbortController();
    s.abort = ac;
    s.streamed = '';
    s.speaking = true;

    // A bontas jele (END_CALL_MARKER) nem hangozhat el: a szuro kiveszi.
    const filter = new MarkerFilter();
    // Tegezo nevmas soha nem mehet ki a vonalra (turn.ts).
    const formal = new FormalFilter();
    // Ha a "Van meg kerdese?" mar elhangzott, ujra nem mehet ki (turn.ts).
    // Kiszurt mondatok (turn.ts dropPattern): a mar elhangzott vagy korai
    // "Van meg kerdese?", es az ar, amig a hivo nem kerdezte.
    const rules = dropRules(s.history, maxCallSeconds() - (Date.now() - s.startedAt) / 1000);
    const once = new SentenceDropFilter(rules.strict, rules.relaxed);
    // Visszahivasban mi hivtuk az ugyfelet: "Köszönöm a beszélgetést" (turn.ts).
    const wording = (t: string): string => (t ? polishReply(isCallback ? callbackWording(t) : t) : t);

    // A modell valaszideje ingadozik (merve: 0,5 s es 9 s kozott, egyszer
    // 20 s felett). Nema vonal helyett: ket masodperc utan egy rovid
    // "Egy pillanat.", ket es fel masodperc utan pedig a tartalek-modell is
    // indul, parhuzamosan (lasd HEDGE_AFTER_MS).
    let gotFirst = false;
    const filler = setTimeout(() => {
      if (gotFirst || ac.signal.aborted || s.closed) return;
      send(say().hold, true);
      console.log(`[ws] lassu modell, "egy pillanat" callSid=${s.callSid}`);
    }, FILLER_AFTER_MS);

    const prompt = buildSystemPrompt(
      cfg.currentProjects,
      s.facts,
      s.from,
      s.lang,
      s.history,
      maxCallSeconds() - (Date.now() - s.startedAt) / 1000,
    );

    /**
     * Versenyfutas a fo es a tartalek modell kozott.
     *
     * A fo modell indul. Ha HEDGE_AFTER_MS alatt nem ad tokent, vagy hibaval
     * all le, a tartalek is elindul (ha nincs beallitva, ugyanaz a modell
     * masodszor: a valaszido kerelmenkent ingadozik). Az a kiserlet beszel,
     * amelyik ELOBB ad tokent; a masikat azonnal leallitjuk, es a tokenjei
     * soha nem jutnak a vonalra - a ket valasz nem keveredhet.
     *
     * Hiba: ha a beszelo kiserlet szakad meg, az a hiba (a felmondatot a
     * hivo oldal lezarja). Ha egyik sem szolalt meg, az utolso hiba.
     * Felbeszakitas (ac): minden kiserlet leall, es az a hiba jon vissza.
     */
    const race = (): Promise<string> =>
      new Promise<string>((resolve, reject) => {
        const hedgeModel = cfg.fallbackModel || undefined;
        const live: Array<{ ctl: AbortController; done: boolean; label: string }> = [];
        let winner: AbortController | null = null;
        let fallbackLaunched = false;
        let retried = false;
        // Ujrakiserlet-korok, ha az osszes modell gyorsan hibazott (503/429):
        // a szolgaltato tulterheltsege jellemzoen masodpercekig tart, a hivonak
        // jobb egy fel-masfel masodperc kesleltetes, mint a hibauzenet.
        let rounds = 0;
        let settled = false;
        let lastErr: unknown = new Error('nem indult modellkeres');
        let hedgeTimer: NodeJS.Timeout | null = null;
        let noTokenTimer: NodeJS.Timeout | null = null;
        let turnTimer: NodeJS.Timeout | null = null;

        const finish = (fn: () => void): void => {
          if (settled) return;
          settled = true;
          if (hedgeTimer) clearTimeout(hedgeTimer);
          if (noTokenTimer) clearTimeout(noTokenTimer);
          if (turnTimer) clearTimeout(turnTimer);
          fn();
        };

        const launch = (model: string | undefined, timeoutMs: number, label: string): void => {
          const ctl = new AbortController();
          const me = { ctl, done: false, label };
          live.push(me);
          const forward = (): void => ctl.abort();
          ac.signal.addEventListener('abort', forward, { once: true });
          replyStream(
            s.history,
            prompt,
            (delta) => {
              if (settled) return;
              if (!winner) {
                winner = ctl;
                gotFirst = true;
                clearTimeout(filler);
                if (hedgeTimer) clearTimeout(hedgeTimer);
                if (noTokenTimer) clearTimeout(noTokenTimer);
                for (const other of live) if (other !== me) other.ctl.abort();
                if (label !== 'fo') console.log(`[ws] a tartalek valaszolt (${label}) callSid=${s.callSid}`);
              }
              if (winner !== ctl) return;
              const out = wording(once.push(formal.push(filter.push(delta))));
              if (!out) return;
              s.streamed += out;
              send(out, false);
            },
            { signal: ctl.signal, maxTokens: 700, temperature: 0.3, timeoutMs, model },
          )
            .then((full) => {
              me.done = true;
              // A vesztes (leallitott) kiserlet eredmenye nem szamit.
              if (winner === ctl) finish(() => resolve(full));
            })
            .catch((err: unknown) => {
              me.done = true;
              if (ac.signal.aborted || winner === ctl) {
                finish(() => reject(err));
                return;
              }
              if (winner) return; // a vesztes, amit mi allitottunk le
              lastErr = err;
              console.warn(`[ws] modellhiba (${label}) callSid=${s.callSid}:`, String(err));
              // A fo modell hibaja: a tartalek azonnal indul, nem varunk
              // a HEDGE_AFTER_MS-ra. Egy eles hivasban ketszer egymas utan
              // elhangzott a "megszakadt a kapcsolat, megismetelne?", pedig
              // a vonallal semmi baj nem volt - csak a modell hibazott.
              if (!fallbackLaunched) {
                hedge('hiba');
                return;
              }
              if (live.every((a) => a.done)) {
                if (retryRound()) return;
                finish(() => reject(lastErr));
              }
            })
            .finally(() => ac.signal.removeEventListener('abort', forward));
        };

        /**
         * Tartalek inditasa.
         *  - Hiba utan: a tartalek-modell azonnal (ha a fo modell 429-cel
         *    utasit el, ugyanannak ujra szolni ertelmetlen).
         *  - Lassusag miatt: a tartalek-modell ES a fo modell masodszor is,
         *    egyszerre. Mert a lassusag kerelmenkent ingadozik: elesben merve
         *    a fo modell egy kerese 22,7 s-ig tartott, a kovetkezo ketto
         *    0,6 s alatt jott - a tartalek-modell ugyanakkor 4-5 s volt.
         */
        const hedge = (why: 'lassu' | 'hiba'): void => {
          if (settled || winner || ac.signal.aborted) return;
          if (!fallbackLaunched) {
            fallbackLaunched = true;
            console.warn(
              `[ws] tartalek indul (${why}${hedgeModel ? `, ${hedgeModel}` : ''}) callSid=${s.callSid}`,
            );
            launch(hedgeModel, HEDGE_TIMEOUT_MS, 'tartalek');
          }
          const firstStillRunning = live.length > 0 && !live[0]!.done;
          if (why === 'lassu' && hedgeModel && firstStillRunning && !retried) {
            retried = true;
            launch(undefined, HEDGE_TIMEOUT_MS, 'fo-2');
          }
        };

        /**
         * Ha minden eddigi kiserlet hibaval allt le, es meg van ido a hataridobol,
         * rovid varakozas utan ujra probaljuk: a fo modellt, es ha be van allitva,
         * a harmadik modellt (FALLBACK_MODEL_2) is. Legfeljebb ket kor.
         * Igaz, ha ujrakiserlet indul.
         */
        const retryRound = (): boolean => {
          if (settled || winner || ac.signal.aborted) return false;
          if (rounds >= 2) return false;
          rounds += 1;
          const round = rounds;
          console.warn(`[ws] minden modell hibazott, ujra probalom (${round}. kor) callSid=${s.callSid}`);
          setTimeout(() => {
            if (settled || winner || ac.signal.aborted) return;
            launch(undefined, HEDGE_TIMEOUT_MS, `ujra${round}-fo`);
            if (cfg.fallbackModel2) launch(cfg.fallbackModel2, HEDGE_TIMEOUT_MS, `ujra${round}-3`);
          }, 500 * round);
          return true;
        };

        hedgeTimer = setTimeout(() => hedge('lassu'), HEDGE_AFTER_MS);
        // Sajat hataridok, a szolgaltatotol fuggetlenul (lasd PRIMARY_TIMEOUT_MS).
        noTokenTimer = setTimeout(() => {
          if (winner || settled) return;
          console.warn(`[ws] ${NO_TOKEN_DEADLINE_MS} ms alatt egyik modell sem szolalt meg callSid=${s.callSid}`);
          finish(() => reject(new Error('egyik modell sem kezdett el valaszolni')));
          for (const a of live) a.ctl.abort();
        }, NO_TOKEN_DEADLINE_MS);
        turnTimer = setTimeout(() => {
          if (settled) return;
          console.warn(`[ws] a valasz ${TURN_DEADLINE_MS} ms alatt sem ert veget callSid=${s.callSid}`);
          finish(() => reject(new Error('a valasz nem ert veget a hataridoig')));
          for (const a of live) a.ctl.abort();
        }, TURN_DEADLINE_MS);
        launch(undefined, PRIMARY_TIMEOUT_MS, 'fo');
      });

    try {
      const full = await race();
      const rest = wording(once.push(formal.push(filter.flush()) + formal.flush()) + once.flush());
      if (rest) {
        s.streamed += rest;
        send(rest, false);
      }
      // Bontas elott mindig elhangzik az elkoszones. Ha a bucsumondat
      // kiesett a szuron (pl. egy mondatban volt egy meg nem engedett
      // SMS-ajanlattal), a rogzitett sor potolja - kulonben a hivo egy
      // "Köszönöm a tájékoztatást." utan a vonal bontasat hallana.
      // Kerdes utan nincs bontas. A promptszabaly ("soha ne tedd ki a jelet,
      // ha te tettél fel neki kérdést") a szimulatorban nem tartott: a modell
      // "Van még kérdése...?" utan tette ki a jelet - a hivo a kerdes utan a
      // vonal bontasat hallotta volna.
      const endsWithQuestion = /\?\s*$/u.test(s.streamed.trim());
      const hangUp = filter.found && !endsWithQuestion;
      if (filter.found && !hangUp) {
        console.log(`[ws] bontas elmarad: kerdessel zarult a valasz callSid=${s.callSid}`);
      }
      let tail = '';
      if (hangUp && !GOODBYE_SAID_RE.test(s.streamed)) {
        tail = THANKS_SAID_RE.test(s.streamed) ? (s.lang === 'en' ? 'Goodbye!' : 'Viszonthallásra!') : say().goodbye;
        const sep = s.streamed.trim() ? ' ' : '';
        s.streamed += sep + tail;
        send(sep + tail, false);
        console.log(`[ws] elkoszones potolva callSid=${s.callSid}`);
      }
      send('', true);
      const kept = wording(dropSentences(formalize(stripMarker(full)), rules.strict, rules.relaxed));
      const spoken = tail ? `${kept} ${tail}`.trim() : kept;
      s.history.push({ role: 'assistant', content: spoken });
      if (hangUp) scheduleHangup(spoken);
    } catch (err) {
      if (ac.signal.aborted) {
        // Felbeszakitottak. Amit tenylegesen kimondtunk, az kerul a
        // tortenetbe - kulonben a modell azt hinne, hogy elmondta a
        // teljes mondatot, es arra epitene a kovetkezo valaszat.
        const said = s.streamed.trim();
        if (said) s.history.push({ role: 'assistant', content: said });
        console.log(`[ws] felbeszakitva callSid=${s.callSid}`);
        return;
      }

      console.error('[ws] modellhiba:', err);
      if (s.streamed.trim()) {
        // Mar beszeltunk: a felmondatot lezarjuk, nem kezdunk uj szoveget.
        send('', true);
        s.history.push({ role: 'assistant', content: s.streamed.trim() });
      } else {
        send(say().failure, true);
        s.history.push({ role: 'assistant', content: say().failure });
      }
    } finally {
      clearTimeout(filler);
      s.speaking = false;
      s.abort = null;
    }
  };

  /**
   * A mar elhangzott adatok frissitese, HATTERBEN.
   *
   * Szandekosan nem varjuk meg: a valasz mar kiment a vonalra, mire ez
   * elindul. Igy nulla varakozast ad a hivasnak. Cserebe a frissites egy
   * fordulot kesik - ami eleg, mert a kovetkezo kerdes elott keszen van.
   *
   * Ha elszall, a korabbi tenyek megmaradnak. A hivas soha nem all meg
   * emiatt.
   */
  const refreshFacts = (): void => {
    if (s.extracting || s.closed) return;
    s.extracting = true;

    void (async () => {
      try {
        const found = await extractFacts(s.history, FACTS_PROMPT, {
          maxTokens: 300,
          timeoutMs: 10_000,
        });
        if (found) s.facts = mergeFacts(s.facts, found);
      } catch (err) {
        console.error('[ws] tenyfrissites hiba:', err);
      } finally {
        s.extracting = false;
      }
    })();
  };

  /**
   * A varakozo mondatok feldolgozasa.
   *
   * Ha a hivo beszel, mikozben a modell dolgozik, a mondata a sorba kerul,
   * es a kovetkezo fordulonal ossze van vonva. A korabbi verzio ilyenkor
   * NEMAN ELDOBTA a mondatot - a hivo ugy erezte, nem figyelnek ra.
   */
  const drain = async (): Promise<void> => {
    if (s.draining) return;
    s.draining = true;
    try {
      while (s.queue.length > 0 && !s.closed) {
        const text = s.queue.splice(0, s.queue.length).join(' ').trim();
        if (!text) continue;
        // Elinditjuk, de nem varunk ra: a valasz azonnal indul, a nyelvvaltas
        // pedig akkor lep eletbe, amikor megjon - jellemzoen a kovetkezo
        // fordulora. Lasd a fuggveny magyarazatat.
        maybeSwitchLang(text);
        s.history.push({ role: 'user', content: text });
        await speakReply();

        // A beszed alatt eldontott valtas most lephet eletbe.
        if (s.pendingLang) {
          const next = s.pendingLang;
          s.pendingLang = null;
          switchLang(next);
        }

        if (s.needsRepeat && !s.closed) {
          s.needsRepeat = false;
          // A felreirt kerdes es a ra adott, mar rossz nyelvu valasz kikerul
          // a tortenetbol: egyik sem tortent meg ugy, ahogy ott all, es a
          // modell kesobb erre epitene.
          s.history.splice(-2, 2);
          const askAgain = say().switched;
          send(askAgain, true);
          s.history.push({ role: 'assistant', content: askAgain });
          continue;
        }

        refreshFacts();
      }
    } finally {
      s.draining = false;
    }
  };

  // Hivashossz-korlat. A timer a socket megnyitasakor indul, nem a setup
  // uzenetnel: a Twilio innentol szamlaz.
  s.timer = setTimeout(() => {
    if (s.closed) return;
    console.log(`[ws] idokorlat lejart callSid=${s.callSid}`);
    // Ha eppen beszelunk, elobb elvagjuk - kulonben ket szoveg keveredne.
    s.abort?.abort();
    s.queue.length = 0;
    send(say().timeLimit, true);
    setTimeout(() => {
      if (ws.readyState === ws.OPEN) ws.close(1000, 'time limit');
    }, 6_000);
  }, maxCallSeconds() * 1_000);

  ws.on('message', (data) => {
    void (async () => {
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(data.toString()) as Record<string, unknown>;
      } catch {
        console.warn('[ws] ertelmezhetetlen uzenet');
        return;
      }

      const type = msg['type'];

      if (type === 'setup') {
        // Visszahivasnal a `from` MI vagyunk: ilyenkor a TwiML-bol kapott
        // szam az ugyfele, es azt nem irjuk felul.
        if (!peer && typeof msg['from'] === 'string') s.from = msg['from'];
        s.callSid = typeof msg['callSid'] === 'string' ? msg['callSid'] : s.callSid;
        console.log(
          `[ws] setup from=${s.from} callSid=${s.callSid} ` +
            `nyelv=${s.lang}${langFixed ? ' (valasztott)' : ' (alapertelmezett)'}`,
        );
        if (!s.greeted && !s.greetTimer) {
          s.greetTimer = setTimeout(() => {
            s.greetTimer = null;
            greetCallback();
          }, CALLBACK_GREET_DELAY_MS);
        }
        return;
      }

      // Visszahivas, a koszones elott: a Twilio jelzi, hogy a felvevo
      // beszelni kezdett (speaker-events, clientSpeaking). Ilyenkor nem
      // koszonunk bele az egy masodperces idozitovel - megvarjuk a mondata
      // veget (a vegleges prompt jon), legfeljebb harom masodpercig.
      if (!s.greeted && s.greetTimer && isClientSpeakingStart(msg)) {
        clearTimeout(s.greetTimer);
        s.greetTimer = setTimeout(() => {
          s.greetTimer = null;
          greetCallback();
        }, 3000);
        return;
      }

      // Felbeszakitas: a hivo belevagott a mondatunkba. A Twilio megmondja,
      // meddig jutottunk a felolvasasban.
      if (type === 'interrupt') {
        const said =
          typeof msg['utteranceUntilInterrupt'] === 'string'
            ? msg['utteranceUntilInterrupt'].trim()
            : '';

        if (s.speaking) {
          if (said) s.streamed = said;
          s.abort?.abort();
          return;
        }

        // A stream mar lezarult, de a TTS meg jatszott. A tortenet utolso
        // sajat mondatat visszavagjuk arra, ami tenylegesen elhangzott.
        //
        // Ez az ag korabban NEM naplozott semmit, es pontosan emiatt volt
        // nehez megtalalni, miert erkeztek felbevagott mondatok a masik
        // oldalra ("Wie viele Personen sind bei Ihnen mit E"). Egy csonkolt
        // valasz nem tunhet el nyomtalanul.
        const last = s.history[s.history.length - 1];
        if (last && last.role === 'assistant' && said && said !== last.content) {
          console.log(
            `[ws] felbeszakitva felolvasas kozben callSid=${s.callSid} ` +
              `${said.length}/${last.content.length} karakter hangzott el`,
          );
          last.content = said;
        }
        return;
      }

      if (type === 'error') {
        console.error('[ws] ConversationRelay hiba:', msg['description'] ?? msg);
        return;
      }

      if (type !== 'prompt') return;

      // A ConversationRelay reszleges leiratokat is kuldhet; csak a
      // veglegesre valaszolunk, kulonben felmondatokra reagalnank.
      //
      // Visszahivasnal (csak ott kerjuk a reszleges leiratot) a koszones
      // elott a reszleges leirat azt jelenti: a felvevo eppen beszel
      // ("Hallo, Kovacs Peter vagyok..."). Ilyenkor nem vagunk bele az egy
      // masodperces idozitovel, hanem megvarjuk a mondata veget. Ha a vegleges
      // leirat valamiert nem jonne meg, harom masodperc mulva koszonunk.
      if (msg['last'] === false) {
        if (!s.greeted && s.greetTimer) {
          clearTimeout(s.greetTimer);
          s.greetTimer = setTimeout(() => {
            s.greetTimer = null;
            greetCallback();
          }, 3000);
        }
        return;
      }

      const text = typeof msg['voicePrompt'] === 'string' ? msg['voicePrompt'].trim() : '';
      if (!text) return;

      if (s.hold) {
        clearTimeout(s.hold);
        s.hold = null;
      }

      // Visszahivas: a felvevo szolalt meg elobb ("Hallo, Kovacs Peter").
      // Ez a mondat a tortenetbe kerul (igy a nevet is ismerjuk), es erre
      // koszonunk - kulon valaszt nem adunk ra.
      if (!s.greeted) {
        s.history.push({ role: 'user', content: text });
        greetCallback('a felvevo szolt');
        return;
      }

      // Elkoszontunk, de a hivo meg mond valamit: nem bontunk ra. Ha csak
      // visszakoszont, a modell ujra elkoszon, es akkor bontunk.
      if (s.hangup) {
        clearTimeout(s.hangup);
        s.hangup = null;
        console.log(`[ws] bontas elhalasztva, a hivo meg beszel callSid=${s.callSid}`);
      }

      s.queue.push(text);

      // Felbehagyott mondat ("Megjon a termek. Teszem azt,"): rovid ideig
      // varunk a folytatasra, es azzal egyutt valaszolunk. Lasd turn.ts.
      if (!s.draining && looksUnfinished(s.queue.join(' '))) {
        console.log(`[ws] befejezetlen mondat, varunk ${HOLD_MS}ms callSid=${s.callSid}`);
        s.hold = setTimeout(() => {
          s.hold = null;
          void drain();
        }, HOLD_MS);
        return;
      }
      await drain();
    })();
  });

  ws.on('close', () => {
    if (s.closed) return;
    s.closed = true;

    s.abort?.abort();
    if (s.greetTimer) {
      clearTimeout(s.greetTimer);
      s.greetTimer = null;
    }
    if (s.hold) {
      clearTimeout(s.hold);
      s.hold = null;
    }
    if (s.timer) {
      clearTimeout(s.timer);
      s.timer = null;
    }
    if (s.hangup) {
      clearTimeout(s.hangup);
      s.hangup = null;
    }
    callEnded();

    const durationSec = Math.round((Date.now() - s.startedAt) / 1000);
    console.log(`[ws] hivas vege callSid=${s.callSid} ${durationSec}s`);

    // Az osszefoglalo a hivas utan fut. A bevezeto koszonest kihagyjuk
    // belole: nem informacio, csak zajt vinne az osszefoglaloba.
    const transcript = s.history.slice(1);

    void (async () => {
      try {
        const summary = await summarize(transcript);
        await sendSummary(summary, transcript, {
          from: s.from,
          durationSec,
          callSid: s.callSid,
        });
      } catch (err) {
        console.error('[ws] osszefoglalo kuldes hiba:', err);
      }
      try {
        await sendContactSms(s.from, s.lang);
      } catch (err) {
        console.error('[ws] SMS kuldes hiba:', err);
      }
    })();
  });

  ws.on('error', (err) => {
    console.error('[ws] socket hiba:', err);
  });
});

/* ------------------------------------------------------------------ */

/**
 * Fustteszt inditas utan: egy valodi teszthivas, automatikusan.
 *
 * A beepitett hivastesztelot eddig csak kezzel, a weboldalrol lehetett
 * elinditani - vagyis egy nyelvi vagy hangbeallitasi regresszio csak akkor
 * derult ki, ha valaki eszebe jutott ranezni. Pont ez tortent ketszer
 * egymas utan a felismeres nyelvevel.
 *
 * ALAPBOL KI VAN KAPCSOLVA. Csak akkor fut, ha a SMOKE_TEST_SCENARIO
 * valtozo egy forgatokonyv kulcsat tartalmazza (pl. `alap`), es akkor is
 * deploy-onkent pontosan egyszer: egy indulas, egy hivas. Valodi hivas,
 * valodi koltseggel, ezert nem alapertelmezes - es a napi hivaskeret
 * (MAX_CALLS_PER_DAY) ugyanugy vonatkozik ra.
 *
 * A hivas eredmenye a szokasos helyre kerul: `[test] ...` sorok, a vegen a
 * teljes `[atirat]`. Nem dobunk hibat semmilyen agon: egy sikertelen
 * fustteszt nem akadalyozhatja meg, hogy a szolgaltatas elinduljon.
 */
function scheduleSmokeTest(): void {
  const scenario = process.env['SMOKE_TEST_SCENARIO']?.trim() ?? '';
  if (!scenario) return;

  // Rovid varakozas: a hivas azonnal visszahiv a sajat /test/twiml
  // vegpontunkra, aminek addigra fogadokepesnek kell lennie.
  setTimeout(() => {
    void (async () => {
      try {
        // A szolgaltatas talen alszik, es minden ebredes ujrainditas: a
        // "deploy-onkent egyszer" igeretet a koteten tartott jelzo tartja be,
        // kulonben minden ebresztes egy valodi, fizetos teszthivas lenne.
        const deploy = process.env['RAILWAY_DEPLOYMENT_ID']?.trim() || 'local';
        const dir = process.env['TEST_RUNS_DIR']?.trim() || '/data/test-runs';
        const mark = path.join(dir, `smoke-${deploy.replace(/[^A-Za-z0-9_-]/g, '')}.done`);
        try {
          await fs.writeFile(mark, new Date().toISOString(), { flag: 'wx' });
        } catch (e) {
          if ((e as NodeJS.ErrnoException).code === 'EEXIST') {
            console.log('[smoke] ennel a deploynal mar lefutott, kihagyom');
            return;
          }
          await fs.mkdir(dir, { recursive: true });
          await fs.writeFile(mark, new Date().toISOString(), { flag: 'wx' });
        }
        console.log(`[smoke] fustteszt indul forgatokonyv=${scenario}`);
        const res = await startTestCall(scenario);
        if (!res.ok) console.error(`[smoke] nem indult el: ${res.error}`);
      } catch (err) {
        console.error('[smoke] kivetel:', err);
      }
    })();
  }, 5_000).unref();
}

server.listen(cfg.port, '0.0.0.0', () => {
  console.log(`[start] AXIMBRA voice agent fut a ${cfg.port} porton`);
  console.log(
    `[start] napi keret=${cfg.maxCallsPerDay} hivashossz=${cfg.maxCallSeconds}s ` +
      `modell=${cfg.model} hatter=${cfg.auxModel || '-'} tartalek=${cfg.fallbackModel || '-'} ` +
      `gondolkodas=${process.env['VOICE_REASONING_EFFORT']?.trim() || '-'} ` +
      `beszedvege=${process.env['SPEECH_TIMEOUT'] ?? '1500'}ms ` +
      `felbeszakitas=${process.env['INTERRUPT_SENSITIVITY'] ?? 'low'} ` +
      `alairas-ellenorzes=${cfg.validateSignature} atkapcsolas=${cfg.ownerPhone !== ''}`,
  );
  scheduleSmokeTest();
});

process.on('SIGTERM', () => {
  console.log('[stop] SIGTERM, leallas');
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 10_000);
});
