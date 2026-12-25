"""Visszateszt: a szabályalapú stratégia + előrejelző szűrő a múltbeli gyertyákon.

    python backtest.py BTC/USDT ETH/USDT --tf 1h --bars 3000 --exchange binance

Fontos korlát: a Claude-döntéseket nem lehet becsületesen visszatesztelni, mert a modell a múltbeli
időszak egy részét a tanítóadatából ismeri (előretekintési torzítás). Ezért az AI-t papírkereskedéssel,
előre haladva kell mérni; ez a szkript a tartalékstratégiát és az előrejelzőt méri.
Belépés a jelzés utáni gyertya nyitóárán (nincs előretekintés), díj és csúszás mindkét oldalon,
egy gyertyán belül a stopot vesszük előre (óvatos feltevés).
"""
from __future__ import annotations

import argparse
import asyncio
import math

from brain import rule_decision
from forecast import make_forecaster
from indicators import analyze
from market import Market, make_exchange

WINDOW = 500
FC_BARS = 3000  # az előrejelző tanulóablaka (egyezik az engine HISTORY_BARS értékével)


def simulate(rows: list[list[float]], risk: float = 0.01, max_pos: float = 0.25, fee: float = 0.001,
             slip: float = 0.0005, trail_atr: float = 2.5, retrain_every: int = 24,
             daily_rows: list[list[float]] | None = None, start_at: int | None = None,
             tp_mult: float = 2.5, breakeven_atr: float = 1.5, stop_atr: float = 4.0) -> dict:
    fc_model = make_forecaster()
    equity, cash = 10_000.0, 10_000.0
    pos = None
    trades, curve = [], []
    fc, fc_at = None, -10**9
    start = max(WINDOW, start_at or 0)
    for i in range(start, len(rows) - 1):
        o, h, l, c = rows[i][1:5]
        if pos:
            pos["hw"] = max(pos["hw"], h)
            exit_px = None
            if l <= pos["stop"]:
                exit_px, why = min(o, pos["stop"]), "stop"
            elif h >= pos["tp"]:
                exit_px, why = max(o, pos["tp"]), "cél"
            if exit_px is not None:
                px = exit_px * (1 - slip)
                cash += pos["qty"] * px * (1 - fee)
                pnl = pos["qty"] * (px - pos["entry"]) - pos["qty"] * (px + pos["entry"]) * fee
                trades.append({"pnl": pnl, "r": pnl / pos["risk"] if pos["risk"] else 0, "why": why, "bars": i - pos["i"]})
                pos = None
        window = rows[i - WINDOW + 1:i + 1]
        tf = analyze(window[-300:])
        if i - fc_at >= retrain_every:
            fc, fc_at = fc_model.predict(rows[max(0, i - FC_BARS + 1):i + 1]), i  # mint élesben: hosszú tanulóablak
        if pos:
            atr = tf["atr"]
            if pos["hw"] - pos["entry"] >= breakeven_atr * atr and pos["stop"] < pos["entry"]:
                pos["stop"] = pos["entry"] * (1 + 2 * fee)
            trail = pos["hw"] - trail_atr * atr
            if pos["hw"] - pos["entry"] >= 2 * atr and trail > pos["stop"]:
                pos["stop"] = trail
        daily = None
        if daily_rows is not None:
            cut = [r for r in daily_rows if r[0] + 86_400_000 <= rows[i][0] + 1]  # csak lezárt napi gyertyák (nincs előretekintés)
            if len(cut) >= 60:
                daily = analyze(cut[-250:])
        d = rule_decision("X", tf, fc, {"side": "long"} if pos else None, daily, tp_mult, stop_atr)
        nxt_open = rows[i + 1][1]
        if pos and d["action"] == "CLOSE":
            px = nxt_open * (1 - slip)
            cash += pos["qty"] * px * (1 - fee)
            pnl = pos["qty"] * (px - pos["entry"]) - pos["qty"] * (px + pos["entry"]) * fee
            trades.append({"pnl": pnl, "r": pnl / pos["risk"] if pos["risk"] else 0, "why": "jelzés", "bars": i - pos["i"]})
            pos = None
        elif not pos and d["action"] == "OPEN_LONG":
            entry = nxt_open * (1 + slip)
            dist = entry - d["stop_loss"]
            if dist > 0:
                notional = min(equity * risk / dist * entry, equity * max_pos, cash / (1 + fee))
                qty = notional / entry
                cash -= notional * (1 + fee)
                pos = {"qty": qty, "entry": entry, "stop": d["stop_loss"], "tp": entry + tp_mult * dist, "hw": entry,
                       "risk": qty * dist, "i": i}
        equity = cash + (pos["qty"] * c if pos else 0)
        curve.append(equity)
    if pos:
        cash += pos["qty"] * rows[-1][4] * (1 - fee)
        equity = cash
    peak, mdd = -math.inf, 0.0
    for e in curve:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    wins = [t for t in trades if t["pnl"] > 0]
    bh = rows[-1][4] / rows[start][4] - 1
    return {
        "bars": len(rows) - start, "trades": len(trades),
        "win_rate": round(len(wins) / len(trades), 3) if trades else None,
        "avg_r": round(sum(t["r"] for t in trades) / len(trades), 3) if trades else None,
        "return": round(equity / 10_000 - 1, 4), "max_drawdown": round(mdd, 4), "buy_and_hold": round(bh, 4),
        "exits": {k: sum(1 for t in trades if t["why"] == k) for k in ("stop", "cél", "jelzés")},
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="+")
    ap.add_argument("--tf", default="1h")
    ap.add_argument("--bars", type=int, default=3000)
    ap.add_argument("--exchange", default="binance")
    a = ap.parse_args()
    m = Market(a.exchange, make_exchange(a.exchange))
    try:
        for sym in a.symbols:
            rows = await m.history(sym, a.tf, a.bars + WINDOW)
            if len(rows) < WINDOW + 100:
                print(f"{sym}: kevés adat ({len(rows)})")
                continue
            r = simulate(rows)
            print(f"\n{sym} {a.tf}, {r['bars']} gyertya")
            for k, v in r.items():
                print(f"  {k:>14}: {v}")
    finally:
        await m.close()


if __name__ == "__main__":
    asyncio.run(main())
