"""Technikai mutatók és a gyertyákból kiolvasható helyzetkép (numpy, külső függőség nélkül)."""
from __future__ import annotations

import math

import numpy as np


def arrays(ohlcv: list[list[float]]) -> tuple[np.ndarray, ...]:
    a = np.asarray(ohlcv, dtype=float)
    if a.ndim != 2 or a.shape[1] < 6:
        raise ValueError("OHLCV: [ts, open, high, low, close, volume] sorokat várok")
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5]


def ema(x: np.ndarray, n: int) -> np.ndarray:
    out = np.empty_like(x, dtype=float)
    if len(x) == 0:
        return out
    alpha = 2.0 / (n + 1.0)
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = alpha * x[i] + (1 - alpha) * out[i - 1]
    return out


def wilder(x: np.ndarray, n: int) -> np.ndarray:
    out = np.empty_like(x, dtype=float)
    if len(x) == 0:
        return out
    alpha = 1.0 / n
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = alpha * x[i] + (1 - alpha) * out[i - 1]
    return out


def rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    d = np.diff(c, prepend=c[0])
    up = wilder(np.clip(d, 0, None), n)
    dn = wilder(np.clip(-d, 0, None), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = np.where(dn > 0, up / dn, np.inf)
    return np.where(np.isinf(rs), 100.0, 100.0 - 100.0 / (1.0 + rs))


def true_range(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:
    prev = np.concatenate([[c[0]], c[:-1]])
    return np.maximum.reduce([h - l, np.abs(h - prev), np.abs(l - prev)])


def atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:
    return wilder(true_range(h, l, c), n)


def macd(c: np.ndarray, fast: int = 12, slow: int = 26, sig: int = 9) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    line = ema(c, fast) - ema(c, slow)
    signal = ema(line, sig)
    return line, signal, line - signal


def rolling(x: np.ndarray, n: int, fn) -> np.ndarray:
    out = np.full(len(x), np.nan)
    for i in range(n - 1, len(x)):
        out[i] = fn(x[i - n + 1:i + 1])
    return out


def bollinger(c: np.ndarray, n: int = 20, k: float = 2.0):
    mid = rolling(c, n, np.mean)
    sd = rolling(c, n, np.std)
    upper, lower = mid + k * sd, mid - k * sd
    with np.errstate(divide="ignore", invalid="ignore"):
        width = (upper - lower) / mid
        pctb = (c - lower) / (upper - lower)
    return mid, upper, lower, width, pctb


def log_returns(c: np.ndarray) -> np.ndarray:
    r = np.zeros_like(c)
    r[1:] = np.log(c[1:] / c[:-1])
    return r


def correlation(a: list[list[float]], b: list[list[float]], n: int = 60, bucket_ms: int = 86_400_000) -> float | None:
    """Két gyertyasor utolsó n közös hozamának korrelációja (naponta illesztve); None, ha kevés a közös adat."""
    pa, pb = ({int(r[0] // bucket_ms): r[4] for r in rows} for rows in (a, b))
    days = sorted(set(pa) & set(pb))[-(n + 1):]
    if len(days) < 30:
        return None
    x, y = (np.diff(np.log([p[d] for d in days])) for p in (pa, pb))
    if x.std() == 0 or y.std() == 0:
        return None
    return float(np.corrcoef(x, y)[0, 1])


def pivots(h: np.ndarray, l: np.ndarray, w: int = 3, lookback: int = 150) -> tuple[list[float], list[float]]:
    """Fraktál-csúcsok és -aljak: egyszerű ellenállás- és támaszszintek."""
    highs, lows = [], []
    start = max(w, len(h) - lookback)
    for i in range(start, len(h) - w):
        if h[i] == max(h[i - w:i + w + 1]):
            highs.append(float(h[i]))
        if l[i] == min(l[i - w:i + w + 1]):
            lows.append(float(l[i]))
    return highs, lows


def _f(x: float, nd: int = 6) -> float | None:
    if x is None or not math.isfinite(float(x)):
        return None
    return round(float(x), nd)


def analyze(ohlcv: list[list[float]]) -> dict:
    """Lezárt gyertyák helyzetképe. Legalább 60 gyertya kell; 200 felett teljes (EMA200)."""
    if len(ohlcv) < 60:
        raise ValueError(f"kevés gyertya az elemzéshez: {len(ohlcv)}")
    _, o, h, l, c, v = arrays(ohlcv)
    price = float(c[-1])
    e20, e50 = ema(c, 20), ema(c, 50)
    e200 = ema(c, 200) if len(c) >= 200 else np.full_like(c, np.nan)
    r = rsi(c)
    a = atr(h, l, c)
    _, _, hist = macd(c)
    _, bb_up, bb_lo, bb_w, pctb = bollinger(c)
    lr = log_returns(c)
    vol_now = float(np.std(lr[-24:])) if len(lr) >= 24 else float("nan")
    vol_long = float(np.std(lr[-120:])) if len(lr) >= 120 else float(np.std(lr))
    w_valid = bb_w[-120:][~np.isnan(bb_w[-120:])]
    width_rank = float((w_valid < bb_w[-1]).mean()) if len(w_valid) > 10 else None
    logv = np.log(np.maximum(v, 1e-12))
    vz = float((logv[-1] - logv[-49:-1].mean()) / (logv[-49:-1].std() + 1e-9)) if len(v) > 50 else 0.0
    high20 = float(h[-21:-1].max())
    low20 = float(l[-21:-1].min())
    high50 = float(h[-50:].max())
    piv_h, piv_l = pivots(h, l)
    res = sorted([x for x in piv_h if x > price])[:2]
    sup = sorted([x for x in piv_l if x < price], reverse=True)[:2]

    stack_up = e20[-1] > e50[-1] and (np.isnan(e200[-1]) or e50[-1] > e200[-1])
    stack_dn = e20[-1] < e50[-1] and (np.isnan(e200[-1]) or e50[-1] < e200[-1])
    trend = "emelkedő" if stack_up and price > e50[-1] else "csökkenő" if stack_dn and price < e50[-1] else "oldalazó"

    def pct(n: int) -> float | None:
        return _f(c[-1] / c[-1 - n] - 1, 5) if len(c) > n else None

    atr_v = float(a[-1])
    return {
        "price": _f(price, 8),
        "ts": int(ohlcv[-1][0]),
        "ret": {"1": pct(1), "6": pct(6), "24": pct(24), "72": pct(72)},
        "ema20": _f(e20[-1], 8), "ema50": _f(e50[-1], 8), "ema200": _f(e200[-1], 8),
        "rsi": _f(r[-1], 2),
        "macd_hist_atr": _f(hist[-1] / atr_v if atr_v > 0 else 0, 3),
        "atr": _f(atr_v, 8),
        "atr_pct": _f(atr_v / price, 5),
        "bb_pctb": _f(pctb[-1], 3),
        "bb_width_rank": _f(width_rank, 3) if width_rank is not None else None,
        "vol_ratio": _f(vol_now / vol_long if vol_long > 0 else 1.0, 3),
        "volume_z": _f(vz, 2),
        "high20": _f(high20, 8), "low20": _f(low20, 8),
        "drawdown_from_high50": _f(price / high50 - 1, 4),
        "dist_ema200_atr": _f((price - e200[-1]) / atr_v, 2) if atr_v > 0 and not np.isnan(e200[-1]) else None,
        "trend": trend,
        "breakout_up": bool(price > high20),
        "breakdown": bool(price < low20),
        "squeeze": bool(width_rank is not None and width_rank < 0.1),
        "volume_surge": bool(vz > 2.0),
        "resistance": [_f(x, 8) for x in res],
        "support": [_f(x, 8) for x in sup],
    }
