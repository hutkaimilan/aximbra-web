"""Google Gemini (ingyenes kulccsal is) a Claude-kliens felületén.

A `GeminiClient` ugyanúgy hívható, mint az Anthropic kliens (`client.messages.create(...)`), és ugyanolyan
alakú választ ad (content-blokkok, stop_reason, usage), ezért az `llm.py` és minden modul (döntés, hírértékelés,
webes keresés, chat) változtatás nélkül működik rajta.

Leképezés:
- rendszerprompt → systemInstruction; JSON-séma → responseSchema (Gemini OpenAPI-részhalmazára alakítva)
- kliensoldali eszközök → functionDeclarations; a szerveroldali web_search → google_search (Google-keresés)
- eszközhívás-oda-vissza: tool_use ↔ functionCall, tool_result ↔ functionResponse (a thoughtSignature is visszamegy)
- hibák → anthropic-hibaosztályok, hogy az llm.py hibakezelése (szünet, tartalék) ugyanúgy működjön
- 429 (elfogyott a keret) esetén a következő modellre vált: az ingyenes keret modellenként külön számít

Korlátok: Gemini nem engedi egyszerre a függvényhívást és a google_search eszközt, ezért a chatben (ami függvényeket
használ) a webes keresés kimarad; a hírek és a háttérkeresés (search.py) ettől függetlenül megvan.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx

log = logging.getLogger("gemini")

BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODELS = ["gemini-flash-latest", "gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite"]
_ids = itertools.count(1)
_TYPE = {"string": "STRING", "number": "NUMBER", "integer": "INTEGER", "boolean": "BOOLEAN", "array": "ARRAY", "object": "OBJECT"}


def gschema(sch: Any) -> Any:
    """JSON-séma → Gemini Schema: nagybetűs típusok, nullable az anyOf[x, null] helyett, additionalProperties nélkül."""
    if not isinstance(sch, dict):
        return sch
    if "anyOf" in sch:
        opts = sch["anyOf"]
        non_null = [o for o in opts if not (isinstance(o, dict) and o.get("type") == "null")]
        out = gschema(non_null[0]) if non_null else {"type": "STRING"}
        if len(non_null) != len(opts):
            out = {**out, "nullable": True}
        return out
    out: dict = {}
    for k, v in sch.items():
        if k in ("additionalProperties", "strict", "$schema", "default", "title"):
            continue
        if k == "type" and isinstance(v, str):
            out["type"] = _TYPE.get(v, v.upper())
        elif k == "properties" and isinstance(v, dict):
            out["properties"] = {pk: gschema(pv) for pk, pv in v.items()}
        elif k == "items":
            out["items"] = gschema(v)
        elif k == "required" and isinstance(v, list):
            continue  # lent, a ténylegesen létező tulajdonságokra szűrve
        else:
            out[k] = v
    if "required" in sch and isinstance(sch.get("required"), list) and "properties" in out:
        req = [r for r in sch["required"] if r in out["properties"]]
        if req:
            out["required"] = req
    return out


def _get(o: Any, k: str, default=None):
    return o.get(k, default) if isinstance(o, dict) else getattr(o, k, default)


def to_contents(messages: list) -> list[dict]:
    names: dict[str, str] = {}
    contents: list[dict] = []
    for m in messages:
        role = "model" if m["role"] == "assistant" else "user"
        c = m["content"]
        parts: list[dict] = []
        if isinstance(c, str):
            parts.append({"text": c})
        else:
            for b in c:
                t = _get(b, "type")
                if t == "text":
                    if _get(b, "text"):
                        parts.append({"text": _get(b, "text")})
                elif t == "tool_use":
                    names[_get(b, "id")] = _get(b, "name")
                    part = {"functionCall": {"name": _get(b, "name"), "args": _get(b, "input") or {}}}
                    sig = _get(b, "_sig")
                    if sig:
                        part["thoughtSignature"] = sig
                    parts.append(part)
                elif t == "tool_result":
                    body = _get(b, "content")
                    if isinstance(body, list):
                        body = "\n".join(str(_get(x, "text", "")) for x in body)
                    key = "error" if _get(b, "is_error") else "result"
                    parts.append({"functionResponse": {"name": names.get(_get(b, "tool_use_id"), "tool"),
                                                       "response": {key: body if body is not None else ""}}})
                # a többi blokk (thinking, szerveroldali eszköz) Geminin nem értelmezhető: kihagyjuk
        if parts:
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": role, "parts": parts})
    return contents


def _error(status: int, body_text: str, request: httpx.Request, headers=None):
    # Csak a retry-after fejlécet visszük át: a content-encoding/-length az eredeti (tömörített) válaszra vonatkozik,
    # a már kicsomagolt szövegre téve DecodingError-t okozna.
    keep = {k: v for k, v in (headers or {}).items() if k.lower() == "retry-after"}
    resp = httpx.Response(status, request=request, headers=keep, text=body_text)
    try:
        msg = json.loads(body_text)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        msg = body_text[:200]
    low = msg.lower()
    if status == 429:
        return anthropic.RateLimitError(msg, response=resp, body=None)
    if status == 401 or (status == 400 and ("api key" in low or "api_key" in low)):
        return anthropic.AuthenticationError(msg, response=resp, body=None)
    if status == 403:
        return anthropic.PermissionDeniedError(msg, response=resp, body=None)
    if status == 404:
        return anthropic.NotFoundError(msg, response=resp, body=None)
    if status == 400:
        return anthropic.BadRequestError(msg, response=resp, body=None)
    return anthropic.InternalServerError(msg, response=resp, body=None)


def _retry_seconds(body_text: str) -> int:
    """A Gemini a 429-ben megmondja a várakozást (RetryInfo, pl. "37s"); napi keretnél hosszú szünet kell."""
    low = body_text.lower()
    if "perday" in low.replace(" ", "").replace("_", "") or "per day" in low:
        return 3600
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', body_text)
    return max(5, min(3600, int(float(m.group(1))) + 1)) if m else 60


_EXCLUDE = ("tts", "image", "live", "audio", "embedding", "robotics", "computer", "native", "learnlm", "-exp", "thinking-exp")


def pick_models(items: list[dict]) -> list[str]:
    """A models.list válaszból a használható szöveges flash-modellek, jó sorrendben:
    stabil előbb, mint előzetes (preview); a nem-lite előbb; a legújabb verzió előbb; a "-latest" alias a végén."""
    names = []
    for m in items:
        name = str(m.get("name", "")).removeprefix("models/")
        if "generateContent" not in (m.get("supportedGenerationMethods") or []):
            continue
        if not name.startswith("gemini-") or "flash" not in name or any(x in name for x in _EXCLUDE):
            continue
        names.append(name)

    def key(n: str):
        ver = [int(x) for x in re.findall(r"\d+", n.split("flash")[0])] or [0]
        return ("preview" in n, "lite" in n, n.endswith("-latest"), [-v for v in ver], n)
    return sorted(dict.fromkeys(names), key=key)


class _Block(SimpleNamespace):
    pass


class GeminiMessages:
    ATTEMPT_TIMEOUT = httpx.Timeout(45.0, connect=10.0)  # egy lassú/túlterhelt modell ne tartsa fel a láncot
    TOTAL_BUDGET_S = 100.0

    def __init__(self, api_key: str, models: list[str] | None, client: httpx.AsyncClient | None = None, min_interval: float = 0.0):
        self.api_key = api_key
        self.models = models or []          # kézzel megadott lánc (GEMINI_MODELS); üres = automatikus felderítés
        self._auto: list[str] = []
        self._auto_ts = 0.0
        self._bad_until: dict[str, float] = {}  # modell → mikorig nem próbáljuk (kifogyott keret, túlterhelés)
        self.http = client or httpx.AsyncClient(timeout=self.ATTEMPT_TIMEOUT)
        self.last_model: str | None = None
        self.min_interval = min_interval  # az ingyenes sáv percenkénti korlátja miatt a hívások közt minimális szünet
        self._gate = asyncio.Lock()
        self._last_call = 0.0

    async def model_chain(self) -> list[str]:
        """Kézi lista, különben a kulcshoz tartozó, a Google által ténylegesen kínált modellek (12 óráig gyorsítótárazva)."""
        if self.models:
            return self.models
        if self._auto and time.monotonic() - self._auto_ts < 12 * 3600:
            return self._auto
        try:
            r = await self.http.get(f"{BASE}/models", params={"pageSize": 1000}, headers={"x-goog-api-key": self.api_key}, timeout=20)
            if r.status_code == 200:
                chosen = pick_models(r.json().get("models") or [])[:6]
                if chosen:
                    self._auto, self._auto_ts = chosen, time.monotonic()
                    log.info("Gemini modellek felderítve: %s", ", ".join(chosen))
                    return chosen
            else:
                log.warning("Gemini modellista: HTTP %s %s", r.status_code, r.text[:160].replace("\n", " "))
        except (httpx.HTTPError, ValueError) as e:
            log.warning("Gemini modellista nem érhető el: %s", type(e).__name__)
        return self._auto or DEFAULT_MODELS

    async def _throttle(self) -> None:
        if self.min_interval <= 0:
            return
        async with self._gate:
            wait = self._last_call + self.min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.monotonic()

    async def create(self, *, max_tokens: int = 4096, messages: list, system: Any = None, tools: list | None = None,
                     output_config: dict | None = None, model: str | None = None, **_ignored) -> Any:
        body: dict[str, Any] = {"contents": to_contents(messages),
                                "generationConfig": {"maxOutputTokens": min(max(max_tokens, 1024), 65536)}}
        if system:
            text = system if isinstance(system, str) else "\n".join(_get(b, "text", "") for b in system)
            body["systemInstruction"] = {"parts": [{"text": text}]}
        fmt = ((output_config or {}).get("format") or {})
        if fmt.get("type") == "json_schema":
            body["generationConfig"]["responseMimeType"] = "application/json"
            body["generationConfig"]["responseSchema"] = gschema(fmt["schema"])
        decls, wants_search = [], False
        for t in tools or []:
            if str(t.get("type", "")).startswith("web_search"):
                wants_search = True
            elif t.get("name"):
                d = {"name": t["name"], "description": t.get("description", "")[:1000]}
                schema = gschema(t.get("input_schema") or {})
                if schema.get("properties"):  # a paraméter nélküli függvénynek nem adható üres OBJECT
                    d["parameters"] = schema
                decls.append(d)
        if decls:
            body["tools"] = [{"functionDeclarations": decls}]  # függvényhívás mellett a google_search nem engedélyezett
        elif wants_search:
            body["tools"] = [{"google_search": {}}]
            body["generationConfig"].pop("responseMimeType", None)  # keresés mellett nincs kötött kimenet
            body["generationConfig"].pop("responseSchema", None)

        last: Exception | None = None
        delays: list[int] = []
        waits: list[int] = []
        started = time.monotonic()
        for mdl in await self.model_chain():
            if time.monotonic() - started > self.TOTAL_BUDGET_S and last is not None:
                break  # a chat/döntés ne várjon percekig a modellláncon
            rest = self._bad_until.get(mdl, 0) - time.monotonic()
            if rest > 0:
                waits.append(int(rest) + 1)  # ezt a modellt nemrég elutasította a Google: kímélet, nem kérdezzük újra
                continue
            url = f"{BASE}/models/{mdl}:generateContent"
            req = httpx.Request("POST", url)
            await self._throttle()
            try:
                r = await self.http.post(url, json=body, headers={"x-goog-api-key": self.api_key}, timeout=self.ATTEMPT_TIMEOUT)
            except httpx.TimeoutException as e:
                log.warning("Gemini %s: időtúllépés (%s), következő modell", mdl, type(e).__name__)
                self._bad_until[mdl] = time.monotonic() + 120
                last = anthropic.APITimeoutError(request=req)
                continue
            except httpx.HTTPError as e:
                log.warning("Gemini %s: hálózati hiba (%s: %s)", mdl, type(e).__name__, str(e)[:120])
                raise anthropic.APIConnectionError(message=f"{type(e).__name__}: {e}"[:200], request=req) from e
            if r.status_code == 200:
                self.last_model = mdl
                return self._parse(r.json(), mdl)
            if r.status_code in (429, 404, 503):
                # elfogyott a keret / nincs ilyen modell / túlterhelt: a következő modellel próbáljuk
                last = _error(r.status_code, r.text, req, r.headers)
                if r.status_code == 429:
                    delays.append(_retry_seconds(r.text))
                    self._bad_until[mdl] = time.monotonic() + delays[-1]
                else:
                    self._bad_until[mdl] = time.monotonic() + (86400 if r.status_code == 404 else 30)
                log.warning("Gemini %s: HTTP %s (%s), következő modell", mdl, r.status_code,
                            r.text[:600].replace("\n", " "))
                continue
            raise _error(r.status_code, r.text, req, r.headers)
        if delays or (waits and last is None):
            retry = min(delays + waits)
            resp = httpx.Response(429, request=httpx.Request("POST", BASE), headers={"retry-after": str(max(5, retry))})
            raise anthropic.RateLimitError("minden elérhető Gemini-modell most kifogyott vagy túlterhelt", response=resp, body=None)
        if last is None:
            raise anthropic.APIConnectionError(message="nincs elérhető Gemini-modell", request=httpx.Request("POST", BASE))
        raise last

    @staticmethod
    def _parse(data: dict, model: str) -> Any:
        fb = data.get("promptFeedback") or {}
        cands = data.get("candidates") or []
        usage_m = data.get("usageMetadata") or {}
        cached = int(usage_m.get("cachedContentTokenCount") or 0)
        prompt = int(usage_m.get("promptTokenCount") or 0)
        out_tok = int(usage_m.get("candidatesTokenCount") or 0) + int(usage_m.get("thoughtsTokenCount") or 0)
        content: list[Any] = []
        stop = "end_turn"
        details = None
        if not cands:
            reason = fb.get("blockReason")
            stop, details = "refusal", SimpleNamespace(category=reason or "empty", explanation="a Gemini nem adott választ")
        else:
            cand = cands[0]
            for part in (cand.get("content") or {}).get("parts") or []:
                if part.get("thought"):
                    continue
                if "text" in part:
                    content.append(_Block(type="text", text=part["text"]))
                elif "functionCall" in part:
                    fc = part["functionCall"]
                    content.append(_Block(type="tool_use", id=f"gem_{next(_ids)}", name=fc.get("name", ""),
                                          input=fc.get("args") or {}, _sig=part.get("thoughtSignature")))
            fr = cand.get("finishReason", "STOP")
            if any(b.type == "tool_use" for b in content):
                stop = "tool_use"
            elif fr == "MAX_TOKENS":
                stop = "max_tokens"
            elif fr in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"):
                stop, details = "refusal", SimpleNamespace(category=fr, explanation="a Gemini biztonsági szűrője megállította")
            gm = cand.get("groundingMetadata") or {}
            chunks = [c.get("web") or {} for c in gm.get("groundingChunks") or []]
            if chunks:
                content.append(_Block(type="web_search_tool_result", content=[
                    SimpleNamespace(type="web_search_result", url=c.get("uri"), title=c.get("title", ""), page_age=None)
                    for c in chunks if c.get("uri")]))
        queries = len((((cands[0] if cands else {}).get("groundingMetadata")) or {}).get("webSearchQueries") or [])
        usage = SimpleNamespace(input_tokens=max(0, prompt - cached), output_tokens=out_tok, cache_read_input_tokens=cached,
                                cache_creation_input_tokens=0, server_tool_use=SimpleNamespace(web_search_requests=queries))
        return SimpleNamespace(content=content, stop_reason=stop, stop_details=details, model=model, usage=usage)


class GeminiClient:
    """Az AsyncAnthropic helyettesítője: `.messages` és `.beta.messages` ugyanaz a Gemini-hívás."""
    provider = "gemini"

    def __init__(self, api_key: str, models: list[str] | None = None, client: httpx.AsyncClient | None = None,
                 min_interval: float = 0.0):
        self.messages = GeminiMessages(api_key, models, client, min_interval)
        self.beta = SimpleNamespace(messages=self.messages)

    async def close(self) -> None:
        await self.messages.http.aclose()
