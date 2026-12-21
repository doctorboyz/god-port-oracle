#!/usr/bin/env python3
"""ACCOUNT SUBSET SELECTOR — 1 account : 1 spec (doctorboyz 20/12 final).

From the all-market survivors (each spec alone: total>0, worst-year E>-1.0,
sigYears>=5), greedily assemble the SET of accounts that maximizes combined
profit under regime tolerance:
  - combined worst-year total must stay >= FLOOR (-100 pts)
  - a candidate is skipped if its per-year profile correlates > 0.90 with an
    already-chosen account (avoid stacking the same bets twice)
Output: account lineup (spec per account), combined per-year totals, merged
parallel walk maxDD, per-account capital @DD20%.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reversal_bet_search as rbs
from reversal_bet_search import features, load, pvalue  # noqa: E402
from reversal_bet_search import simulate as sim_m5  # noqa: E402

BASE = Path(__file__).resolve().parents[2]
OUT_JSON = BASE / "psi/outbox/account_subset_2026-12-20.json"
GEOMS = [(0.5, 0.5), (0.75, 0.75), (1.0, 1.0), (1.5, 1.5), (1.0, 2.0), (2.0, 1.0), (0.5, 1.0), (1.0, 0.5)]
WORST_E_FLOOR = -1.0
MIN_SIG_YEARS = 5
YEAR_FLOOR = -100.0
MAX_CORR = 0.90
MAX_ACCOUNTS = 10


def main():
    df = load()
    f = features(df)
    t = f["time"]
    n = len(t)
    h4 = df.set_index("time")["close"].resample("4h").last().dropna()
    ema = h4.ewm(span=20, adjust=False).mean()
    h4state = np.sign(h4 - ema)
    df2 = df.copy()
    df2["bucket"] = df2["time"].dt.floor("4h")
    m = pd.DataFrame({"bucket": h4state.index, "h4s": h4state.values})
    f["h4s"] = df2.merge(m, on="bucket", how="left")["h4s"].to_numpy()
    h4s = f["h4s"]

    windows = []
    for y in range(2004, 2027):
        s = int(np.searchsorted(t, np.datetime64(f"{y}-01-01")))
        e = min(int(np.searchsorted(t, np.datetime64(f"{y + 1}-01-01"))), n - 1)
        if s < n - 100:
            windows.append((y, s, e))

    def specs_for(side):
        lib = f["buy"] if side == "BUY" else f["sell"]
        cond = {"BUY": {"none": np.ones(n, dtype=bool), "h4up": h4s > 0},
                "SELL": {"none": np.ones(n, dtype=bool), "h4down": h4s < 0}}[side]
        direction = 1 if side == "BUY" else -1
        out = []
        for sname, trig in lib.items():
            if sname.startswith("ENS"):
                continue
            for cname, cmask in cond.items():
                full = trig & cmask
                if full.sum() < 5000:
                    continue
                for tp_k, sl_k in GEOMS:
                    out.append((sname, cname, side, tp_k, sl_k, full, direction))
        return out

    all_specs = specs_for("BUY") + specs_for("SELL")
    print(f"evaluating {len(all_specs)} specs x {len(windows)} year-windows ...")
    rbs.TIME_STOP = 288

    survivors = {}
    for sname, cname, side, tp_k, sl_k, trig, direction in all_specs:
        be = sl_k / (tp_k + sl_k) * 100
        yearly = {}
        sig = 0
        worst = 99.0
        total = 0.0
        for y, s, e in windows:
            arr = sim_m5(f, trig, direction, tp_k, sl_k, s, e)
            if len(arr) == 0:
                continue
            ev = float(arr.mean())
            wr = float((arr > 0).mean()) * 100
            p = pvalue(wr, be, len(arr))
            yearly[y] = round(float(arr.sum()), 1)
            if p < 0.05 and ev > 0:
                sig += 1
            worst = min(worst, ev)
            total += float(arr.sum())
        if total > 0 and worst > WORST_E_FLOOR and sig >= MIN_SIG_YEARS:
            survivors[(sname, cname, side, tp_k, sl_k)] = yearly
    print(f"survivors: {len(survivors)}")

    # greedy subset by total profit with year-floor + correlation cap
    order = sorted(survivors, key=lambda k: -sum(survivors[k].values()))
    chosen = []
    years = [y for y, _, _ in windows]

    def corr(a, b):
        ks = sorted(set(a) | set(b))
        va = np.array([a.get(k, 0.0) for k in ks])
        vb = np.array([b.get(k, 0.0) for k in ks])
        if va.std() == 0 or vb.std() == 0:
            return 0.0
        return float(np.corrcoef(va, vb)[0, 1])

    for k in order:
        if len(chosen) >= MAX_ACCOUNTS:
            break
        trial = chosen + [k]
        comb = {y: sum(survivors[c].get(y, 0.0) for c in trial) for y in years}
        if min(comb.values()) < YEAR_FLOOR:
            continue
        if any(corr(survivors[k], survivors[c]) > MAX_CORR for c in chosen):
            continue
        chosen.append(k)

    print(f"\nchosen accounts ({len(chosen)}):")
    caps = []
    for k in chosen:
        sname, cname, side, tp_k, sl_k = k
        lib = f["buy"] if side == "BUY" else f["sell"]
        trig = lib[sname] & ((h4s > 0) if cname == "h4up" else ((h4s < 0) if cname == "h4down" else True))
        # merged walk per spec for its own maxDD
        arr, idx = None, None
        trig_idx = np.where(trig)[0] + 1
        trig_idx = trig_idx[(trig_idx < n - 1)]
        v = f["vol"][trig_idx]
        trig_idx = trig_idx[~np.isnan(v) & (v > 0)]
        arr = sim_m5(f, trig, 1 if side == "BUY" else -1, tp_k, sl_k, 0, n - 1)
        m_ = min(len(trig_idx), len(arr))
        evs = sorted(zip(trig_idx[:m_].tolist(), arr[:m_].tolist()))
        eq = peak = 0.0
        mdd = 0.0
        for _, p in evs:
            eq += p
            peak = max(peak, eq)
            mdd = min(mdd, eq - peak)
        cap = abs(mdd) / 0.2
        caps.append(cap)
        tot = sum(survivors[k].values())
        print(f"  {sname:14s} {cname:7s} {side:4s} TP{tp_k}/SL{sl_k} · รวม={tot:+9.0f} · maxDD={mdd:6.0f} · ทุน@DD20%=${cap:,.0f}")

    comb = {y: sum(survivors[c].get(y, 0.0) for c in chosen) for y in years}
    tot_all = sum(comb.values())
    print(f"\ncombined per-year (pts):")
    neg = [y for y in years if comb[y] < 0]
    for y in years:
        print(f"  {y}: {comb[y]:+9.0f}")
    print(f"COMBINED total: {tot_all:+,.0f} pts · ปีติดลบ: {neg if neg else 'ไม่มี'}")
    print(f"capital per account @DD20%: {[f'${c:,.0f}' for c in caps]}")
    print(f"TOTAL capital for the set: ${sum(caps):,.0f}")

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({
        "accounts": [{"spec": list(k), "yearly": survivors[k], "cap_dd20": round(caps[i], 0)}
                     for i, k in enumerate(chosen)],
        "combined_yearly": {str(y): round(v, 0) for y, v in comb.items()},
        "total_pts": round(tot_all, 0),
        "total_capital": round(sum(caps), 0),
    }, indent=1))


if __name__ == "__main__":
    sys.exit(main())
