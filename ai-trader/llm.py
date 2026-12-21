"""Claude-hívások egy helyen: költségmérés, napi keret, hibaosztályozás, folytatás.

Tervezési döntések:
- Minden hívás ide fut be, így a napi költségkeret (AI_DAILY_BUDGET_USD) nem kerülhető meg.
- A háttérmunka (hírszűrés, webes keresés) a keret 75%-áig fut; a felette lévő részt a
  kereskedési döntések és a chat kapják, hogy a drága háttér ne fogyassza el a döntések elől.
- Átmeneti hiba (429, túlterhelés, hálózat) után a hívó a szabályalapú tartalékra vált,
  és a modul a retry-after ideig nem próbálkozik újra.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

import anthropic

from store import Store

log = logging.getLogger("llm")

# USD / 1M token: (bemenet, kimenet, cache-olvasás). Becslés a hivatalos árlista alapján;
# a valódi számla az Anthropic Console-ban van.
PRICING = {
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-fable-5-1": (10.0, 50.0, 1.0),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
DEFAULT_PRICE = (5.0, 25.0, 0.50)
CACHE_WRITE_MULT = 1.25
WEB_SEARCH_USD = 0.01  # keresésenként (becslés)
# A szerveroldali tartalékmodell (refusal esetén) csak ezeken a modelleken engedélyezett.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
BACKGROUND_SHARE = 0.75
ESSENTIAL = {"decision", "chat"}
# Az ingyenes Gemini napi kérésszáma kicsi: a háttérmunka (hírszűrés, kutatás, önértékelés) ennyi hívás után
# aznapra leáll, hogy a keret a chatnek és a döntéseknek maradjon.
GEMINI_BACKGROUND_CALLS = 6


FREE_PROVIDERS = ("gemini", "pollinations", "freepool")  # ingyenes szolgáltatók: nincs költség, a chat nem vár a közös szünetre

class LLMError(Exception):
    """Nem átmeneti hiba (hibás kérés, csonka válasz). Újrapróbálás nem segít."""


class LLMUnavailable(LLMError):
    """Átmeneti: kéréskorlát, túlterhelés, hálózat, keret, kikapcsolt AI."""


class LLMRefused(LLMError):
    pass


@dataclass
class LLMResult:
    response: Any
    blocks: list = field(default_factory=list)
    cost_usd: float = 0.0
    model: str = ""

    @property
    def text(self) -> str:
        return "\n".join(b.text for b in self.response.content if getattr(b, "type", "") == "text").strip()

    def json(self) -> Any:
        raw = self.text
        if raw.startswith("```"):  # néhány modell kódkerítésbe teszi a JSON-t
            raw = raw.strip("`").removeprefix("json").strip()
        try:
            return json.loads(raw)
        except ValueError as e:
            raise LLMError(f"a modell válasza nem érvényes JSON: {raw[:200]!r}") from e


def estimate_cost(model: str, usage: Any, free: bool = False) -> tuple[float, dict]:
    free = free or model.startswith("gemini")
    if free:
        pin = pout = pread = 0.0  # az ingyenes keret nem kerül pénzbe (a fizetős Gemini-ár nincs nyilvántartva)
    else:
        pin, pout, pread = PRICING.get(model, DEFAULT_PRICE)
    inp = int(getattr(usage, "input_tokens", 0) or 0)
    out = int(getattr(usage, "output_tokens", 0) or 0)
    cr = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    cw = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    stu = getattr(usage, "server_tool_use", None)
    ws = int(getattr(stu, "web_search_requests", 0) or 0) if stu is not None else 0
    search_cost = 0.0 if free else ws * WEB_SEARCH_USD
    cost = (inp * pin + out * pout + cr * pread + cw * pin * CACHE_WRITE_MULT) / 1_000_000 + search_cost
    return cost, {"input": inp, "output": out, "cache_read": cr, "cache_write": cw, "web_searches": ws}


class LLM:
    def __init__(self, store: Store, enabled: bool, daily_budget_usd: float, tz_offset_fn,
                 fallbacks: bool = True, client: Any = None, max_concurrency: int = 2):
        self.store = store
        self.daily_budget = daily_budget_usd
        self.fallbacks = fallbacks
        self._day_start = tz_offset_fn  # függvény: a mai nap kezdete (epoch), a beállított időzónában
        has_creds = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
        self.enabled = enabled and (client is not None or has_creds)
        self.disabled_reason = "" if self.enabled else (
            "az AI ki van kapcsolva (AI_ENABLED=off)" if not enabled else
            "nincs AI-kulcs: add meg a Railway-en a GEMINI_API_KEY (ingyenes, aistudio.google.com) vagy az ANTHROPIC_API_KEY változót")
        self.client = client
        self.provider = getattr(client, "provider", "anthropic")
        if self.enabled and self.client is None:
            self.client = anthropic.AsyncAnthropic(timeout=180.0, max_retries=2)
        self._sem = asyncio.Semaphore(max_concurrency)
        self.cooldown_until = 0.0
        self.last_error = ""

    # --- keret ---------------------------------------------------------------------
    def spent_today(self) -> float:
        return self.store.cost_since(self._day_start())

    def budget_state(self) -> dict:
        spent = self.spent_today()
        return {
            "provider": self.provider,
            "enabled": self.enabled,
            "disabled_reason": self.disabled_reason,
            "spent_today_usd": round(spent, 4),
            "budget_usd": self.daily_budget,
            "cooldown_seconds": max(0, int(self.cooldown_until - time.time())),
            "last_error": self.last_error,
            "by_purpose": self.store.usage_by_purpose(self._day_start()),
        }

    def available(self, purpose: str) -> tuple[bool, str]:
        if not self.enabled:
            return False, self.disabled_reason
        # A chat Gemininél nem vár a közös szünetre: a kliens modellenként tudja, melyik pihen, és ha mind pihen,
        # azonnal (hívás nélkül) jelez. Így amint bármelyik modell újra elérhető, a chat azonnal AI-val válaszol.
        chat_free = purpose == "chat" and self.provider in FREE_PROVIDERS
        if time.time() < self.cooldown_until and not chat_free:
            return False, f"az AI pihen még {int(self.cooldown_until - time.time())} mp-ig ({self.last_error})"
        if self.provider == "gemini" and purpose not in ESSENTIAL:
            bg = sum(r["calls"] for r in self.store.usage_by_purpose(self._day_start()) if r["purpose"] not in ESSENTIAL)
            if bg >= GEMINI_BACKGROUND_CALLS:
                return False, "a mai ingyenes AI-keret a chatnek és a döntéseknek van fenntartva"
        spent = self.spent_today()
        limit = self.daily_budget * (1.0 if purpose in ESSENTIAL else BACKGROUND_SHARE)
        if spent >= limit:
            return False, f"elfogyott a mai AI-keret ({spent:.2f} / {limit:.2f} USD)"
        return True, ""

    # --- hívás ---------------------------------------------------------------------
    async def create(self, *, purpose: str, model: str, system: str, messages: list, max_tokens: int,
                     effort: str | None = None, tools: list | None = None,
                     output_schema: dict | None = None, max_continuations: int = 3) -> LLMResult:
        ok, why = self.available(purpose)
        if not ok:
            raise LLMUnavailable(why)

        output_config: dict[str, Any] = {}
        if effort:
            output_config["effort"] = effort
        if output_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": output_schema}
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            # a rendszerprompt állandó, ezért gyorsítótárazható (prefix-egyezés)
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": list(messages),
        }
        if output_config:
            kwargs["output_config"] = output_config
        if tools:
            kwargs["tools"] = tools
        use_fallbacks = self.fallbacks and model in FALLBACK_MODELS

        total_cost = 0.0
        all_blocks: list = []
        async with self._sem:
            for _ in range(max_continuations + 1):
                try:
                    if use_fallbacks:
                        resp = await self.client.beta.messages.create(
                            **kwargs, betas=[FALLBACK_BETA], fallbacks="default")
                    else:
                        resp = await self.client.messages.create(**kwargs)
                except anthropic.RateLimitError as e:
                    retry = _retry_after(e, 60)
                    self._cool(retry, "kéréskorlát (429)")
                    raise LLMUnavailable(f"kéréskorlát, újra {retry} mp múlva") from e
                except anthropic.AuthenticationError as e:
                    self._cool(3600, "érvénytelen API-kulcs")
                    raise LLMUnavailable("érvénytelen ANTHROPIC_API_KEY") from e
                except anthropic.PermissionDeniedError as e:
                    self._cool(3600, "a kulcsnak nincs jogosultsága")
                    raise LLMUnavailable("az API-kulcsnak nincs jogosultsága ehhez a modellhez") from e
                except anthropic.BadRequestError as e:
                    self.last_error = f"hibás kérés: {e.message[:200]}"
                    log.error("Claude 400 (%s): %s", purpose, e.message)
                    raise LLMError(self.last_error) from e
                except anthropic.NotFoundError as e:
                    self.last_error = f"ismeretlen modell: {model}"
                    raise LLMError(self.last_error) from e
                except anthropic.APIStatusError as e:
                    if e.status_code >= 500:
                        self._cool(120, f"szerverhiba ({e.status_code})")
                        raise LLMUnavailable(f"a Claude szervere most hibát ad ({e.status_code})") from e
                    self.last_error = f"API-hiba {e.status_code}"
                    raise LLMError(self.last_error) from e
                except (anthropic.APIConnectionError, anthropic.APITimeoutError) as e:
                    self._cool(60, "hálózati hiba")
                    raise LLMUnavailable("nem érem el a Claude-ot (hálózat)") from e

                served = getattr(resp, "model", model) or model
                cost, u = estimate_cost(served, resp.usage, free=self.provider in FREE_PROVIDERS)
                total_cost += cost
                self.store.add_usage(purpose, served, u["input"], u["output"], u["cache_read"], u["cache_write"],
                                     u["web_searches"], cost)
                all_blocks.extend(resp.content)

                if resp.stop_reason == "pause_turn":
                    # szerveroldali eszköz (webes keresés) megállt: a válaszát visszaküldve folytatjuk
                    kwargs["messages"] = kwargs["messages"] + [{"role": "assistant", "content": resp.content}]
                    continue
                if resp.stop_reason == "refusal":
                    det = getattr(resp, "stop_details", None)
                    raise LLMRefused(f"a modell elutasította a kérést ({getattr(det, 'category', None)})")
                if resp.stop_reason == "max_tokens" and output_schema is not None:
                    raise LLMError("a válasz csonka maradt (max_tokens)")
                self.last_error = ""
                return LLMResult(response=resp, blocks=all_blocks, cost_usd=total_cost, model=served)
        raise LLMError("túl sok folytatás (pause_turn)")

    def _cool(self, seconds: int, why: str) -> None:
        self.cooldown_until = max(self.cooldown_until, time.time() + seconds)
        self.last_error = why
        log.warning("AI szünet %s mp: %s", seconds, why)


def _retry_after(e: anthropic.APIStatusError, default: int) -> int:
    try:
        return max(5, min(3600, int(float(e.response.headers.get("retry-after", default)))))
    except (TypeError, ValueError, AttributeError):
        return default
