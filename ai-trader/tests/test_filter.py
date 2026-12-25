import asyncio
import json
import time

import pytest

from app import build
from brain import Brain, load_knowledge, rule_decision
from config import apply_risk_limits, exchange_symbol, load_settings
from indicators import analyze
from risk import MarketInfo, Portfolio, RiskGate
from tests.conftest import FakeClient, FakeMarket, synth_candles, text_response


def run(c):
    return asyncio.run(c)


@pytest.fixture
def fsettings(env):
    env.setenv("DECISION_MODE", "filter")
    return load_settings()


def test_limits_file_is_the_ceiling(fsettings, env):
    s = fsettings
    assert s.allowed_symbols == [] and s.decision_tf == "1d" and "4h" in s.context_tfs  # minden piac, napi jel
    assert (s.max_open_positions, s.max_trades_per_day, s.weekly_loss_limit, s.min_edge_cost_ratio) == (5, 5, 0.06, 3.0)
    env.setenv("RISK_PER_TRADE", "0.05")       # a környezeti változó nem emelheti a plafon fölé
    env.setenv("MAX_OPEN_POSITIONS", "10")
    s2 = load_settings()
    assert s2.risk_per_trade == 0.02 and s2.max_open_positions == 5
    env.setenv("RISK_PER_TRADE", "0.005")      # szigorítani lehet
    assert load_settings().risk_per_trade == 0.005
    assert exchange_symbol("BTCUSDT") == "BTC/USDT" and exchange_symbol("TSLA") == "TSLA"


def test_leverage_in_limits_is_rejected(fsettings, tmp_path):
    from config import ConfigError
    bad = tmp_path / "l.json"
    bad.write_text(json.dumps({"max_leverage": 3}))
    with pytest.raises(ConfigError):
        apply_risk_limits(fsettings, str(bad))


def _pf(**kw):
    base = dict(equity=10_000, cash=10_000, exposure=0, positions=[], day_start_equity=10_000, peak_equity=10_000,
                week_start_equity=10_000)
    base.update(kw)
    return Portfolio(**base)


@pytest.mark.parametrize("p,pf,why", [
    ({}, {"entries_today": 5}, "napi kötéskorlát"),
    ({}, {"equity": 9_300, "day_start_equity": 9_300}, "heti"),
    ({"take_profit": 100.5, "src": "manual"}, {}, "költségek"),  # kézi: az R/R-szabály nem fut, a költségkorlát igen
])
def test_hard_limits_block(fsettings, p, pf, why):
    g = RiskGate(fsettings)
    base = {"symbol": "BTC/USDT", "action": "OPEN_LONG", "confidence": 0.9, "stop_loss": 98, "take_profit": 106}
    src = p.pop("src", "ai")
    v = g.check_entry({**base, **p}, _pf(**pf), MarketInfo(100, time.time(), 1.0), src)
    assert not v.ok and why in v.reason, v.reason


def test_filter_can_only_shrink(fsettings):
    g = RiskGate(fsettings)
    base = {"symbol": "BTC/USDT", "action": "OPEN_LONG", "confidence": 0.9, "stop_loss": 98, "take_profit": 106}
    full = g.check_entry(base, _pf(), MarketInfo(100, time.time(), 1.0), "ai").order["notional"]
    half = g.check_entry({**base, "size_scale": 0.5}, _pf(), MarketInfo(100, time.time(), 1.0), "ai").order["notional"]
    more = g.check_entry({**base, "size_scale": 3}, _pf(), MarketInfo(100, time.time(), 1.0), "ai").order["notional"]
    assert half == pytest.approx(full / 2) and more == pytest.approx(full)  # növelni nem lehet


def test_daily_trend_filter_blocks_entries():
    tf = analyze(synth_candles(300, drift=0.004, seed=2))
    tf.update({"trend": "emelkedő", "breakout_up": True, "rsi": 60})
    assert rule_decision("BTC/USDT", tf, None, None, {"trend": "csökkenő"})["action"] == "HOLD"
    assert rule_decision("BTC/USDT", tf, None, None, {"trend": "emelkedő", "dist_ema200_atr": 2})["action"] == "OPEN_LONG"


def _entry_ctx():
    tf = analyze(synth_candles(300, drift=0.004, seed=2))
    tf.update({"trend": "emelkedő", "breakout_up": True, "rsi": 60})
    return {"now_utc": "x", "portfolio": {"positions": []},
            "markets": {"BTC/USDT": {"tf": tf, "context": {"1d": {"trend": "emelkedő", "dist_ema200_atr": 1}}, "forecast": None},
                        "ETH/USDT": {"tf": tf, "context": {"1d": {"trend": "emelkedő", "dist_ema200_atr": 1}}, "forecast": None}}}


class _LLM:
    def __init__(self, out=None, available=True, err=None):
        self.out, self.avail, self.err, self.calls = out, available, err, []

    def available(self, purpose):
        return (self.avail, "" if self.avail else "nincs kulcs")

    async def create(self, **kw):
        from llm import LLMResult
        self.calls.append(kw)
        if self.err:
            raise self.err
        return LLMResult(response=text_response(json.dumps(self.out)), cost_usd=0.0, model="m")


def test_filter_verdicts_applied():
    out = {"summary": "óvatos piac", "verdicts": [
        {"symbol": "BTC/USDT", "verdict": "CSOKKENT", "reduce_pct": 50, "reason": "Fed-döntés holnap"},
        {"symbol": "ETH/USDT", "verdict": "VETO", "reduce_pct": 100, "reason": "tőzsdecsőd-hír"}]}
    llm = _LLM(out)
    b = Brain(llm, "m", "low", mode="filter", knowledge=load_knowledge())
    data, meta = run(b.decide(_entry_ctx(), ["BTC/USDT", "ETH/USDT"]))
    d = {x["symbol"]: x for x in data["decisions"]}
    assert d["BTC/USDT"]["action"] == "OPEN_LONG" and d["BTC/USDT"]["size_scale"] == 0.5
    assert d["ETH/USDT"]["action"] == "HOLD" and "AI-vétó" in d["ETH/USDT"]["thesis"]
    assert "LLM-szűrője" in llm.calls[0]["system"]  # a tudásbázis a rendszerprompt
    assert meta["source"] == "filter" and len(meta["verdicts"]) == 2


def test_filter_error_means_veto_and_no_call_without_signal():
    from llm import LLMError
    b = Brain(_LLM(err=LLMError("429")), "m", "low", mode="filter", knowledge="k")
    data, meta = run(b.decide(_entry_ctx(), ["BTC/USDT", "ETH/USDT"]))
    assert all(x["action"] == "HOLD" for x in data["decisions"])  # hiba/időtúllépés → VÉTÓ (risk_limits.json)
    b2 = Brain(_LLM(available=False), "m", "low", mode="filter", knowledge="k")
    assert all(x["action"] == "HOLD" for x in run(b2.decide(_entry_ctx(), ["BTC/USDT"]))[0]["decisions"])
    quiet = _LLM({"summary": "", "verdicts": []})
    ctx = _entry_ctx()
    for m in ctx["markets"].values():
        m["context"]["1d"]["trend"] = "csökkenő"
    run(Brain(quiet, "m", "low", mode="filter").decide(ctx, ["BTC/USDT"]))
    assert quiet.calls == []  # jel nélkül nincs AI-hívás: az ingyenes keret kímélése


def test_engine_filter_mode_end_to_end(fsettings):
    async def go():
        def h(kw):
            payload = json.loads(kw["messages"][0]["content"])
            return text_response(json.dumps({"summary": "ok", "verdicts": [
                {"symbol": s["symbol"], "verdict": "ENGED", "reduce_pct": 0, "reason": "rendben"} for s in payload["signals"]]}))
        comps = build(fsettings, llm_client=FakeClient(h), market=FakeMarket(fsettings.symbols))
        eng = comps[4]
        await eng.start()
        await eng._market_step()
        await eng._sentinel_step()
        r = await eng.run_decision([{"reason": "manual", "urgent": True, "symbol": None, "detail": "", "ts": time.time()}])
        assert r["source"] == "filter"
        ev = eng.evaluation()
        assert ev["status"] in ("folyamatban", "megbukott", "átment") and "napok" in ev["checks"]
        rep = eng.daily_report(await eng.portfolio())
        assert "Napi összesítő" in rep and "BTC megtartása" in rep
        await eng.stop()
    run(go())


def test_allowed_list_still_enforced_when_set(fsettings):
    import dataclasses
    g = RiskGate(dataclasses.replace(fsettings, allowed_symbols=["BTC/USDT"]))
    v = g.check_entry({"symbol": "TSLA", "action": "OPEN_LONG", "confidence": 0.9, "stop_loss": 98, "take_profit": 106},
                      _pf(), MarketInfo(100, time.time(), 1.0), "ai")
    assert not v.ok and "engedélyezett" in v.reason


def _tsla_ctx():
    tf = {"price": 100.0, "atr": 2.0, "trend": "emelkedő", "breakout_up": True, "rsi": 60, "ema50": 95, "support": [98.0]}
    return {"markets": {"TSLA": {"tf": tf, "context": {"1d": {"trend": "emelkedő", "dist_ema200_atr": 3}}}}, "portfolio": {"positions": []}}


class _Gate:
    provider = "anthropic"

    def __init__(self, enabled, why):
        self.enabled, self.why = enabled, why

    def available(self, purpose):
        return False, self.why


def test_without_ai_key_the_rule_core_trades_but_ai_errors_still_veto():
    out, meta = run(Brain(_Gate(False, "nincs kulcs"), "m", "high", mode="filter").decide(_tsla_ctx(), ["TSLA"]))
    d = out["decisions"][0]
    assert d["action"] == "OPEN_LONG" and "size_scale" not in d and "szűrő nélkül" in d["thesis"]
    assert d["stop_loss"] == pytest.approx(92.0)  # 4×ATR, nem a közeli támasz alatt
    out, meta = run(Brain(_Gate(True, "elfogyott a keret"), "m", "high", mode="filter").decide(_tsla_ctx(), ["TSLA"]))
    assert out["decisions"][0]["action"] == "HOLD" and meta["verdicts"][0]["verdict"] == "VETO"


def test_signal_on_closed_market_waits_for_the_open(fsettings):
    async def go():
        comps = build(fsettings, llm_client=FakeClient(None), market=FakeMarket(fsettings.symbols))
        eng = comps[4]
        await eng.start()
        await eng._market_step()
        await eng._sentinel_step()

        async def signal(ctx, symbols):
            return ({"market_view": "", "decisions": [{"symbol": "BTC/USDT", "action": "OPEN_LONG", "confidence": 0.65, "thesis": "jel",
                                                       "stop_loss": None, "take_profit": None}]},
                    {"source": "filter", "model": None, "cost_usd": 0.0, "note": "", "verdicts": [], "ai_configured": False})
        eng.brain.decide = signal
        fresh = eng.prices["BTC/USDT"]["ts"]
        eng.prices["BTC/USDT"]["ts"] = time.time() - 3600
        before = len(eng.store.proposals(limit=50))
        r = await eng.run_decision([])
        assert r["results"][0]["status"] == "waiting" and len(eng.store.proposals(limit=50)) == before  # nincs elutasítás-szemét
        eng._triggers.clear()
        await eng._sentinel_step()  # friss ár érkezik: kinyitott
        assert fresh and any(t["reason"] == "open" and t["urgent"] for t in eng._triggers) and not eng._await_open
        await eng.stop()
    run(go())
