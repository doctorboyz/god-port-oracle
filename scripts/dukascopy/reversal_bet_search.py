#!/usr/bin/env python3
"""REVERSAL BET SEARCH — doctorboyz spec 20/12.

- Test window: ONE random 1-year slice of XAUUSD M5 (drawn with a fixed seed,
  reported in the output). A second random window scores the top specs again
  (persistence check).
- Signal triggers (Hermes list, pure statistics, no theory): RSI / Stoch /
  MA-stretch / Bollinger / consecutive bars / engulfing / hammer / flip /
  ensemble score (>=2, >=3).
- Each spec: trigger x direction x TP/SL grid (8 geoms, 1-day-vol units).
  Entry next open, explicit TP/SL, SL-first pessimism, time-stop 1 day,
  cost = measured demo spread 0.40 pts flat.
- Rankings: top by E and by significance (one-sided binomial WR>BE),
  minimum n>=100, p<0.05.
"""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/reversal_bet_search_2026-12-20.json"

COST = 0.40
TIME_STOP = 288  # 1 trading day
GEOMS = [(0.5, 0.5), (0.75, 0.75), (1.0, 1.0), (1.5, 1.5), (1.0, 2.0), (2.0, 1.0), (0.5, 1.0), (1.0, 0.5)]
SEED = 20261220
MIN_N = 100


def load():
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))]
    return pd.concat(frames).sort_values("time").drop_duplicates("time").reset_index(drop=True)


def features(df):
    o, h, l, c = df["open"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    # Wilder RSI 14
    delta = np.diff(c, prepend=c[0])
    up = np.where(delta > 0, delta, 0.0)
    dn = np.where(delta < 0, -delta, 0.0)
    au = pd.Series(up).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    ad = pd.Series(dn).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    rsi = 100 - 100 / (1 + np.divide(au, np.maximum(ad, 1e-12)))
    # Stoch %K(14,3)
    ll = pd.Series(l).rolling(14, min_periods=14).min().to_numpy()
    hh = pd.Series(h).rolling(14, min_periods=14).max().to_numpy()
    raw_k = 100 * (c - ll) / np.maximum(hh - ll, 1e-12)
    k = pd.Series(raw_k).rolling(3, min_periods=3).mean().to_numpy()
    # MAs / vol / BB
    ma20 = pd.Series(c).rolling(20, min_periods=20).mean().to_numpy()
    ma50 = pd.Series(c).rolling(50, min_periods=50).mean().to_numpy()
    vol = pd.Series(c).rolling(288, min_periods=100).std().to_numpy()
    sd20 = pd.Series(c).rolling(20, min_periods=20).std().to_numpy()
    bb_lo = ma20 - 2 * sd20
    bb_hi = ma20 + 2 * sd20
    # candle anatomy
    body = c - o
    red = body < 0
    green = body > 0
    rng = np.maximum(h - l, 1e-12)
    lower_wick = np.minimum(o, c) - l
    upper_wick = h - np.maximum(o, c)
    # consecutive same-direction closes
    bit = np.where(green, 1, np.where(red, 0, np.nan))
    for i in np.where(np.isnan(bit))[0]:
        bit[i] = bit[i - 1] if i > 0 else 1
    bit = bit.astype(int)
    consec_down = np.zeros(len(c), dtype=int)
    consec_up = np.zeros(len(c), dtype=int)
    for i in range(1, len(c)):
        if bit[i] == 0:
            consec_down[i] = consec_down[i - 1] + 1
        else:
            consec_up[i] = consec_up[i - 1] + 1
    warm = 300
    ok = np.arange(len(c)) > warm
    v = np.where(np.isnan(vol), 0.0, vol)

    def m(mask):
        return ok & mask & (vol > 0)

    engulf_bull = np.r_[False, red[:-1] & green[1:] & (c[1:] >= o[:-1]) & (o[1:] <= c[:-1])]
    engulf_bear = np.r_[False, green[:-1] & red[1:] & (c[1:] <= o[:-1]) & (o[1:] >= c[:-1])]
    hammer = (lower_wick >= 2 * np.abs(body)) & (upper_wick <= 0.5 * np.abs(body) + 1e-9)
    flip_bull = np.r_[False, (bit[:-1] == 0)] & green & np.r_[False, consec_down[:-1] >= 3]
    flip_bear = np.r_[False, (bit[:-1] == 1)] & red & np.r_[False, consec_up[:-1] >= 3]

    buy_signals = {
        "RSI<25": m(rsi < 25), "RSI<30": m(rsi < 30), "RSI<35": m(rsi < 35),
        "StochK<15": m(k < 15), "StochK<20": m(k < 20),
        "MA20stretch-2": m(c < ma20 - 2 * v), "MA20stretch-2.5": m(c < ma20 - 2.5 * v),
        "MA20stretch-3": m(c < ma20 - 3 * v),
        "BB-low-touch": m(c <= bb_lo),
        "4down": m(consec_down >= 4), "5down": m(consec_down >= 5), "6down": m(consec_down >= 6),
        "engulf-bull": m(engulf_bull), "hammer": m(hammer & np.r_[False, consec_down[:-1] >= 2]),
        "flip-bull3": m(flip_bull),
    }
    sell_signals = {
        "RSI>75": m(rsi > 75), "RSI>70": m(rsi > 70), "RSI>65": m(rsi > 65),
        "StochK>85": m(k > 85), "StochK>80": m(k > 80),
        "MA20stretch+2": m(c > ma20 + 2 * v), "MA20stretch+2.5": m(c > ma20 + 2.5 * v),
        "MA20stretch+3": m(c > ma20 + 3 * v),
        "BB-high-touch": m(c >= bb_hi),
        "4up": m(consec_up >= 4), "5up": m(consec_up >= 5), "6up": m(consec_up >= 6),
        "engulf-bear": m(engulf_bear), "shooting": m((upper_wick >= 2 * np.abs(body)) & (lower_wick <= 0.5 * np.abs(body) + 1e-9) & np.r_[False, consec_up[:-1] >= 2]),
        "flip-bear3": m(flip_bear),
    }
    # ensemble: count of side signals firing on the same bar
    buy_stack = np.vstack(list(buy_signals.values()))
    sell_stack = np.vstack(list(sell_signals.values()))
    buy_signals["ENS>=2"] = ok & (buy_stack.sum(axis=0) >= 2) & (vol > 0)
    buy_signals["ENS>=3"] = ok & (buy_stack.sum(axis=0) >= 3) & (vol > 0)
    sell_signals["ENS>=2"] = ok & (sell_stack.sum(axis=0) >= 2) & (vol > 0)
    sell_signals["ENS>=3"] = ok & (sell_stack.sum(axis=0) >= 3) & (vol > 0)
    return {"o": o, "h": h, "l": l, "c": c, "vol": vol, "time": df["time"].to_numpy(),
            "buy": buy_signals, "sell": sell_signals}


def simulate(f, trig, direction, tp_k, sl_k, lo, hi):
    o, h, l, vol = f["o"], f["h"], f["l"], f["vol"]
    idx = np.where(trig[lo:hi])[0] + lo + 1
    idx = idx[(idx < hi - 1) & (idx < len(o) - 1)]
    v = vol[idx]
    ok = ~np.isnan(v) & (v > 0)
    idx, v = idx[ok], v[ok]
    if len(idx) == 0:
        return np.array([])
    entry = o[idx]
    tp = entry + direction * tp_k * v
    sl = entry - direction * sl_k * v
    n_tr = len(idx)
    exit_px = np.full(n_tr, np.nan)
    end_cap = np.minimum(idx + TIME_STOP, hi - 2)
    active = np.arange(n_tr)
    for step in range(0, TIME_STOP + 1):
        if len(active) == 0:
            break
        rows = idx[active] + step
        inb = rows <= end_cap[active]
        act, rows = active[inb], rows[inb]
        out_all = active[~inb]
        if len(out_all):
            last = np.minimum(idx[out_all] + TIME_STOP, len(o) - 1)
            exit_px[out_all] = o[last]
        if len(act) == 0:
            break
        o_v, h_v, l_v = o[rows], h[rows], l[rows]
        if direction > 0:
            gap = o_v <= sl[act]
            hit_sl = l_v <= sl[act]
            hit_tp = h_v >= tp[act]
        else:
            gap = o_v >= sl[act]
            hit_sl = h_v >= sl[act]
            hit_tp = l_v <= tp[act]
        done = gap | hit_sl | hit_tp | (rows >= end_cap[act])
        d = act[done]
        if len(d):
            px = np.where(gap[done], o[rows[done]],
                          np.where(hit_sl[done], sl[d],
                                   np.where(hit_tp[done], tp[d], o[rows[done]])))
            exit_px[d] = px
        active = act[~done]
    ok2 = ~np.isnan(exit_px)
    return (exit_px[ok2] - entry[ok2]) * direction - COST


def pvalue(wr, be, n):
    """One-sided binomial (normal approx) p for WR > BE."""
    p = be / 100.0
    se = math.sqrt(p * (1 - p) / n)
    if se == 0:
        return 1.0
    z = (wr / 100.0 - p) / se
    return 0.5 * (1 - math.erf(z / math.sqrt(2)))


def draw_window(rng, t):
    lo = int(np.searchsorted(t, np.datetime64("2003-06-01")))
    hi = int(np.searchsorted(t, np.datetime64("2025-06-01")))
    s = rng.integers(lo, hi)
    e = int(np.searchsorted(t, t[s] + np.timedelta64(365, "D")))
    return s, min(e, len(t) - 1)


def eval_all(f, lo, hi):
    rows = []
    for side, signals, direction in (("BUY", f["buy"], 1), ("SELL", f["sell"], -1)):
        for name, trig in signals.items():
            for tp_k, sl_k in GEOMS:
                arr = simulate(f, trig, direction, tp_k, sl_k, lo, hi)
                if len(arr) < MIN_N:
                    continue
                be = sl_k / (tp_k + sl_k) * 100
                wr = float((arr > 0).mean()) * 100
                e = float(arr.mean())
                wins, losses = arr[arr > 0], arr[arr <= 0]
                pf = float(wins.sum() / -losses.sum()) if losses.sum() < 0 else None
                rows.append({
                    "signal": name, "dir": side, "tp": tp_k, "sl": sl_k, "be": round(be, 1),
                    "n": int(len(arr)), "wr": round(wr, 1), "e": round(e, 3),
                    "total": round(float(arr.sum()), 1),
                    "pf": round(pf, 2) if pf else None,
                    "p": round(pvalue(wr, be, len(arr)), 5),
                })
    return rows


def main():
    df = load()
    f = features(df)
    t = f["time"]
    rng = np.random.default_rng(SEED)
    s1, e1 = draw_window(rng, t)
    s2, e2 = draw_window(rng, t)
    w1 = f"{str(t[s1])[:10]} .. {str(t[e1])[:10]}"
    w2 = f"{str(t[s2])[:10]} .. {str(t[e2])[:10]}"
    print(f"window1 (MAIN): {w1}")
    print(f"window2 (check): {w2}\n")

    rows = eval_all(f, s1, e1)
    print(f"candidates with n>={MIN_N}: {len(rows)}")

    sig = [r for r in rows if r["p"] < 0.05 and r["e"] > 0]
    by_e_all = sorted(rows, key=lambda r: -r["e"])
    by_e = sorted(sig, key=lambda r: -r["e"])
    by_p = sorted(sig, key=lambda r: r["p"])

    print(f"\n=== TOP 15 BY E — ALL 272 (p<0.05 แสดงเครื่องหมาย *) — window {w1} ===")
    print(f"{'signal':16s} {'dir':5s} {'TP/SL':8s} {'BE%':>5s} {'n':>5s} {'WR%':>6s} {'E':>7s} {'PF':>5s} {'p':>8s}")
    for r in by_e_all[:15]:
        star = "*" if (r["p"] < 0.05 and r["e"] > 0) else " "
        print(f"{r['signal']:16s} {r['dir']:5s} {str(r['tp'])+'/'+str(r['sl']):8s} {r['be']:5.1f} {r['n']:5d} {r['wr']:6.1f} {r['e']:7.2f} {str(r['pf']):>5s} {r['p']:8.5f}{star}")

    print(f"\n=== TOP 15 BY E (p<0.05, E>0) — window {w1} ===")
    for r in by_e[:15]:
        print(f"{r['signal']:16s} {r['dir']:5s} {str(r['tp'])+'/'+str(r['sl']):8s} {r['be']:5.1f} {r['n']:5d} {r['wr']:6.1f} {r['e']:7.2f} {str(r['pf']):>5s} {r['p']:8.5f}")

    print(f"\n=== TOP 10 BY SIGNIFICANCE ===")
    for r in by_p[:10]:
        print(f"{r['signal']:16s} {r['dir']:5s} {str(r['tp'])+'/'+str(r['sl']):8s} {r['be']:5.1f} {r['n']:5d} {r['wr']:6.1f} {r['e']:7.2f} p={r['p']:.6f}")

    # persistence: same specs on window2
    top = by_e[:15]
    rows2 = {(r["signal"], r["dir"], r["tp"], r["sl"]): r for r in eval_all(f, s2, e2)}
    print(f"\n=== SAME TOP SPECS ON window2 {w2} ===")
    kept = 0
    for r in top:
        r2 = rows2.get((r["signal"], r["dir"], r["tp"], r["sl"]))
        mark = ""
        if r2:
            mark = f"n={r2['n']} WR={r2['wr']} E={r2['e']}"
            if r2["e"] > 0:
                kept += 1
        else:
            mark = "no-trades"
        print(f"{r['signal']:16s} {r['dir']:5s} {str(r['tp'])+'/'+str(r['sl']):8s} -> {mark}")
    print(f"\npersisted E>0 on window2: {kept}/{len(top)}")

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({
        "window1": w1, "window2": w2, "tested_with_min_n": len(rows),
        "significant": len(sig), "top_by_e": by_e, "top_by_p": by_p,
    }, indent=1))


if __name__ == "__main__":
    sys.exit(main())
