"""Több ingyenes AI-szolgáltató egy kliensben, automatikus átváltással ("korlátlan" chat).

Egyetlen ingyenes AI sem korlátlan: a kulcs nélküli Pollinations ~45 mp-enként ad egy választ, a Gemini modellenként
napi ~20 kérést. A gyakorlatban korlátlan akkor lesz, ha több ingyenes szolgáltató áll sorban: amelyik épp keretre fut,
azt átugorjuk, és a következő válaszol azonnal. Kulcsos szolgáltató csak akkor kerül a sorba, ha a kulcsa be van
állítva (Railway-változóként); a kulcs nélküli Pollinations mindig ott van utolsó tartaléknak.

Szolgáltatók (OpenAI-kompatibilis végpontok; a modell környezeti változóval felülírható):
  GROQ_API_KEY       → Groq          (Llama 70B, nagyon gyors)
  CEREBRAS_API_KEY   → Cerebras      (nagyon gyors)
  MISTRAL_API_KEY    → Mistral       (ingyenes "Experiment" csomag)
  OPENROUTER_API_KEY → OpenRouter    (":free" modellek)
  GITHUB_MODELS_TOKEN→ GitHub Models
  (kulcs nélkül)     → Pollinations
Ha egy modellnevet a szolgáltató már nem ismer (a nevek gyakran változnak), a kliens lekéri a /models listát, és a
legjobb elérhető modellt választja magától.
"""
from __future__ import annotations

import logging
import os
import time
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx

from openai_compat import CompatMessages

log = logging.getLogger("ai_pool")

# név, kulcs-változó(k), chat-completions URL, alapmodell, modellválasztó kulcsszavak (preferencia-sorrend)
PROVIDERS = [
    ("groq", ("GROQ_API_KEY",), "https://api.groq.com/openai/v1/chat/completions", "llama-3.3-70b-versatile",
     ("llama-3.3-70b", "70b", "gpt-oss-120b", "llama")),
    ("cerebras", ("CEREBRAS_API_KEY",), "https://api.cerebras.ai/v1/chat/completions", "llama-3.3-70b",
     ("gpt-oss-120b", "70b", "qwen", "llama")),
    ("mistral", ("MISTRAL_API_KEY",), "https://api.mistral.ai/v1/chat/completions", "mistral-medium-latest",
     ("mistral-medium", "mistral-large", "mistral-small")),
    ("openrouter", ("OPENROUTER_API_KEY",), "https://openrouter.ai/api/v1/chat/completions",
     "meta-llama/llama-3.3-70b-instruct:free", (":free",)),
    ("github", ("GITHUB_MODELS_TOKEN",), "https://models.github.ai/inference/chat/completions", "openai/gpt-4.1-mini",
     ("gpt-4.1-mini", "gpt-4o-mini", "mini")),
]
POLLINATIONS_URL = "https://text.pollinations.ai/openai"
# A Pollinations gyakran átnevezi a modelljeit ("openai" 2026 decemberében érvénytelen aliasra mutatott): a /models
# listából ezek közül választunk, ha a beállított név hibás.
POLLINATIONS_MODEL = "openai-fast"
POLLINATIONS_PREFER = ("openai-fast", "openai", "mistral", "gemini", "deepseek", "llama", "")
# A Gemini (a kereskedési döntések kulcsa) csak végső tartalék a chatben: akkor kap kérést, ha minden más elbukott.
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GEMINI_CHAT_MODEL = "gemini-flash-lite-latest"
GEMINI_PREFER = ("flash-lite", "flash")


class _Member:
    def __init__(self, name: str, url: str, model: str, key: str, prefer: tuple, http: httpx.AsyncClient,
                 max_chars: int, reserve: bool = False):
        self.name, self.url, self.key, self.prefer = name, url, key, prefer
        self.reserve = reserve  # csak akkor próbáljuk, ha a többi elbukott
        self.messages = CompatMessages(url, model, key, http, max_chars)
        self.messages.retry_limited = name == "pollinations"  # kulcsos szolgáltatónál nem várunk: jön a következő
        self.cool_until = 0.0
        self.last_error = ""
        self.model_checked_at = 0.0
        self.http = http

    @property
    def model(self) -> str:
        return self.messages.model

    def ready_in(self) -> float:
        """Hány mp múlva fogad kérést (0 = most)."""
        now = time.time()
        return max(0.0, self.cool_until - now, self.messages.next_ok_at - now)

    async def pick_model(self) -> bool:
        """A /models listából a legjobb elérhető modell (ha a beállított már nem létezik). True, ha váltott."""
        if time.time() - self.model_checked_at < 600:  # a lista legfeljebb 10 percenként kérhető le újra
            return False
        self.model_checked_at = time.time()
        ids = await self.list_models()
        for kw in self.prefer:
            hit = next((i for i in ids if kw in i), None)
            if hit and hit != self.model:
                log.warning("%s: a(z) %s modell nem elérhető, helyette %s", self.name, self.model, hit)
                self.messages.model = hit
                return True
        return False


    async def list_models(self) -> list[str]:
        """Modellnevek a /models végpontról. Kétféle formátum: OpenAI ({"data": [{"id"}]}) és Pollinations
        ([{"name", "aliases"}]); a Pollinations végpontja a /openai előtti gyökér alatt van."""
        base = self.url.rsplit("/chat/completions", 1)[0]
        if base == self.url:
            base = self.url.rsplit("/openai", 1)[0]
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        try:
            r = await self.http.get(base + "/models", headers=headers, timeout=15)
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return []
        rows = data.get("data") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        ids: list[str] = []
        for m in rows:
            if isinstance(m, str):
                ids.append(m)
            elif isinstance(m, dict):
                name = m.get("id") or m.get("name")
                if isinstance(name, str) and name:
                    ids.append(name)
        return ids


class PoolMessages:
    def __init__(self, members: list[_Member]):
        self.members = members
        self.last_used = ""

    def wait_seconds(self) -> int:
        # a felület visszaszámlálója: csak akkor várunk, ha minden szolgáltató pihen
        if any(m.ready_in() == 0 for m in self.members):
            return max((m.messages.wait_seconds() for m in self.members), default=0)
        return max(m.messages.wait_seconds() for m in self.members)

    def order(self) -> list[_Member]:
        # a most azonnal elérhetők a beállítási sorrendben, utánuk a hamarabb felszabadulók
        # a tartalék (Gemini) mindig a sor végén
        return sorted(self.members, key=lambda m: (m.reserve, m.ready_in() > 0, m.ready_in() if m.ready_in() > 0 else 0))

    async def create(self, **kw) -> Any:
        last: Exception | None = None
        for m in self.order():
            if m.ready_in() > CompatMessages.MAX_WAIT_S:
                continue
            for attempt in range(2):
                try:
                    res = await m.messages.create(**kw)
                    m.last_error = ""
                    self.last_used = m.name
                    res.provider_name = m.name
                    return res
                except anthropic.NotFoundError as e:  # ismeretlen modellnév → választunk egy elérhetőt
                    last = e
                    if attempt == 0 and await m.pick_model():
                        continue
                    m.cool_until = time.time() + 3600
                    m.last_error = f"404: {str(e)[:120]}"
                except anthropic.BadRequestError as e:
                    last = e
                    msg = str(e).lower()
                    if attempt == 0 and "model" in msg and await m.pick_model():
                        continue
                    if "model" in msg:  # a szolgáltató modellje hibás (nem a kérés): pihentetjük, hogy ne várjunk rá
                        m.cool_until = time.time() + 900
                    m.last_error = f"400: {str(e)[:120]}"  # pl. túl hosszú kérés: a következő szolgáltató próbálja
                except anthropic.RateLimitError as e:
                    last = e
                    retry = 60.0
                    try:
                        retry = float(e.response.headers.get("retry-after", 60))
                    except (AttributeError, TypeError, ValueError):
                        pass
                    m.cool_until = time.time() + max(5.0, min(retry, 3600.0))
                    m.last_error = f"kéréskorlát, {int(retry)} mp"
                except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
                    last = e
                    m.cool_until = time.time() + 6 * 3600  # rossz vagy lejárt kulcs: ne próbálgassuk
                    m.last_error = "a kulcs érvénytelen vagy nincs jogosultsága"
                except (anthropic.APIStatusError, anthropic.APIConnectionError, anthropic.APITimeoutError) as e:
                    last = e
                    m.cool_until = time.time() + 30
                    m.last_error = f"{type(e).__name__}: {str(e)[:120]}"
                break
            log.warning("AI-készlet: %s nem válaszolt (%s), jön a következő", m.name, m.last_error)
        if last is None:
            req = httpx.Request("POST", "https://ai-pool.local")
            raise anthropic.RateLimitError("minden ingyenes AI pihen", response=httpx.Response(
                429, request=req, headers={"retry-after": str(int(min(m.ready_in() for m in self.members)) + 1)}), body=None)
        raise last

    def status(self) -> list[dict]:
        return [{"name": m.name, "model": m.model, "ready_in_s": int(m.ready_in()), "last_error": m.last_error}
                for m in self.members]


class PoolClient:
    """Az AsyncAnthropic helyettesítője: több OpenAI-kompatibilis ingyenes szolgáltató, átváltással."""
    provider = "freepool"
    compact = True  # a kis keretű szolgáltatók miatt rövid rendszerprompt és kevesebb eszköz

    def __init__(self, members: list[_Member]):
        self.messages = PoolMessages(members)
        self.beta = SimpleNamespace(messages=self.messages)

    @property
    def names(self) -> list[str]:
        return [m.name for m in self.messages.members]

    async def close(self) -> None:
        for h in {id(m.http): m.http for m in self.messages.members}.values():
            await h.aclose()


def build_pool(env: dict | None = None, client: httpx.AsyncClient | None = None,
               pollinations_key: str = "", keyed_max_chars: int = 30000, gemini_key: str = "") -> PoolClient:
    env = os.environ if env is None else env
    http = client or httpx.AsyncClient(timeout=CompatMessages.TIMEOUT)
    members = []
    for name, keys, url, model, prefer in PROVIDERS:
        key = next((env.get(k, "").strip() for k in keys if env.get(k, "").strip()), "")
        if key:
            model = env.get(f"{name.upper()}_MODEL", "").strip() or model
            members.append(_Member(name, url, model, key, prefer, http, keyed_max_chars))
    pol_max = 0 if pollinations_key else 15000
    pol_model = (env.get("CHAT_AI_MODEL", "") or "").strip()
    if pol_model in ("", "openai"):  # a régi alapérték már érvénytelen aliasra mutat
        pol_model = POLLINATIONS_MODEL
    members.append(_Member("pollinations", POLLINATIONS_URL, pol_model, pollinations_key, POLLINATIONS_PREFER, http,
                           pol_max))
    if gemini_key:
        members.append(_Member("gemini", GEMINI_URL, env.get("GEMINI_CHAT_MODEL", "").strip() or GEMINI_CHAT_MODEL,
                               gemini_key, GEMINI_PREFER, http, keyed_max_chars, reserve=True))
    return PoolClient(members)
