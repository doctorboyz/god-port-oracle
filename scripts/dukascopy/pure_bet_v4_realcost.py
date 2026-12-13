#!/usr/bin/env python3
"""v4: all-plan simulation with the REAL measured demo spread (0.40 $/oz flat).

Families (from cross winners): F2to1 (TP2/SL1) and F1to2 (TP1/SL2), both
BUY-on-h4up / SELL-on-h4down, exit h4flip, one position, pattern 0000.
Cost models: (a) flat 0.40 pts = measured IC demo spread, (b) 0.035% of
price = the conservative scaled assumption from v3 (for comparison).
Capital table for lot 0.01/0.02 at the live account balances.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/pure_bet_v4_realcost_2026-12-13.json"

REAL_SPREAD_PTS = 0.40  # measured IC demo XAUUSD spread (flat)
FAMILIES = {"TP2:SL1": (2.0, 1.0), "TP1:SL2": (1.0, 2.0)}
COSTS = {"real_flat0.40": None, "scaled0.035%": 0.00035}
TIME_STOP = 864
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


def cost_of(kind, entry_px):
    if kind == "real_flat0.40":
        return REAL_SPREAD_PTS
    return entry_px * COSTS["scaled0.035%"]


def run(f, tp_k, sl_k, cost_kind, lo, hi):
    o, h, l, code, vol, h4s = f["o"], f["h"], f["l"], f["code"], f["vol"], f["h4s"]
    pos = 0
    entry_px = tp = sl = 0.0
    entry_i = 0
    eq = 0.0
    peak = 0.0
    maxdd = 0.0
    worst_streak = streak = 0
    trades = []
    for i in range(lo, hi):
        if pos != 0:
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
                pnl = (exit_px - entry_px) * pos - cost_of(cost_kind, entry_px)
                eq += pnl
                trades.append(pnl)
                if pnl <= 0:
                    streak += 1
                    worst_streak = max(worst_streak, streak)
                else:
                    streak = 0
                pos = 0
        if pos == 0 and i > 300 and code[i - 1] == 0 and not np.isnan(vol[i]) and vol[i] > 0:
            if h4s[i - 1] > 0:
                pos, entry_i, entry_px = 1, i, o[i]
                tp, sl = entry_px + tp_k * vol[i], entry_px - sl_k * vol[i]
            elif h4s[i - 1] < 0:
                pos, entry_i, entry_px = -1, i, o[i]
                tp, sl = entry_px - tp_k * vol[i], entry_px + sl_k * vol[i]
        peak = max(peak, eq)
        maxdd = min(maxdd, eq - peak)
    arr = np.array(trades) if trades else np.array([0.0])
    return {
        "n": len(trades),
        "wr": round(float((arr > 0).mean()) * 100, 1) if len(arr) else 0.0,
        "e": round(float(arr.mean()), 3),
        "total": round(float(eq), 1),
        "maxdd": round(float(maxdd), 1),
        "worst_streak": int(worst_streak),
    }


def main():
    df = load()
    f = build(df)
    t = f["time"]
    out = {}
    for fam, (tp_k, sl_k) in FAMILIES.items():
        for ck in COSTS:
            res = {}
            for name, a, b in SPLITS:
                lo = int(np.searchsorted(t, np.datetime64(a)))
                hi = min(int(np.searchsorted(t, np.datetime64(b + "T23:59"))), len(t) - 1)
                res[name] = run(f, tp_k, sl_k, ck, lo, hi)
            out[f"{fam}|{ck}"] = res
            full = res["full 23.5y"]
            print(f"{fam:9s} cost={ck:14s} full: n={full['n']:6d} WR={full['wr']:5.1f}% E={full['e']:7.2f} "
                  f"total={full['total']:9.1f} maxDD={full['maxdd']:8.1f} streak={full['worst_streak']}")

    print("\n── ทุนที่ต้องมี @ lot 0.01 (maxDD จาก full 23.5y ต้นทุนจริง 0.40):")
    tab = []
    for fam in FAMILIES:
        dd = abs(out[f"{fam}|real_flat0.40"]["full 23.5y"]["maxdd"])
        print(f"{fam}: maxDD ${dd:.0f} -> ทุน @DD20% ${dd/0.2:,.0f} · @DD10% ${dd/0.1:,.0f}")
        tab.append({"family": fam, "maxdd_usd_lot001": round(dd, 0)})
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
