#!/usr/bin/env python3
"""F6: Crash-protected drift on Dukascopy gold 23.5y (pre-registered).

Hypothesis: always-long gold, but exit when a CRASH is underway (close falls
3x ATR14 below the running peak of closes) and re-enter only when price
recovers above the d1 EMA20. Single direction, no prediction of direction —
only crash insurance with re-entry (distinct from closed T1 which modeled
direction via d1+h4 agreement).

PASS: total >= 70% of buy&hold AND maxDD <= 50% of buy&hold (full period),
plus within the 2026 crash era: DD at least 40% smaller than BH's.
Cost: 0.035% of price per position change (round trips are few).
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/f6_crashstop_verdict_2026-12-13.json"

ATR_MULT = 3.0
COST_PCT = 0.00035


def load_daily() -> pd.DataFrame:
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))]
    df = pd.concat(frames)
    d = df.set_index("time").resample("1D").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()
    pc = d["close"].shift(1)
    tr = pd.concat([d["high"] - d["low"], (d["high"] - pc).abs(), (d["low"] - pc).abs()], axis=1).max(axis=1)
    d["atr14"] = tr.rolling(14).mean()
    d["ema20"] = d["close"].ewm(span=20, adjust=False).mean()
    return d


def run(d: pd.DataFrame):
    c = d["close"].to_numpy()
    atr = d["atr14"].to_numpy().copy()
    ema = d["ema20"].to_numpy()
    n = len(d)
    pos = 1.0
    peak = c[0]
    stopped_at = None
    pnl = np.zeros(n)
    trades = 0
    for i in range(1, n):
        # daily P&L for yesterday's position, realized at today's close
        pnl[i] = pos * (c[i] - c[i - 1])
        if np.isnan(atr[i]):
            atr[i] = np.nanmedian(atr)
        peak = max(peak, c[i])
        crash_line = peak - ATR_MULT * atr[i]
        if pos == 1.0:
            if c[i] < crash_line:
                pos = 0.0  # crash stop
                stopped_at = c[i]
                pnl[i] -= c[i] * COST_PCT
                trades += 1
        else:
            if c[i] > ema[i]:  # recovered above the mean
                pos = 1.0
                peak = c[i]
                pnl[i] += -c[i] * COST_PCT
                trades += 1
    return pnl, trades


def metrics(eq: np.ndarray) -> dict:
    total = float(eq[-1])
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    dd = eq - peak
    maxdd = float(dd.min())
    return {"total": round(total, 1), "maxdd": round(maxdd, 1)}


def main() -> None:
    d = load_daily()
    pnl, trades = run(d)
    ret = d["close"].diff().fillna(0.0).to_numpy()

    eq_f6 = np.cumsum(pnl)
    eq_bh = np.cumsum(ret)
    m_f6, m_bh = metrics(eq_f6), metrics(eq_bh)

    m2026 = d.index >= "2026-01-01"
    i26 = np.where(m2026)[0]
    m_f6_26 = metrics(eq_f6[i26[0]: i26[-1] + 1] - eq_f6[i26[0] - 1])
    m_bh_26 = metrics(eq_bh[i26[0]: i26[-1] + 1] - eq_bh[i26[0] - 1])

    in_market = float((pnl != 0).mean() * 100)
    verdict = {
        "family": "F6 crash-protected drift (3xATR chandelier from close-peak, re-enter above EMA20)",
        "full": {"f6": m_f6, "bh": m_bh},
        "turnovers": trades,
        "in_market_pct": round(in_market, 1),
        "era_2026": {"f6": m_f6_26, "bh": m_bh_26},
        "pass": bool(
            m_f6["total"] >= 0.70 * m_bh["total"]
            and m_f6["maxdd"] >= 0.50 * m_bh["maxdd"]
            and m_f6_26["maxdd"] >= 0.60 * m_bh_26["maxdd"]
        ),
    }
    print(f"FULL 23.5y: F6 {m_f6}  BH {m_bh}  trades={trades} in_market={in_market:.0f}%")
    print(f"2026 crash era: F6 {m_f6_26}  BH {m_bh_26}")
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
    OUT_JSON.write_text(json.dumps(verdict, indent=1, ensure_ascii=False, default=_np_safe))


if __name__ == "__main__":
    main()
