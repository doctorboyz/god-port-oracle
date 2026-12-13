#!/usr/bin/env python3
"""Regime-only V2 test on Dukascopy 23.5y M5 (XAUUSD) — THE ONE SHOT.

Pre-registered 2026-12-12 (doctorboyz 'ลอง V2 ครับ') BEFORE running:
  V1 failed (6/10 eras positive, TIM 70%). The single change in V2:
  entry additionally requires TREND STRENGTH = |close - d1_ema20| / d1_atr14 >= 1.0
  (K=1.0 chosen a-priori by principle: one daily-ATR of stretch means the
  market is running, not oscillating around the mean — NOT fitted to results).
  Everything else identical to V1: state = d1+h4 EMA20 agreement (completed
  bars only), chandelier trailing 3x d1 ATR14, exit on state flip,
  cost 0.035% of entry price, 1 oz constant.

  Entry rule V2: flat AND state clear AND strength >= K -> enter next bar open.
  (V1 was transition-only; V2's condition naturally re-arms after a trailing
  exit, which the 3-ATR stop keeps far enough to avoid churn.)

  PASS criteria (identical to V1): E/trade > 0 after cost in >= 7/10 eras,
  beat random in >= 7/10 eras, time-in-market < 60%, chop eras (2015-2018.5,
  2020.3-2022.9) lose less than buy&hold. NO RETUNING — if this fails,
  the T1 direction closes permanently (no V3).
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/regime_only_v2_verdict_2026-12-12.json"

COST_PCT = 0.00035
ATR_MULT = 3.0
STRENGTH_K = 1.0  # pre-registered, do not tune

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
CHOP_ERAS = {3, 5}


def load_m5() -> pd.DataFrame:
    frames = [pd.read_csv(f, parse_dates=["time"]) for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))]
    return pd.concat(frames).sort_values("time").drop_duplicates("time").reset_index(drop=True)


def build_state(df: pd.DataFrame) -> pd.DataFrame:
    d = df.set_index("time").resample("1D").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()
    d["ema20"] = d["close"].ewm(span=20, adjust=False).mean()
    pc = d["close"].shift(1)
    tr = pd.concat(
        [d["high"] - d["low"], (d["high"] - pc).abs(), (d["low"] - pc).abs()], axis=1
    ).max(axis=1)
    d["atr14"] = tr.rolling(14).mean()
    d["d1_dir"] = np.sign(d["close"] - d["ema20"])
    d_state = d[["d1_dir", "atr14", "ema20"]].shift(1)  # completed previous day only

    h = df.set_index("time").resample("4h").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()
    h["ema20"] = h["close"].ewm(span=20, adjust=False).mean()
    h["h4_dir"] = np.sign(h["close"] - h["ema20"])
    h_state = h[["h4_dir"]].shift(1)

    df = df.copy()
    df["date"] = df["time"].dt.floor("D")
    df["h4_bucket"] = df["time"].dt.floor("4h")
    d_map = d_state.reset_index().rename(columns={"time": "date"})
    h_map = h_state.reset_index().rename(columns={"time": "h4_bucket"})
    df = df.merge(d_map, on="date", how="left").merge(h_map, on="h4_bucket", how="left")
    df["state"] = 0
    df.loc[(df["d1_dir"] > 0) & (df["h4_dir"] > 0), "state"] = 1
    df.loc[(df["d1_dir"] < 0) & (df["h4_dir"] < 0), "state"] = -1
    # strength: stretch from daily mean in daily-ATR units (previous completed day's ema/atr)
    df["strength"] = (df["close"] - df["ema20"]).abs() / df["atr14"]
    return df


def run_strategy(s: pd.DataFrame) -> list[dict]:
    t = s["time"].to_numpy()
    o = s["open"].to_numpy()
    hi = s["high"].to_numpy()
    lo = s["low"].to_numpy()
    st = s["state"].to_numpy().astype(int)
    strg = s["strength"].to_numpy(dtype=float)
    atr = s["atr14"].to_numpy(dtype=float)
    n = len(s)
    trades = []
    pos = 0
    entry_i = 0
    entry_px = stop = 0.0
    for i in range(1, n):
        if pos != 0:
            exit_px = None
            if pos > 0:
                if o[i] <= stop:
                    exit_px = o[i]
                elif lo[i] <= stop:
                    exit_px = stop
            else:
                if o[i] >= stop:
                    exit_px = o[i]
                elif hi[i] >= stop:
                    exit_px = stop
            if exit_px is None and st[i] != pos:
                exit_px = o[i]  # regime exit at next open
            if exit_px is not None:
                pnl = (exit_px - entry_px) * pos
                trades.append({"bars": i - entry_i, "pnl": pnl, "entry_px": entry_px, "dir": pos})
                pos = 0
        if pos == 0 and st[i] != 0 and not np.isnan(strg[i]) and strg[i] >= STRENGTH_K:
            if i + 1 < n:
                a = atr[i + 1]
                if np.isnan(a):
                    continue
                pos = st[i]
                entry_i = i + 1
                entry_px = o[i + 1]
                stop = entry_px - pos * ATR_MULT * a
    return trades


def stats(trades: list[dict]) -> dict:
    if not trades:
        return {"n": 0, "wr": None, "e_net": None, "e_random": None, "total": 0.0}
    pnl = np.array([t["pnl"] for t in trades])
    entry = np.array([t["entry_px"] for t in trades])
    net = pnl - entry * COST_PCT
    wins, losses = net[net > 0], net[net <= 0]
    return {
        "n": len(trades),
        "wr": round(float((net > 0).mean()) * 100, 1),
        "e_net": round(float(net.mean()), 3),
        "pf": round(float(wins.sum() / -losses.sum()), 2) if losses.sum() < 0 else None,
        "total": round(float(net.sum()), 1),
    }


def random_baseline(s: pd.DataFrame, trade_bars: list[int], seeds=(7, 42, 2026)) -> float:
    o = s["open"].to_numpy()
    n = len(s)
    res = []
    for seed in seeds:
        rng = np.random.default_rng(seed)
        idx = rng.integers(1, n - max(trade_bars) - 1, size=len(trade_bars))
        dirs = rng.choice([-1, 1], size=len(trade_bars))
        net = []
        for k, i in enumerate(idx):
            j = min(i + trade_bars[k], n - 1)
            net.append((o[j] - o[i]) * dirs[k] - o[i] * COST_PCT)
        res.append(float(np.mean(net)))
    return float(np.median(res))


def time_in_market(s: pd.DataFrame, trades: list[dict]) -> float:
    if not trades:
        return 0.0
    return round(100.0 * sum(t["bars"] for t in trades) / len(s), 1)


def buyhold(s: pd.DataFrame) -> dict:
    r = (s["close"].iloc[-1] / s["open"].iloc[0] - 1) * 100
    eq = s["close"] / s["open"].iloc[0]
    dd = (eq / eq.cummax() - 1).min() * 100
    return {"ret_pct": round(float(r), 1), "maxdd_pct": round(float(dd), 1)}


def main() -> None:
    df = load_m5()
    print(f"loaded {len(df):,} M5 bars 2003 .. 2026 (V2 K={STRENGTH_K})")
    df = build_state(df)
    results = []
    for i, (name, a, b) in enumerate(ERAS):
        s = df[(df["time"] >= a) & (df["time"] < b + " 23:59")].reset_index(drop=True)
        if len(s) < 5000:
            results.append({"era": name, "n": 0, "note": "insufficient data"})
            continue
        trades = run_strategy(s)
        st = stats(trades)
        rb = random_baseline(s, [t["bars"] for t in trades]) if trades else None
        st["e_random"] = round(rb, 3) if rb is not None else None
        st["beat_random"] = bool(st["e_net"] is not None and rb is not None and st["e_net"] > rb)
        st["tim"] = time_in_market(s, trades)
        st["buyhold"] = buyhold(s)
        st["chop"] = i in CHOP_ERAS
        results.append({"era": name, **st})

    valid = [r for r in results if r["n"]]
    pos = sum(1 for r in valid if r["e_net"] > 0)
    beat = sum(1 for r in valid if r.get("beat_random"))
    tim_ok = all(r["tim"] < 60 for r in valid)
    for idx, r in enumerate(results):
        if r.get("chop") and r["n"]:
            a, b = ERAS[idx][1], ERAS[idx][2]
            s = df[(df["time"] >= a) & (df["time"] < b + " 23:59")]
            bh_pts = float(s["close"].iloc[-1] - s["open"].iloc[0])
            r["bh_pts"] = round(bh_pts, 1)
            r["chop_ok"] = bool(r["total"] > min(0, bh_pts))
    chop_ok = all(r.get("chop_ok") for r in results if r.get("chop") and r["n"])

    verdict = {
        "version": "V2 strength-gate K=1.0 (pre-registered)",
        "eras_positive": f"{pos}/{len(valid)}",
        "eras_beat_random": f"{beat}/{len(valid)}",
        "time_in_market_ok": bool(tim_ok),
        "chop_ok": bool(chop_ok),
        "pass_all": bool(pos >= 7 and beat >= 7 and tim_ok and chop_ok),
        "rule": "V2 fails -> T1 direction closes permanently (no V3)",
    }

    print(f"\n{'era':32s} {'n':>5s} {'WR%':>6s} {'E_net':>8s} {'E_rand':>8s} {'beat':>5s} {'TIM%':>6s} {'total':>9s} {'BH%':>7s}")
    for r in results:
        if not r["n"]:
            print(f"{r['era']:32s} insufficient data")
            continue
        print(
            f"{r['era']:32s} {r['n']:5d} {str(r['wr']):>6s} {str(r['e_net']):>8s} "
            f"{str(r['e_random']):>8s} {str(r.get('beat_random')):>5s} {r['tim']:6.1f} "
            f"{r['total']:9.1f} {r['buyhold']['ret_pct']:7.1f}"
        )
    print("\nVERDICT:", json.dumps(verdict))

    def _np_safe(o):
        if isinstance(o, np.bool_):
            return bool(o)
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, np.floating):
            return float(o)
        raise TypeError(o)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(
        json.dumps({"verdict": verdict, "eras": results}, indent=1, ensure_ascii=False, default=_np_safe)
    )
    sys.exit(0)


if __name__ == "__main__":
    main()
