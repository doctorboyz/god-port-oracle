#!/usr/bin/env python3
"""FIX TESTS — doctorboyz 4 hypotheses, 20/12.

T1: larger timeframe (H1) — spread 0.40 becomes proportionally smaller
    vs bigger TP/SL; same signal library on H1 bars (vol = 24-bar std).
T2: opposite bets — every BUY signal also fired as a SELL bet and vice
    versa (direction inversion, never tested before).
T3: combined signals as AND-pairs of the strongest triggers (never tested;
    previously only score-count ensembles existed).
T4: golden equity — compounding sizing: units = floor(equity/1000), lot =
    units*0.01 (anti-martingale, min 1 unit), vs fixed 1 oz, on the champion.
All evaluated per-year (2004-2026) with significance, cost 0.40 flat.
"""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/reversal_fix_tests_2026-12-20.json"

COST = 0.40
GEOMS = [(0.5, 0.5), (0.75, 0.75), (1.0, 1.0), (1.5, 1.5), (1.0, 2.0), (2.0, 1.0), (0.5, 1.0), (1.0, 0.5)]
MIN_N = 100


def load_m5():
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))]
    return pd.concat(frames).sort_values("time").drop_duplicates("time").reset_index(drop=True)


def to_h1(df):
    return (df.set_index("time")
            .resample("1h")
            .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
            .dropna()
            .reset_index())


def features(df, vol_bars):
    o, h, l, c = df["open"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    delta = np.diff(c, prepend=c[0])
    up = np.where(delta > 0, delta, 0.0)
    dn = np.where(delta < 0, -delta, 0.0)
    au = pd.Series(up).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    ad = pd.Series(dn).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    rsi = 100 - 100 / (1 + np.divide(au, np.maximum(ad, 1e-12)))
    ll = pd.Series(l).rolling(14, min_periods=14).min().to_numpy()
    hh = pd.Series(h).rolling(14, min_periods=14).max().to_numpy()
    raw_k = 100 * (c - ll) / np.maximum(hh - ll, 1e-12)
    k = pd.Series(raw_k).rolling(3, min_periods=3).mean().to_numpy()
    ma20 = pd.Series(c).rolling(20, min_periods=20).mean().to_numpy()
    vol = pd.Series(c).rolling(vol_bars, min_periods=vol_bars // 3).std().to_numpy()
    sd20 = pd.Series(c).rolling(20, min_periods=20).std().to_numpy()
    body = c - o
    red, green = body < 0, body > 0
    bit = np.where(green, 1, np.where(red, 0, np.nan))
    for i in np.where(np.isnan(bit))[0]:
        bit[i] = bit[i - 1] if i > 0 else 1
    bit = bit.astype(int)
    cd_ = np.zeros(len(c), dtype=int)
    cu_ = np.zeros(len(c), dtype=int)
    for i in range(1, len(c)):
        if bit[i] == 0:
            cd_[i] = cd_[i - 1] + 1
        else:
            cu_[i] = cu_[i - 1] + 1
    warm = 300
    ok = np.arange(len(c)) > warm

    def m(mask):
        return ok & mask & (vol > 0)

    buy = {
        "RSI<25": m(rsi < 25), "RSI<30": m(rsi < 30),
        "StochK<15": m(k < 15), "StochK<20": m(k < 20),
        "BB-low": m(c <= ma20 - 2 * sd20),
        "4down": m(cd_ >= 4), "6down": m(cd_ >= 6),
    }
    sell = {
        "RSI>75": m(rsi > 75), "RSI>70": m(rsi > 70),
        "StochK>85": m(k > 85), "StochK>80": m(k > 80),
        "BB-high": m(c >= ma20 + 2 * sd20),
        "4up": m(cu_ >= 4), "6up": m(cu_ >= 6),
    }
    # T3: AND-pairs of the strongest oversold triggers (BUY side) + mirror SELL
    buy["RSI<25&Stoch<15"] = buy["RSI<25"] & buy["StochK<15"]
    buy["RSI<25&4down"] = buy["RSI<25"] & buy["4down"]
    buy["RSI<25&BB-low"] = buy["RSI<25"] & buy["BB-low"]
    buy["Stoch<15&4down"] = buy["StochK<15"] & buy["4down"]
    buy["Stoch<15&BB-low"] = buy["StochK<15"] & buy["BB-low"]
    buy["RSI<30&Stoch<20"] = buy["RSI<30"] & buy["StochK<20"]
    sell["RSI>75&Stoch>85"] = sell["RSI>75"] & sell["StochK>85"]
    sell["RSI>75&4up"] = sell["RSI>75"] & sell["4up"]
    sell["Stoch>85&4up"] = sell["StochK>85"] & sell["4up"]
    sell["RSI>70&Stoch>80"] = sell["RSI>70"] & sell["StochK>80"]
    return {"o": o, "h": h, "l": l, "c": c, "vol": vol, "time": df["time"].to_numpy(),
            "buy": buy, "sell": sell}


def simulate(f, trig, direction, tp_k, sl_k, lo, hi, time_stop):
    o, h, l, vol = f["o"], f["h"], f["l"], f["vol"]
    idx = np.where(trig[lo:hi])[0] + lo + 1
    idx = idx[(idx < hi - 1) & (idx < len(o) - 1)]
    v = vol[idx]
    ok = ~np.isnan(v) & (v > 0)
    idx, v = idx[ok], v[ok]
    if len(idx) == 0:
        return np.array([]), idx
    entry = o[idx]
    tp = entry + direction * tp_k * v
    sl = entry - direction * sl_k * v
    n_tr = len(idx)
    exit_px = np.full(n_tr, np.nan)
    end_cap = np.minimum(idx + time_stop, hi - 2)
    active = np.arange(n_tr)
    for step in range(0, time_stop + 1):
        if len(active) == 0:
            break
        rows = idx[active] + step
        inb = rows <= end_cap[active]
        act, rows = active[inb], rows[inb]
        out_all = active[~inb]
        if len(out_all):
            last = np.minimum(idx[out_all] + time_stop, len(o) - 1)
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
    return (exit_px[ok2] - entry[ok2]) * direction - COST, idx[ok2]


def pvalue(wr, be, n):
    p = be / 100.0
    se = math.sqrt(p * (1 - p) / n)
    if se == 0:
        return 1.0
    z = (wr / 100.0 - p) / se
    return 0.5 * (1 - math.erf(z / math.sqrt(2)))


def yearly_table(f, specs, time_stop, label):
    """specs: list of (signal, dir, tp, sl, trig_array, direction_int)."""
    t = f["time"]
    out = {}
    for y in range(2004, 2027):
        s = int(np.searchsorted(t, np.datetime64(f"{y}-01-01")))
        e = min(int(np.searchsorted(t, np.datetime64(f"{y + 1}-01-01"))), len(t) - 1)
        if s >= len(t) - 100:
            break
        row = {}
        for name, dname, tp_k, sl_k, trig, direction in specs:
            arr, _ = simulate(f, trig, direction, tp_k, sl_k, s, e, time_stop)
            if len(arr) >= MIN_N:
                be = sl_k / (tp_k + sl_k) * 100
                wr = float((arr > 0).mean()) * 100
                row[name] = {"n": len(arr), "wr": round(wr, 1), "e": round(float(arr.mean()), 3),
                             "total": round(float(arr.sum()), 1),
                             "p": round(pvalue(wr, be, len(arr)), 5),
                             "sig": bool(pvalue(wr, be, len(arr)) < 0.05 and arr.mean() > 0)}
        out[y] = row
    print(f"\n===== {label} =====")
    hdr = f"{'year':6s} " + " ".join(f"{n[:14]:>16s}" for n, *_ in specs)
    print(hdr)
    for y, row in out.items():
        cells = []
        for name, *_ in specs:
            r = row.get(name)
            cells.append(f"{r['e']:+.2f}{'*' if r['sig'] else ' '} n{r['n']}" if r else "—".rjust(16))
        print(f"{y:6d} " + " ".join(f"{c:>16s}" for c in cells))
    totals = {}
    for name, dname, tp_k, sl_k, trig, direction in specs:
        arr, _ = simulate(f, trig, direction, tp_k, sl_k, 0, len(f["time"]) - 1, time_stop)
        sig_years = sum(1 for y in out if (r := out[y].get(name)) and r["sig"])
        totals[name] = {"total": round(float(arr.sum()), 1), "n": int(len(arr)),
                        "e": round(float(arr.mean()), 3), "sig_years": sig_years}
        print(f"TOTAL {name}: total={totals[name]['total']:+.0f} pts · n={totals[name]['n']} · E={totals[name]['e']:+.3f} · sigYears={sig_years}")
    return out, totals


def t4_golden_equity(f, trig, tp_k, sl_k, time_stop):
    """Champion spec with compounding units = floor(equity/1000), min 1."""
    t = f["time"]
    equity = 1000.0
    peak = equity
    maxdd = 0.0
    eq_curve = []
    # sequential walk over triggers (no overlap: one bet at a time)
    trig_idx = np.where(trig)[0]
    pos_open = False
    entry_i = 0
    o, h, l, vol = f["o"], f["h"], f["l"], f["vol"]
    hi = len(t) - 1
    last_i = 0
    trades = 0
    for i in trig_idx:
        if i < 300 or i <= last_i:
            continue
        if pos_open:
            continue
        entry_i = i + 1
        if entry_i >= hi or np.isnan(vol[entry_i]) or vol[entry_i] <= 0:
            continue
        units = max(1, int(equity // 1000))
        entry = o[entry_i]
        tp = entry + tp_k * vol[entry_i]
        sl = entry - sl_k * vol[entry_i]
        exit_px = None
        for j in range(entry_i, min(entry_i + time_stop, hi)):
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
            jj = min(entry_i + time_stop, hi)
            exit_px = o[jj]
        pnl_pts = (exit_px - entry) - COST
        equity += pnl_pts * units
        peak = max(peak, equity)
        maxdd = min(maxdd, equity - peak)
        eq_curve.append(equity)
        pos_open = False
        last_i = jj
        trades += 1
    return {"final_equity": round(equity, 0), "start": 1000, "trades": trades,
            "maxdd_usd": round(maxdd, 0), "x": round(equity / 1000, 2)}


def main():
    df = load_m5()
    h1 = to_h1(df)
    print(f"M5 bars {len(df):,} · H1 bars {len(h1):,}")

    # T1: H1 with vol=24 bars, time stop 24 bars (1 day)
    fh = features(h1, vol_bars=24)
    specs_h1 = [
        ("RSI<25 B 2:1", "BUY", 2.0, 1.0, fh["buy"]["RSI<25"], 1),
        ("RSI<30 B 2:1", "BUY", 2.0, 1.0, fh["buy"]["RSI<30"], 1),
        ("StochK<15 B 1.5", "BUY", 1.5, 1.5, fh["buy"]["StochK<15"], 1),
        ("6down B 2:1", "BUY", 2.0, 1.0, fh["buy"]["6down"], 1),
        ("RSI<25&S B 2:1", "BUY", 2.0, 1.0, fh["buy"]["RSI<25&Stoch<15"], 1),
    ]
    yearly_table(fh, specs_h1, time_stop=24, label="T1: H1 timeframe (spread drag /3.5)")

    # T1b: same specs on M5 for direct comparison
    fm5 = features(df, vol_bars=288)
    specs_m5 = [
        ("RSI<25 B 2:1", "BUY", 2.0, 1.0, fm5["buy"]["RSI<25"], 1),
        ("StochK<15 B 1.5", "BUY", 1.5, 1.5, fm5["buy"]["StochK<15"], 1),
    ]
    yearly_table(fm5, specs_m5, time_stop=288, label="T1b: same specs on M5 (baseline)")

    # T2: opposite bets — BUY signals fired as SELL bets (M5)
    specs_opp = [
        ("RSI<25 -> SELL 2:1", "SELL", 2.0, 1.0, fm5["buy"]["RSI<25"], -1),
        ("RSI<25 -> SELL 1:2", "SELL", 1.0, 2.0, fm5["buy"]["RSI<25"], -1),
        ("6down -> SELL 2:1", "SELL", 2.0, 1.0, fm5["buy"]["6down"], -1),
        ("RSI>75 -> BUY 2:1", "BUY", 2.0, 1.0, fm5["sell"]["RSI>75"], 1),
        ("RSI>75 -> BUY 1:2", "BUY", 1.0, 2.0, fm5["sell"]["RSI>75"], 1),
        ("6up -> BUY 2:1", "BUY", 2.0, 1.0, fm5["sell"]["6up"], 1),
    ]
    yearly_table(fm5, specs_opp, time_stop=288, label="T2: OPPOSITE bets (signal fired, direction inverted)")

    # T3: AND-pair combined signals (M5)
    specs_pairs = [
        ("RSI<25&Stoch 2:1", "BUY", 2.0, 1.0, fm5["buy"]["RSI<25&Stoch<15"], 1),
        ("RSI<25&4down 2:1", "BUY", 2.0, 1.0, fm5["buy"]["RSI<25&4down"], 1),
        ("RSI<25&BB 2:1", "BUY", 2.0, 1.0, fm5["buy"]["RSI<25&BB-low"], 1),
        ("Stoch&4down 2:1", "BUY", 2.0, 1.0, fm5["buy"]["Stoch<15&4down"], 1),
        ("RSI<30&St20 2:1", "BUY", 2.0, 1.0, fm5["buy"]["RSI<30&Stoch<20"], 1),
        ("RSI>75&S85 S 2:1", "SELL", 2.0, 1.0, fm5["sell"]["RSI>75&Stoch>85"], -1),
    ]
    yearly_table(fm5, specs_pairs, time_stop=288, label="T3: COMBINED (AND-pair) signals")

    # T4: golden equity compounding on champion (M5, no-overlap)
    res = t4_golden_equity(fm5, fm5["buy"]["RSI<25"], 2.0, 1.0, 288)
    print("\n===== T4: GOLDEN EQUITY (compounding units=floor(E/1000), start $1,000) =====")
    print(json.dumps(res))

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"t4": res}, indent=1))


if __name__ == "__main__":
    sys.exit(main())
