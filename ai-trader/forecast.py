"""Előrejelző modell: valószínűség a következő H gyertya irányára, zuhanására és kilövésére.

Bővíthető: új modell = új osztály a FORECASTERS-ben (pl. gradient boosting, LSTM). A felület és
a döntéshozó csak a predict() kimenetét látja, a belsejét nem.

Őszintén a minőségről: a modell minden újratanításkor a saját, korábban nem látott adatán is
mérődik (walk-forward). Ha nincs mérhető előnye (AUC ~0,5), azt jelzi, és a döntéshozó ennek
megfelelően kis súlyt ad neki. Rövid távú árfolyamot senki nem tud megbízhatóan előre jelezni;
a cél egy kicsi, mérhető statisztikai előny, nem jóslás.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from indicators import arrays, atr, bollinger, ema, log_returns, macd, rsi

FEATURES = [
    "r1", "r3", "r6", "r12", "r24", "rsi", "macd", "d_ema20", "d_ema50", "d_ema200",
    "atr_pct", "vol_ratio", "volume_z", "bb_pctb", "range_pos", "dd50",
]
WARMUP = 200


def _roll_std(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    cs, cs2 = np.cumsum(np.insert(x, 0, 0.0)), np.cumsum(np.insert(x * x, 0, 0.0))
    s, s2 = cs[n:] - cs[:-n], cs2[n:] - cs2[:-n]
    var = np.maximum(s2 / n - (s / n) ** 2, 0)
    out[n - 1:] = np.sqrt(var)
    return out


def _roll_ext(x: np.ndarray, n: int, fn) -> np.ndarray:
    out = np.full(len(x), np.nan)
    for i in range(n - 1, len(x)):
        out[i] = fn(x[i - n + 1:i + 1])
    return out


def build_features(ohlcv: list[list[float]]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Jellemzőmátrix (n x k), a volatilitás (szigma) és a záróár. A t. sor csak a t-ig ismert adatot használja."""
    _, o, h, l, c, v = arrays(ohlcv)
    lr = log_returns(c)
    sig = _roll_std(lr, 48)
    sig = np.where(sig > 1e-9, sig, np.nan)
    a = atr(h, l, c)
    e20, e50, e200 = ema(c, 20), ema(c, 50), ema(c, 200)
    _, _, hist = macd(c)
    _, _, _, _, pctb = bollinger(c)
    hi20, lo20 = _roll_ext(h, 20, np.max), _roll_ext(l, 20, np.min)
    hi50 = _roll_ext(h, 50, np.max)
    logv = np.log(np.maximum(v, 1e-12))
    vm = _roll_ext(logv, 48, np.mean)
    vs = _roll_std(logv, 48)

    def ret(n: int) -> np.ndarray:
        out = np.full(len(c), np.nan)
        out[n:] = np.log(c[n:] / c[:-n])
        return out / (sig * math.sqrt(n))

    with np.errstate(divide="ignore", invalid="ignore"):
        cols = [
            ret(1), ret(3), ret(6), ret(12), ret(24),
            rsi(c) / 100.0 - 0.5,
            hist / a,
            (c - e20) / a, (c - e50) / a, (c - e200) / a,
            np.log(a / c),
            _roll_std(lr, 12) / _roll_std(lr, 72),
            (logv - vm) / (vs + 1e-9),
            pctb - 0.5,
            (c - lo20) / (hi20 - lo20) - 0.5,
            c / hi50 - 1.0,
        ]
    X = np.column_stack(cols)
    X[:min(WARMUP, len(X))] = np.nan  # az EMA200 bemelegedése előtti sorok megbízhatatlanok
    return X, sig, c


def auc(y: np.ndarray, p: np.ndarray) -> float:
    """Rangsoron alapuló AUC (Mann–Whitney)."""
    y = y.astype(bool)
    npos, nneg = int(y.sum()), int((~y).sum())
    if npos == 0 or nneg == 0:
        return float("nan")
    order = np.argsort(p, kind="mergesort")
    ranks = np.empty(len(p))
    ranks[order] = np.arange(1, len(p) + 1)
    # azonos értékek átlagos rangja
    sp = p[order]
    i = 0
    while i < len(sp):
        j = i
        while j + 1 < len(sp) and sp[j + 1] == sp[i]:
            j += 1
        if j > i:
            ranks[order[i:j + 1]] = (i + j + 2) / 2.0
        i = j + 1
    return float((ranks[y].sum() - npos * (npos + 1) / 2.0) / (npos * nneg))


class Logit:
    """L2-regularizált logisztikus regresszió IRLS-sel, standardizált jellemzőkön."""

    def __init__(self, l2: float = 2.0, iters: int = 30):
        self.l2, self.iters = l2, iters
        self.mu = self.sd = self.w = None

    def fit(self, X: np.ndarray, y: np.ndarray) -> "Logit":
        self.mu = X.mean(axis=0)
        self.sd = X.std(axis=0) + 1e-9
        Z = np.column_stack([np.ones(len(X)), (X - self.mu) / self.sd])
        w = np.zeros(Z.shape[1])
        base = min(max(y.mean(), 1e-4), 1 - 1e-4)
        w[0] = math.log(base / (1 - base))
        reg = self.l2 * np.eye(Z.shape[1])
        reg[0, 0] = 0.0
        for _ in range(self.iters):
            p = 1.0 / (1.0 + np.exp(-np.clip(Z @ w, -30, 30)))
            g = Z.T @ (p - y) + reg @ w
            W = p * (1 - p) + 1e-6
            H = (Z * W[:, None]).T @ Z + reg
            try:
                step = np.linalg.solve(H, g)
            except np.linalg.LinAlgError:
                break
            w -= step
            if np.max(np.abs(step)) < 1e-6:
                break
        self.w = w
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        Z = np.column_stack([np.ones(len(X)), (X - self.mu) / self.sd])
        return 1.0 / (1.0 + np.exp(-np.clip(Z @ self.w, -30, 30)))


@dataclass
class TargetSpec:
    name: str
    threshold: float  # szigmában (H gyertyára skálázva)
    above: bool


TARGETS = [
    TargetSpec("up", 0.0, True),        # emelkedik-e H gyertya alatt
    TargetSpec("crash", -1.5, False),   # legalább 1,5 szigmás esés
    TargetSpec("pump", 1.5, True),      # legalább 1,5 szigmás emelkedés
]


def auc_se(a: float, n_pos: float, n_neg: float) -> float:
    """Az AUC standard hibája (Hanley–McNeil)."""
    if n_pos < 1 or n_neg < 1:
        return float("inf")
    q1, q2 = a / (2 - a), 2 * a * a / (1 + a)
    var = (a * (1 - a) + (n_pos - 1) * (q1 - a * a) + (n_neg - 1) * (q2 - a * a)) / (n_pos * n_neg)
    return math.sqrt(max(var, 1e-12))


def quality_label(a: float | None, n_pos: int = 0, n_neg: int = 0, horizon: int = 1) -> str:
    """Előny csak akkor, ha az AUC statisztikailag 0,5 fölött van. Az átfedő H gyertyás célok miatt
    a független megfigyelések száma kb. n/H, ezért azzal számolunk (különben a zaj előnynek látszik)."""
    if a is None or not math.isfinite(a):
        return "nincs elég adat"
    h = max(1, horizon)
    se = auc_se(a, n_pos / h, n_neg / h)
    if a - 2 * se > 0.5:
        return "mérhető előny"
    if a - 1 * se > 0.5 and a >= 0.53:
        return "gyenge előny"
    return "nincs előny"


class LogitForecaster:
    name = "logit-walkforward"

    def __init__(self, horizon: int = 6, test_frac: float = 0.25, min_positive: int = 15, min_test_events: int = 30):
        self.h, self.test_frac, self.min_pos, self.min_test_events = horizon, test_frac, min_positive, min_test_events

    def predict(self, ohlcv: list[list[float]]) -> dict:
        n = len(ohlcv)
        if n < WARMUP + self.h + 100:
            return {"model": self.name, "horizon_bars": self.h, "available": False,
                    "reason": f"legalább {WARMUP + self.h + 100} gyertya kell (most {n})"}
        X, sig, c = build_features(ohlcv)
        fwd = np.full(n, np.nan)
        fwd[:-self.h] = np.log(c[self.h:] / c[:-self.h]) / (sig[:-self.h] * math.sqrt(self.h))
        rows = np.where(np.isfinite(X).all(axis=1) & np.isfinite(fwd))[0]
        last = n - 1
        if not np.isfinite(X[last]).all() or len(rows) < 150:
            return {"model": self.name, "horizon_bars": self.h, "available": False, "reason": "hiányos jellemzők"}

        split = int(len(rows) * (1 - self.test_frac))
        train_idx = rows[:max(0, split - self.h)]  # rés a teszt előtt: az átfedő célok ne szivárogjanak
        test_idx = rows[split:]
        out = {"model": self.name, "horizon_bars": self.h, "available": True, "trained_on": int(len(rows)),
               "targets": {}}
        for t in TARGETS:
            y_all = (fwd > t.threshold) if t.above else (fwd < t.threshold)
            y_all = y_all.astype(float)
            base = float(y_all[rows].mean())
            info = {"base_rate": round(base, 4)}
            if y_all[train_idx].sum() < self.min_pos:
                info.update({"p": round(base, 4), "oos_auc": None, "quality": "nincs elég adat"})
                out["targets"][t.name] = info
                continue
            m = Logit().fit(X[train_idx], y_all[train_idx])
            p_test = m.predict(X[test_idx])
            a = auc(y_all[test_idx], p_test)
            brier = float(np.mean((p_test - y_all[test_idx]) ** 2))
            final = Logit().fit(X[rows], y_all[rows])
            p_now = float(final.predict(X[last:last + 1])[0])
            n_pos_test = int(y_all[test_idx].sum())
            # kevés tesztesemény mellett az AUC zaj (az átfedő célok miatt az események csoportosulnak is)
            n_neg_test = len(test_idx) - n_pos_test
            q = (quality_label(a, n_pos_test, n_neg_test, self.h)
                 if min(n_pos_test, n_neg_test) >= self.min_test_events else "nincs elég adat")
            info.update({"p": round(p_now, 4), "oos_auc": round(a, 4) if math.isfinite(a) else None,
                         "brier": round(brier, 4), "test_events": n_pos_test, "quality": q})
            out["targets"][t.name] = info
        # várható sáv H gyertyára (1 szigma), a döntéshozó forgatókönyveihez
        s_now = float(sig[last]) if math.isfinite(sig[last]) else 0.0
        band = s_now * math.sqrt(self.h)
        out["one_sigma_move_pct"] = round(band, 5)
        out["range_1sigma"] = [round(float(c[last] * math.exp(-band)), 8), round(float(c[last] * math.exp(band)), 8)]
        return out


FORECASTERS = {"logit": LogitForecaster}


def make_forecaster(name: str = "logit", horizon: int = 6):
    cls = FORECASTERS.get(name)
    if cls is None:
        raise ValueError(f"ismeretlen előrejelző: {name}")
    return cls(horizon=horizon)
