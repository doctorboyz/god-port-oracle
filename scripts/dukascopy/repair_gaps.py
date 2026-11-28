#!/usr/bin/env python3
"""Repair out-of-order day gaps in the Dukascopy M5 year CSVs.

Why gaps can exist (found live 19/11): a day that fails on one pass and
is retried on a LATER pass appends out of chronological order — the
append guard correctly refuses to write it (protecting CSV order) but
the day is then marked completed. The bars exist upstream, just not on
disk. This script finds every completed day whose bars are missing
from its year CSV, re-downloads it, and REWRITES the year CSV with the
day merged in sorted order.

Detection is exact: progress.json `completed_days` (days that produced
bars) minus the day set actually present in each year CSV. Weekend /
holiday days never enter completed_days, so they are not false gaps.

Usage (run AFTER the downloader has finished for good):
    python3 scripts/dukascopy/repair_gaps.py          # report + repair
    python3 scripts/dukascopy/repair_gaps.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pandas as pd  # noqa: E402
import requests  # noqa: E402

from broky.research.dukascopy import check_price_sanity  # noqa: E402
from scripts.dukascopy.download_ticks import (  # noqa: E402
    HostHealth,
    M5_DIR,
    PROGRESS_FILE,
    Pacer,
    fetch_day_file,
    load_progress,
    parse_day_ticks,
)


def csv_days_by_year() -> dict[int, set[str]]:
    out: dict[int, set[str]] = {}
    for path in sorted(M5_DIR.glob("XAUUSD_M5_*.csv")):
        year = int(path.stem.split("_")[-1])
        df = pd.read_csv(path, usecols=["time"])
        out[year] = set(df["time"].str[:10])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    progress = load_progress()
    completed = set(progress["completed_days"])
    on_disk = csv_days_by_year()
    missing = sorted(
        d for d in completed
        if int(d[:4]) not in on_disk or d not in on_disk[int(d[:4])]
    )
    print(f"completed days: {len(completed)} · days on disk: "
          f"{sum(len(v) for v in on_disk.values())} · missing: {len(missing)}")
    if not missing:
        print("no gaps — CSVs are complete")
        return 0
    for d in missing[:20]:
        print(f"  gap: {d}")
    if args.dry_run:
        print("dry-run: no repair performed")
        return 1

    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (research; gap repair)"
    pacer = Pacer(spacing=2.0, workers=1)
    health = HostHealth()
    repaired = 0
    for day_key in missing:
        year = int(day_key[:4])
        month = int(day_key[5:7])
        day = int(day_key[8:10])
        data, status = fetch_day_file(year, month, day, pacer, health, session)
        if data is None:
            print(f"  {day_key}: fetch failed ({status}) — still missing")
            continue
        rows = parse_day_ticks(data, datetime(year, month, day, tzinfo=timezone.utc))
        if not rows:
            print(f"  {day_key}: fetch ok but no ticks — dropping from completed")
            progress["completed_days"].remove(day_key)
            continue
        lows = min(r[3] for r in rows)
        highs = max(r[2] for r in rows)
        ok, msg = check_price_sanity(year, lows, highs)
        if not ok:
            print(f"  {day_key}: SUSPECT prices ({msg}) — not written, kept in gap list")
            continue
        # merge into the year CSV in sorted order (full rewrite)
        path = M5_DIR / f"XAUUSD_M5_{year}.csv"
        df = pd.read_csv(path)
        new = pd.DataFrame(rows, columns=["time", "open", "high", "low",
                                          "close", "volume"])
        new["time"] = new["time"].str.replace("T", " ", regex=False)
        merged = pd.concat([df, new], ignore_index=True)
        merged = merged.drop_duplicates(subset="time", keep="first")
        merged = merged.sort_values("time").reset_index(drop=True)
        merged.to_csv(path, index=False)
        repaired += 1
        print(f"  {day_key}: repaired ({len(rows)} bars, "
              f"{len(merged) - len(df)} net rows)")
    PROGRESS_FILE.write_text(json.dumps(progress, indent=1, sort_keys=True))
    print(f"repaired {repaired}/{len(missing)} gap days")
    return 0 if repaired == len(missing) else 1


if __name__ == "__main__":
    raise SystemExit(main())
