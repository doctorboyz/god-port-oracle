#!/usr/bin/env python3
"""v3 portfolio mode: the v2 winner family as ONE position at a time.

Spec (from v2 cross winners, numbers not theory):
  BUY when flat & h4 close>ema20 & entry-pattern fires
  SELL when flat & h4 close<ema20 & entry-pattern fires
  exit: h4 flip against position / TP 2x / SL 1x (1-day-vol units) / 3-day stop
  size: 1 oz constant. Cost 0.035% per round trip.
Outputs per split + full: n, WR, E, total, maxDD (points), worst losing streak,
DD table -> required capital for DD caps at given lot sizes.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/pure_bet_v3_portfolio_2026-12-13.json"

TP_K, SL_K = 2.0, 1.0
COST_PCT = 0.00035
TIME_STOP = 864
ENTRY_PAT = 0b0000  # top winner pattern

SPLITS = [
    ("train 2003-2021", "2003-01-01", "2022-01-01"),
    ("val 2022-24.5", "2022-01-01", "2024-07-01"),
    ("hold 24.5-26", "2024-07-01", "2026-12-31"),
    ("full 23.5y", "2003-01-01", "2026-12-31"),
]


def load():
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))]
    return pd.concat(frames).sort_values("time").drop_duplicates("time").reset_index(drop=True)


def build(df):
    c = df["close"].to_numpy()
    o, h, l = df["open"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy()
    up = (c > o).astype(np.int8)
    dn = (c < o).astype(np.int8)
    bit = np.where(up == 1, 1, np.where(dn == 1, 0, np.nan))
    for i in np.where(np.isnan(bit))[0]:
        bit[i] = bit[i - 1] if i > 0 else 1
    bit = bit.astype(np.int8)
    code = np.roll(bit, 3) * 8 + np.roll(bit, 2) * 4 + np.roll(bit, 1) * 2 + bit
    vol = pd.Series(c).rolling(288, min_periods=100).std().to_numpy()
    h4 = df.set_index("time")["close"].resample("4h").last().dropna()
    ema = h4.ewm(span=20, adjust=False).mean()
    h4s = np.sign(h4 - ema)
    df2 = df.copy()
    df2["bucket"] = df2["time"].dt.floor("4h")
    m = pd.DataFrame({"bucket": h4s.index, "h4s": h4s.values})
    df2 = df2.merge(m, on="bucket", how="left")
    return {"o": o, "h": h, "l": l, "code": code, "vol": vol,
            "h4s": df2["h4s"].to_numpy(), "time": df["time"].to_numpy()}


def run_portfolio(f, lo, hi):
    o, h, l, code, vol, h4s = f["o"], f["h"], f["l"], f["code"], f["vol"], f["h4s"]
    pos = 0
    entry_px = tp = sl = 0.0
    entry_i = 0
    eq = 0.0
    peak = 0.0
    maxdd = 0.0
    dd_days = 0
    cur_dd_start = None
    trades = []
    streak = 0
    worst_streak = 0
    for i in range(lo, hi):
        # resolve open position exits at bar i
        if pos != 0:
            v = vol[entry_i] if not np.isnan(vol[entry_i]) else vol[i]
            exit_px = None
            if pos > 0:
                if o[i] <= sl:
                    exit_px = o[i]
                elif l[i] <= sl:
                    exit_px = sl
                elif h[i] >= tp:
                    exit_px = tp
            else:
                if o[i] >= sl:
                    exit_px = o[i]
                elif h[i] >= sl:
                    exit_px = sl
                elif l[i] <= tp:
                    exit_px = tp
            flip = (pos > 0 and h4s[i - 1] < 0) or (pos < 0 and h4s[i - 1] > 0) if i > 0 else False
            timeout = i - entry_i >= TIME_STOP
            if exit_px is None and (flip or timeout):
                exit_px = o[i]
            if exit_px is not None:
                pnl = (exit_px - entry_px) * pos - entry_px * COST_PCT
                eq += pnl
                trades.append(pnl)
                if pnl <= 0:
                    streak += 1
                    worst_streak = max(worst_streak, streak)
                else:
                    streak = 0
                pos = 0
        # entries: flat + state + pattern (previous closed bar) -> enter at open[i]
        if pos == 0 and i > 300 and code[i - 1] == ENTRY_PAT and not np.isnan(vol[i]) and vol[i] > 0:
            if h4s[i - 1] > 0:
                pos, entry_i, entry_px = 1, i, o[i]
                tp, sl = entry_px + TP_K * vol[i], entry_px - SL_K * vol[i]
            elif h4s[i - 1] < 0:
                pos, entry_i, entry_px = -1, i, o[i]
                tp, sl = entry_px - TP_K * vol[i], entry_px + SL_K * vol[i]
        # DD tracking
        peak = max(peak, eq)
        dd = eq - peak
        if dd < maxdd:
            maxdd = dd
        if dd < 0:
            if cur_dd_start is None:
                cur_dd_start = i
        else:
            cur_dd_start = None
    arr = np.array(trades) if trades else np.array([0.0])
    return {
        "n": len(trades),
        "wr": round(float((arr > 0).mean()) * 100, 1) if len(arr) else 0.0,
        "e": round(float(arr.mean()), 3),
        "total": round(float(eq), 1),
        "maxdd_pts": round(float(maxdd), 1),
        "worst_streak": int(worst_streak),
        "final_equity": round(float(eq), 1),
    }


def main():
    df = load()
    f = build(df)
    t = f["time"]
    res = {}
    for name, a, b in SPLITS:
        lo = int(np.searchsorted(t, np.datetime64(a)))
        hi = int(np.searchsorted(t, np.datetime64(b + "T23:59")))
        hi = min(hi, len(t) - 1)
        r = run_portfolio(f, lo, hi)
        res[name] = r
        print(f"{name:18s} n={r['n']:5d} WR={r['wr']:5.1f}% E={r['e']:7.2f} total={r['total']:9.1f} pts  maxDD={r['maxdd_pts']:8.1f} pts  worstLoseStreak={r['worst_streak']}")

    full = res["full 23.5y"]
    print("\n── ทุนที่ต้องมี (สมมติ DD จริงสูงสุด = maxDD จาก full 23.5y):")
    table = []
    for lot in (0.01, 0.02, 0.05, 0.10):
        dd_usd = abs(full["maxdd_pts"]) * lot * 100  # 1 lot = 100 oz
        row = {"lot": lot, "maxDD_usd": round(dd_usd, 0)}
        for cap in (0.10, 0.20, 0.30):
            row[f"cap{int(cap*100)}%"] = round(dd_usd / cap, 0)
        table.append(row)
        print(f"lot {lot:.2f} ({lot*100:.0f} oz): maxDD = ${dd_usd:,.0f} -> ทุน @DD10% = ${dd_usd/0.10:,.0f} · @20% = ${dd_usd/0.20:,.0f} · @30% = ${dd_usd/0.30:,.0f}")

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"spec": {"tp": TP_K, "sl": SL_K, "exit": "h4flip", "pattern": "0000"},
                                    "splits": res, "capital_table": table}, indent=1))


if __name__ == "__main__":
    main()
