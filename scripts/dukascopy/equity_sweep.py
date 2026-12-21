#!/usr/bin/env python3
"""INITIAL EQUITY SWEEP — find the starting capital that survives and wins.

Systems (one position at a time, realistic account walk, 23.5y):
  TREND-2:1  — live engine spec: h4up BUY / h4down SELL, pattern 0000,
               TP2/SL1 vol-units, exit h4flip, 3-day stop, cost 0.40
  TREND-1:2  — mirror family (TP1/SL2)
  REV-CHAMP  — reversal RSI<25&4down BUY TP2/SL1 (for contrast: negative-E
               system at any equity)
Extract each system's trade-pnl sequence ONCE (entries don't depend on
equity), then sweep initial equity x sizing rules arithmetically:
  init in 100,250,500,750,1000,1500,2000,3000,5000,10000
  rules: fixed1 (always 1 unit) | comp1000 (units = max(1, floor(E/1000)))
        | comp2000 (units = max(1, floor(E/2000)))
Ruin = equity <= 0 (cannot sustain even min lot).
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/equity_sweep_2026-12-20.json"

COST = 0.40


def load():
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))]
    return pd.concat(frames).sort_values("time").drop_duplicates("time").reset_index(drop=True)


def build_state(df):
    c = df["close"].to_numpy()
    o = df["open"].to_numpy()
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
    # reversal champion trigger: RSI<25 AND >=4 down bars
    delta = np.diff(c, prepend=c[0])
    up_d = np.where(delta > 0, delta, 0.0)
    dn_d = np.where(delta < 0, -delta, 0.0)
    au = pd.Series(up_d).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    ad = pd.Series(dn_d).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    rsi = 100 - 100 / (1 + np.divide(au, np.maximum(ad, 1e-12)))
    cd_ = np.zeros(len(c), dtype=int)
    for i in range(1, len(c)):
        if bit[i] == 0:
            cd_[i] = cd_[i - 1] + 1
    rev_trig = (rsi < 25) & (cd_ >= 4) & ~np.isnan(vol) & (np.arange(len(c)) > 300)
    return {"o": o, "h": df["high"].to_numpy(), "l": df["low"].to_numpy(),
            "code": code, "vol": vol, "h4s": df2["h4s"].to_numpy(),
            "time": df["time"].to_numpy(), "rev_trig": rev_trig}


def walk_trend(f, tp_k, sl_k):
    """One-position walk, returns list of pnl_pts."""
    o, h, l, code, vol, h4s = f["o"], f["h"], f["l"], f["code"], f["vol"], f["h4s"]
    n = len(o)
    pos = 0
    entry_px = tp = sl = 0.0
    entry_i = 0
    pnls = []
    for i in range(300, n - 1):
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
            flip = (pos > 0 and h4s[i - 1] < 0) or (pos < 0 and h4s[i - 1] > 0)
            timeout = i - entry_i >= 864
            if exit_px is None and (flip or timeout):
                exit_px = o[i]
            if exit_px is not None:
                pnls.append((exit_px - entry_px) * pos - COST)
                pos = 0
        if pos == 0 and code[i - 1] == 0 and not np.isnan(vol[i]) and vol[i] > 0:
            if h4s[i - 1] > 0:
                pos, entry_i, entry_px = 1, i, o[i]
                tp, sl = entry_px + tp_k * vol[i], entry_px - sl_k * vol[i]
            elif h4s[i - 1] < 0:
                pos, entry_i, entry_px = -1, i, o[i]
                tp, sl = entry_px - tp_k * vol[i], entry_px + sl_k * vol[i]
    return pnls


def walk_rev(f):
    o, h, l, vol, trig = f["o"], f["h"], f["l"], f["vol"], f["rev_trig"]
    n = len(o)
    last_j = 0
    pnls = []
    for i in np.where(trig)[0]:
        entry_i = int(i) + 1
        if entry_i <= last_j or entry_i >= n - 1 or np.isnan(vol[entry_i]) or vol[entry_i] <= 0:
            continue
        entry = o[entry_i]
        tp, sl = entry + 2.0 * vol[entry_i], entry - 1.0 * vol[entry_i]
        exit_px = None
        for j in range(entry_i, min(entry_i + 288, n - 1)):
            if o[j] <= sl:
                exit_px, jj = o[j], j
                break
            if l[j] <= sl:
                exit_px, jj = sl, j
                break
            if h[j] >= tp:
                exit_px, jj = tp, j
                break
        if exit_px is None:
            jj = min(entry_i + 288, n - 1)
            exit_px = o[jj]
        pnls.append((exit_px - entry) - COST)
        last_j = jj
    return pnls


def sweep(pnls, init, rule):
    eq = float(init)
    peak = eq
    maxdd = 0.0
    ruined = False
    min_eq = eq
    for p in pnls:
        if rule == "fixed1":
            units = 1
        elif rule == "comp1000":
            units = max(1, int(eq // 1000))
        elif rule == "comp2000":
            units = max(1, int(eq // 2000))
        eq += p * units
        if eq <= 0:
            ruined = True
            break
        peak = max(peak, eq)
        maxdd = min(maxdd, eq - peak)
        min_eq = min(min_eq, eq)
    return {"init": init, "rule": rule, "final": round(eq, 0), "x": round(eq / init, 2),
            "ruined": ruined, "maxdd_usd": round(maxdd, 0),
            "maxdd_pct": round(maxdd / peak * 100, 1) if peak > 0 else None,
            "min_eq": round(min_eq, 0), "n_trades": len(pnls)}


def main():
    df = load()
    f = build_state(df)
    print("walking TREND-2:1 ...")
    t21 = walk_trend(f, 2.0, 1.0)
    print(f"  trades={len(t21)} E={np.mean(t21):+.3f} total={np.sum(t21):+.0f}")
    print("walking TREND-1:2 ...")
    t12 = walk_trend(f, 1.0, 2.0)
    print(f"  trades={len(t12)} E={np.mean(t12):+.3f} total={np.sum(t12):+.0f}")
    print("walking REV-CHAMP ...")
    rev = walk_rev(f)
    print(f"  trades={len(rev)} E={np.mean(rev):+.3f} total={np.sum(rev):+.0f}")

    inits = [100, 250, 500, 750, 1000, 1500, 2000, 3000, 5000, 10000]
    results = {}
    for name, pnls in (("TREND-2:1", t21), ("TREND-1:2", t12), ("REV-CHAMP", rev)):
        rows = []
        for init in inits:
            for rule in ("fixed1", "comp1000", "comp2000"):
                rows.append(sweep(pnls, init, rule))
        results[name] = rows
        print(f"\n===== {name} (E={np.mean(pnls):+.3f}/ไม้ · n={len(pnls)}) =====")
        print(f"{'init':>6s} | {'fixed1':>16s} | {'comp1000':>16s} | {'comp2000':>16s}")
        for init in inits:
            cells = []
            for rule in ("fixed1", "comp1000", "comp2000"):
                r = next(x for x in rows if x["init"] == init and x["rule"] == rule)
                cells.append(f"{r['final']:>9.0f} {'RUIN' if r['ruined'] else f'x{r[chr(120)]:.2f}'}")
            print(f"{init:6d} | {cells[0]:>16s} | {cells[1]:>16s} | {cells[2]:>16s}")

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
