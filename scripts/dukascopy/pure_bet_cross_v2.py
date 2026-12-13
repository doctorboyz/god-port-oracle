#!/usr/bin/env python3
"""PURE BET CROSS SEARCH v2 — full cartesian product.

Dimensions (crossed exhaustively):
  entry cond    : none / h4up / h4down
  entry trigger : 4-bar direction code (16)
  exit method   : TP/SL only / h4flip / exit-pattern P (16)  -> 18
                  (TP/SL always armed as broker-exact backstop)
  TP:SL         : (0.5,0.5) (0.75,0.75) (1,1) (1,2) (2,1) in 1-day-vol units
  direction     : BUY / SELL
  asset         : XAUUSD (EURUSD: run when download completes)
Grid = 3 x 16 x 18 x 5 x 2 = 8,640 candidates.

Execution: every entry trigger = one bet (census). Trigger on closed bar ->
entry next open; exit trigger on closed bar -> exit next open; TP/SL explicit
levels, SL-first same bar, SL-gap fills at open; time-stop 3 days.
Cost 0.035% per bet. Splits: TRAIN 2003-2021 / VAL 2022-2024.5 / HOLD
2024.5-2026 (one pass). Survivor: train & val E>0 and WR>BE+2pp, holdout
n>=200 & E>0.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]

ASSET = sys.argv[1] if len(sys.argv) > 1 else "XAUUSD"
M5_DIR = (BASE / "data/research/dukascopy/m5") if ASSET == "XAUUSD" else (BASE / "data/research/dukascopy_eurusd/m5")
OUT_JSON = BASE / f"psi/outbox/pure_bet_cross_v2_{ASSET.lower()}_2026-12-13.json"

COST_PCT = 0.00035
TIME_STOP_BARS = 864
GEOMS = [(0.5, 0.5), (0.75, 0.75), (1.0, 1.0), (1.0, 2.0), (2.0, 1.0)]
ENTRY_CONDS = ["none", "h4up", "h4down"]
EXIT_METHODS = [("tpsl", None), ("h4flip", None)] + [("pat", p) for p in range(16)]

TRAIN = ("2003-01-01", "2022-01-01")
VAL = ("2022-01-01", "2024-07-01")
HOLD = ("2024-07-01", "2026-12-31")


def load() -> pd.DataFrame:
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob(f"{ASSET}_M5_*.csv"))]
    return pd.concat(frames).sort_values("time").drop_duplicates("time").reset_index(drop=True)


def features(df: pd.DataFrame) -> dict:
    c = df["close"].to_numpy()
    o = df["open"].to_numpy()
    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    up = (c > o).astype(np.int8)
    dn = (c < o).astype(np.int8)
    bit = np.where(up == 1, 1, np.where(dn == 1, 0, np.nan))
    for i in np.where(np.isnan(bit))[0]:
        bit[i] = bit[i - 1] if i > 0 else 1
    bit = bit.astype(np.int8)
    b1, b2, b3 = np.roll(bit, 1), np.roll(bit, 2), np.roll(bit, 3)
    code = b3 * 8 + b2 * 4 + b1 * 2 + bit
    vol = pd.Series(c).rolling(288, min_periods=100).std().to_numpy()
    h4 = df.set_index("time")["close"].resample("4h").last().dropna()
    ema = h4.ewm(span=20, adjust=False).mean()
    h4state = np.sign(h4 - ema)
    df2 = df.copy()
    df2["bucket"] = df2["time"].dt.floor("4h")
    hmap = pd.DataFrame({"bucket": h4state.index, "h4s": h4state.values})
    df2 = df2.merge(hmap, on="bucket", how="left")
    return {"o": o, "h": h, "l": l, "c": c, "code": code, "vol": vol,
            "h4s": df2["h4s"].to_numpy(), "time": df["time"].to_numpy()}


def simulate(f, trig, direction, tp_k, sl_k, exit_kind, exit_pat, lo_i, hi_i):
    o, h, l, code, vol, h4s = f["o"], f["h"], f["l"], f["code"], f["vol"], f["h4s"]
    idx = np.where(trig[lo_i:hi_i])[0] + lo_i + 1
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
        out_all = active[~inb]
        if len(out_all):
            last = np.minimum(idx[out_all] + TIME_STOP_BARS, len(o) - 1)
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
        # exit trigger / h4flip evaluated on the PREVIOUS closed bar -> exit at this open
        prev = rows - 1
        trig_exit = np.zeros(len(act), dtype=bool)
        if exit_kind == "pat":
            trig_exit = code[prev] == exit_pat
        elif exit_kind == "h4flip":
            trig_exit = np.where(direction > 0, h4s[prev] < 0, h4s[prev] > 0)
        timeout = rows >= end_cap[act]
        done = gap | hit_sl | hit_tp | trig_exit | timeout
        d = act[done]
        if len(d):
            px = np.where(
                gap[done], o[rows[done]],
                np.where(hit_sl[done], sl[d],
                         np.where(hit_tp[done], tp[d], o[rows[done]])))
            exit_px[d] = px
        active = act[~done]
    ok2 = ~np.isnan(exit_px)
    return (exit_px[ok2] - entry[ok2]) * direction - entry[ok2] * COST_PCT


def be_wr(tp_k, sl_k):
    return sl_k / (tp_k + sl_k) * 100.0


def eval_split(f, trig, direction, tp_k, sl_k, exit_kind, exit_pat, a, b):
    t = f["time"]
    lo_i = int(np.searchsorted(t, np.datetime64(a)))
    hi_i = int(np.searchsorted(t, np.datetime64(b + "T23:59")))
    trades = simulate(f, trig, direction, tp_k, sl_k, exit_kind, exit_pat, lo_i, hi_i)
    if len(trades) == 0:
        return {"n": 0}
    arr = trades
    return {
        "n": int(len(arr)),
        "wr": round(float((arr > 0).mean()) * 100, 1),
        "e": round(float(arr.mean()), 3),
        "total": round(float(arr.sum()), 1),
    }


def main():
    df = load()
    print(f"asset={ASSET} bars={len(df):,}")
    f = features(df)
    n = len(df)
    code = f["code"]
    vol_ok = ~np.isnan(f["vol"])
    h4s = f["h4s"]
    warm = np.arange(n) > 300

    pat_masks = [(p, (code == p) & vol_ok & warm) for p in range(16)]
    count = 0
    survivors = []
    for cond in ENTRY_CONDS:
        if cond == "h4up":
            cond_m = h4s > 0
        elif cond == "h4down":
            cond_m = h4s < 0
        else:
            cond_m = np.ones(n, dtype=bool)
        for entry_pat, pmask in pat_masks:
            base = pmask & cond_m
            if base.sum() < 500:
                continue
            for direction, dname in ((1, "BUY"), (-1, "SELL")):
                for tp_k, sl_k in GEOMS:
                    for exit_kind, exit_pat in EXIT_METHODS:
                        count += 1
                        tr = eval_split(f, base, direction, tp_k, sl_k, exit_kind, exit_pat, *TRAIN)
                        if tr.get("n", 0) < 1500 or tr["e"] <= 0:
                            continue
                        be = be_wr(tp_k, sl_k)
                        if tr["wr"] < be + 2.0:
                            continue
                        va = eval_split(f, base, direction, tp_k, sl_k, exit_kind, exit_pat, *VAL)
                        if va.get("n", 0) < 300:
                            continue
                        if va["e"] > 0 and va["wr"] > be + 2.0:
                            survivors.append({
                                "cond": cond, "entry": format(entry_pat, "04b"), "dir": dname,
                                "tp": tp_k, "sl": sl_k, "be": round(be, 1),
                                "exit": exit_kind if exit_kind != "pat" else f"pat{format(exit_pat, '04b')}",
                                "train": tr, "val": va,
                            })
    print(f"tested={count} val-survivors={len(survivors)}")

    final = []
    for s in survivors:
        exit_kind = "pat" if s["exit"].startswith("pat") else s["exit"]
        exit_pat = int(s["exit"][3:], 2) if s["exit"].startswith("pat") else None
        cond_m = {"h4up": h4s > 0, "h4down": h4s < 0}.get(s["cond"], np.ones(n, dtype=bool))
        base = (code == int(s["entry"], 2)) & cond_m & vol_ok & warm
        ho = eval_split(f, base, 1 if s["dir"] == "BUY" else -1, s["tp"], s["sl"],
                        exit_kind, exit_pat, *HOLD)
        s["holdout"] = ho
        s["winner"] = bool(ho.get("n", 0) >= 200 and ho.get("e", 0) > 0)
        if s["winner"]:
            final.append(s)

    print(f"winners (holdout E>0, n>=200): {len(final)}")
    print(f"\n{'cond':8s} {'entry':5s} {'dir':5s} {'TP/SL':7s} {'exit':8s} {'BE%':>5s} | {'tr n':>6s} {'trWR':>6s} {'trE':>7s} | {'va n':>5s} {'vaWR':>6s} {'vaE':>7s} | {'ho n':>5s} {'hoWR':>6s} {'hoE':>7s}")
    for s in sorted(survivors, key=lambda x: -x["holdout"].get("e", -9))[:40]:
        tr, va, ho = s["train"], s["val"], s["holdout"]
        print(
            f"{s['cond']:8s} {s['entry']:5s} {s['dir']:5s} {str(s['tp'])+'/'+str(s['sl']):7s} {s['exit']:8s} {s['be']:5.1f} | "
            f"{tr['n']:6d} {tr['wr']:6.1f} {tr['e']:7.2f} | "
            f"{va['n']:5d} {va['wr']:6.1f} {va['e']:7.2f} | "
            f"{ho.get('n',0):5d} {ho.get('wr',0):6.1f} {ho.get('e',0):7.2f}"
        )

    def _np_safe(o):
        if isinstance(o, np.bool_):
            return bool(o)
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, np.floating):
            return float(o)
        raise TypeError(o)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({
        "asset": ASSET, "tested": count, "survivors": len(survivors),
        "winners": len(final), "all_survivors": survivors,
    }, indent=1, ensure_ascii=False, default=_np_safe))


if __name__ == "__main__":
    sys.exit(main())
