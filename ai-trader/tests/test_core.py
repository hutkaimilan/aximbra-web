import numpy as np
import pytest

from config import ConfigError, load_settings
from forecast import Logit, auc, make_forecaster
from indicators import analyze, ema, rsi
from news import keyword_sentiment, news_uid, prefilter_score
from risk import MarketInfo, Portfolio, RiskGate
from search import parse_digest
from sentinel import assess
from brain import rule_decision, validate
from tests.conftest import synth_candles
import time


def test_config_rejects_live_without_confirmation(env):
    env.setenv("TRADING_MODE", "live")
    env.setenv("EXCHANGE_API_KEY", "k")
    env.setenv("EXCHANGE_API_SECRET", "s")
    with pytest.raises(ConfigError):
        load_settings()
    env.setenv("LIVE_TRADING_CONFIRM", "I_UNDERSTAND_REAL_MONEY")
    s = load_settings()
    assert s.is_live and s.max_order_usd == 1000


def test_config_rejects_dangerous_risk(env):
    env.setenv("RISK_PER_TRADE", "0.5")
    with pytest.raises(ConfigError):
        load_settings()


def test_config_rejects_mixed_quotes(env):
    env.setenv("SYMBOLS", "BTC/USDT,ETH/EUR")
    with pytest.raises(ConfigError):
        load_settings()


def test_indicators_basic():
    c = np.full(100, 50.0)
    assert np.allclose(ema(c, 20), 50.0)
    r = rsi(np.linspace(1, 100, 100))
    assert r[-1] > 95
    a = analyze(synth_candles(300))
    for k in ("price", "rsi", "atr", "trend", "support", "resistance", "squeeze"):
        assert k in a
    assert 0 <= a["rsi"] <= 100


def test_auc_known_values():
    y = np.array([0, 0, 1, 1])
    assert auc(y, np.array([0.1, 0.2, 0.8, 0.9])) == 1.0
    assert auc(y, np.array([0.9, 0.8, 0.2, 0.1])) == 0.0
    assert auc(y, np.array([0.5, 0.5, 0.5, 0.5])) == 0.5


def test_logit_learns_separable_signal():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(800, 3))
    y = (X[:, 0] + 0.3 * rng.normal(size=800) > 0).astype(float)
    p = Logit().fit(X[:600], y[:600]).predict(X[600:])
    assert auc(y[600:], p) > 0.9


def test_forecaster_outputs_probabilities():
    fc = make_forecaster().predict(synth_candles(600, seed=3))
    assert fc["available"]
    for k in ("up", "crash", "pump"):
        t = fc["targets"][k]
        assert 0 <= t["p"] <= 1 and 0 <= t["base_rate"] <= 1
    assert fc["range_1sigma"][0] < fc["range_1sigma"][1]


def test_forecaster_short_history_is_unavailable():
    assert make_forecaster().predict(synth_candles(150))["available"] is False


def _pf(**kw):
    base = dict(equity=10_000, cash=10_000, exposure=0, positions=[], day_start_equity=10_000, peak_equity=10_000)
    base.update(kw)
    return Portfolio(**base)


def test_risk_sizing_and_caps(settings):
    g = RiskGate(settings)
    mi = MarketInfo(price=100, price_ts=time.time(), atr=1.0)
    v = g.check_entry({"symbol": "BTC/USDT", "action": "OPEN_LONG", "confidence": 0.8, "stop_loss": 98, "take_profit": 106},
                      _pf(), mi, "ai")
    assert v.ok
    # 1% kockázat / 2% stop = 5000 névérték, de a pozíciókorlát 25% = 2500
    assert v.order["notional"] == pytest.approx(2500)
    assert v.order["risk_usd"] <= 100 + 1e-9


@pytest.mark.parametrize("patch,why", [
    ({"confidence": 0.3}, "meggyőződés"),
    ({"stop_loss": 101}, "rossz oldalon"),
    ({"stop_loss": None}, "stop-loss"),
    ({"take_profit": 100.5}, "nyereség/kockázat"),
])
def test_risk_blocks_bad_ai_entries(settings, patch, why):
    g = RiskGate(settings)
    p = {"symbol": "BTC/USDT", "action": "OPEN_LONG", "confidence": 0.8, "stop_loss": 98, "take_profit": 106, **patch}
    v = g.check_entry(p, _pf(), MarketInfo(100, time.time(), 1.0), "ai")
    assert not v.ok and why in v.reason


def test_risk_blocks_on_state(settings):
    g = RiskGate(settings)
    p = {"symbol": "BTC/USDT", "action": "OPEN_LONG", "confidence": 0.9, "stop_loss": 98, "take_profit": 106}
    mi = MarketInfo(100, time.time(), 1.0)
    assert "vészfék" in g.check_entry(p, _pf(halted=True), mi, "ai").reason
    assert "napi" in g.check_entry(p, _pf(equity=9_600), mi, "ai").reason
    assert "elavult" in g.check_entry(p, _pf(), MarketInfo(100, time.time() - 600, 1.0), "ai").reason
    assert "short" in g.check_entry({**p, "action": "OPEN_SHORT", "stop_loss": 102, "take_profit": 94}, _pf(), mi, "ai").reason
    pos = {"id": 1, "symbol": "BTC/USDT", "side": "long", "stop": 95, "qty": 1, "entry_price": 100}
    assert "már van" in g.check_entry(p, _pf(positions=[pos]), mi, "ai").reason


def test_risk_adjust_only_tightens(settings):
    g = RiskGate(settings)
    pos = {"id": 1, "symbol": "BTC/USDT", "side": "long", "stop": 95, "qty": 1, "entry_price": 100}
    mi = MarketInfo(100, time.time(), 1.0)
    assert not g.check_adjust({"symbol": "BTC/USDT", "stop_loss": 90}, _pf(positions=[pos]), mi).ok
    v = g.check_adjust({"symbol": "BTC/USDT", "stop_loss": 97}, _pf(positions=[pos]), mi)
    assert v.ok and v.order["stop"] == 97


def test_sentinel_detects_crash_and_pump():
    rows = synth_candles(120, 60, 100, drift=0, vol=0.0008, seed=5)
    last = rows[-1][4]
    alert, stats = assess(rows, last * 0.96, 3.5, 0.03, 3.5)
    assert alert and alert.kind == "crash"
    alert, _ = assess(rows, last * 1.03, 3.5, 0.03, 3.5)
    rows2 = [r[:5] + [r[5] * (5 if i > 115 else 1)] for i, r in enumerate(rows)]
    alert, _ = assess(rows2, last * 1.03, 3.5, 0.03, 3.5)
    assert alert and alert.kind == "pump"
    alert, _ = assess(rows, last, 3.5, 0.03, 3.5)
    assert alert is None


def test_news_prefilter_and_dedup():
    s, hits = prefilter_score("Bitcoin plunges as SEC sues major exchange", ["BTC", "ETH"])
    assert s >= 0.9 and hits == ["BTC"]
    assert prefilter_score("Local bakery wins award", ["BTC"])[0] == 0
    assert news_uid("Fed cuts rates!") == news_uid("fed cuts rates")
    assert keyword_sentiment("Bitcoin crash after hack") < 0 < keyword_sentiment("Bitcoin rally to record")


def test_search_digest_parsing():
    txt = 'pontok\n```json\n{"bias": {"BTC": 2, "XYZ": 1}, "risk_level": "high", "key_events": ["a"]}\n```'
    d = parse_digest(txt, ["BTC"])
    assert d["bias"] == {"BTC": 1.0} and d["risk_level"] == "high"
    assert parse_digest("nincs json", ["BTC"])["risk_level"] == "unknown"


def test_brain_validate_cleans_output():
    raw = {"market_view": "x", "risk_regime": "weird", "lessons": ["l1", ""], "decisions": [
        {"symbol": "btc/usdt", "action": "OPEN_LONG", "confidence": 3, "stop_loss": 90, "take_profit": 120,
         "scenarios": [{"name": "bull", "probability": 2, "target_price": 1, "path": ""},
                       {"name": "bear", "probability": 2, "target_price": 1, "path": ""}]},
        {"symbol": "DOGE/USDT", "action": "OPEN_LONG"},
        {"symbol": "BTC/USDT", "action": "CLOSE"},
    ]}
    out = validate(raw, ["BTC/USDT", "ETH/USDT"])
    assert out["risk_regime"] == "normal" and out["lessons"] == ["l1"]
    syms = [d["symbol"] for d in out["decisions"]]
    assert syms == ["BTC/USDT", "ETH/USDT"]
    btc = out["decisions"][0]
    assert btc["confidence"] == 1.0 and btc["action"] == "OPEN_LONG"
    assert sum(s["probability"] for s in btc["scenarios"]) == pytest.approx(1.0)
    assert out["decisions"][1]["action"] == "HOLD"


def test_rule_decision_exits_on_trend_break():
    tf = analyze(synth_candles(300, drift=-0.003, seed=9))
    pos = {"side": "long", "symbol": "BTC/USDT"}
    assert rule_decision("BTC/USDT", tf, None, pos)["action"] in ("CLOSE", "HOLD")
    assert rule_decision("BTC/USDT", None, None, None)["action"] == "HOLD"


def _ar_candles(n=1000, phi=0.35, seed=0):
    """Önkorrelált hozamok: van valódi, kihasználható minta."""
    rng = np.random.default_rng(seed)
    r, p, rows, t0 = 0.0, 100.0, [], 1_700_000_000_000
    for i in range(n):
        r = phi * r + rng.normal(0, 0.006)
        o, p = p, p * float(np.exp(r))
        rows.append([t0 + i * 3_600_000, o, max(o, p) * 1.001, min(o, p) * 0.999, p, 1000 + rng.random() * 100])
    return rows


def test_forecaster_no_false_edge_on_random_walk():
    labels = [make_forecaster().predict(synth_candles(1000, seed=s + 40))["targets"]["up"]["quality"] for s in range(6)]
    assert labels.count("mérhető előny") == 0


def test_forecaster_finds_real_pattern():
    t = make_forecaster().predict(_ar_candles(n=3000, phi=0.6))["targets"]["up"]
    assert t["oos_auc"] > 0.6 and t["quality"] == "mérhető előny"
