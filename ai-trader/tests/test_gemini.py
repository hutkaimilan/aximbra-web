import asyncio
import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from gemini import GeminiClient, gschema, pick_models, to_contents
from llm import LLM, LLMUnavailable
from search import collect_sources
from store import Store


def run(c):
    return asyncio.run(c)


def ok(parts, finish="STOP", extra=None, usage=None):
    cand = {"content": {"role": "model", "parts": parts}, "finishReason": finish}
    cand.update(extra or {})
    return httpx.Response(200, json={"candidates": [cand], "usageMetadata": usage or {"promptTokenCount": 100, "candidatesTokenCount": 20}})


def client_with(handler, models=("m1", "m2")):
    return GeminiClient("KEY", list(models), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_schema_conversion():
    out = gschema({"type": "object", "additionalProperties": False, "required": ["a", "ghost"],
                   "properties": {"a": {"type": "string"}, "b": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                                  "c": {"type": "array", "items": {"type": "object", "properties": {"x": {"type": "integer"}},
                                                                    "required": ["x"], "additionalProperties": False}},
                                  "d": {"type": "string", "enum": ["u", "v"]}}})
    assert out["type"] == "OBJECT" and "additionalProperties" not in out
    assert out["properties"]["b"] == {"type": "NUMBER", "nullable": True}
    assert out["properties"]["c"]["items"]["type"] == "OBJECT" and out["properties"]["d"]["enum"] == ["u", "v"]
    assert out["required"] == ["a"]  # a nem létező tulajdonság kiesik


def test_structured_request_and_response_mapping():
    seen = {}

    def h(req: httpx.Request):
        seen["url"], seen["key"], seen["body"] = str(req.url), req.headers["x-goog-api-key"], json.loads(req.content)
        return ok([{"text": '{"a": 1}'}], usage={"promptTokenCount": 1000, "cachedContentTokenCount": 400, "candidatesTokenCount": 50,
                                                 "thoughtsTokenCount": 30})
    c = client_with(h)
    r = run(c.messages.create(model="claude-opus-5-5", max_tokens=2000, system=[{"type": "text", "text": "SYS", "cache_control": {}}],
                              messages=[{"role": "user", "content": "kérdés"}],
                              output_config={"effort": "low", "format": {"type": "json_schema", "schema": {
                                  "type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"],
                                  "additionalProperties": False}}}))
    b = seen["body"]
    assert seen["key"] == "KEY" and "models/m1:generateContent" in seen["url"]  # a kért Claude-modellnév helyett a Gemini-lánc
    assert b["systemInstruction"]["parts"][0]["text"] == "SYS"
    assert b["generationConfig"]["responseMimeType"] == "application/json" and b["generationConfig"]["responseSchema"]["type"] == "OBJECT"
    assert r.stop_reason == "end_turn" and r.content[0].text == '{"a": 1}' and r.model == "m1"
    assert (r.usage.input_tokens, r.usage.cache_read_input_tokens, r.usage.output_tokens) == (600, 400, 80)


def test_tool_roundtrip_with_signature():
    calls = []

    def h(req):
        body = json.loads(req.content)
        calls.append(body)
        if len(calls) == 1:
            return ok([{"functionCall": {"name": "get_portfolio", "args": {}}, "thoughtSignature": "SIG1"}])
        return ok([{"text": "Kész."}])
    c = client_with(h)
    tools = [{"name": "get_portfolio", "description": "d", "strict": True,
              "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
             {"name": "get_market", "description": "d", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}},
                                                                           "required": ["symbol"], "additionalProperties": False}},
             {"type": "web_search_20260209", "name": "web_search", "max_uses": 3}]
    msgs = [{"role": "user", "content": "mi a helyzet?"}]
    r1 = run(c.messages.create(max_tokens=1000, messages=msgs, tools=tools))
    decl = calls[0]["tools"]
    assert len(decl) == 1 and "functionDeclarations" in decl[0]  # függvényhívás mellett nincs google_search
    d0, d1 = decl[0]["functionDeclarations"]
    assert "parameters" not in d0 and d1["parameters"]["required"] == ["symbol"]  # paraméter nélküli: nincs üres OBJECT
    assert r1.stop_reason == "tool_use" and r1.content[0].type == "tool_use" and r1.content[0].name == "get_portfolio"
    msgs += [{"role": "assistant", "content": r1.content},
             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": r1.content[0].id, "content": '{"equity": 1}'}]}]
    r2 = run(c.messages.create(max_tokens=1000, messages=msgs, tools=tools))
    contents = calls[1]["contents"]
    assert contents[1]["role"] == "model" and contents[1]["parts"][0]["thoughtSignature"] == "SIG1"  # a szignatúra visszamegy
    fr = contents[2]["parts"][0]["functionResponse"]
    assert contents[2]["role"] == "user" and fr["name"] == "get_portfolio" and fr["response"] == {"result": '{"equity": 1}'}
    assert r2.stop_reason == "end_turn" and r2.content[0].text == "Kész."


def test_google_search_and_sources():
    def h(req):
        body = json.loads(req.content)
        assert body["tools"] == [{"google_search": {}}]
        return ok([{"text": "Összefoglaló"}], extra={"groundingMetadata": {
            "webSearchQueries": ["fed", "btc"], "groundingChunks": [{"web": {"uri": "https://x.com/a", "title": "x.com"}},
                                                                     {"web": {"uri": "https://y.com/b", "title": "y.com"}}]}})
    c = client_with(h)
    r = run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "keress"}],
                              tools=[{"type": "web_search_20260209", "name": "web_search"}],
                              output_config={"format": {"type": "json_schema", "schema": {"type": "object"}}}))
    src = collect_sources(r.content)
    assert [s["url"] for s in src] == ["https://x.com/a", "https://y.com/b"] and r.usage.server_tool_use.web_search_requests == 2


def test_quota_falls_through_models_then_raises():
    order = []

    def h(req):
        m = str(req.url).split("models/")[1].split(":")[0]
        order.append(m)
        if m == "m1":
            return httpx.Response(429, json={"error": {"message": "quota", "details": [{"retryDelay": "30s"}]}})
        return ok([{"text": "jó"}])
    c = client_with(h)
    r = run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert order == ["m1", "m2"] and r.model == "m2" and r.content[0].text == "jó"

    c2 = client_with(lambda req: httpx.Response(429, text='{"error":{"message":"Quota exceeded for metric ... PerDay"}}'))
    with pytest.raises(anthropic.RateLimitError) as e:
        run(c2.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert e.value.response.headers["retry-after"] == "3600"  # napi keret: hosszú szünet


@pytest.mark.parametrize("status,body,exc", [
    (400, '{"error":{"message":"API key not valid. Please pass a valid API key."}}', anthropic.AuthenticationError),
    (403, '{"error":{"message":"denied"}}', anthropic.PermissionDeniedError),
    (400, '{"error":{"message":"bad schema"}}', anthropic.BadRequestError),
    (500, '{"error":{"message":"boom"}}', anthropic.InternalServerError),
])
def test_error_mapping(status, body, exc):
    c = client_with(lambda req: httpx.Response(status, text=body))
    with pytest.raises(exc):
        run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))


def test_safety_block_is_refusal_and_max_tokens():
    c = client_with(lambda req: ok([], finish="SAFETY"))
    assert run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}])).stop_reason == "refusal"
    c = client_with(lambda req: httpx.Response(200, json={"candidates": [], "promptFeedback": {"blockReason": "SAFETY"}}))
    r = run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert r.stop_reason == "refusal" and r.stop_details.category == "SAFETY"
    c = client_with(lambda req: ok([{"text": "csonka"}], finish="MAX_TOKENS"))
    assert run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}])).stop_reason == "max_tokens"


def test_network_error_is_connection_error():
    def h(req):
        raise httpx.ConnectError("nincs háló")
    with pytest.raises(anthropic.APIConnectionError):
        run(client_with(h).messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))


def test_llm_wrapper_free_cost_and_cooldown(tmp_path):
    store = Store(str(tmp_path / "g.db"))
    c = client_with(lambda req: ok([{"text": '```json\n{"a": 2}\n```'}]))  # kódkerítéses JSON is érthető
    llm = LLM(store, True, 1.0, lambda: 0.0, client=c)
    res = run(llm.create(purpose="decision", model="claude-opus-5-5", system="s", messages=[{"role": "user", "content": "x"}],
                         max_tokens=500, output_schema={"type": "object"}))
    assert res.json() == {"a": 2} and res.cost_usd == 0 and llm.provider == "gemini"
    assert llm.budget_state()["provider"] == "gemini" and llm.spent_today() == 0

    c2 = client_with(lambda req: httpx.Response(429, text='{"error":{"message":"PerDay quota"}}'))
    llm2 = LLM(Store(str(tmp_path / "g2.db")), True, 1.0, lambda: 0.0, client=c2)
    with pytest.raises(LLMUnavailable):
        run(llm2.create(purpose="chat", model="m", system="s", messages=[{"role": "user", "content": "x"}], max_tokens=500))
    assert not llm2.available("decision")[0]  # a bot szünetet tart, és a szabályalapú tartalékra vált
    assert llm2.available("chat")[0]  # a chat mégis megpróbálja: a kliens modellenként tudja, melyik pihen
    with pytest.raises(LLMUnavailable):  # mind pihen → azonnali jelzés (a chat ekkor adatalapú gyorsválaszt ad)
        run(llm2.create(purpose="chat", model="m", system="s", messages=[{"role": "user", "content": "x"}], max_tokens=500))
    for _ in range(6):
        store2 = llm2.store
        store2.add_usage("triage", "m", 1, 1, 0, 0, 0, 0.0)
    llm2.cooldown_until = 0
    assert not llm2.available("triage")[0] and llm2.available("decision")[0]  # a háttér nem eszi meg a keretet


def test_gemini_never_makes_decisions(settings, monkeypatch):
    from app import build
    from tests.conftest import FakeMarket
    monkeypatch.setenv("GEMINI_API_KEY", "abc")
    from config import load_settings
    s = load_settings()
    comps = build(s, market=FakeMarket(s.symbols))
    assert comps[1].provider == "anthropic" and not comps[1].enabled  # Gemini-kulcs mellett sincs Gemini-döntés
    assert comps[4].brain.fallback is None
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    assert build(load_settings(), market=FakeMarket(s.symbols))[1].provider == "anthropic"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    comps = build(load_settings(), market=FakeMarket(s.symbols))
    assert comps[1].provider == "anthropic" and comps[1].enabled


def test_to_contents_merges_roles_and_skips_thinking():
    out = to_contents([{"role": "user", "content": "a"}, {"role": "user", "content": "b"},
                       {"role": "assistant", "content": [SimpleNamespace(type="thinking", thinking="x"), SimpleNamespace(type="text", text="t")]}])
    assert len(out) == 2 and len(out[0]["parts"]) == 2 and out[1]["role"] == "model" and out[1]["parts"] == [{"text": "t"}]


def test_gzip_error_response_does_not_break_error_mapping():
    import gzip
    raw = gzip.compress(b'{"error":{"message":"API key not valid. Please pass a valid API key."}}')
    c = client_with(lambda req: httpx.Response(400, content=raw, headers={"content-encoding": "gzip", "content-type": "application/json"}))
    with pytest.raises(anthropic.AuthenticationError) as e:
        run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert "API key not valid" in str(e.value)  # a valódi Google-hibaválasz gzip-es: ezt a hibakezelés is kibírja


def test_gemini_key_name_variants(env):
    from config import load_settings
    env.delenv("GEMINI_API_KEY", raising=False)
    assert load_settings().gemini_key == ""
    env.setenv("GEMINI_API_KEY_2", "k2")
    assert load_settings().gemini_key == "k2"          # a "_2" végű név is megfelel
    env.setenv("GEMINI_API_KEY", "k1")
    assert load_settings().gemini_key == "k1"          # a pontos név az elsőbbséget élvezi


def test_timeout_moves_to_next_model_and_throttle_spaces_calls():
    import time as _t
    seen = []

    def h(req):
        m = str(req.url).split("models/")[1].split(":")[0]
        seen.append((m, _t.monotonic()))
        if m == "m1":
            raise httpx.ReadTimeout("lassú")
        return ok([{"text": "jó"}])
    c = GeminiClient("KEY", ["m1", "m2"], client=httpx.AsyncClient(transport=httpx.MockTransport(h)), min_interval=0.2)
    r = run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert r.model == "m2" and [m for m, _ in seen] == ["m1", "m2"]  # időtúllépésnél a következő modell
    assert seen[1][1] - seen[0][1] >= 0.19  # a hívások közt legalább min_interval telik el


def test_pick_models_ranks_stable_first_and_filters():
    gm = ["generateContent"]
    items = [{"name": "models/gemini-3.8-flash-preview-09-2026", "supportedGenerationMethods": gm},
             {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": gm},
             {"name": "models/gemini-3.7-flash", "supportedGenerationMethods": gm},
             {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": gm},
             {"name": "models/gemini-flash-latest", "supportedGenerationMethods": gm},
             {"name": "models/gemini-3.7-flash-image", "supportedGenerationMethods": gm},
             {"name": "models/gemini-3.7-flash-tts", "supportedGenerationMethods": gm},
             {"name": "models/gemini-embedding-001", "supportedGenerationMethods": ["embedContent"]},
             {"name": "models/gemini-3.7-pro", "supportedGenerationMethods": gm},
             {"name": "models/gemma-3-27b", "supportedGenerationMethods": gm}]
    assert pick_models(items) == ["gemini-3.7-flash", "gemini-3.5-flash", "gemini-flash-latest", "gemini-3.5-flash-lite",
                                  "gemini-3.8-flash-preview-09-2026"]


def test_auto_discovery_uses_models_list_and_caches():
    posts, gets = [], []

    def h(req):
        if req.method == "GET":
            gets.append(1)
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-3.7-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]}]})
        posts.append(str(req.url).split("models/")[1].split(":")[0])
        return ok([{"text": "jó"}])
    c = GeminiClient("KEY", None, client=httpx.AsyncClient(transport=httpx.MockTransport(h)))
    run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert posts == ["gemini-3.7-flash", "gemini-3.7-flash"] and len(gets) == 1  # a lista gyorsítótárazva


def test_discovery_failure_falls_back_to_defaults():
    from gemini import DEFAULT_MODELS

    def h(req):
        if req.method == "GET":
            return httpx.Response(500, text="boom")
        return ok([{"text": "jó"}])
    c = GeminiClient("KEY", None, client=httpx.AsyncClient(transport=httpx.MockTransport(h)))
    r = run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert r.model == DEFAULT_MODELS[0]


def test_exhausted_models_are_not_hammered_and_fail_fast():
    posts = []

    def h(req):
        posts.append(str(req.url).split("models/")[1].split(":")[0])
        return httpx.Response(429, text='{"error":{"message":"You exceeded your current quota","details":[{"retryDelay":"40s"}]}}')
    c = client_with(h)
    with pytest.raises(anthropic.RateLimitError) as e:
        run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert posts == ["m1", "m2"] and e.value.response.headers["retry-after"] == "41"
    with pytest.raises(anthropic.RateLimitError) as e2:  # a pihenő alatt a második hívás nem is megy ki a hálózatra
        run(c.messages.create(max_tokens=1000, messages=[{"role": "user", "content": "x"}]))
    assert posts == ["m1", "m2"] and int(e2.value.response.headers["retry-after"]) <= 41


def test_frugal_mode_only_with_gemini_without_claude(env):
    from config import load_settings
    env.setenv("GEMINI_API_KEY", "k")
    s = load_settings()
    assert s.frugal and s.search_minutes == 180 and s.autonomy_hours == 12 and s.decision_heartbeat_minutes == 120
    env.setenv("SEARCH_MINUTES", "30")
    assert load_settings().search_minutes == 30      # kézi beállítás felülír
    env.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    s2 = load_settings()
    assert not s2.frugal and s2.autonomy_hours == 6
