#!/usr/bin/env python3
"""Dukascopy XAUUSD daily-tick downloader → M5 bars (offline research).

Multi-era bet study (Hermes invest scope 18/11/2026). Downloads the
free Dukascopy historical feed, decodes it with broky.research.dukascopy
(stdlib + numpy + repo-existing `requests` only), aggregates to UTC M5
bars and appends to per-year CSVs under data/research/dukascopy/m5_eurusd/.
NEVER touches data/paper-feed/ (the farm feed stays pristine).

Feed facts this design is built on (probed 19/11/2026):
- DAILY files exist on the HTTP feed: {SYMBOL}/{Y}/{M-1:02d}/{D:02d}_ticks.bi5
  (month 0-indexed). One request per day instead of 24 — verified to
  carry the identical tick stream (hour-12 census matches the hourly
  file exactly). Coverage for XAUUSD starts ~2003 (2000 answers 503).
- The host rate-limits bursts with 429 and, if abused, escalates to a
  TCP-level block (~20-30 min, probed live). Hence: adaptive pacer +
  HostHealth gate that short-circuits all requests and sleeps in quiet
  5-minute cycles while the block lasts.
- A requests.Session reuses the TLS connection: 0.2-0.4s per warm
  request vs 16-32s cold. urllib (no keep-alive) is 80× slower here.
- Days with no ticks (weekend / holiday) are 404/empty → no bars, no
  fabrication. The daily halt hour (21:00 UTC in the 2026 sample)
  simply has no ticks inside the day file.
- A day is the resume unit (11/11 tick downloader pattern): completed
  days go to progress.json; an interrupted day re-downloads whole.
  Run fully detached: nohup ... & — it survives the session.
- Raw .bi5 files are DELETED after parsing (disk budget 39Gi) EXCEPT
  the KEEP_RAW week 2026-03-09..15 kept for independent spot-checks.

Usage:
    nohup python3 scripts/dukascopy/download_ticks.py \
        > data/research/dukascopy/download.log 2>&1 &
    python3 scripts/dukascopy/download_ticks.py --status
    python3 scripts/dukascopy/download_ticks.py --years 2008 --end-date 2008-02-01
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import requests  # noqa: E402 — existing repo dependency (pyproject)

from broky.research.dukascopy import (  # noqa: E402
    DAY_MS,
    bi5_url_daily,
    check_price_sanity,
    decode_bi5,
    ticks_to_m5_rows,
)
from broky.research import dukascopy as _dk  # noqa: E402

# EURUSD price envelope per year (the default table is gold-only).
_dk.ERA_PRICE_SANITY = {
    2004: (1.13, 1.36), 2005: (1.16, 1.36),
    2006: (1.14, 1.34), 2007: (1.30, 1.50), 2008: (1.24, 1.60),
    2009: (1.24, 1.52), 2010: (1.19, 1.51), 2011: (1.21, 1.49),
    2012: (1.20, 1.35), 2013: (1.20, 1.38), 2014: (1.20, 1.40),
    2015: (1.05, 1.21), 2016: (1.03, 1.17), 2017: (1.03, 1.21),
    2018: (1.13, 1.26), 2019: (1.09, 1.16), 2020: (1.06, 1.25),
    2021: (1.13, 1.23), 2022: (0.95, 1.15), 2023: (1.05, 1.13),
    2024: (1.03, 1.13), 2025: (1.02, 1.16), 2026: (1.02, 1.18),
}
# EURUSD bi5 raw prices use 1e-5 scaling (gold uses 1e-3).
_dk.PRICE_SCALE = 100000.0

SYMBOL = "EURUSD"
OUT_DIR = _ROOT / "data" / "research" / "dukascopy_eurusd"
M5_DIR = OUT_DIR / "m5"
KEEP_DIR = OUT_DIR / "bi5_keep"
PROGRESS_FILE = OUT_DIR / "progress.json"

# Overlap week kept as raw .bi5 for independent spot-checks.
KEEP_RAW_DAYS = (
    datetime(2026, 3, 9, tzinfo=timezone.utc),
    datetime(2026, 3, 15, tzinfo=timezone.utc),
)

# Priority years first (done-criteria #5): 2026+2025 lead because the
# cross-venue reproduction check needs the Exness overlap window, then
# the regime-diverse history, then everything else back to the feed's
# 2003 start. 2026 is capped at yesterday by the downloader itself.
PRIORITY_YEARS = (2026, 2025, 2008, 2011, 2012, 2013, 2016, 2020,
                  2022, 2023, 2024)
FILL_YEARS = (2003, 2004, 2005, 2006, 2007, 2009, 2010, 2014, 2015,
              2017, 2018, 2019, 2021)
DEFAULT_YEARS = ",".join(str(y) for y in PRIORITY_YEARS + FILL_YEARS)

MAX_ATTEMPTS = 3          # per day file
HTTP_TIMEOUT = 120        # seconds per request
BASE_SPACING = 2.0        # seconds between request starts (adaptive)
MAX_SPACING = 30.0
COOLDOWN_429 = 90.0        # seconds of global silence after a 429/503
DOWN_SLEEP = 300.0         # quiet cycle while TCP-blocked
FAIL_SLEEP = 60.0          # pause after a transport-failed day
MAX_PASSES = 4             # failed days are retried within the same run


class HostHealth:
    """Tracks whether the feed host is refusing us (TCP-level block).

    After MAX_CONN_FAILS consecutive connection-level failures the host
    is considered DOWN: requests short-circuit without touching the
    network and the main loop sleeps in quiet cycles until a probe
    succeeds. Any HTTP response (even a 429) resets the streak — a 429
    means the host is alive and talking to us.
    """

    MAX_CONN_FAILS = 3

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._streak = 0
        self._down_since: float | None = None

    def note_conn_fail(self) -> None:
        with self._lock:
            self._streak += 1
            if self._streak >= self.MAX_CONN_FAILS and self._down_since is None:
                self._down_since = time.time()

    def note_alive(self) -> None:
        with self._lock:
            self._streak = 0
            self._down_since = None

    def is_down(self) -> bool:
        with self._lock:
            return self._down_since is not None

    def down_for(self) -> float:
        with self._lock:
            return 0.0 if self._down_since is None else time.time() - self._down_since


class Pacer:
    """Global request pacer with adaptive spacing + 429 cooldown."""

    def __init__(self, spacing: float = BASE_SPACING, workers: int = 3):
        self._lock = threading.Lock()
        self._spacing = spacing
        self._next_ok = 0.0
        self._max_in_flight = workers
        self._in_flight = 0

    @property
    def spacing(self) -> float:
        with self._lock:
            return self._spacing

    def wait_slot(self) -> None:
        """Block until a worker slot + spacing slot open up."""
        while True:
            with self._lock:
                now = time.monotonic()
                if self._in_flight < self._max_in_flight and now >= self._next_ok:
                    self._in_flight += 1
                    self._next_ok = now + self._spacing
                    return
                wake = max(self._next_ok, now) + 0.05
            time.sleep(max(0.0, min(wake - time.monotonic(), 0.25)))

    def release(self) -> None:
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)

    def penalise(self) -> None:
        """A 429 arrived: global cooldown + wider spacing."""
        with self._lock:
            self._spacing = min(MAX_SPACING, self._spacing * 1.5)
            self._next_ok = time.monotonic() + COOLDOWN_429

    def reward(self) -> None:
        """A clean streak: relax spacing quickly back toward the floor.

        Recovery must be FASTER than the penalise growth — a single 429
        widens spacing ×1.5 in one step, so shrinking ×0.95 would need
        ~30 reward ticks to undo one penalty (live: spacing sat at
        10s for thousands of requests after ONE 429). ×0.8 per 20-day
        clean streak undoes one penalty in ~3 ticks.
        """
        with self._lock:
            self._spacing = max(BASE_SPACING, self._spacing * 0.8)


def fetch_day_file(year: int, month: int, day: int, pacer: Pacer,
                   health: HostHealth, session: requests.Session
                   ) -> tuple[bytes | None, str]:
    """Fetch one DAILY tick file through the pacer.

    Returns (data | None, status): 'ok' / 'empty' / 'nofeed' (404 or
    503 = no data that day) / 'rate' (429) / 'fail' / 'down'.
    """
    if health.is_down():
        return None, "down"
    url = bi5_url_daily(SYMBOL, year, month, day)
    last = "fail"
    for attempt in range(MAX_ATTEMPTS):
        if health.is_down():
            return None, "down"
        pacer.wait_slot()
        t_start = time.monotonic()
        try:
            r = session.get(url, timeout=HTTP_TIMEOUT)
            pacer.release()
            health.note_alive()
            if r.status_code == 200:
                if not r.content:
                    return None, "empty"
                return r.content, "ok"
            if r.status_code == 404:
                return None, "nofeed"
            if r.status_code in (429, 503):
                # 503 is NOT absence: probed live — half a year of 2008
                # answered 503 in a burst while the same month answered
                # 200 when requested quietly. It is the throttle talking.
                pacer.penalise()
                last = "rate"
                time.sleep(2.0)
                continue
            last = "fail"
            time.sleep(3.0 * (attempt + 1))
        except requests.RequestException:
            pacer.release()
            health.note_conn_fail()
            last = "fail"
            time.sleep(3.0 * (attempt + 1))
        if time.monotonic() - t_start < 1.0:
            time.sleep(0.5)   # a fast failure still owes the pacer politeness
    return None, last


def append_day_bars(year: int, rows: list[tuple]) -> bool:
    """Append one day's M5 rows to the per-year CSV (Exness format).

    IDEMPOTENT GUARD: if the year CSV already contains bars at-or-after
    this day's first bar, the day is already on disk (a second writer /
    a crash between append and progress-save) — skip the append and
    return False so the caller logs loudly instead of corrupting the
    study with duplicate rows (live incident 19/11: a nohup instance
    the sandbox made invisible in ps raced the primary instance and
    double-appended all of 2026 — caught by bars/day > 288).
    """
    if not rows:
        return True
    M5_DIR.mkdir(parents=True, exist_ok=True)
    path = M5_DIR / f"{SYMBOL}_M5_{year}.csv"
    this_day = rows[0][0].replace("T", " ")[:10]
    if path.exists():
        with path.open("rb") as fh:
            fh.seek(0, 2)             # tail read: last line only
            size = fh.tell()
            fh.seek(max(0, size - 200))
            tail = fh.read().decode(errors="replace").strip().splitlines()
            last = tail[-1] if tail else ""
            if last[:10] >= this_day:
                print(f"APPEND-GUARD: {year} CSV already has {last[:10]} "
                      f">= {this_day} — skipping duplicate append", flush=True)
                return False
    new_file = not path.exists()
    with path.open("a", newline="") as fh:
        w = csv.writer(fh)
        if new_file:
            w.writerow(["time", "open", "high", "low", "close", "volume"])
        for iso, o, h, lo, c, v in rows:
            w.writerow([iso.replace("T", " "), f"{o:.3f}", f"{h:.3f}",
                        f"{lo:.3f}", f"{c:.3f}", v])
    return True


def load_progress() -> dict:
    if PROGRESS_FILE.exists():
        return json.loads(PROGRESS_FILE.read_text())
    return {
        "completed_days": [], "empty_days": [], "failed_days": [],
        "suspect_days": {}, "stats": {"days_ok": 0, "days_nofeed": 0,
                                      "days_rate": 0, "days_fail": 0,
                                      "bars": 0, "429s": 0},
    }


def save_progress(progress: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PROGRESS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(progress, indent=1, sort_keys=True))
    tmp.replace(PROGRESS_FILE)


def day_range(year: int, end_date: datetime) -> list[datetime]:
    """UTC calendar days of `year`, capped at `end_date` (inclusive)."""
    d = datetime(year, 1, 1, tzinfo=timezone.utc)
    stop = min(datetime(year + 1, 1, 1, tzinfo=timezone.utc),
               end_date + timedelta(days=1))
    days = []
    while d < stop:
        days.append(d)
        d += timedelta(days=1)
    return days


def parse_day_ticks(data: bytes, day: datetime) -> list[tuple]:
    """Decode one daily file into M5 bar rows (ms offsets from day start)."""
    arr = decode_bi5(data, max_ms=DAY_MS)
    return ticks_to_m5_rows(arr, day)


def process_day(day: datetime, pacer: Pacer, health: HostHealth,
                progress: dict, session: requests.Session) -> str:
    """One day end-to-end: download, parse, sanity, append, record."""
    data, status = fetch_day_file(day.year, day.month, day.day, pacer,
                                  health, session)
    st = progress["stats"]
    key = day.date().isoformat()

    if status == "down":
        return "down"
    if status == "nofeed" or status == "empty":
        progress["empty_days"].append(key)
        st["days_nofeed"] += 1
        return "empty"
    if status == "rate" or status == "fail":
        st["days_rate" if status == "rate" else "days_fail"] += 1
        if status == "rate":
            st["429s"] += 1
        return "failed"   # main() owns the failed-day set + retry passes

    # status == ok
    st["days_ok"] += 1
    rows = parse_day_ticks(data, day)
    if not rows:
        progress["empty_days"].append(key)
        return "empty"
    lows = min(r[3] for r in rows)
    highs = max(r[2] for r in rows)
    ok, msg = check_price_sanity(day.year, lows, highs)
    if not ok:
        progress["suspect_days"][key] = msg
        return "suspect"
    if KEEP_RAW_DAYS[0] <= day <= KEEP_RAW_DAYS[1]:
        KEEP_DIR.mkdir(parents=True, exist_ok=True)
        (KEEP_DIR / f"{day.date().isoformat()}_ticks.bi5").write_bytes(data)
    if not append_day_bars(day.year, rows):
        # already on disk — count as complete, do NOT double-add bars
        progress["completed_days"].append(key)
        return "ok"
    st["bars"] += len(rows)
    progress["completed_days"].append(key)
    return "ok"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=str, default=DEFAULT_YEARS)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--spacing", type=float, default=BASE_SPACING)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--end-date", type=str, default=None,
                    help="cap the final year at YYYY-MM-DD (default: yesterday)")
    args = ap.parse_args()

    if args.status:
        prog = load_progress()
        s = prog["stats"]
        print(f"completed={len(prog['completed_days'])} empty={len(prog['empty_days'])} "
              f"failed={len(prog['failed_days'])} suspect={len(prog['suspect_days'])}")
        print(f"days ok/nofeed/rate/fail: {s['days_ok']}/{s['days_nofeed']}/"
              f"{s['days_rate']}/{s['days_fail']} · 429s={s['429s']} · bars={s['bars']}")
        return 0

    years = [int(y) for y in args.years.split(",") if y.strip()]
    if args.end_date:
        end_date = datetime.strptime(args.end_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        end_date = (datetime.now(timezone.utc) - timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # single-instance lock: two writers double-append bars and race
    # progress.json (live incident 19/11 — the sandbox hid the second
    # process from ps). flock is atomic and self-releasing on crash.
    import fcntl

    lock_fh = (OUT_DIR / "download.lock").open("w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("REFUSED: another downloader instance holds download.lock — "
              "exiting (single-instance rule)", flush=True)
        return 2

    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (research; single-connection)"
    pacer = Pacer(spacing=args.spacing, workers=args.workers)
    health = HostHealth()
    progress = load_progress()
    failed_keys = set(progress["failed_days"])
    done = set(progress["completed_days"]) | set(progress["empty_days"])
    t0 = time.time()
    n_done = 0
    n_clean = 0
    down_logged_at = 0.0
    all_days = [d for y in years for d in day_range(y, end_date)]
    for pass_num in range(1, MAX_PASSES + 1):
        for day in all_days:
            key = day.date().isoformat()
            if key in done:
                continue
            while health.is_down():
                if time.time() - down_logged_at >= DOWN_SLEEP:
                    print(f"[{key}] host DOWN {health.down_for():.0f}s — "
                          f"sleeping {DOWN_SLEEP:.0f}s (block cooldown)", flush=True)
                    down_logged_at = time.time()
                time.sleep(DOWN_SLEEP)
                health.note_alive()   # let ONE probe through next cycle
            status = process_day(day, pacer, health, progress, session)
            if status != "down":
                done.add(key)
                failed_keys.discard(key)
                n_done += 1
                # 'ok' and 'empty' are both clean answers (200/404, no 429):
                # an empty day is a WEEKEND/holiday, not a penalty signal.
                # Counting only 'ok' left the streak resetting on every
                # weekend (~28% of days) so a single 429 penalty never
                # recovered — live 19/11: spacing sat at 15s for hours
                # (250 days/h instead of 700+).
                if status in ("ok", "empty"):
                    n_clean += 1
                    if n_clean % 20 == 0:
                        pacer.reward()
                else:
                    n_clean = 0
                    if status == "failed":
                        failed_keys.add(key)
            progress["failed_days"] = sorted(failed_keys)
            save_progress(progress)
            if n_done % 25 == 0 or status in ("failed", "suspect", "down"):
                s = progress["stats"]
                rate = n_done / max(1e-9, time.time() - t0)
                eta_days = sum(1 for d in all_days
                               if d.date().isoformat() not in done)
                print(f"[pass{pass_num} {key}] {status} · "
                      f"spacing={pacer.spacing:.2f}s · bars={s['bars']} · "
                      f"429s={s['429s']} · {rate * 3600:.0f} days/h · "
                      f"eta={eta_days}d · done={n_done}", flush=True)
            if status == "failed":
                time.sleep(FAIL_SLEEP)
        if not failed_keys:
            break
        print(f"[pass{pass_num} end] {len(failed_keys)} days still failed — "
              f"pass {pass_num + 1} will retry them", flush=True)
        time.sleep(120.0)   # quiet before the retry pass
    s = progress["stats"]
    print(f"[download complete] days={n_done} bars={s['bars']} "
          f"429s={s['429s']} failed_left={len(failed_keys)} "
          f"elapsed={(time.time() - t0) / 60:.0f}min", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
