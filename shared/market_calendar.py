"""Market calendar — single source of truth for "is the market open".

ISSUE-104 (2026-10-11): the farm watchdog priced feed-stale alerts in wall-clock
time — gold stops printing M5 bars every weekend and during the daily
maintenance break, so 300+ alerts accumulated that were pure calendar noise
(the agent's launchd fired every 15 min while the market was simply closed).
Every consumer that asks "should fresh bars exist right now?" must ask THIS
module, not re-derive the calendar:

  - scripts/farm_watchdog.py      feed-stale gate (this fix)
  - metty/execution/live_trader.py + scripts/bet_engine.py  entry gates
    (Job 18 market-session gate + Job 21 Friday no-entry window)
  - ~/.hermes/scripts/farm_daily_check.py (Hermes imports this module in its
    next round — its local market_open() copy is hard-coded to winter hours)

Two calendars, selected by the feed the bars come from (farm feed switch
2026-10-30 — paper moved from yfinance GC=F to bridge XAUUSD; the watchdog
picks via the fetcher's era marker, XAUUSD_M5.csv.era):

  feed="cme" (default) — CME gold futures (GC=F), Chicago local, DST-shifted:
    - Trading week: Sunday 17:00 → Friday 16:00 America/Chicago
    - Daily maintenance break: 16:00-17:00 America/Chicago, every day
    - Saturday: closed all day
    Why Chicago-local instead of fixed UTC hours: CME publishes its schedule
    in Chicago time and shifts with US DST. Verified against the farm's own
    feed (2026-10, CDT = UTC-5): last Friday bar stamps 20:55 (close 21:00
    UTC), first Sunday bar stamps 22:00 (open 22:00 UTC), and the weekday
    break silences bars 21:00-22:00 UTC — one hour earlier than the fixed
    winter hours (Sun 23:00 → Fri 22:00 UTC, break 22:00-23:00) that hold
    after the November DST end. Hard-coding either fixed UTC schedule would
    false-alert ~4× every day for one half of the year; the local-time rule
    is correct in both.

  feed="exness" — Exness XAUUSD spot over the MT5 bridge (brokerless farm
    realtime feed, 2026-10-30). Fixed UTC hours — Exness server time is
    GMT+0 (verified 2026-10-30: newest bridge bar stamped 09:40 with real
    UTC 09:44, i.e. bar epochs ARE wall-clock UTC), so the schedule does
    not shift with US DST. Verified against three months of the bridge's
    own M5 bars (2026-08-31..10-30, grouped by day; gap labels = first bar
    AFTER the silence):
    - Sunday: opens 22:00 UTC, NO halt that evening (24 continuous bars
      22:00-23:55, every Sunday in the window)
    - Monday-Thursday: bars 00:00-23:55 minus the 21:00-22:00 halt — the
      20:55 bar is the last before it, the 22:00 bar the first after
      (12-bar hole, every weekday; also the US Labor Day early close
      2026-09-07 is visible in the evidence)
    - Friday: last bar opens 20:55, then the weekend (halt from 21:00)
    - Saturday: closed all day
    During US CDT this happens to coincide with the CME calendar in UTC —
    the two only diverge after the 2026-11-01 DST end (CME hours shift an
    hour later in UTC, Exness stays put). Re-verify with one bridge probe
    after 2026-11-01 — GMT+0 server time means no shift is expected, but
    the calendar is priced on evidence, not on expectation.

Not modeled: CME holiday half-days and Exness holiday variations (a
half-day prints bars until its early close, so the feed gate errs toward
checking, which is the safe direction).

  feed="ic" — IC Markets XAUUSD spot over cTrader (era ic-ctrader since
  2026-11-23, farm-opening dispatch 23/11). Moved here from
  scripts/farm_watchdog.py (Job 18, 2026-11-28) so the watchdog AND the
  live engine's market gate read ONE calendar — nobody keeps a second
  hand-written copy. Fixed winter-UTC hours:
    - Sunday: opens 23:00 UTC, NO halt that evening
    - Monday-Thursday: open minus the 22:00-23:00 halt
    - Friday: last bar opens 21:55, weekend from 22:00
    - Saturday: closed all day
  PROVISIONAL — same caveat as the watchdog carried it: derived from the
  dispatch's winter hours, bars only flow since 23/11 01:22 UTC. The
  watchdog SELF-VERIFIES (_check_ic_calendar) once a week of bars exists;
  its alerts say "update the IC constants in shared/market_calendar.py".
  Summer (~March, US DST) shifts IC hours an hour in UTC — the self-check
  catches that too.

Not modeled: CME holiday half-days and Exness holiday variations (a
half-day prints bars until its early close, so the feed gate errs toward
checking, which is the safe direction).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

__all__ = [
    "market_open", "market_open_now", "friday_no_entry_active", "FEED_CALENDARS",
]

_CHICAGO = ZoneInfo("America/Chicago")

# CME gold futures hours, Chicago local (Sun 17:00 open, Fri 16:00 close,
# daily 16:00-17:00 maintenance break, Saturday closed).
_OPEN_HOUR_SUNDAY = 17
_CLOSE_HOUR = 16
_BREAK_END_HOUR = 17

# Exness XAUUSD hours, minutes-since-midnight UTC (see module docstring):
# Sunday open 22:00, Friday close 21:00 (last bar 20:55), Mon-Thu daily halt
# 21:00-22:00 (last bar 20:55, first bar 22:00), Saturday closed, NO halt
# on Sunday evening.
_EXNESS_SUNDAY_OPEN_MIN = 22 * 60
_EXNESS_FRIDAY_CLOSE_MIN = 21 * 60
_EXNESS_BREAK_START_MIN = 21 * 60
_EXNESS_BREAK_END_MIN = 22 * 60

# IC Markets XAUUSD hours (cTrader spot, era 2026-11-23) — fixed winter-UTC,
# same shape as Exness one hour later (see module docstring): Sunday first
# bar 23:00 no halt that evening, Friday last bar 21:55 then the weekend,
# Mon-Thu daily halt 22:00-23:00, Saturday closed.
_IC_SUNDAY_OPEN_MIN = 23 * 60
_IC_FRIDAY_CLOSE_MIN = 22 * 60
_IC_BREAK_START_MIN = 22 * 60
_IC_BREAK_END_MIN = 23 * 60

FEED_CALENDARS = ("cme", "exness", "ic")


def _as_chicago(t: datetime) -> datetime:
    """Interpret `t` as UTC (naive = UTC) and convert to Chicago local time."""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(_CHICAGO)


def _as_utc(t: datetime) -> datetime:
    """Interpret `t` as UTC (naive = UTC) — Exness hours are fixed UTC."""
    if t.tzinfo is None:
        return t
    return t.astimezone(timezone.utc).replace(tzinfo=None)


def _cme_open(t: datetime) -> bool:
    """CME gold should be printing bars at UTC instant `t`.

    Weekday numbering (Chicago local): Mon=0 .. Sun=6.
      Sat (5)  — closed all day
      Sun (6)  — opens 17:00
      Fri (4)  — closes 16:00 (weekend starts, no late reopen)
      Mon-Thu  — open, minus the daily 16:00-17:00 maintenance break
    """
    local = _as_chicago(t)
    wd, h = local.weekday(), local.hour
    if wd == 5:
        return False
    if wd == 6:
        return h >= _OPEN_HOUR_SUNDAY
    if wd == 4:
        return h < _CLOSE_HOUR
    # Mon-Thu: closed during the daily maintenance window
    return h < _CLOSE_HOUR or h >= _BREAK_END_HOUR


def _exness_open(t: datetime) -> bool:
    """Exness XAUUSD should be printing bars at UTC instant `t`.

    Weekday numbering (UTC): Mon=0 .. Sun=6.
      Sat (5)  — closed all day
      Sun (6)  — first bar opens 22:00, no halt that evening
      Fri (4)  — last bar opens 20:55, then the weekend (halt from 21:00)
      Mon-Thu  — open, minus the daily 21:00-22:00 halt
    """
    utc = _as_utc(t)
    wd, m = utc.weekday(), utc.hour * 60 + utc.minute
    if wd == 5:
        return False
    if wd == 6:
        return m >= _EXNESS_SUNDAY_OPEN_MIN
    if wd == 4:
        return m < _EXNESS_FRIDAY_CLOSE_MIN
    # Mon-Thu: closed during the daily halt
    return m < _EXNESS_BREAK_START_MIN or m >= _EXNESS_BREAK_END_MIN


def _ic_open(t: datetime) -> bool:
    """IC Markets XAUUSD should be printing bars at UTC instant `t`.

    Weekday numbering (UTC): Mon=0 .. Sun=6.
      Sat (5)  — closed all day
      Sun (6)  — first bar opens 23:00, no halt that evening
      Fri (4)  — last bar opens 21:55, then the weekend (halt from 22:00)
      Mon-Thu  — open, minus the 22:00-23:00 daily halt
    """
    utc = _as_utc(t)
    wd, m = utc.weekday(), utc.hour * 60 + utc.minute
    if wd == 5:
        return False
    if wd == 6:
        return m >= _IC_SUNDAY_OPEN_MIN  # Sunday evening: no halt after open
    if wd == 4:
        return m < _IC_FRIDAY_CLOSE_MIN
    # Mon-Thu: closed during the daily halt
    return m < _IC_BREAK_START_MIN or m >= _IC_BREAK_END_MIN


def market_open(t: datetime, feed: str = "cme") -> bool:
    """True when `feed` should be printing bars at UTC instant `t`.

    feed: "cme" (yfinance GC=F futures, default), "exness" (bridge XAUUSD
    spot) or "ic" (IC Markets cTrader spot). Unknown values fall back to
    "cme" — the legacy default.
    """
    if feed == "exness":
        return _exness_open(t)
    if feed == "ic":
        return _ic_open(t)
    return _cme_open(t)


def market_open_now(feed: str = "cme") -> bool:
    """Convenience wrapper: market_open at the current UTC instant."""
    return market_open(datetime.now(timezone.utc), feed=feed)


# ── Job 21 (2026-11-28): Friday no-entry cutoff ───────────────────────────
#
# Evidence (VPS bet_bets): the last bet entered 2026-11-27T19:45:53 —
# minutes before the Friday close — paying the spread with essentially no
# bars left before the weekend. Tail-of-Friday entries are pure churn:
# they cannot resolve before the market shuts and ride the weekend gap.
#
# The window is ENTRY-ONLY: exit/monitoring paths never consult it (an
# open position is managed to its normal end through the close).

#: default lead minutes (configurable per era by the callers —
#: FRIDAY_NO_ENTRY_MINUTES_{FEED} > FRIDAY_NO_ENTRY_MINUTES)
FRIDAY_NO_ENTRY_DEFAULT_MINUTES = 60


def _friday_close_instant(t: datetime, feed: str) -> Optional[datetime]:
    """Friday's close instant for `t`, in the feed's own frame — Chicago
    local for cme (DST-shifted), fixed UTC for exness/ic — or None when
    `t` is not a Friday in that frame."""
    if feed == "cme":
        local = _as_chicago(t)
        if local.weekday() != 4:
            return None
        return local.replace(hour=_CLOSE_HOUR, minute=0, second=0, microsecond=0)
    utc = _as_utc(t)
    if utc.weekday() != 4:
        return None
    close_min = _EXNESS_FRIDAY_CLOSE_MIN if feed == "exness" else _IC_FRIDAY_CLOSE_MIN
    return utc.replace(hour=close_min // 60, minute=close_min % 60,
                        second=0, microsecond=0)


def friday_no_entry_active(
    t: datetime, feed: str = "cme", lead_minutes: int = FRIDAY_NO_ENTRY_DEFAULT_MINUTES,
) -> bool:
    """True inside Friday's no-entry window [close − lead, end of Friday].

    Per ERA, from THIS calendar (the close constants are the same ones
    market_open() prices — nobody re-derives them):
      - cme   → Friday 16:00 America/Chicago (DST-shifted)
      - exness→ Friday 21:00 UTC
      - ic    → Friday 22:00 UTC (PROVISIONAL, like the rest of the IC row)

    The window extends to the END of Friday (not just to the close): after
    the close the entry paths have no fresh bars anyway, and blocking them
    costs nothing while the weekend gap is the exact harm this guards
    against. `lead_minutes <= 0` disables the gate entirely (kill switch).

    Boundaries: the cutoff instant itself is INSIDE (a bet opened exactly
    `lead_minutes` before close rides exactly the window we ban); one
    minute before it is outside. Non-Fridays are never active.
    """
    if lead_minutes is None or lead_minutes <= 0:
        return False
    if feed == "cme":
        local = _as_chicago(t)
        close = _friday_close_instant(t, feed)
        if close is None:
            return False
        return local >= close - timedelta(minutes=lead_minutes)
    utc = _as_utc(t)
    close = _friday_close_instant(t, feed)
    if close is None:
        return False
    return utc >= close - timedelta(minutes=lead_minutes)