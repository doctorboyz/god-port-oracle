#!/usr/bin/env python3
"""F2: Vol-targeted drift capture on Dukascopy gold 23.5y (pre-registered).

Rule: always long gold, position size_t = min(1, TARGET_VOL / realized_vol20_prev),
daily rebalance, no leverage, no prediction. Null = constant size 1.0 (buy&hold).
PASS (full period): maxDD <= 60% of BH's maxDD AND total >= 60% of BH's total.
Per era: maxDD reduced in >= 7/10 eras.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/f2_voltarget_verdict_2026-12-12.json"

TARGET_VOL_PCT = 1.0  # pre-registered: ~gold's long-run daily vol
VOL_WINDOW = 20

ERAS = [
    ("2003-2007.9 early-bull", "2003-01-01", "2007-10-31"),
    ("2008-2011.8 parabolic", "2007-11-01", "2011-08-31"),
    ("2011.8-2015 bear", "2011-09-01", "2015-01-31"),
    ("2015-2018.5 base CHOP-A", "2015-02-01", "2018-06-30"),
    ("2018.5-2020.3 bull", "2018-07-01", "2020-03-15"),
    ("2020.3-2022.9 range CHOP-B", "2020-03-16", "2022-10-31"),
    ("2022.9-2024.5 bull", "2022-11-01", "2024-06-30"),
    ("2024.5-2025.3 strong-bull", "2024-07-01", "2025-03-31"),
    ("2025.3-2026.0 parabolic", "2025-04-01", "2025-12-31"),
    ("2026 current", "2026-01-01", "2026-12-31"),
]


def load_daily() -> pd.DataFrame:
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))]
    df = pd.concat(frames)
    d = df.set_index("time").resample("1D").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()
    return d


def run(d: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Returns (size, pnl_per_day) arrays. size uses previous-day vol (no lookahead)."""
    ret = d["close"].diff()
    vol = d["close"].pct_change().rolling(VOL_WINDOW).std() * 100.0
    size = (TARGET_VOL_PCT / vol.shift(1)).clip(upper=1.0).fillna(0.0)
    pnl = (size * ret).fillna(0.0)
    return size.to_numpy(), pnl.to_numpy()


def metrics(pnl: np.ndarray) -> dict:
    eq = np.cumsum(pnl)
    total = float(eq[-1]) if len(eq) else 0.0
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    dd = eq - peak
    maxdd = float(dd.min()) if len(dd) else 0.0
    calmar = total / abs(maxdd) if maxdd < 0 else None
    return {"total": round(total, 1), "maxdd": round(maxdd, 1), "calmar": round(calmar, 2) if calmar else None}


def main() -> None:
    d = load_daily()
    size, pnl_vt = run(d)
    ret = d["close"].diff().fillna(0.0).to_numpy()
    pnl_bh = ret

    full_vt, full_bh = metrics(pnl_vt), metrics(pnl_bh)
    print(f"daily bars: {len(d)}  avg exposure VT: {np.nanmean(size):.2f}x")
    print(f"\nFULL 23.5y  buy&hold: {full_bh}   vol-target: {full_vt}")

    results = []
    for name, a, b in ERAS:
        m = (d.index >= a) & (d.index < b + " 23:59")
        idx = np.where(m)[0]
        if len(idx) < 100:
            continue
        vt, bh = metrics(pnl_vt[idx[0]: idx[-1] + 1]), metrics(pnl_bh[idx[0]: idx[-1] + 1])
        results.append({
            "era": name, "vt": vt, "bh": bh,
            "dd_reduced": bool(vt["maxdd"] > bh["maxdd"] * 0.999),  # less negative = better
            "ret_ratio": round(vt["total"] / bh["total"], 2) if bh["total"] != 0 else None,
        })

    n_dd = sum(1 for r in results if r["dd_reduced"])
    pass_full = (full_vt["maxdd"] >= full_bh["maxdd"] * 0.60) and (full_vt["total"] >= full_bh["total"] * 0.60)
    verdict = {
        "family": "F2 vol-targeted drift (TARGET 1%/day, vol20 prev-day, cap 1x)",
        "full": {"bh": full_bh, "vt": full_vt},
        "pass_full": bool(pass_full),
        "eras_dd_reduced": f"{n_dd}/{len(results)}",
        "pass_eras": bool(n_dd >= 7),
        "verdict": "PASS" if (pass_full and n_dd >= 7) else "FAIL",
    }
    print(f"\n{'era':32s} {'BH tot':>8s} {'VT tot':>8s} {'BH dd':>8s} {'VT dd':>8s} {'ret/':>5s} {'dd↓':>4s}")
    for r in results:
        print(
            f"{r['era']:32s} {r['bh']['total']:8.1f} {r['vt']['total']:8.1f} "
            f"{r['bh']['maxdd']:8.1f} {r['vt']['maxdd']:8.1f} {str(r['ret_ratio']):>5s} {str(r['dd_reduced']):>4s}"
        )
    print("\nVERDICT:", json.dumps(verdict))

    def _np_safe(o):
        if isinstance(o, (np.bool_,)):
            return bool(o)
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return float(o)
        raise TypeError(o)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"verdict": verdict, "eras": results}, indent=1, ensure_ascii=False, default=_np_safe))


if __name__ == "__main__":
    main()
