import json

import httpx
from fastapi.testclient import TestClient

from app import build, create_app
from llm import LLM
from openai_compat import CompatClient, parse, to_openai
from tests.conftest import FakeMarket

H = {"X-Requested-With": "axt"}


def compat(handler):
    return CompatClient("https://chat.test/v1", "m", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def answer(text=None, calls=None, finish="stop"):
    msg = {"role": "assistant", "content": text}
    if calls:
        msg["tool_calls"] = [{"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                             for i, (n, a) in enumerate(calls)]
    return httpx.Response(200, json={"model": "m", "choices": [{"message": msg, "finish_reason": finish}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 5}})


def test_message_conversion_roundtrip():
    resp = parse({"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "x1", "type": "function", "function": {"name": "get_portfolio", "arguments": "{}"}}]},
        "finish_reason": "tool_calls"}]}, "m")
    assert resp.stop_reason == "tool_use" and resp.content[0].name == "get_portfolio"
    msgs = [{"role": "user", "content": "szia"}, {"role": "assistant", "content": resp.content},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x1", "content": '{"equity": 1}'}]}]
    out = to_openai(msgs, [{"type": "text", "text": "rendszer"}])
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool"]
    assert out[2]["tool_calls"][0]["function"]["name"] == "get_portfolio" and out[3]["tool_call_id"] == "x1"
    # a kulcs nélküli sáv reklámfarka levágva
    assert parse({"choices": [{"message": {"content": "Válasz.\n\n---\n🌸 Ad 🌸\nvegyél"}}]}, "m").content[0].text == "Válasz."


def chat_app(settings, handler):
    comps = build(settings, market=FakeMarket(settings.symbols))
    comps[1].enabled = False  # a fő (döntési) AI nem elérhető
    chat = comps[5]
    chat_llm = LLM(comps[0], True, 1.0, lambda: 0.0, fallbacks=False, client=compat(handler))
    chat.chain = [(chat_llm, "m")]
    return comps, TestClient(create_app(settings, comps), base_url="https://testserver")


def test_chat_uses_free_chat_ai_with_live_context_and_tools(settings):
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        if len(seen) == 1:
            return answer(calls=[("get_portfolio", {})], finish="tool_calls")
        return answer("A 4 órás trend kitörésénél lépek be, 2×ATR stoppal.")

    comps, c = chat_app(settings, handler)
    with c:
        c.post("/api/login", json={"password": "titok-123"})
        r = c.post("/api/chat", json={"message": "Mi alapján lépsz be és ki?"}, headers=H).json()
    assert r["text"].startswith("A 4 órás") and r["tools"] == ["get_portfolio"]
    first = seen[0]["messages"]
    assert first[0]["role"] == "system" and "ÉLŐ ADATOK" in first[-1]["content"] and "STRATÉGIA" in first[-1]["content"]
    assert seen[1]["messages"][-1]["role"] == "tool"  # az eszköz eredménye visszament
    assert comps[0].chat_history(2)[-1]["meta"]["ai"] == "pollinations"


def test_chat_falls_back_to_strategy_answer_when_no_ai(settings):
    comps, c = chat_app(settings, lambda req: httpx.Response(500, text="hiba"))
    with c:
        c.post("/api/login", json={"password": "titok-123"})
        r = c.post("/api/chat", json={"message": "Na hallod mi alapján lépsz be és lépsz ki a piacból"}, headers=H).json()
    assert "BELÉPÉS" in r["text"] and "KILÉPÉS" in r["text"] and "Stop-loss" in r["text"]


def test_fit_keeps_question_within_free_limit():
    from openai_compat import fit
    hist = [{"role": "user" if i % 2 == 0 else "assistant", "content": "régi üzenet " * 200} for i in range(10)]
    q = {"role": "user", "content": "[ÉLŐ ADATOK]\n" + "adat " * 2000 + "\n\n[A TULAJDONOS KÉRDÉSE]\nMi az a short squeeze?"}
    msgs = [{"role": "system", "content": "rendszer " * 400}] + hist + [q]
    out = fit(msgs, 3000, 15000)
    assert len(json.dumps(out, ensure_ascii=False)) + 3000 <= 15000
    assert out[0]["role"] == "system" and out[-1]["content"].endswith("Mi az a short squeeze?")


def test_free_limit_is_waited_out_then_answered(settings, monkeypatch):
    import openai_compat
    monkeypatch.setattr(openai_compat.CompatMessages, "MAX_WAIT_S", 2)
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(402, json={"error": {"code": "FREE_LIMIT", "message": "Free limit reached: Retry after 1s"}})
        return answer("Kész.")

    comps, c = chat_app(settings, handler)
    with c:
        c.post("/api/login", json={"password": "titok-123"})
        assert c.post("/api/chat", json={"message": "szia"}, headers=H).json()["text"] == "Kész."
        assert c.get("/api/ai/check").json()["chain"][0]["ok"] is True


def test_waits_ahead_for_free_window_and_reports_countdown(settings):
    import asyncio
    import time as _t
    comps, c = chat_app(settings, lambda req: answer("ok"))
    chat = comps[5]
    m = chat.chain[0][0].client.messages
    m.next_ok_at = _t.time() + 2  # az előző válasz óta még nem telt le az ablak

    async def go():
        task = asyncio.create_task(m.create(messages=[{"role": "user", "content": "x"}], max_tokens=100))
        await asyncio.sleep(0.3)
        mid = chat.status()["wait_s"]
        await task
        return mid
    assert asyncio.run(go()) >= 1 and chat.status()["wait_s"] == 0


def test_gemini_not_in_chat_chain_and_analysis_runs_in_background(settings, monkeypatch):
    import asyncio
    monkeypatch.setenv("GEMINI_API_KEY", "abc")
    monkeypatch.setenv("CHAT_AI", "on")
    from config import load_settings
    s = load_settings()
    comps = build(s, market=FakeMarket(s.symbols))
    chat = comps[5]
    assert [l.provider for l, _ in chat.chain] == ["freepool"]  # a Gemini-keret a döntéseké
    assert chat.engine.brain.fallback is chat.chain[0][0]  # az AI-szűrő tartaléka is a készlet

    async def go():
        r = await chat._run("run_analysis", {}, [])
        again = await chat._run("run_analysis", {}, [])
        await chat._bg
        return r, again
    r, again = asyncio.run(go())
    assert r["started"] is True and "Már fut" in again["info"]


def test_sentinel_small_absolute_dip_is_not_emergency_exit():
    import numpy as np
    from sentinel import assess
    rng = np.random.default_rng(1)
    px = 100 + np.cumsum(rng.normal(0, 0.01, 120))  # nagyon nyugodt piac
    candles = [[i * 60000, p, p + 0.005, p - 0.005, p, 1000.0] for i, p in enumerate(px)]
    last = px[-1] * (1 - 0.009)  # -0,9%: sok szigma, de kis abszolút esés
    alert, _ = assess(candles, last, 3.5, 0.03, 3.5)
    assert alert is not None and alert.severity == "warn"
    alert2, _ = assess(candles, px[-1] * (1 - 0.06), 3.5, 0.03, 3.5)
    assert alert2.severity == "severe"


def test_trump_post_is_triaged_instantly_and_triggers(settings):
    import time as _t
    from news import is_trump
    comps = build(settings, market=FakeMarket(settings.symbols))
    store, engine = comps[0], comps[4]
    now = _t.time()
    store.add_news("u1", "Trump – Truth Social posztok", "We will put a 50% Tariff on all goods coming from China, starting Monday!",
                   None, "", now - 60, 0.5)
    store.add_news("u2", "Trump – Truth Social posztok", "Congratulations to the Great John Wayne airport supporters, very nice",
                   None, "", now - 60, 0.5)
    urgent = engine.news.trump_fast()
    assert [u["title"][:20] for u in urgent] == ["We will put a 50% Ta"]
    assert is_trump("CNBC", "President Trump says the Fed must cut rates")
    assert engine.news.trump_recent(24, 5)[0]["source"].startswith("Trump")
