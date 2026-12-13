#!/usr/bin/env python3
"""F1: Exit science on Dukascopy gold 23.5y (pre-registered).

Same entries for every exit family: fixed calendar schedule (every 10th daily
bar, at open), each polarity (BUY / SELL) run separately. Families:
  a) HOLD   — exit at era end (null = pure drift of that entry schedule)
  b) TS1    — TP/SL symmetric 1x ATR14
  c) TS2    — TP 2x / SL 1x ATR14
  d) TRAIL  — chandelier trailing 3x ATR14 (ATR frozen at entry)
  e) TIME   — exit after 20 days
Pessimistic fill: SL checked before TP within the same daily bar.
Cost 0.035% of entry price per trade. 1 oz.

PASS: a family beats HOLD's E/trade in >= 7/10 eras in BOTH polarities.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/f1_exit_verdict_2026-12-12.json"

ENTRY_EVERY = 10
ATR_MULT_TS = 1.0
ATR_MULT_TS2_TP = 2.0
ATR_MULT_TRAIL = 3.0
TIME_DAYS = 20
COST_PCT = 0.00035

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
    pc = d["close"].shift(1)
    tr = pd.concat([d["high"] - d["low"], (d["high"] - pc).abs(), (d["low"] - pc).abs()], axis=1).max(axis=1)
    d["atr14"] = tr.rolling(14).mean()
    return d


def simulate_family(o, hi, lo, atr, i, end, d, family):
    """Returns exit price for entry at bar i open, direction d (+1/-1)."""
    a = atr[i]
    if np.isnan(a):
        a = np.nanmean(atr)
    if family == "HOLD":
        return lo, None  # signal: exit at era close
    if family == "TIME":
        j = min(i + TIME_DAYS, end)
        return None, j
    stop = o[i] - d * ATR_MULT_TS * a
    tp = o[i] + d * ATR_MULT_TS * a
    if family == "TS2":
        tp = o[i] + d * ATR_MULT_TS2_TP * a
    if family == "TRAIL":
        stop = o[i] - d * ATR_MULT_TRAIL * a
        tp = None
    for j in range(i + 1, end + 1):
        if family == "TRAIL":
            if d > 0:
                if o[j] <= stop:
                    return o[j], j
                if lo[j] <= stop:
                    return stop, j
                new = hi[j] - ATR_MULT_TRAIL * a
                if new > stop:
                    stop = new
            else:
                if o[j] >= stop:
                    return o[j], j
                if hi[j] >= stop:
                    return stop, j
                new = lo[j] + ATR_MULT_TRAIL * a
                if new < stop:
                    stop = new
        else:
            hit_sl = lo[j] <= stop if d > 0 else hi[j] >= stop
            hit_tp = (tp is not None) and (hi[j] >= tp if d > 0 else lo[j] <= tp)
            if hit_sl:  # pessimistic: SL first
                return stop, j
            if hit_tp:
                return tp, j
    return None, end


def run_era(d: pd.DataFrame, era_mask, family, direction) -> dict:
    idx = np.where(era_mask)[0]
    if len(idx) < 200:
        return {"n": 0}
    o = d["open"].to_numpy()
    hi = d["high"].to_numpy()
    lo = d["low"].to_numpy()
    c = d["close"].to_numpy()
    atr = d["atr14"].to_numpy()
    end = idx[-1]
    entries = list(range(idx[0] + 5, end, ENTRY_EVERY))
    pnls = []
    for i in entries:
        if family == "HOLD":
            pnl = (c[end] - o[i]) * direction
        else:
            px, j = simulate_family(o, hi, lo, atr, i, end, direction, family)
            if family == "HOLD":
                pass
            if px is None:
                px = o[j]
            pnl = (px - o[i]) * direction
        pnls.append(pnl - o[i] * COST_PCT)
    pnls = np.array(pnls)
    eq = np.cumsum(pnls)
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    maxdd = float((eq - peak).min()) if len(eq) else 0.0
    return {
        "n": len(pnls),
        "e": round(float(pnls.mean()), 2),
        "wr": round(float((pnls > 0).mean()) * 100, 1),
        "total": round(float(pnls.sum()), 1),
        "maxdd": round(maxdd, 1),
    }


FAMILIES = ["HOLD", "TS1", "TS2", "TRAIL", "TIME"]


def main() -> None:
    d = load_daily()
    results = {pol: {f: [] for f in FAMILIES} for pol in ("BUY", "SELL")}
    for name, a, b in ERAS:
        m = (d.index >= a) & (d.index < b + " 23:59")
        for pol, direction in (("BUY", 1), ("SELL", -1)):
            for f in FAMILIES:
                r = run_era(d, m, f, direction)
                r["era"] = name
                results[pol][f].append(r)

    print(f"{'BUY polarity: E/trade per family':50s}")
    print(f"{'era':26s} " + " ".join(f"{f:>7s}" for f in FAMILIES))
    per_era = {}
    for k, name in enumerate(ERAS):
        row = []
        for f in FAMILIES:
            r = results["BUY"][f][k]
            row.append(r.get("e"))
        per_era[name[0]] = row
        print(f"{name[0]:26s} " + " ".join(f"{str(x):>7s}" for x in row))
    print(f"\n{'SELL polarity: E/trade per family':50s}")
    print(f"{'era':26s} " + " ".join(f"{f:>7s}" for f in FAMILIES))
    for k, name in enumerate(ERAS):
        row = []
        for f in FAMILIES:
            r = results["SELL"][f][k]
            row.append(r.get("e"))
        print(f"{name[0]:26s} " + " ".join(f"{str(x):>7s}" for x in row))

    # verdict per family: beats HOLD in >=7/10 eras in BOTH polarities
    verdict = {}
    for f in FAMILIES:
        if f == "HOLD":
            continue
        buy_beats = sum(
            1 for k in range(len(ERAS))
            if results["BUY"][f][k].get("e") is not None
            and results["BUY"][f][k]["e"] > results["BUY"]["HOLD"][k]["e"]
        )
        sell_beats = sum(
            1 for k in range(len(ERAS))
            if results["SELL"][f][k].get("e") is not None
            and results["SELL"][f][k]["e"] > results["SELL"]["HOLD"][k]["e"]
        )
        verdict[f] = {
            "buy_beats_hold": f"{buy_beats}/10",
            "sell_beats_hold": f"{sell_beats}/10",
            "pass": bool(buy_beats >= 7 and sell_beats >= 7),
        }
    print("\nVERDICT vs HOLD (null):", json.dumps(verdict, indent=1))

    def _np_safe(o):
        if isinstance(o, (np.bool_,)):
            return bool(o)
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return float(o)
        raise TypeError(o)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(
        json.dumps({"verdict": verdict, "results": results}, indent=1, ensure_ascii=False, default=_np_safe)
    )


if __name__ == "__main__":
    main()
