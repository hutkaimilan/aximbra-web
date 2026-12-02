"""Villámriasztó: percre bontott adatokból ismeri fel a hirtelen zuhanást vagy kilövést.

A lassú (órás) döntési ciklus két gyertya között vak. Ez a modul 20 másodpercenként fut, és:
- zuhanásnál (szokatlan, szigmában mért esés, megugró forgalommal) azonnal védi a nyitott
  pozíciót: szorosabb stop vagy kiszállás, módtól függően;
- kilövésnél sürgős elemzést kér a döntéshozótól, hogy az a mozgás elején dönthessen.

Statisztikai riasztás, nem jóslat: az esések egy része a riasztás után visszafordul.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass
class Alert:
    kind: str        # crash | pump
    severity: str    # warn | severe
    z5: float
    drop15: float
    rise15: float
    vol_spike: float
    message: str


def assess(candles_1m: list[list[float]], price: float, crash_z: float, crash_drop_pct: float,
           pump_z: float) -> tuple[Alert | None, dict]:
    """candles_1m: lezárt 1 perces gyertyák (legalább 60). price: friss árfolyam."""
    if len(candles_1m) < 60 or not (price and math.isfinite(price)):
        return None, {"ready": False}
    a = np.asarray(candles_1m, dtype=float)
    c, h, l, v = a[:, 4], a[:, 2], a[:, 3], a[:, 5]
    closes = np.append(c, price)
    lr = np.diff(np.log(closes))
    sigma = float(np.std(lr[-121:-6])) if len(lr) > 30 else float(np.std(lr))
    sigma = max(sigma, 1e-5)
    r5 = math.log(price / c[-5]) if len(c) >= 5 else 0.0
    z5 = r5 / (sigma * math.sqrt(5))
    hi15, lo15 = float(h[-15:].max()), float(l[-15:].min())
    drop15 = price / max(hi15, price) - 1.0      # negatív: ennyit esett a 15 perces csúcshoz képest
    rise15 = price / min(lo15, price) - 1.0
    med_v = float(np.median(v[-61:-1])) if len(v) > 61 else float(np.median(v))
    vol_spike = float(v[-3:].mean() / med_v) if med_v > 0 else 1.0
    stats = {"ready": True, "z5": round(z5, 2), "drop15": round(drop15, 4), "rise15": round(rise15, 4),
             "vol_spike": round(vol_spike, 2), "sigma_1m": round(sigma, 6)}

    crash_hard = z5 <= -crash_z * 1.5 or drop15 <= -crash_drop_pct * 1.6
    crash_soft = z5 <= -crash_z or (drop15 <= -crash_drop_pct and vol_spike >= 2.0)
    # Vészkiszálláshoz (severe) érdemi abszolút esés is kell: egy nyugodt részvénynél 0,9% is lehet "6 szigma",
    # ami zaj, és egy nyerő pozíció kidobása lenne. A sima stop és a követő stop ettől függetlenül véd.
    meaningful = drop15 <= -crash_drop_pct * 0.5
    if crash_hard or crash_soft:
        # extrém esésnél nem várunk forgalmi megerősítésre; enyhébb esésnél a forgalom dönt
        sev = "severe" if meaningful and (crash_hard or vol_spike >= 3.0) else "warn"
        return Alert("crash", sev, z5, drop15, rise15, vol_spike,
                     f"hirtelen esés: 5 perc alatt {r5 * 100:+.2f}% ({z5:.1f} szigma), "
                     f"15 perces csúcstól {drop15 * 100:.2f}%, forgalom {vol_spike:.1f}×"), stats
    if z5 >= pump_z and vol_spike >= 2.0:
        sev = "severe" if z5 >= pump_z * 1.5 else "warn"
        return Alert("pump", sev, z5, drop15, rise15, vol_spike,
                     f"hirtelen emelkedés: 5 perc alatt {r5 * 100:+.2f}% ({z5:.1f} szigma), "
                     f"forgalom {vol_spike:.1f}×"), stats
    return None, stats
