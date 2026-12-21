"""OpenAI-kompatibilis chat-API (alapból a kulcs nélküli, ingyenes Pollinations) a Claude-kliens felületén.

Miért: az ingyenes Gemini-keret modellenként napi ~20 kérés, ami a kereskedési döntésekre is alig elég. A chat ezért
egy külön, kulcs nélkül is működő AI-n fut (eszközhívással), a Gemini-keret pedig a döntéseké marad.

Ugyanúgy hívható, mint az Anthropic kliens (`client.messages.create(...)`), és ugyanolyan alakú választ ad,
ezért az `llm.py` hibakezelése (szünet, tartalék) és a chat eszköz-ciklusa változtatás nélkül működik rajta.

Leképezés: rendszerprompt → system üzenet; tool_use ↔ tool_calls; tool_result → "tool" szerepű üzenet;
JSON-séma → response_format json_object + a séma a rendszerpromptban. A szerveroldali web_search kimarad.
A hibák anthropic-hibaosztályokká alakulnak (429 → RateLimitError a várakozással stb.).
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

from gemini import _Block, _error, _get

log = logging.getLogger("openai_compat")

DEFAULT_URL = "https://text.pollinations.ai/openai"
DEFAULT_MODEL = "openai-fast"
_ids = itertools.count(1)
# a kulcs nélküli sávban a szolgáltató néha reklámot fűz a válasz végére: azt levágjuk
_AD_RE = re.compile(r"\n*(?:-{3,}\s*\n+)?\s*🌸.*\Z", re.S)


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(_get(b, "text", "")) for b in content if _get(b, "type") == "text" or isinstance(b, str))
    return json.dumps(content, ensure_ascii=False, default=str)


def to_openai(messages: list, system: Any) -> list[dict]:
    out: list[dict] = []
    if system:
        text = system if isinstance(system, str) else "\n".join(str(_get(b, "text", "")) for b in system)
        out.append({"role": "system", "content": text})
    for m in messages:
        role, c = m["role"], m["content"]
        if isinstance(c, str):
            out.append({"role": role, "content": c})
            continue
        texts, calls, results = [], [], []
        for b in c:
            t = _get(b, "type")
            if t == "text":
                texts.append(str(_get(b, "text", "")))
            elif t == "tool_use":
                calls.append({"id": _get(b, "id"), "type": "function",
                              "function": {"name": _get(b, "name"),
                                           "arguments": json.dumps(_get(b, "input") or {}, ensure_ascii=False)}})
            elif t == "tool_result":
                results.append({"role": "tool", "tool_call_id": _get(b, "tool_use_id"),
                                "content": _text_of(_get(b, "content", ""))})
        if role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": "\n".join(texts) or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
        else:
            out.extend(results)  # az eszközválaszoknak közvetlenül a hívó asszisztens-üzenet után kell jönniük
            if texts:
                out.append({"role": "user", "content": "\n".join(texts)})
    return out


def to_tools(tools: list | None) -> list[dict]:
    out = []
    for t in tools or []:
        if not t.get("name") or str(t.get("type", "")).startswith("web_search"):
            continue
        out.append({"type": "function", "function": {
            "name": t["name"], "description": str(t.get("description", ""))[:1000],
            "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}})
    return out


QUESTION_MARK = "[A TULAJDONOS KÉRDÉSE]"


def _size(msgs: list[dict]) -> int:
    return len(json.dumps(msgs, ensure_ascii=False))


def fit(msgs: list[dict], tools_len: int, limit: int) -> list[dict]:
    """Az ingyenes sáv karakterkorlátjába (üzenetek + eszközök) illeszti a kérést, a legkevésbé fontos résszel kezdve:
    1) a legrégebbi előzmények, 2) a hosszú eszközválaszok, 3) a rendszerprompt vége, 4) az élő adatok vége.
    A kérdés maga és az aktuális eszköz-oda-vissza mindig megmarad."""
    if limit <= 0:
        return msgs
    msgs = [dict(m) for m in msgs]
    budget = limit - tools_len

    def over() -> int:
        return _size(msgs) - budget

    users = [i for i, m in enumerate(msgs) if m["role"] == "user" and isinstance(m.get("content"), str)]
    protect = users[-1] if users else len(msgs)
    first = 1 if msgs and msgs[0]["role"] == "system" else 0
    while over() > 0 and first < protect:
        msgs.pop(first)
        protect -= 1
    for m in sorted((m for m in msgs if m["role"] == "tool"), key=lambda m: -len(m.get("content") or "")):
        ex = over()
        if ex <= 0:
            break
        c = m.get("content") or ""
        m["content"] = c[:max(400, len(c) - ex - 50)] + " …(levágva)"
    if over() > 0 and first == 1:
        c = msgs[0]["content"] or ""
        msgs[0]["content"] = c[:max(1200, len(c) - over() - 50)]
    if over() > 0 and protect < len(msgs):
        c = msgs[protect]["content"]
        head, sep, q = c.partition(QUESTION_MARK)
        if not sep:
            head, q = c, ""
        q = q[-2000:]
        head = head[:max(300, len(head) - over() - 50)]
        msgs[protect]["content"] = head + ("\n…\n\n" + QUESTION_MARK + q if sep else "")
    return msgs


def parse(data: dict, model: str) -> Any:
    ch = (data.get("choices") or [{}])[0] or {}
    msg = ch.get("message") or {}
    content: list[Any] = []
    text = msg.get("content")
    if isinstance(text, str) and text.strip():
        text = _AD_RE.sub("", text).strip()
        if text:
            content.append(_Block(type="text", text=text))
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except (TypeError, ValueError):
            args = {}
        content.append(_Block(type="tool_use", id=tc.get("id") or f"oc_{next(_ids)}", name=fn.get("name", ""),
                              input=args if isinstance(args, dict) else {}))
    fr = ch.get("finish_reason") or "stop"
    details = None
    if any(b.type == "tool_use" for b in content):
        stop = "tool_use"
    elif fr == "length":
        stop = "max_tokens"
    elif fr == "content_filter":
        stop, details = "refusal", SimpleNamespace(category="content_filter", explanation="a szolgáltató szűrője megállította")
    elif not content:
        stop, details = "refusal", SimpleNamespace(category="empty", explanation="üres válasz")
    else:
        stop = "end_turn"
    u = data.get("usage") or {}
    usage = SimpleNamespace(input_tokens=int(u.get("prompt_tokens") or 0), output_tokens=int(u.get("completion_tokens") or 0),
                            cache_read_input_tokens=0, cache_creation_input_tokens=0,
                            server_tool_use=SimpleNamespace(web_search_requests=0))
    return SimpleNamespace(content=content, stop_reason=stop, stop_details=details, model=data.get("model") or model, usage=usage)


class CompatMessages:
    TIMEOUT = httpx.Timeout(60.0, connect=10.0)
    # A kulcs nélküli sáv IP-nként ~45 mp-enként egy választ ad: ennyit kivárunk (a válasz később, de megjön);
    # hosszabb tiltásnál nem várunk, akkor a következő tartalék jön.
    MAX_WAIT_S = 50

    def __init__(self, url: str, model: str, api_key: str = "", client: httpx.AsyncClient | None = None,
                 max_chars: int = 0):
        self.url, self.model, self.api_key, self.max_chars = url, model, api_key, max_chars
        self.http = client or httpx.AsyncClient(timeout=self.TIMEOUT)
        # kulcs nélküli Pollinations: ~45 mp-enként egy válasz. Előre kivárjuk (nincs fölösleges elutasított kérés),
        # és a felület a hátralévő másodperceket mutatja.
        self.window_s = 45.0 if ("pollinations" in url and not api_key) else 0.0
        self.next_ok_at = 0.0   # mikortól fogad újra kérést (time.time)
        self.wait_until = 0.0   # ha éppen várunk: meddig
        self.retry_limited = True  # keretre futáskor kivárjuk-e (az AI-készletben nem: ott a következő szolgáltató jön)

    def wait_seconds(self) -> int:
        return max(0, int(round(self.wait_until - time.time())))

    async def _wait(self, until: float) -> None:
        self.wait_until = until
        try:
            await asyncio.sleep(max(0.0, until - time.time()))
        finally:
            self.wait_until = 0.0

    async def create(self, *, max_tokens: int = 4096, messages: list, system: Any = None, tools: list | None = None,
                     output_config: dict | None = None, model: str | None = None, **_ignored) -> Any:
        sys_text = system
        body: dict[str, Any] = {"model": self.model, "max_tokens": min(max(max_tokens, 1024), 16000)}
        fmt = (output_config or {}).get("format") or {}
        if fmt.get("type") == "json_schema":
            extra = ("\n\nVálaszolj KIZÁRÓLAG egyetlen JSON-objektummal, ami megfelel ennek a sémának:\n"
                     + json.dumps(fmt.get("schema"), ensure_ascii=False))
            sys_text = (system if isinstance(system, str) else "\n".join(str(_get(b, "text", "")) for b in system or [])) + extra
            body["response_format"] = {"type": "json_object"}
        tl = to_tools(tools)
        if tl:
            body["tools"] = tl
        body["messages"] = fit(to_openai(messages, sys_text), len(json.dumps(tl, ensure_ascii=False)) if tl else 0,
                               self.max_chars)
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = httpx.Request("POST", self.url)
        ahead = self.next_ok_at - time.time()
        if ahead > 0:
            if ahead > self.MAX_WAIT_S:
                raise _error(429, '{"error":{"message":"az ingyenes chat-AI most pihen"}}', req, {"retry-after": str(int(ahead) + 1)})
            await self._wait(self.next_ok_at)
        for attempt in range(2):
            try:
                r = await self.http.post(self.url, json=body, headers=headers, timeout=self.TIMEOUT)
            except httpx.TimeoutException as e:
                if attempt == 0:
                    continue
                raise anthropic.APITimeoutError(request=req) from e
            except httpx.HTTPError as e:
                if attempt == 0:
                    await asyncio.sleep(1)
                    continue
                raise anthropic.APIConnectionError(message=f"{type(e).__name__}: {e}"[:200], request=req) from e
            if r.status_code == 200:
                if self.window_s:
                    self.next_ok_at = time.time() + self.window_s
                try:
                    return parse(r.json(), self.model)
                except ValueError as e:
                    raise anthropic.APIConnectionError(message="érvénytelen válasz (nem JSON)", request=req) from e
            limited = r.status_code == 429 or (r.status_code == 402 and "limit" in r.text.lower())
            retry = _retry_after(r)
            if limited:
                self.next_ok_at = time.time() + retry + 1
            if attempt == 0 and (r.status_code >= 500 or (limited and retry <= self.MAX_WAIT_S and self.retry_limited)):
                log.warning("chat-AI HTTP %s, újrapróbálom %s mp múlva", r.status_code, retry)
                await self._wait(time.time() + min(retry + 1, self.MAX_WAIT_S))
                continue
            log.warning("chat-AI HTTP %s: %s", r.status_code, r.text[:300].replace("\n", " "))
            if limited:
                raise _error(429, r.text, req, {"retry-after": str(retry)})
            raise _error(r.status_code, r.text, req)
        raise anthropic.APIConnectionError(message="a chat-AI nem válaszolt", request=req)


def _retry_after(r: httpx.Response) -> int:
    try:
        return max(1, min(3600, int(float(r.headers.get("retry-after", "")))))
    except ValueError:
        pass
    m = re.search(r"retry after (\d+)\s*s", r.text, re.I)  # pl. "Free limit reached ... Retry after 38s"
    if m:
        return max(1, min(3600, int(m.group(1))))
    return 3 if r.status_code >= 500 else 30


class CompatClient:
    """Az AsyncAnthropic helyettesítője egy OpenAI-kompatibilis végponthoz."""
    provider = "pollinations"

    def __init__(self, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL, api_key: str = "",
                 client: httpx.AsyncClient | None = None, max_chars: int | None = None):
        # A kulcs nélküli Pollinations-sáv legfeljebb 16 000 karaktert fogad (üzenetek + eszközök együtt): kis tartalékkal.
        if max_chars is None:
            max_chars = 15000 if ("pollinations" in url and not api_key) else 0
        self.compact = 0 < max_chars < 60000  # kis keretnél a chat rövidebb rendszerpromptot és kevesebb eszközt küld
        self.messages = CompatMessages(url, model, api_key, client, max_chars)
        self.beta = SimpleNamespace(messages=self.messages)

    async def close(self) -> None:
        await self.messages.http.aclose()
