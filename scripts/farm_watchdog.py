#!/usr/bin/env python3
"""Farm watchdog — durable alerting for the brokerless paper farm (ISSUE-097).

The farm's own guards are silent by design: MAX_CANDLE_AGE_SECONDS blocks
ENTRIES on a stale feed but nothing alerts — a multi-hour Yahoo rate-limit
means the league table quietly fills with "0 trades" while the data froze
(ISSUE-097). Likewise a dead container or a regression of a fixed bug
(see ISSUE-099/101) currently has no signal outside a live agent session
(ISSUE-094/084 — session-only monitors die with the session).

This script runs via launchd every 15 min (com.godport.farm-watchdog),
survives reboots, needs no agent session. Checks:

  1. feed age  — newest M5 bar in data/paper-feed/XAUUSD_M5.csv vs
     FARM_WATCHDOG_MAX_FEED_AGE_MIN (default 30, same ceiling as
     MAX_CANDLE_AGE_SECONDS; GC=F delay is ~10-15 min)
     ONLY while the market is open (shared/market_calendar.py, ISSUE-104:
     gold prints no bars on weekends / during the daily break — 300+ stale
     alerts were pure calendar noise before this gate)
  2. containers — paper-fetcher + every oracle-engine-* group container
     (derived from docker-compose.paper-farm.yml) must be Up
  3. regression — 'spread unavailable' / 'ranging_hard_block' must not
     reappear in the engine log since the last watchdog pass
  4. IC calendar (era ic-ctrader only) — the provisional IC Markets
     hours are self-verified against the accumulated bars once the era
     spans a full week (hardening 23/11; before that the OK line carries
     the PROVISIONAL flag)

Tooling failures (docker CLI unavailable/slow) are SELF-ERRORs, not farm
problems (ISSUE-104): they go to watchdog.log only — never to the alert
channel, which must stay trustworthy. A self-error also refuses to advance
the regression-scan state, so the missed window is rescanned next pass.

On a farm problem: append one alert file per day to ψ/outbox (Hermes reads
outbox on its own schedule) + a macOS notification (visible on the Mac
mini desktop) + one line to data/farm/watchdog.log. All-clear passes log
one line only — no alert spam when healthy.

Exit code: 0 healthy, 1 farm problems, 2 self-errors only (launchd ignores
it; the log channel is the point).
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared.market_calendar import market_open  # noqa: E402

FEED_M5 = ROOT / "data" / "paper-feed" / "XAUUSD_M5.csv"
# Era marker written by scripts/paper_feed_fetcher.py — which feed wrote the
# history (missing = legacy yfinance). The stale gate must be priced with the
# calendar of the feed that OWNS the bars: CME futures (yfinance GC=F), Exness
# spot (bridge XAUUSD) and IC Markets cTrader spot halt at different hours
# (feed switches 2026-10-30 and 2026-11-23).
FEED_ERA = ROOT / "data" / "paper-feed" / "XAUUSD_M5.csv.era"
# Dir-level era stamp ({era, since, venue}) — same semantics as the fetcher's
# own _read_era: the per-TF marker is authoritative when present; this file
# is the venue truth when the per-TF marker is lost. `since` (epoch) is what
# the IC-era calendar self-verification ages its evidence on.
FEED_ERA_JSON = ROOT / "data" / "paper-feed" / "feed-era.json"
OUTBOX = ROOT / "ψ" / "outbox"
LOG = ROOT / "data" / "farm" / "watchdog.log"
STATE_FILE = ROOT / "data" / "farm" / ".watchdog_since"
COMPOSE_FILE = ROOT / "docker-compose.paper-farm.yml"

REGRESSION_PATTERNS = ["spread unavailable", "ranging_hard_block"]
DEFAULT_MAX_AGE_MIN = 30.0
SELF_ERROR_PREFIX = "SELF-ERROR: "

# ─── IC Markets XAUUSD calendar (era ic-ctrader, 2026-11-23) ──────────────
# PROVISIONAL — verify after the first full week of bars. Derived from the
# farm-opening dispatch (23/11): bars started flowing 23/11 01:22 UTC, so
# no daily break has been OBSERVED yet. The provisional constants are the
# winter-UTC hours consistent with the observed Sun 23:00 open / Fri 22:00
# close (break daily 22:00-23:00 UTC; Sunday evening opens AT the break's
# end, no halt after it — same shape as the Exness calendar):
#   Sat        closed all day
#   Sun        first bar 23:00, no halt that evening
#   Mon-Thu    open minus the 22:00-23:00 halt
#   Fri        last bar 21:55, weekend from 22:00
# The watchdog SELF-VERIFIES once IC-era evidence spans a full week
# (_check_ic_calendar): bars inside predicted-closed windows, or a recurring
# unmodeled break, ALERT so the constants get updated from data — the same
# "let the data teach" rule the Exness calendar was built on (2026-10-30).
# Summer (US DST, ~March) shifts IC hours an hour in UTC — the self-check
# catches that too. The Exness/DST-aware entry below stays for era bridge.
_IC_SUNDAY_OPEN_MIN = 23 * 60
_IC_FRIDAY_CLOSE_MIN = 22 * 60
_IC_BREAK_START_MIN = 22 * 60
_IC_BREAK_END_MIN = 23 * 60
# Self-verification needs a full trading week of IC-era bars — less than
# this keeps the calendar flagged PROVISIONAL in the OK log line.
_IC_PROVISIONAL_DAYS = 7
# A recurring interior gap counts as an unmodeled daily break only from this
# length (min) and this many distinct days — one holiday half-day is noise,
# a real break repeats.
_IC_GAP_MIN_MINUTES = 30
_IC_GAP_RECURRENCE_DAYS = 3
# Bars inside predicted-closed windows below this count are tolerated
# (holiday half-days print a few late bars; a wrong calendar prints them
# every single day and blows past the threshold fast).
_IC_CLOSED_BAR_ALERT_THRESHOLD = 3

# The watchlist is DERIVED from the generated compose (itself built from
# farm_variants.yml), not hand-maintained: axis2 added oracle-engine-farm2
# (2026-10-24) and the next group must be watchdogged the moment it appears
# in the compose — a second list to forget is how farm2 would have gone
# unwatched in the first place.
_ENGINE_NAME_RE = re.compile(r"container_name:\s*(oracle-engine-[\w-]+)")
_FALLBACK_ENGINES = ["oracle-engine-farm1"]


def _engine_containers() -> list[str]:
    """Every oracle-engine-* container the compose declares.

    Unreadable compose (half-deployed box) falls back to farm1 — fail-open
    to the known container, never to "check nothing".
    """
    try:
        text = COMPOSE_FILE.read_text()
    except OSError:
        return list(_FALLBACK_ENGINES)
    names = _ENGINE_NAME_RE.findall(text)
    return names or list(_FALLBACK_ENGINES)


def _docker_bin() -> str:
    """Absolute docker path — launchd agents get a minimal PATH without
    /usr/local/bin (first real run ALERTed 'docker: No such file or
    directory'). Resolve at call time so tests pick up whatever is on PATH
    and the launchd fallback hits the OrbStack symlink."""
    return shutil.which("docker") or "/usr/local/bin/docker"


def _newest_bar_age_minutes(feed_csv: Path, now: datetime) -> float | None:
    """Age of the newest M5 bar in minutes. None if file unreadable/empty."""
    try:
        with open(feed_csv, newline="") as fh:
            rows = list(csv.reader(fh))
    except OSError:
        return None
    for row in reversed(rows):
        if not row:
            continue
        try:
            ts = datetime.fromisoformat(row[0].strip())
        except ValueError:
            continue
        if ts.tzinfo is not None:
            ts = ts.replace(tzinfo=None)
        return (now.replace(tzinfo=None) - ts).total_seconds() / 60.0
    return None


def _calendar_feed() -> str:
    """Calendar to price the feed gate with, from the fetcher's era markers.

    Era values are the fetcher's SOURCE names (XAUUSD_M5.csv.era) and the
    dir-level era stamp (feed-era.json):
      ctrader / ic-ctrader → "ic"   (IC Markets cTrader spot, era 2026-11-23)
      bridge   / exness-bridge → "exness" (Exness spot, era 2026-10-30)
      anything else / missing → "cme" (yfinance GC=F, legacy default)

    Same semantics as the fetcher's own _read_era: the per-TF marker is
    AUTHORITATIVE when present (a seed can complete for one timeframe and
    fail for another); the dir-level stamp is the venue truth when the
    per-TF marker was lost.
    """
    try:
        era = FEED_ERA.read_text().strip()
    except OSError:
        era = ""
    if era == "ctrader":
        return "ic"
    if era == "bridge":
        return "exness"
    if era:
        return "cme"  # yfinance / legacy history
    try:
        marker = json.loads(FEED_ERA_JSON.read_text())
    except (OSError, ValueError):
        return "cme"
    if isinstance(marker, dict):
        era_name = str(marker.get("era") or "")
        if era_name == "ic-ctrader":
            return "ic"
        if era_name == "exness-bridge":
            return "exness"
    return "cme"


def _ic_market_open(t: datetime) -> bool:
    """IC Markets XAUUSD should be printing bars at UTC instant `t`.

    PROVISIONAL (see the constants block above) — the era began 23/11
    01:22 UTC, so the daily break is derived from the dispatch's winter
    hours, not yet from observed gaps. The self-check (_check_ic_calendar)
    verifies it once a week of bars accumulates.
    """
    utc = t.astimezone(timezone.utc).replace(tzinfo=None) \
        if t.tzinfo is not None else t
    wd, m = utc.weekday(), utc.hour * 60 + utc.minute
    if wd == 5:
        return False
    if wd == 6:
        return m >= _IC_SUNDAY_OPEN_MIN  # Sunday evening: no halt after open
    if wd == 4:
        return m < _IC_FRIDAY_CLOSE_MIN
    # Mon-Thu: closed during the provisional daily halt
    return m < _IC_BREAK_START_MIN or m >= _IC_BREAK_END_MIN


def _market_open(t: datetime, feed: str) -> bool:
    """Era-aware dispatch: the IC calendar lives HERE (shared/ is locked to
    the 23/11 dispatch; the era gate is the watchdog's own concern). Every
    other calendar comes from shared/market_calendar.py as before."""
    if feed == "ic":
        return _ic_market_open(t)
    return market_open(t, feed=feed)


def check_feed(max_age_min: float, now: datetime) -> str | None:
    """Return a problem description, or None when the feed is fine.

    ISSUE-104 gate: while the market is closed (weekend + daily break, see
    shared/market_calendar.py) gold prints no bars by design — a "stale" feed
    then is the calendar talking, not the farm. Skip the age check entirely;
    the last market-open pass owns the feed's health. The calendar follows
    the feed era: Exness (bridge) halts 22:05-23:05 UTC + weekends, CME
    (yfinance) halts on Chicago hours.
    """
    if not _market_open(now, feed=_calendar_feed()):
        return None
    age = _newest_bar_age_minutes(FEED_M5, now)
    if age is None:
        return "feed unreadable/empty — fetcher may have never written a bar"
    if age > max_age_min:
        return (
            f"feed stale: newest M5 bar {age:.0f} min old "
            f"(limit {max_age_min:.0f} min) — fetcher down or feed source unreachable?"
        )
    return None


def check_containers() -> str | None:
    """All farm containers must report Up in docker ps.

    A docker CLI failure is SELF-ERROR (ISSUE-104): the watchdog's own
    tooling broke — a farm problem can be neither confirmed nor excluded,
    and writing it to the alert channel trains readers to distrust alerts.
    """
    try:
        out = subprocess.run(
            [_docker_bin(), "ps", "--format", "{{.Names}}: {{.Status}}"],
            capture_output=True, text=True, timeout=30,
        ).stdout
    except (subprocess.TimeoutExpired, OSError) as e:
        return f"{SELF_ERROR_PREFIX}docker ps failed: {e}"
    for name in ["paper-fetcher", *_engine_containers()]:
        line = next((ln for ln in out.splitlines() if ln.startswith(name + ":")), None)
        if line is None:
            return f"container {name} NOT RUNNING (docker ps has no entry)"
        if "Up" not in line:
            return f"container {name} not Up: {line}"
    return None


def check_regression(since: datetime) -> str | None:
    """Fixed-bug signatures must not reappear in any engine log since `since`.

    STATE_FILE records the last healthy pass — first run after a gap scans
    from the file's saved time so a regression during downtime is still
    caught. Missing state (first ever run) scans the last 15 minutes only.
    A docker CLI failure is SELF-ERROR (ISSUE-104) — log-only, and the
    caller must not advance the state past the unscanned window.
    """
    for engine in _engine_containers():
        try:
            out = subprocess.run(
                [_docker_bin(), "logs", engine, "--since",
                 since.strftime("%Y-%m-%dT%H:%M:%S")],
                capture_output=True, text=True, timeout=60,
            ).stdout
        except (subprocess.TimeoutExpired, OSError) as e:
            return f"{SELF_ERROR_PREFIX}docker logs failed: {e}"
        for pattern in REGRESSION_PATTERNS:
            if pattern in out:
                # context line for the alert
                line = next((ln for ln in out.splitlines() if pattern in ln), "")
                return (
                    f"REGRESSION: '{pattern}' reappeared in {engine} log: "
                    f"{line[-200:]}"
                )
    return None


# ─── IC calendar self-verification (era ic-ctrader) ────────────────────────


def _ic_era_since() -> datetime | None:
    """UTC instant (naive) the IC era began, from feed-era.json `since`.

    None when the stamp is missing/malformed — the self-check and the
    provisional flag both treat that as "cannot verify" (the gate keeps
    using the provisional calendar; the era discipline alerting that a
    stamp is missing belongs to the fetcher's own checks, not the stale
    gate)."""
    try:
        marker = json.loads(FEED_ERA_JSON.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(marker, dict):
        return None
    try:
        epoch = int(marker.get("since") or 0)
    except (TypeError, ValueError):
        return None
    if epoch <= 0:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).replace(tzinfo=None)


def _bar_timestamps(since: datetime) -> list[datetime]:
    """All M5 bar timestamps at/after `since` (naive UTC), oldest first."""
    try:
        with open(FEED_M5, newline="") as fh:
            rows = list(csv.reader(fh))
    except OSError:
        return []
    out: list[datetime] = []
    for row in rows:
        if not row:
            continue
        try:
            ts = datetime.fromisoformat(row[0].strip())
        except ValueError:
            continue
        if ts.tzinfo is not None:
            ts = ts.replace(tzinfo=None)
        if ts >= since:
            out.append(ts)
    out.sort()  # CSV row order is not evidence — a stray late append must
    # not masquerade as the newest bar (span math reads bars[-1]).
    return out


def _interior_gaps(minutes: list[int]) -> list[tuple[int, int, int]]:
    """Maximal missing windows BETWEEN bars of one day (start, end, length).

    Edges (before the first / after the last bar) are excluded: a break's
    evidence is bars on BOTH sides, and a late-open/early-close edge is
    indistinguishable from a quiet feed without the predicted-open context.
    """
    gaps: list[tuple[int, int, int]] = []
    ordered = sorted(minutes)
    for a, b in zip(ordered, ordered[1:]):
        length = b - a - 5  # M5 bars: a full house steps 5 minutes
        if length >= _IC_GAP_MIN_MINUTES:
            gaps.append((a + 5, b, length))
    return gaps


def _ic_calendar_provisional(now: datetime) -> bool:
    """True while the IC-era evidence spans less than a full week.

    The provisional constants have not been OBSERVED yet — the OK log
    line carries this flag so the first week's silence reads as
    "not yet verified", not "verified"."""
    since = _ic_era_since()
    if since is None:
        return True  # cannot age the evidence — stays provisional
    bars = _bar_timestamps(since)
    if not bars:
        return True
    span_days = (bars[-1] - since).total_seconds() / 86400.0
    return span_days < _IC_PROVISIONAL_DAYS


def _check_ic_calendar(now: datetime) -> str | None:
    """Verify the provisional IC calendar against the accumulated bars.

    Runs only once the IC-era evidence spans a full week (below that there
    is nothing to verify — the constants are flagged PROVISIONAL instead).
    Two mismatches are definite evidence the constants are wrong:

    (a) bars printed inside a predicted-CLOSED window (>= the tolerance
        threshold — a holiday half-day prints a couple of late bars, a
        wrong calendar prints them every day);
    (b) a recurring interior gap (>= _IC_GAP_MIN_MINUTES, on
        >= _IC_GAP_RECURRENCE_DAYS distinct days) the calendar does not
        model — an unmodeled daily break blinds the stale gate for an
        hour every day of the week.

    Both mean the stale gate is priced by a wrong calendar — the alert asks
    for the constants to be updated from the data (same "let the data
    teach" rule as the Exness calendar, 2026-10-30).
    """
    since = _ic_era_since()
    if since is None:
        return None  # no era stamp → the gate never picked the IC calendar
    bars = _bar_timestamps(since)
    if not bars:
        return None  # the feed check owns an empty/unreadable feed
    if (bars[-1] - since).total_seconds() < _IC_PROVISIONAL_DAYS * 86400:
        return None  # provisional window — not enough evidence yet

    closed_bars = [b for b in bars if not _ic_market_open(b)]
    if len(closed_bars) >= _IC_CLOSED_BAR_ALERT_THRESHOLD:
        first = closed_bars[0].strftime("%a %H:%M")
        return (
            f"IC calendar mismatch: {len(closed_bars)} bars inside "
            f"predicted-closed windows (first {first} UTC) — update "
            f"_ic_market_open in scripts/farm_watchdog.py from the data"
        )

    # Recurring unmodeled break: group interior gaps by (rounded) start minute
    by_start: dict[int, set[str]] = {}
    by_day: dict[object, list[int]] = {}
    for b in bars:
        by_day.setdefault(b.date(), []).append(b.hour * 60 + b.minute)
    for day, minutes in by_day.items():
        for start, end, _length in _interior_gaps(minutes):
            # Only a gap overlapping PREDICTED-OPEN time is unmodeled — a
            # gap fully inside a modeled halt (22:00-23:00 daily) is the
            # calendar working exactly as designed.
            overlapping = any(
                _ic_market_open(datetime(day.year, day.month, day.day,
                                         m // 60, m % 60))
                for m in range(start, end, 5)
            )
            if overlapping:
                by_start.setdefault((start // 5) * 5, set()).add(day.isoformat())
    for start, days in sorted(by_start.items()):
        if len(days) >= _IC_GAP_RECURRENCE_DAYS:
            sh, sm = divmod(start, 60)
            return (
                f"IC calendar mismatch: unmodeled daily break around "
                f"{sh:02d}:{sm:02d} UTC recurring on {len(days)} days — "
                f"update _ic_market_open in scripts/farm_watchdog.py"
            )
    return None


def _notify_macos(message: str) -> None:
    """macOS desktop notification — best effort, never fatal."""
    try:
        subprocess.run(
            ["osascript", "-e",
             f'display notification "{message}" with title "Farm Watchdog"'],
            capture_output=True, timeout=15,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass


def _log(line: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG, "a") as fh:
        fh.write(f"{stamp} {line}\n")


def _write_alert(problems: list[str]) -> Path:
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = OUTBOX / f"farm_alert_{date}.md"
    existing = out.read_text() if out.exists() else ""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    entry = "\n".join(f"- **{stamp}** — {p}" for p in problems)
    header = (
        "# Farm Alert — ต้องตรวจด่วน\n\n"
        "เกิดปัญหาใน paper farm (เขียนอัตโนมัติโดย scripts/farm_watchdog.py)\n\n"
        if not existing.startswith("# Farm Alert")
        else ""
    )
    out.write_text(header + existing.rstrip("\n") + "\n" + entry + "\n")
    return out


def main() -> int:
    now = datetime.now(timezone.utc)
    max_age = float(os.environ.get(
        "FARM_WATCHDOG_MAX_FEED_AGE_MIN", str(DEFAULT_MAX_AGE_MIN)))

    # last pass time for regression scan (state written on every run)
    if STATE_FILE.exists():
        try:
            since = datetime.fromisoformat(STATE_FILE.read_text().strip())
        except ValueError:
            since = now - timedelta(minutes=15)
    else:
        since = now - timedelta(minutes=15)
    if since.tzinfo is not None:
        since = since.replace(tzinfo=None)

    checks: list = [
        lambda: check_feed(max_age, now),
        check_containers,
        lambda: check_regression(since),
    ]
    if _calendar_feed() == "ic":
        # Era-aware hardening (23/11): once a week of IC-era bars exists,
        # the provisional calendar must survive contact with the data.
        checks.append(lambda: _check_ic_calendar(now))

    farm_problems: list[str] = []
    self_errors: list[str] = []
    for check in checks:
        problem = check()
        if problem is None:
            continue
        if problem.startswith(SELF_ERROR_PREFIX):
            self_errors.append(problem)
        else:
            farm_problems.append(problem)

    if farm_problems:
        alert_path = _write_alert(farm_problems)
        for p in farm_problems:
            _notify_macos(p[:200])
        if self_errors:
            for p in self_errors:
                _log(f"SELF-ERROR (tooling, not farm): {p[len(SELF_ERROR_PREFIX):]}")
        _log(f"ALERT ({len(farm_problems)}): {' | '.join(farm_problems)} → {alert_path.name}")
        return 1
    if self_errors:
        # ISSUE-104: tooling failures never touch the alert channel; the
        # regression scan never ran, so the state must not advance either.
        for p in self_errors:
            _log(f"SELF-ERROR (tooling, not farm): {p[len(SELF_ERROR_PREFIX):]}")
        return 2
    STATE_FILE.write_text(now.isoformat())
    feed_note = (
        "feed fresh" if _market_open(now, feed=_calendar_feed())
        else "market closed (feed check skipped)")
    if _calendar_feed() == "ic" and _ic_calendar_provisional(now):
        feed_note += " — IC calendar PROVISIONAL (verify after first full week)"
    _log(f"OK — {feed_note}, containers up, no regressions")
    return 0


if __name__ == "__main__":
    sys.exit(main())