#!/usr/bin/env python3
"""PURE BET PATTERN SEARCH — zero theory, zero indicator meaning.

Search space (built from scratch, nothing reused):
  pattern  : last-4-bar direction code (16 codes) — pure price path shape
  polarity : BUY / SELL
  geometry : TP/SL in units of rolling 1-day vol (5 grids)
  cond     : none / h4 close>ema20 / h4 close<ema20 (pure binary fact)
Execution (broker-exact): trigger on CLOSED bar -> enter NEXT bar open.
Exit: explicit TP/SL levels, pessimistic same-bar (SL first), time-stop 3 days.
Cost 0.035% of entry per trade.

Splits (luck control, math not theory):
  TRAIN 2003-2021  ->  search
  VAL   2022-2024.5 ->  survivors only
  HOLD  2024.5-2026  ->  FINAL, one pass, reported as-is

Winner = val E>0 AND val WR > BE+2pp AND holdout n>=200 AND holdout E>0.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/pure_bet_search_2026-12-13.json"

COST_PCT = 0.00035
TIME_STOP_BARS = 864  # 3 trading days of M5
GEOMS = [(0.5, 0.5), (0.75, 0.75), (1.0, 1.0), (1.0, 2.0), (2.0, 1.0)]
CONDS = ["none", "h4up", "h4down"]

TRAIN = ("2003-01-01", "2022-01-01")
VAL = ("2022-01-01", "2024-07-01")
HOLD = ("2024-07-01", "2026-12-31")


def load() -> pd.DataFrame:
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))]
    df = pd.concat(frames).sort_values("time").drop_duplicates("time").reset_index(drop=True)
    return df


def features(df: pd.DataFrame) -> dict:
    c = df["close"].to_numpy()
    o = df["open"].to_numpy()
    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    up = (c > o).astype(np.int8)
    dn = (c < o).astype(np.int8)
    doji = (up | dn) == 0
    # direction bit per bar: doji inherits previous direction
    bit = np.where(up == 1, 1, np.where(dn == 1, 0, np.nan))
    for i in np.where(np.isnan(bit))[0]:
        bit[i] = bit[i - 1] if i > 0 else 1
    bit = bit.astype(np.int8)
    # last-4-bar pattern code: code at bar i = shape of bars i-3..i
    b0, b1, b2, b3 = bit, np.roll(bit, 1), np.roll(bit, 2), np.roll(bit, 3)
    code = b3 * 8 + b2 * 4 + b1 * 2 + b0
    # rolling 1-day vol (std of last 288 closes, in price pts)
    s = pd.Series(c)
    vol = s.rolling(288, min_periods=100).std().to_numpy()
    # h4 ema20 state via resample
    h4 = df.set_index("time")["close"].resample("4h").last().dropna()
    ema = h4.ewm(span=20, adjust=False).mean()
    h4state = np.sign(h4 - ema)
    df2 = df.copy()
    df2["bucket"] = df2["time"].dt.floor("4h")
    hmap = pd.DataFrame({"bucket": h4state.index, "h4s": h4state.values})
    df2 = df2.merge(hmap, on="bucket", how="left")
    h4s = df2["h4s"].to_numpy()
    return {"o": o, "h": h, "l": l, "c": c, "code": code, "vol": vol, "h4s": h4s, "time": df["time"].to_numpy()}


def simulate(trig: np.ndarray, f: dict, direction: int, tp_k: float, sl_k: float, lo_i: int, hi_i: int) -> np.ndarray:
    """Vectorized: trigger on closed bar i -> entry at open[i+1]; SL-first pessimism;
    SL-gap fills at open; time-stop exit at the capped bar's open. Returns pnl array."""
    o, h, l, vol = f["o"], f["h"], f["l"], f["vol"]
    idx = np.where(trig[lo_i:hi_i])[0] + lo_i + 1  # entry bar = bar after trigger
    idx = idx[(idx < hi_i - 1) & (idx < len(o) - 1)]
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
    end_cap = np.minimum(idx + TIME_STOP_BARS, hi_i - 2)
    active = np.arange(n_tr)
    for step in range(0, TIME_STOP_BARS + 1):
        if len(active) == 0:
            break
        rows = idx[active] + step
        inb = rows <= end_cap[active]
        act, rows = active[inb], rows[inb]
        timed_out_all = active[~inb]
        if len(timed_out_all):
            last = np.minimum(idx[timed_out_all] + TIME_STOP_BARS, len(o) - 1)
            exit_px[timed_out_all] = o[last]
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
            px = np.where(
                gap[done], o[rows[done]],
                np.where(hit_sl[done], sl[d],
                         np.where(hit_tp[done], tp[d], o[rows[done]])))
            exit_px[d] = px
        active = act[~done]
    ok2 = ~np.isnan(exit_px)
    pnl = (exit_px[ok2] - entry[ok2]) * direction - entry[ok2] * COST_PCT
    return pnl


def be_wr(tp_k: float, sl_k: float) -> float:
    return sl_k / (tp_k + sl_k) * 100.0


def eval_split(f: dict, trig: np.ndarray, direction: int, tp_k: float, sl_k: float, a: str, b: str) -> dict:
    t = f["time"]
    lo_i = np.searchsorted(t, np.datetime64(a))
    hi_i = np.searchsorted(t, np.datetime64(b + "T23:59"))
    trades = simulate(trig, f, direction, tp_k, sl_k, lo_i, hi_i)
    if len(trades) == 0:
        return {"n": 0}
    arr = np.array(trades)
    wins = arr[arr > 0]
    losses = arr[arr <= 0]
    return {
        "n": len(arr),
        "wr": round(float((arr > 0).mean()) * 100, 1),
        "e": round(float(arr.mean()), 3),
        "pf": round(float(wins.sum() / -losses.sum()), 2) if losses.sum() < 0 else None,
        "total": round(float(arr.sum()), 1),
    }


def main() -> None:
    df = load()
    print(f"bars: {len(df):,}")
    f = features(df)
    n = len(df)
    code = f["code"]
    vol_ok = ~np.isnan(f["vol"])
    h4s = f["h4s"]

    candidates = []
    report = []
    for pat in range(16):
        base = (code == pat) & vol_ok & (np.arange(n) > 300)
        if base.sum() < 500:
            continue
        for cond in CONDS:
            if cond == "h4up":
                trig = base & (h4s > 0)
            elif cond == "h4down":
                trig = base & (h4s < 0)
            else:
                trig = base
            if trig.sum() < 500:
                continue
            for direction, dname in ((1, "BUY"), (-1, "SELL")):
                for tp_k, sl_k in GEOMS:
                    candidates.append((pat, cond, direction, dname, tp_k, sl_k, trig))
    print(f"candidates: {len(candidates)}")

    survivors = []
    for pat, cond, direction, dname, tp_k, sl_k, trig in candidates:
        tr = eval_split(f, trig, direction, tp_k, sl_k, *TRAIN)
        if tr.get("n", 0) < 1500:
            continue
        be = be_wr(tp_k, sl_k)
        if tr["e"] <= 0 or tr["wr"] < be + 2.0:
            continue
        va = eval_split(f, trig, direction, tp_k, sl_k, *VAL)
        if va.get("n", 0) < 300:
            continue
        if va["e"] > 0 and va["wr"] > be + 2.0:
            survivors.append({
                "pattern": format(pat, "04b"), "cond": cond, "dir": dname,
                "tp": tp_k, "sl": sl_k, "be": round(be, 1),
                "train": tr, "val": va,
                "_key": (pat, cond, direction, tp_k, sl_k, trig),
            })
    train_pass = sum(1 for s in survivors)
    print(f"val-survivors (train-passed -> val-passed): {len(survivors)}")

    # FINAL: holdout, one pass, reported as-is
    final = []
    for s in survivors:
        pat, cond, direction, tp_k, sl_k, trig = s.pop("_key")
        ho = eval_split(f, trig, direction, tp_k, sl_k, *HOLD)
        s["holdout"] = ho
        ok = ho.get("n", 0) >= 200 and ho.get("e", 0) > 0
        s["winner"] = bool(ok)
        if ok:
            final.append(s)

    print(f"\nsurvivors after holdout (winners): {len(final)} / tested {len(candidates)}")
    print(f"\n{'pat':5s} {'cond':8s} {'dir':5s} {'TP/SL':7s} {'BE%':>5s} | {'tr n':>6s} {'trWR':>6s} {'trE':>7s} | {'va n':>5s} {'vaWR':>6s} {'vaE':>7s} | {'ho n':>5s} {'hoWR':>6s} {'hoE':>7s}")
    for s in sorted(survivors, key=lambda x: -x["holdout"].get("e", -9)):
        tr, va, ho = s["train"], s["val"], s["holdout"]
        print(
            f"{s['pattern']:5s} {s['cond']:8s} {s['dir']:5s} {str(s['tp'])+'/'+str(s['sl']):7s} {s['be']:5.1f} | "
            f"{tr['n']:6d} {tr['wr']:6.1f} {tr['e']:7.2f} | "
            f"{va['n']:5d} {va['wr']:6.1f} {va['e']:7.2f} | "
            f"{ho.get('n',0):5d} {ho.get('wr',0):6.1f} {ho.get('e',0):7.2f}"
        )
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({
        "tested": len(candidates),
        "survivors_val": len(survivors),
        "winners": final,
        "all_survivors": survivors,
    }, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
