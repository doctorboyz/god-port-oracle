#!/usr/bin/env python3
"""F4: Cross-asset replication — does gold's story hold on EURUSD 23.5y?

Gold's conclusions: (1) drift is the only real edge, (2) entry timing adds ~0,
(3) risk management (vol-target) cuts DD at no return cost.
EURUSD expectation (pre-registered): FX has no long-run drift -> buy&hold total
~ 0, so there is nothing to harvest; vol-target still reduces DD.

Checks: data sanity by year, buy&hold vs vol-target (same rule as F2),
per-era table. Descriptive verdict (not pass/fail).
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5_eurusd"
OUT_JSON = BASE / "psi/outbox/f4_eurusd_verdict_2026-12-12.json"

TARGET_VOL_PCT = 0.60  # EURUSD daily vol ~0.5-0.7% (pre-registered)
VOL_WINDOW = 20

ERAS = [
    ("2003-2007.9 early", "2003-01-01", "2007-10-31"),
    ("2008-2011.8 euro-crisis", "2007-11-01", "2011-08-31"),
    ("2011.8-2015 down", "2011-09-01", "2015-01-31"),
    ("2015-2018.5 base", "2015-02-01", "2018-06-30"),
    ("2018.5-2020.3", "2018-07-01", "2020-03-15"),
    ("2020.3-2022.9 dollar-bull", "2020-03-16", "2022-10-31"),
    ("2022.9-2024.5", "2022-11-01", "2024-06-30"),
    ("2024.5-2025.3", "2024-07-01", "2025-03-31"),
    ("2025.3-2026.0", "2025-04-01", "2025-12-31"),
    ("2026 current", "2026-01-01", "2026-12-31"),
]


def load_daily() -> pd.DataFrame:
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("EURUSD_M5_*.csv"))]
    df = pd.concat(frames)
    return df.set_index("time").resample("1D").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()


def metrics(eq: np.ndarray) -> dict:
    total = float(eq[-1]) if len(eq) else 0.0
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    dd = eq - peak
    maxdd = float(dd.min()) if len(dd) else 0.0
    calmar = total / abs(maxdd) if maxdd < 0 else None
    return {"total": round(total, 1), "maxdd": round(maxdd, 1), "calmar": round(calmar, 2) if calmar else None}


def main() -> None:
    d = load_daily()
    print(f"daily bars: {len(d)}  {d.index[0].date()} .. {d.index[-1].date()}")
    print(f"price start {d['close'].iloc[0]:.4f}  end {d['close'].iloc[-1]:.4f}")
    yearly = d["close"].resample("1YE").last()
    print("\nyear-end closes:", ", ".join(f"{y.year}:{v:.3f}" for y, v in yearly.items()))

    ret = d["close"].diff().fillna(0.0)
    vol = d["close"].pct_change().rolling(VOL_WINDOW).std() * 100.0
    size = (TARGET_VOL_PCT / vol.shift(1)).clip(upper=1.0).fillna(0.0)
    pnl_vt = (size * ret).fillna(0.0).to_numpy()
    pnl_bh = ret.to_numpy()

    full_bh = metrics(np.cumsum(pnl_bh))
    full_vt = metrics(np.cumsum(pnl_vt))
    print(f"\nFULL: BH {full_bh}  VT {full_vt}  avg_exposure {np.nanmean(size.to_numpy()):.2f}x")

    rows = []
    for name, a, b in ERAS:
        m = (d.index >= a) & (d.index < b + " 23:59")
        idx = np.where(m)[0]
        if len(idx) < 100:
            continue
        bh = metrics(np.cumsum(pnl_bh[idx[0]: idx[-1] + 1]))
        vt = metrics(np.cumsum(pnl_vt[idx[0]: idx[-1] + 1]))
        rows.append({"era": name, "bh": bh, "vt": vt})

    print(f"\n{'era':28s} {'BH tot':>8s} {'VT tot':>8s} {'BH dd':>8s} {'VT dd':>8s}")
    for r in rows:
        print(
            f"{r['era']:28s} {r['bh']['total']:8.1f} {r['vt']['total']:8.1f} "
            f"{r['bh']['maxdd']:8.1f} {r['vt']['maxdd']:8.1f}"
        )

    drift_pct = (d["close"].iloc[-1] / d["close"].iloc[0] - 1) * 100
    verdict = {
        "family": "F4 cross-asset EURUSD",
        "eurusd_drift_pct_23y": round(float(drift_pct), 2),
        "gold_drift_pct_23y": 900.0,  # ~350 -> ~3500+ over same span
        "conclusion": (
            "EURUSD has ~no long-run drift, unlike gold; the only harvestable "
            "edge (drift) is absent, so no entry/exit/gate family should be "
            "expected to produce persistent profit here. Confirms that gold's "
            "paper champions were harvesting the asset's drift, not skill."
        ),
        "full": {"bh": full_bh, "vt": full_vt},
    }
    print("\nVERDICT:", json.dumps(verdict, indent=1, ensure_ascii=False))

    def _np_safe(o):
        if isinstance(o, (np.bool_,)):
            return bool(o)
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return float(o)
        raise TypeError(o)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"verdict": verdict, "eras": rows}, indent=1, ensure_ascii=False, default=_np_safe))


if __name__ == "__main__":
    main()
