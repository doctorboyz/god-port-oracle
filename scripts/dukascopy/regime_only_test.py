#!/usr/bin/env python3
"""Regime-only direction test on Dukascopy 23.5y M5 (XAUUSD).

Pre-registered hypothesis (Hermes 2026-12-11, doctorboyz 'go'):
  standing aside unless d1+h4 EMA20 agree, trading the drift direction,
  chandelier trailing (3x d1 ATR14), cost 0.035% of price per trade
  -> positive E/trade after cost across >= 7/10 eras, beats random >= 7/10,
     time-in-market < 60%, loses less than buy&hold in the 2 designated
     chop eras (2015-2018.5 base, 2020.3-2022.9 high range).

Eras are fixed BEFORE seeing results. No parameter optimization.
State uses only completed d1 / h4 bars (no lookahead).
P&L is in price points for a constant 1 oz position.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
M5_DIR = BASE / "data/research/dukascopy/m5"
OUT_JSON = BASE / "psi/outbox/regime_only_verdict_2026-12-11.json"

COST_PCT = 0.00035  # 0.035% of entry price per round trip (scaled to our ~$2/trade @ ~1.5oz)
ATR_MULT = 3.0

# 10 eras (fixed pre-registration; boundaries on calendar dates)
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
CHOP_ERAS = {3, 5}  # indices (0-based) of the two designated chop eras


def load_m5() -> pd.DataFrame:
    frames = []
    for f in sorted(M5_DIR.glob("XAUUSD_M5_*.csv")):
        df = pd.read_csv(f, parse_dates=["time"])
        frames.append(df)
    df = pd.concat(frames).sort_values("time").drop_duplicates("time").reset_index(drop=True)
    return df


def build_state(df: pd.DataFrame) -> pd.DataFrame:
    """Attach CLEAR_LONG / CLEAR_SHORT / 0 state per M5 bar from completed h4 + d1 bars."""
    # d1 aggregates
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
    d["d1_atr"] = d["atr14"]
    d_state = d[["d1_dir", "d1_atr"]].shift(1)  # completed previous day only

    # h4 aggregates
    h = df.set_index("time").resample("4h").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()
    h["ema20"] = h["close"].ewm(span=20, adjust=False).mean()
    h["h4_dir"] = np.sign(h["close"] - h["ema20"])
    h_state = h[["h4_dir"]].shift(1)  # completed previous h4 bucket only

    df = df.copy()
    df["date"] = df["time"].dt.floor("D")
    df["h4_bucket"] = df["time"].dt.floor("4h")

    d_map = d_state.reset_index().rename(columns={"time": "date"})
    h_map = h_state.reset_index().rename(columns={"time": "h4_bucket"})
    df = df.merge(d_map, on="date", how="left").merge(h_map, on="h4_bucket", how="left")
    df["state"] = 0
    agree_up = (df["d1_dir"] > 0) & (df["h4_dir"] > 0)
    agree_dn = (df["d1_dir"] < 0) & (df["h4_dir"] < 0)
    df.loc[agree_up, "state"] = 1
    df.loc[agree_dn, "state"] = -1
    return df


def run_strategy(s: pd.DataFrame) -> list[dict]:
    """Entry on transition to clear state (next bar open), chandelier trailing 3xATR d1,
    exit also on state change. Returns trades with pnl in points (1 oz)."""
    t = s["time"].to_numpy()
    o = s["open"].to_numpy()
    hi = s["high"].to_numpy()
    lo = s["low"].to_numpy()
    st = s["state"].to_numpy().astype(int)
    atr = s["d1_atr"].to_numpy(dtype=float)
    n = len(s)
    trades = []
    pos = 0  # +1 long, -1 short
    entry_i = stop = 0.0
    prev_st = 0
    for i in range(1, n):
        if pos != 0:
            gap_exit = False
            if pos > 0:
                if o[i] <= stop:  # gap through stop
                    exit_px, gap_exit = o[i], True
                elif lo[i] <= stop:
                    exit_px, gap_exit = stop, False
            else:
                if o[i] >= stop:
                    exit_px, gap_exit = o[i], True
                elif hi[i] >= stop:
                    exit_px, gap_exit = stop, False
            if gap_exit or st[i] != pos:  # trailing hit OR regime flipped
                if not gap_exit and st[i] != pos:
                    exit_px = o[i]  # regime exit at next open
                pnl = (exit_px - entry_px) * pos
                trades.append({
                    "bars": i - entry_i, "pnl": pnl, "entry_px": entry_px, "dir": pos,
                })
                pos = 0
        if pos == 0 and st[i] != 0 and prev_st == 0:
            # enter at next bar open
            if i + 1 < n:
                pos = st[i]
                entry_i = i + 1
                entry_px = o[i + 1]
                a = atr[i + 1]
                if np.isnan(a):
                    pos = 0
                    continue
                stop = entry_px - pos * ATR_MULT * a
        prev_st = st[i]
    return trades


def stats(trades: list[dict], price_ref: float) -> dict:
    if not trades:
        return {"n": 0, "wr": None, "e": None, "pf": None, "cost_p": None, "e_net": None}
    pnl = np.array([t["pnl"] for t in trades])
    entry = np.array([t["entry_px"] for t in trades])
    cost = entry * COST_PCT
    net = pnl - cost
    wins, losses = net[net > 0], net[net <= 0]
    return {
        "n": len(trades),
        "wr": round(float((net > 0).mean()) * 100, 1),
        "e_gross": round(float(pnl.mean()), 3),
        "cost_p": round(float(cost.mean()), 3),
        "e_net": round(float(net.mean()), 3),
        "pf": round(float(wins.sum() / -losses.sum()), 2) if losses.sum() < 0 else None,
        "total": round(float(net.sum()), 1),
    }


def random_baseline(s: pd.DataFrame, trade_bars: list[int], seeds=(7, 42, 2026)):
    """Same trade count & durations, random entry bars, random direction, same costs."""
    rng_results = []
    t = s["time"].to_numpy()
    o = s["open"].to_numpy()
    hi = s["high"].to_numpy()
    lo = s["low"].to_numpy()
    n = len(s)
    for seed in seeds:
        rng = np.random.default_rng(seed)
        idx = rng.integers(1, n - max(trade_bars) - 1, size=len(trade_bars))
        dirs = rng.choice([-1, 1], size=len(trade_bars))
        net = []
        for k, i in enumerate(idx):
            j = i + trade_bars[k]
            if j >= n:
                j = n - 1
            pnl = (o[j] - o[i]) * dirs[k]
            net.append(pnl - o[i] * COST_PCT)
        rng_results.append(float(np.mean(net)))
    return float(np.median(rng_results))


def time_in_market(s: pd.DataFrame, trades: list[dict]) -> float:
    if not trades:
        return 0.0
    return round(100.0 * sum(t["bars"] for t in trades) / len(s), 1)


def buyhold(s: pd.DataFrame) -> dict:
    r = (s["close"].iloc[-1] / s["open"].iloc[0] - 1) * 100
    eq = s["close"] / s["open"].iloc[0]
    dd = (eq / eq.cummax() - 1).min() * 100
    return {"ret_pct": round(float(r), 1), "maxdd_pct": round(float(dd), 1)}


def strategy_maxdd(trades: list[dict]) -> float:
    if not trades:
        return 0.0
    eq = np.cumsum([t["pnl"] - t["entry_px"] * COST_PCT for t in trades])
    return round(float((eq / np.maximum.accumulate(np.abs(eq)) - 1).min() * 100) if len(eq) > 1 else 0.0, 1)


def main() -> None:
    df = load_m5()
    print(f"loaded {len(df):,} M5 bars {df['time'].iloc[0]} .. {df['time'].iloc[-1]}")
    df = build_state(df)
    results = []
    for i, (name, a, b) in enumerate(ERAS):
        s = df[(df["time"] >= a) & (df["time"] < b + " 23:59")].reset_index(drop=True)
        if len(s) < 5000:
            results.append({"era": name, "note": "insufficient data"})
            continue
        trades = run_strategy(s)
        st = stats(trades, s["open"].iloc[0])
        rb = random_baseline(s, [t["bars"] for t in trades]) if trades else None
        st["e_random"] = round(rb, 3) if rb is not None else None
        st["beat_random"] = (st["e_net"] is not None and rb is not None and st["e_net"] > rb)
        st["tim"] = time_in_market(s, trades)
        st["buyhold"] = buyhold(s)
        st["maxdd_pct"] = strategy_maxdd(trades)
        st["chop"] = i in CHOP_ERAS
        results.append({"era": name, **st})

    # verdict
    valid = [r for r in results if r.get("n")]
    pos = sum(1 for r in valid if r["e_net"] > 0)
    beat = sum(1 for r in valid if r.get("beat_random"))
    tim_ok = all(r["tim"] < 60 for r in valid)
    # chop criterion in comparable points (1 oz): strategy total pts vs buy&hold pts
    for idx, r in enumerate(results):
        if r.get("chop"):
            a, b = ERAS[idx][1], ERAS[idx][2]
            s = df[(df["time"] >= a) & (df["time"] < b + " 23:59")]
            bh_pts = float(s["close"].iloc[-1] - s["open"].iloc[0])
            r["bh_pts"] = round(bh_pts, 1)
            r["chop_ok"] = r["total"] > min(0, bh_pts)

    verdict = {
        "eras_positive": f"{pos}/{len(valid)}",
        "eras_beat_random": f"{beat}/{len(valid)}",
        "time_in_market_ok": tim_ok,
        "chop_ok": all(r.get("chop_ok") for r in results if r.get("chop")),
        "pass_all": pos >= 7 and beat >= 7 and tim_ok,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    print(f"\n{'era':32s} {'n':>5s} {'WR%':>6s} {'E_net':>8s} {'E_rand':>8s} {'beat':>5s} {'TIM%':>6s} {'total':>9s} {'BH%':>7s}")
    for r in results:
        if r.get("n") is None:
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

    OUT_JSON.write_text(json.dumps({"verdict": verdict, "eras": results}, indent=1, ensure_ascii=False, default=_np_safe))
    sys.exit(0)


if __name__ == "__main__":
    main()
