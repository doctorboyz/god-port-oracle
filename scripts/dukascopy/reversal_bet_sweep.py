#!/usr/bin/env python3
"""REVERSAL BET SWEEP — every 1-year window (calendar years 2004-2025).

Same 272-spec grid as reversal_bet_search.py, run once per year window.
Outputs:
  - per year: how many specs are significant (p<0.05, E>0), best spec of the year
  - global: specs ranked by number of significant years (persistence),
    with combined E and best/worst years
Pure statistics; cost 0.40 flat; entry next open; SL-first; time-stop 1 day.
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reversal_bet_search import eval_all, features, load  # noqa: E402

BASE = Path(__file__).resolve().parents[2]
OUT_JSON = BASE / "psi/outbox/reversal_bet_sweep_2026-12-20.json"


def main():
    df = load()
    f = features(df)
    t = f["time"]
    per_year = {}
    spec_years = {}
    for y in range(2004, 2026):
        s = int(np.searchsorted(t, np.datetime64(f"{y}-01-01")))
        e = int(np.searchsorted(t, np.datetime64(f"{y + 1}-01-01")))
        if s >= len(t) - 100:
            break
        rows = eval_all(f, s, min(e, len(t) - 1))
        sig = [r for r in rows if r["p"] < 0.05 and r["e"] > 0]
        best = sorted(sig, key=lambda r: -r["e"])[:3]
        per_year[y] = {
            "tested": len(rows),
            "significant": len(sig),
            "best3": [
                {"signal": b["signal"], "dir": b["dir"], "tp": b["tp"], "sl": b["sl"],
                 "n": b["n"], "wr": b["wr"], "e": b["e"], "p": b["p"]}
                for b in best
            ],
        }
        for r in sig:
            key = (r["signal"], r["dir"], r["tp"], r["sl"])
            d = spec_years.setdefault(key, {"years": [], "e_sum": 0.0, "n_sum": 0})
            d["years"].append(y)
            d["e_sum"] += r["e"]
            d["n_sum"] += r["n"]
        print(f"{y}: tested={len(rows):3d} significant={len(sig):3d}"
              + (f"  best: {best[0]['signal']} {best[0]['dir']} TP{best[0]['tp']}/SL{best[0]['sl']} E={best[0]['e']}" if best else ""))

    ranking = sorted(
        ({"signal": k[0], "dir": k[1], "tp": k[2], "sl": k[3],
          "sig_years": len(v["years"]), "years": v["years"],
          "e_sum": round(v["e_sum"], 2), "n_sum": v["n_sum"]}
         for k, v in spec_years.items()),
        key=lambda r: (-r["sig_years"], -r["e_sum"]),
    )
    print("\n=== SPECS RANKED BY NUMBER OF SIGNIFICANT YEARS (of 22) ===")
    print(f"{'signal':16s} {'dir':5s} {'TP/SL':8s} {'sigYears':>8s} {'Esum':>8s} {'n':>7s}  years")
    for r in ranking[:20]:
        ys = ",".join(str(y)[2:] for y in r["years"])
        print(f"{r['signal']:16s} {r['dir']:5s} {str(r['tp'])+'/'+str(r['sl']):8s} {r['sig_years']:8d} {r['e_sum']:8.2f} {r['n_sum']:7d}  {ys}")

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"per_year": per_year, "ranking": ranking}, indent=1))
    print(f"\nsaved: {OUT_JSON}")


if __name__ == "__main__":
    sys.exit(main())
