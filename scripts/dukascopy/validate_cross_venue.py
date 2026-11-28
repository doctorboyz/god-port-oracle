#!/usr/bin/env python3
"""Cross-venue + calendar validation for the Dukascopy M5 bars (research).

Acceptance gates from the Hermes brief (done-criteria #1):
- cross-venue: sample the overlap with our Exness M5 feed — the MEDIAN
  diff of the same bar's close must be < $2 (venues differ, but the
  data must not be broken). Reports median/p95/max on closes AND a
  bar-missing census per venue.
- era price sanity: per-year observed low/high vs the envelope table —
  a scale mistake must fail loud here, not downstream in the study.
- calendar: which UTC hours actually carry bars (Dukascopy's gold halt
  differs from Exness's — report what is observed, never invent bars).

Read-only. Writes nothing except stdout (the report cites the numbers).
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pandas as pd  # noqa: E402

from broky.research.dukascopy import ERA_PRICE_SANITY, check_price_sanity  # noqa: E402

M5_DIR = _ROOT / "data" / "research" / "dukascopy" / "m5"
EXNESS_M5 = _ROOT / "data" / "paper-feed" / "ticks" / "XAUUSD_M5_full.csv"
MEDIAN_DIFF_LIMIT = 2.0


def main() -> int:
    paths = sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))
    if not paths:
        raise SystemExit("no Dukascopy M5 CSVs — run download_ticks.py first")
    frames = [pd.read_csv(p) for p in paths]
    duk = pd.concat(frames, ignore_index=True)
    duk["time"] = pd.to_datetime(duk["time"], utc=True)
    duk = duk.sort_values("time").reset_index(drop=True)
    print(f"Dukascopy bars: {len(duk)} span {duk['time'].iloc[0]} → {duk['time'].iloc[-1]}")

    print("\n== era price sanity (per observed year) ==")
    fail = False
    for y in sorted(set(duk["time"].dt.year)):
        sub = duk[duk["time"].dt.year == y]
        ok, msg = check_price_sanity(y, float(sub["low"].min()), float(sub["high"].max()))
        print(f"  {y}: {msg} {'OK' if ok else '!!! FAIL'}")
        fail = fail or not ok
        if y not in ERA_PRICE_SANITY:
            fail = True
    if fail:
        print("  → price sanity FAILED — the study must not run on this data")
        return 1

    print("\n== calendar: bars per UTC hour (Dukascopy) ==")
    per_hour = duk["time"].dt.hour.value_counts().sort_index()
    for h, c in per_hour.items():
        print(f"  {h:02d}h: {c}")
    print(f"  hours with data: {len(per_hour)}/24")

    ex = pd.read_csv(EXNESS_M5)
    ex["time"] = pd.to_datetime(ex["time"], utc=True)
    lo = max(duk["time"].iloc[0], ex["time"].iloc[0])
    hi = min(duk["time"].iloc[-1], ex["time"].iloc[-1])
    print(f"\n== cross-venue overlap: {lo} → {hi} ==")
    d2 = duk[(duk["time"] >= lo) & (duk["time"] <= hi)]
    e2 = ex[(ex["time"] >= lo) & (ex["time"] <= hi)]
    print(f"  bars in window: dukascopy {len(d2)} · exness {len(e2)}")

    merged = d2.merge(e2, on="time", suffixes=("_d", "_e"))
    if merged.empty:
        print("  no matched timestamps — timezone/scale suspect, STOP")
        return 1
    diff = (merged["close_d"] - merged["close_e"]).abs()
    print(f"  matched bars: {len(merged)} / duk {len(d2)}")
    print(f"  |close diff|: median ${diff.median():.3f} · "
          f"p95 ${diff.quantile(0.95):.3f} · max ${diff.max():.3f}")
    # sample one week (the keep-raw week) at bar level
    week = merged[(merged["time"] >= "2026-03-09") & (merged["time"] < "2026-03-16")]
    wdiff = (week["close_d"] - week["close_e"]).abs()
    if len(week):
        print(f"  keep-raw week 2026-03-09→15: n={len(week)} "
              f"median ${wdiff.median():.3f} p95 ${wdiff.quantile(0.95):.3f}")
    missing_in_d = len(e2) - len(merged)
    missing_in_e = len(d2) - len(merged)
    print(f"  bars exness has but dukascopy missing: {missing_in_d} "
          f"({100 * missing_in_d / max(1, len(e2)):.1f}%)")
    print(f"  bars dukascopy has but exness missing: {missing_in_e} "
          f"({100 * missing_in_e / max(1, len(d2)):.1f}%)")

    if diff.median() < MEDIAN_DIFF_LIMIT:
        print(f"\n  PASS: median diff ${diff.median():.3f} < ${MEDIAN_DIFF_LIMIT}")
        return 0
    print(f"\n  FAIL: median diff ${diff.median():.3f} >= ${MEDIAN_DIFF_LIMIT}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
