import asyncio
import time

from lab import DAY, ORDER, Lab, momentum_pick, phase_of, revert_entry, revert_exit, rsi
from store import Store


def rows_from(closes, end=None):
    end = end or time.time() - 1.5 * DAY  # az utolsó gyertya már lezárt
    n = len(closes)
    return [[(end - (n - 1 - i) * DAY) * 1000, c, c * 1.01, c * 0.99, c, 1000.0] for i, c in enumerate(closes)]


class FakeMarket:
    def __init__(self, series):
        self.series = series

    async def ohlcv(self, symbol, tf, limit=500, closed_only=True):
        if symbol not in self.series:
            raise RuntimeError("nincs ilyen")
        return rows_from(self.series[symbol])


def test_indicators_and_rules():
    up = [100 * 1.002 ** i for i in range(300)]
    down = [100 * 0.998 ** i for i in range(300)]
    assert momentum_pick({"A": up, "B": down}) == ["A"]
    dip = up[:-3] + [up[-4] * 0.97, up[-4] * 0.94, up[-4] * 0.92]
    assert rsi(dip, 2) < 10 and revert_entry(dip)
    assert not revert_entry(down)
    assert revert_exit(up)
    assert phase_of(0, 0)[0] == 0 and phase_of(0, 21 * DAY)[0] == 1 and phase_of(0, 500 * DAY)[0] == len(ORDER) - 1


def test_full_trial_cycle():
    up = [100 * 1.003 ** i for i in range(300)]
    dip = up[:-3] + [up[-4] * 0.97, up[-4] * 0.94, up[-4] * 0.92]
    series = {"SPY": up, "QQQ": up, "BTC/USDT": up, "NVDA": dip}
    store = Store(":memory:")
    notes = []
    eq = {"main": 10000.0}

    async def main_eq():
        return eq["main"]

    news = {"QQQ": {"impact": 0.8, "sentiment": 0.6, "title": "Nasdaq rally"}}
    lab = Lab(store, FakeMarket(series), lambda m, **k: notes.append(m), main_equity=main_eq,
              meme_equity=lambda: 1000.0, news_fn=lambda: (news, False))
    asyncio.run(lab.tick())                       # első indulás: elindítja a próbaidőt
    st = lab.state()
    assert st["started"] and st["active"] == "trend" and st["phase"] == 0
    mom = {p["symbol"] for p in lab.positions("momentum")}
    assert {"SPY", "QQQ", "BTC/USDT"} <= mom      # emelkedő piacok a momentumban
    assert [p["symbol"] for p in lab.positions("revert")] == ["NVDA"]   # túladott, emelkedő trendben
    assert [p["symbol"] for p in lab.positions("news")] == ["QQQ"]      # erős pozitív hír, trend felett
    # 25 nappal később: új szakasz, értesítés; a fő bot 5%-ot hozott
    store.set("lab_start", time.time() - 25 * DAY)
    eq["main"] = 10500.0
    lab.feeds.clear()
    series["NVDA"] = dip + [up[-1] * 1.05]        # visszapattant: a visszarendeződés eladja
    asyncio.run(lab.step())
    assert lab.positions("revert") == []
    st = lab.state()
    assert st["active"] == "momentum" and any("2. szakasz" in n for n in notes)
    trend = next(s for s in st["strategies"] if s["key"] == "trend")
    assert abs(trend["ret"] - 0.05) < 1e-9
    assert st["board"][0]["key"] in ORDER
    # piaci pánik: a hír-stratégia mindent zár
    lab.news_fn = lambda: ({}, True)
    asyncio.run(lab.step())
    assert lab.positions("news") == []
    # 100 nap után győztes-hirdetés egyszer
    store.set("lab_start", time.time() - 101 * DAY)
    asyncio.run(lab.step())
    asyncio.run(lab.step())
    assert sum("Vége a 100 napos" in n for n in notes) == 1 and lab.state()["done"]
