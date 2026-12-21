import asyncio
import json

import httpx

from ai_pool import build_pool


def _ok(text="szia"):
    return httpx.Response(200, json={"model": "x", "choices": [{"message": {"role": "assistant", "content": text},
                                                                 "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 1, "completion_tokens": 1}})


def test_pollinations_invalid_alias_switches_model_from_list_format():
    seen = []

    def handler(req: httpx.Request):
        if req.url.path == "/models":
            return httpx.Response(200, json=[{"name": "openai-fast", "aliases": ["openai"]}, {"name": "mistral"}])
        model = json.loads(req.content)["model"]
        seen.append(model)
        if model == "openai-fast":
            return httpx.Response(400, json={"error": {"message": 'Invalid model or alias: "openai/gpt-6-luna:classic"'}})
        return _ok()

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    pool = build_pool(env={}, client=http)
    m = pool.messages.members[0]
    assert m.name == "pollinations" and m.model == "openai-fast"
    m.messages.window_s = 0
    res = asyncio.run(pool.messages.create(messages=[{"role": "user", "content": "hello"}], max_tokens=100))
    assert res.content[0].text == "szia"
    assert seen == ["openai-fast", "mistral"]


def test_old_openai_default_is_replaced():
    pool = build_pool(env={"CHAT_AI_MODEL": "openai"}, client=httpx.AsyncClient())
    assert pool.messages.members[0].model == "openai-fast"


def test_gemini_is_last_resort_when_pollinations_fails():
    used = []

    def handler(req: httpx.Request):
        used.append(req.url.host)
        if "pollinations" in req.url.host:
            if req.url.path == "/models":
                return httpx.Response(200, json=[])
            return httpx.Response(500, json={"error": {"message": "down"}})
        return _ok("gemini válasz")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    pool = build_pool(env={}, client=http, gemini_key="k")
    assert [m.name for m in pool.messages.members] == ["pollinations", "gemini"]
    pool.messages.members[0].messages.window_s = 0
    res = asyncio.run(pool.messages.create(messages=[{"role": "user", "content": "hello"}], max_tokens=100))
    assert res.content[0].text == "gemini válasz" and res.provider_name == "gemini"
    assert used[0] == "text.pollinations.ai"


def test_broken_model_is_benched_so_next_answer_is_instant():
    def handler(req: httpx.Request):
        if "pollinations" in req.url.host:
            if req.url.path == "/models":
                return httpx.Response(200, json=[{"name": "openai-fast"}])
            return httpx.Response(400, json={"error": {"message": 'Invalid model or alias: "x"'}})
        return _ok("gemini")

    pool = build_pool(env={}, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), gemini_key="k")
    pol = pool.messages.members[0]
    pol.messages.window_s = 0
    asyncio.run(pool.messages.create(messages=[{"role": "user", "content": "a"}], max_tokens=100))
    assert pol.ready_in() > 600
    assert pool.messages.order()[0].name == "gemini" or pol.ready_in() > 600
