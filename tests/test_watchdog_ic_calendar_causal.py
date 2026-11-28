"""Causal proof: the watchdog prices the stale gate with the IC calendar.

Farm-opening hardening point 3 (dispatch 23/11): the farm moved to the
IC Markets cTrader era (feed-era.json era=ic-ctrader, bars from 23/11
01:22 UTC) — but the watchdog's era mapping only knew bridge/cme, so an
ic-era marker silently priced the gate with the CME calendar.

Pinned here:

1. Era mapping: ctrader/ic-ctrader → the IC calendar; bridge/exness-bridge
   → Exness; yfinance/missing → CME; the dir-level stamp recovers a lost
   per-TF marker (same semantics as the fetcher's _read_era).
2. IC provisional boundaries (winter UTC): Sun 23:00 open, Fri 22:00
   close, Mon-Thu 22:00-23:00 halt, Saturday closed, no Sunday-evening
   halt after the open.
3. The stale gate flips with the era at the same instant (the IC break is
   CME-shaped in winter but the gate must READ the IC calendar).
4. Self-verification (era spans a full week): bars in predicted-closed
   windows and a recurring unmodeled break both ALERT; holiday noise and
   the provisional window do not.
5. The OK log line carries the PROVISIONAL flag until a week accumulated.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import scripts.farm_watchdog as wd
from scripts.farm_watchdog import (
    _calendar_feed,
    _check_ic_calendar,
    _ic_calendar_provisional,
    _ic_era_since,
)
from shared.market_calendar import market_open

UTC = timezone.utc


def _ic_market_open(t: datetime) -> bool:
    """The IC calendar, now shared (Job 18, 2026-11-28): feed="ic" in
    shared/market_calendar.py — the watchdog keeps only its self-verify
    knobs. Boundaries below are SPEC-derived (23/11 dispatch), so they
    test the shared constants, not a local copy."""
    return market_open(t, feed="ic")


# ─── helpers ───────────────────────────────────────────────────────────────


def _set_markers(monkeypatch, tmp_path, per_tf: str | None,
                 era_json: dict | None) -> None:
    """Point the watchdog's era markers at tmp files (or absence)."""
    marker = tmp_path / "XAUUSD_M5.csv.era"
    if per_tf is None:
        marker.unlink(missing_ok=True)
    else:
        marker.write_text(per_tf + "\n")
    monkeypatch.setattr(wd, "FEED_ERA", marker)
    stamp = tmp_path / "feed-era.json"
    if era_json is None:
        stamp.unlink(missing_ok=True)
    else:
        stamp.write_text(json.dumps(era_json))
    monkeypatch.setattr(wd, "FEED_ERA_JSON", stamp)


def _ic_stamp(since: datetime) -> dict:
    return {
        "era": "ic-ctrader",
        "since": int(since.replace(tzinfo=timezone.utc).timestamp()),
        "venue": "IC Markets",
    }


def _write_bars(monkeypatch, tmp_path, bars: list[datetime]) -> None:
    csv = tmp_path / "XAUUSD_M5.csv"
    csv.write_text("".join(
        f"{b.strftime('%Y-%m-%d %H:%M:%S')},4200,4201,4199,4200,100\n"
        for b in bars
    ))
    monkeypatch.setattr(wd, "FEED_M5", csv)


def _day_minutes(day: datetime, drop: range | None = None) -> list[datetime]:
    """One clean IC trading day, SPEC-derived (not read off _ic_market_open
    — that would be a tautology): Sat none · Fri 00:00-21:55 · Sun
    23:00-23:55 · Mon-Thu 00:00-21:55 + 23:00-23:55.

    `drop` removes extra minutes (to plant an unmodeled gap)."""
    wd = day.weekday()
    if wd == 5:
        return []
    if wd == 4:
        windows = [range(0, 22 * 60, 5)]
    elif wd == 6:
        windows = [range(23 * 60, 24 * 60, 5)]
    else:
        windows = [range(0, 22 * 60, 5), range(23 * 60, 24 * 60, 5)]
    bars: list[datetime] = []
    for window in windows:
        for m in window:
            if drop is not None and m in drop:
                continue
            bars.append(day.replace(hour=m // 60, minute=m % 60))
    return bars


def _clean_week(since: datetime, days: int = 8) -> list[datetime]:
    """`days` consecutive days of clean IC-calendar bars (span ≥ 1 week)."""
    bars: list[datetime] = []
    for i in range(days):
        bars += _day_minutes(since + timedelta(days=i))
    return bars


# ─── era mapping ───────────────────────────────────────────────────────────


class TestEraMapping:
    def test_per_tf_marker_ctrader_selects_ic(self, monkeypatch, tmp_path):
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(datetime(2026, 11, 23)))
        assert _calendar_feed() == "ic"

    def test_lost_per_tf_marker_recovers_ic_from_feed_era_json(
        self, monkeypatch, tmp_path,
    ):
        # Same semantics as the fetcher's _read_era: dir-level stamp is the
        # venue truth when the per-TF marker is lost.
        _set_markers(monkeypatch, tmp_path, None, _ic_stamp(datetime(2026, 11, 23)))
        assert _calendar_feed() == "ic"

    def test_bridge_marker_selects_exness(self, monkeypatch, tmp_path):
        _set_markers(monkeypatch, tmp_path, "bridge", _ic_stamp(datetime(2026, 11, 23)))
        assert _calendar_feed() == "exness"

    def test_exness_bridge_json_era_selects_exness(self, monkeypatch, tmp_path):
        _set_markers(monkeypatch, tmp_path, None,
                     {"era": "exness-bridge", "since": 1, "venue": "Exness"})
        assert _calendar_feed() == "exness"

    def test_yfinance_marker_stays_cme(self, monkeypatch, tmp_path):
        _set_markers(monkeypatch, tmp_path, "yfinance", None)
        assert _calendar_feed() == "cme"

    def test_missing_everything_defaults_to_cme(self, monkeypatch, tmp_path):
        _set_markers(monkeypatch, tmp_path, None, None)
        assert _calendar_feed() == "cme"

    def test_malformed_json_is_cme_not_a_crash(self, monkeypatch, tmp_path):
        marker = tmp_path / "XAUUSD_M5.csv.era"
        marker.unlink(missing_ok=True)
        monkeypatch.setattr(wd, "FEED_ERA", marker)
        (tmp_path / "feed-era.json").write_text("{junk")
        monkeypatch.setattr(wd, "FEED_ERA_JSON", tmp_path / "feed-era.json")
        assert _calendar_feed() == "cme"

    def test_era_since_epoch_round_trip(self, monkeypatch, tmp_path):
        since = datetime(2026, 11, 23, 1, 22)
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(since))
        got = _ic_era_since()
        assert got == since.replace(tzinfo=None)

    def test_era_since_none_when_stamp_absent(self, monkeypatch, tmp_path):
        _set_markers(monkeypatch, tmp_path, "ctrader", None)
        assert _ic_era_since() is None


# ─── provisional IC boundaries (winter UTC) ────────────────────────────────


class TestICCalendarBoundaries:
    """Sun 23:00 open / Fri 22:00 close / Mon-Thu 22:00-23:00 halt / Sat
    closed — provisional constants from the 23/11 dispatch, to be verified
    by _check_ic_calendar once a week of bars exists."""

    def test_sunday_opens_23_utc(self):
        assert _ic_market_open(datetime(2026, 11, 22, 22, 59, tzinfo=UTC)) is False
        assert _ic_market_open(datetime(2026, 11, 22, 23, 0, tzinfo=UTC)) is True

    def test_sunday_evening_has_no_halt(self):
        assert _ic_market_open(datetime(2026, 11, 22, 23, 30, tzinfo=UTC)) is True, (
            "IC opens Sunday at the break's END — no second halt that evening"
        )

    def test_friday_closes_22_utc(self):
        assert _ic_market_open(datetime(2026, 11, 20, 21, 55, tzinfo=UTC)) is True
        assert _ic_market_open(datetime(2026, 11, 20, 22, 0, tzinfo=UTC)) is False
        assert _ic_market_open(datetime(2026, 11, 20, 23, 0, tzinfo=UTC)) is False

    def test_saturday_closed_all_day(self):
        assert _ic_market_open(datetime(2026, 11, 21, 12, 0, tzinfo=UTC)) is False

    def test_monday_daily_halt_22_23_utc(self):
        assert _ic_market_open(datetime(2026, 11, 23, 21, 55, tzinfo=UTC)) is True
        assert _ic_market_open(datetime(2026, 11, 23, 22, 0, tzinfo=UTC)) is False
        assert _ic_market_open(datetime(2026, 11, 23, 22, 55, tzinfo=UTC)) is False
        assert _ic_market_open(datetime(2026, 11, 23, 23, 0, tzinfo=UTC)) is True

    def test_monday_morning_open(self):
        assert _ic_market_open(datetime(2026, 11, 23, 3, 55, tzinfo=UTC)) is True


# ─── the stale gate reads the era's calendar ───────────────────────────────


class TestStaleGateEraAware:
    def _stale(self, monkeypatch, tmp_path, now: datetime) -> str | None:
        newest = now - timedelta(minutes=120)
        _write_bars(monkeypatch, tmp_path, [newest])
        return wd.check_feed(max_age_min=30.0, now=now)

    def test_ic_open_market_stale_is_flagged(self, monkeypatch, tmp_path):
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(datetime(2026, 11, 23)))
        problem = self._stale(monkeypatch, tmp_path,
                              datetime(2026, 11, 23, 12, 0, tzinfo=UTC))
        assert problem is not None and "stale" in problem

    def test_ic_daily_halt_not_flagged(self, monkeypatch, tmp_path):
        # 22:30 UTC Monday: inside the provisional halt — no bars by design
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(datetime(2026, 11, 23)))
        problem = self._stale(monkeypatch, tmp_path,
                              datetime(2026, 11, 23, 22, 30, tzinfo=UTC))
        assert problem is None, "the IC halt must not read as a dead fetcher"


# ─── self-verification of the provisional calendar ─────────────────────────


class TestICCalendarSelfVerify:
    def test_provisional_below_one_week_of_evidence(self, monkeypatch, tmp_path):
        since = datetime(2026, 11, 23, 1, 22)
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, tmp_path, _clean_week(since, days=3))
        now = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
        assert _ic_calendar_provisional(now) is True
        assert _check_ic_calendar(now) is None, (
            "3 days of bars is below the verification threshold — nothing "
            "is 'verified' yet, the flag says PROVISIONAL instead"
        )

    def test_one_week_of_evidence_clears_provisional(self, monkeypatch, tmp_path):
        since = datetime(2026, 11, 16, 1, 22)
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, tmp_path, _clean_week(since, days=8))
        now = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
        assert _ic_calendar_provisional(now) is False
        assert _check_ic_calendar(now) is None, "clean week — no mismatch"

    def test_bars_in_closed_window_alert(self, monkeypatch, tmp_path):
        since = datetime(2026, 11, 16, 1, 22)
        bars = _clean_week(since, days=8)
        # Three Saturday bars (predicted closed all day) on one Saturday:
        # definite evidence the constants are wrong
        sat = datetime(2026, 11, 21)
        bars += [sat.replace(hour=h, minute=0) for h in (12, 12 + 1, 12 + 2)]
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, tmp_path, bars)
        problem = _check_ic_calendar(datetime(2026, 11, 24, 12, 0, tzinfo=UTC))
        assert problem is not None and "predicted-closed" in problem

    def test_unmodeled_recurring_break_alerts(self, monkeypatch, tmp_path):
        since = datetime(2026, 11, 16, 1, 22)
        # Plant a REAL break at 21:00-22:00 (inside predicted-open hours)
        # on Mon-Thu — the modeled 22:00-23:00 halt stays in place.
        bars: list[datetime] = []
        for i in range(8):
            day = since + timedelta(days=i)
            drop = range(21 * 60, 22 * 60) if day.weekday() < 4 else None
            bars += _day_minutes(day, drop=drop)
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, tmp_path, bars)
        problem = _check_ic_calendar(datetime(2026, 11, 24, 12, 0, tzinfo=UTC))
        assert problem is not None and "unmodeled daily break" in problem
        assert "21:00" in problem

    def test_one_holiday_gap_does_not_alert(self, monkeypatch, tmp_path):
        since = datetime(2026, 11, 16, 1, 22)
        bars: list[datetime] = []
        for i in range(8):
            day = since + timedelta(days=i)
            # A one-day holiday: quiet afternoon on ONE weekday only
            drop = range(14 * 60, 16 * 60) if i == 2 else None
            bars += _day_minutes(day, drop=drop)
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, tmp_path, bars)
        assert _check_ic_calendar(datetime(2026, 11, 24, 12, 0, tzinfo=UTC)) is None

    def test_modeled_break_is_not_a_mismatch(self, monkeypatch, tmp_path):
        since = datetime(2026, 11, 16, 1, 22)
        bars = _clean_week(since, days=8)
        _set_markers(monkeypatch, tmp_path, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, tmp_path, bars)
        # The 22:00-23:00 interior gap recurs daily — but the calendar
        # MODELS it, so it must never alert.
        assert _check_ic_calendar(datetime(2026, 11, 24, 12, 0, tzinfo=UTC)) is None

    def test_no_era_stamp_no_verification(self, monkeypatch, tmp_path):
        _set_markers(monkeypatch, tmp_path, "ctrader", None)
        _write_bars(monkeypatch, tmp_path, [datetime(2026, 11, 23, 3, 55)])
        assert _check_ic_calendar(datetime(2026, 11, 23, 4, 0, tzinfo=UTC)) is None


# ─── main() wiring ─────────────────────────────────────────────────────────


class TestMainWiring:
    @pytest.fixture
    def _paths(self, monkeypatch, tmp_path):
        monkeypatch.setattr(wd, "OUTBOX", tmp_path / "outbox")
        monkeypatch.setattr(wd, "LOG", tmp_path / "watchdog.log")
        monkeypatch.setattr(wd, "STATE_FILE", tmp_path / ".watchdog_since")
        monkeypatch.setattr(wd, "_notify_macos", lambda message: None)
        monkeypatch.setattr(wd, "check_feed", lambda max_age_min, now: None)
        monkeypatch.setattr(wd, "check_containers", lambda: None)
        monkeypatch.setattr(wd, "check_regression", lambda since: None)
        wd.OUTBOX.mkdir(parents=True, exist_ok=True)
        return tmp_path

    def test_mismatch_reaches_the_alert_channel(self, monkeypatch, _paths):
        since = datetime(2026, 11, 16, 1, 22)
        bars = _clean_week(since, days=8)
        sat = datetime(2026, 11, 21)
        bars += [sat.replace(hour=h) for h in (12, 13, 14)]
        _set_markers(monkeypatch, _paths, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, _paths, bars)

        code = wd.main()

        assert code == 1
        alerts = list(wd.OUTBOX.glob("farm_alert_*.md"))
        assert alerts and "IC calendar mismatch" in alerts[0].read_text()

    def test_ok_line_carries_provisional_flag(self, monkeypatch, _paths):
        since = datetime(2026, 11, 23, 1, 22)
        _set_markers(monkeypatch, _paths, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, _paths, [datetime(2026, 11, 23, 3, 55)])

        assert wd.main() == 0
        assert "PROVISIONAL" in wd.LOG.read_text(), (
            "the first week's silence must read as 'not yet verified'"
        )

    def test_ok_line_drops_flag_after_a_week(self, monkeypatch, _paths):
        since = datetime(2026, 11, 16, 1, 22)
        _set_markers(monkeypatch, _paths, "ctrader", _ic_stamp(since))
        _write_bars(monkeypatch, _paths, _clean_week(since, days=8))

        assert wd.main() == 0
        assert "PROVISIONAL" not in wd.LOG.read_text()

    def test_non_ic_era_never_runs_the_ic_check(self, monkeypatch, _paths):
        _set_markers(monkeypatch, _paths, "bridge", None)
        called = []
        monkeypatch.setattr(wd, "_check_ic_calendar",
                            lambda now: called.append(now) or "SHOULD NOT MATTER")
        assert wd.main() == 0
        assert not called, "the IC check is era-gated — Exness era never runs it"
        assert "SHOULD NOT MATTER" not in wd.LOG.read_text()
