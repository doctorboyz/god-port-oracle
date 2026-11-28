"""Causal tests for the Dukascopy research pipeline (offline, additive).

Covers the done-criteria acceptance surface:
- .bi5 decode on synthetic fixtures (record layout, price scale,
  timezone semantics, structural failure modes)
- M5 aggregation correctness (bucketing, OHLC from file order, no
  fabrication of empty buckets)
- era price sanity envelopes (fail-loud on scale mistakes)
- era window logic (no overlaps, year assignment)
- downloader URL construction (month 0-indexed — the classic trap)

No network, no wall-clock pinning (rule from the repo lessons).
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from broky.research import dukascopy as ds  # noqa: E402
from broky.research.dukascopy import (  # noqa: E402
    Bi5DecodeError,
    bi5_url,
    bi5_url_daily,
    check_price_sanity,
    decode_bi5,
    encode_bi5,
    ticks_to_m5_rows,
)
from broky.research.eras import (  # noqa: E402
    PROPOSED_ERAS,
    era_of_year,
    split_years_by_era,
    validate_eras,
)
from broky.betbracket.events import all_event_indices  # noqa: E402
from scripts.dukascopy.download_ticks import HostHealth, Pacer  # noqa: E402

UTC = timezone.utc


# ── helpers ────────────────────────────────────────────────────────────────

def tick(ms: int, ask: float, bid: float) -> tuple[int, int, int, int, int]:
    """Raw record fixture: prices given in DOLLARS, scaled up like the feed."""
    return (ms, int(ask * ds.PRICE_SCALE), int(bid * ds.PRICE_SCALE), 100, 100)


def hour(noon: int = 12) -> datetime:
    return datetime(2026, 3, 10, noon, tzinfo=UTC)


# ── .bi5 decode fixtures ───────────────────────────────────────────────────

def test_decode_roundtrip_layout_and_scale():
    ticks = [tick(0, 5175.635, 5175.005), tick(1_799_999, 5180.0, 5179.5),
             tick(3_599_707, 5187.465, 5186.835)]
    arr = decode_bi5(encode_bi5(ticks))
    assert arr.shape == (3, 5)
    assert arr[0, 0] == 0 and arr[2, 0] == 3_599_707
    # ask/bid preserved as raw ints, scale untouched by decode
    assert arr[0, 1] == int(5175.635 * 1000)
    assert arr[0, 2] == int(5175.005 * 1000)


def test_decode_empty_payload_is_empty_array():
    assert decode_bi5(b"").shape == (0, 5)
    # zero-length lzma stream (feed sometimes returns an empty body)
    assert decode_bi5(encode_bi5([])).shape == (0, 5)


def test_decode_rejects_truncated_payload():
    data = encode_bi5([tick(100, 900.0, 899.9)])
    with pytest.raises(Bi5DecodeError):
        decode_bi5(data[:-7])


def test_decode_rejects_garbage():
    with pytest.raises(Bi5DecodeError):
        decode_bi5(b"this is not lzma at all, not even close to it")


def test_decode_rejects_ms_outside_hour():
    with pytest.raises(Bi5DecodeError):
        decode_bi5(encode_bi5([tick(3_600_000, 900.0, 899.9)]))


def test_decode_rejects_bid_above_ask():
    with pytest.raises(Bi5DecodeError):
        decode_bi5(encode_bi5([tick(500, 900.0, 901.0)]))


def test_decode_rejects_non_monotonic_ms():
    with pytest.raises(Bi5DecodeError):
        decode_bi5(encode_bi5([tick(10_000, 900.0, 899.9), tick(5_000, 901.0, 900.9)]))


def test_decode_rejects_non_positive_price():
    with pytest.raises(Bi5DecodeError):
        decode_bi5(encode_bi5([tick(500, 0.0, -1.0)]))


# ── M5 aggregation ─────────────────────────────────────────────────────────

def test_m5_bucketing_and_ohlc_from_file_order():
    # two ticks in the first M5 bucket, one in the second
    ticks = [tick(10_000, 100.0, 99.9),       # open of bar :00
             tick(60_000, 101.0, 100.9),      # high of bar :00
             tick(200_000, 100.5, 100.4),     # close of bar :00
             tick(400_000, 102.0, 101.9)]     # bar :05
    rows = ticks_to_m5_rows(decode_bi5(encode_bi5(ticks)), hour())
    assert len(rows) == 2
    t, o, h, lo, c, v = rows[0]
    assert t == "2026-03-10T12:00:00"
    assert o == pytest.approx((100.0 + 99.9) / 2)      # first tick mid
    assert h == pytest.approx((101.0 + 100.9) / 2)     # max mid
    assert lo == pytest.approx((100.0 + 99.9) / 2)      # min mid
    assert c == pytest.approx((100.5 + 100.4) / 2)     # last tick mid
    assert v == 3
    assert rows[1][0] == "2026-03-10T12:05:00"
    assert rows[1][5] == 1


def test_m5_no_fabrication_of_empty_buckets():
    # ticks only at :00 and :55 — buckets :05..:50 must not exist
    ticks = [tick(1_000, 100.0, 99.9), tick(55 * 60_000, 101.0, 100.9)]
    rows = ticks_to_m5_rows(decode_bi5(encode_bi5(ticks)), hour())
    assert [r[0] for r in rows] == ["2026-03-10T12:00:00", "2026-03-10T12:55:00"]


def test_m5_boundary_tick_belongs_to_its_own_bucket():
    # a tick at exactly 5:00.000 belongs to the SECOND bucket [300000, 600000)
    ticks = [tick(299_999, 100.0, 99.9), tick(300_000, 100.5, 100.4)]
    rows = ticks_to_m5_rows(decode_bi5(encode_bi5(ticks)), hour())
    assert len(rows) == 2
    assert rows[0][5] == 1 and rows[1][5] == 1
    assert rows[1][1] == pytest.approx((100.5 + 100.4) / 2)


def test_m5_rejects_naive_or_non_utc_hour_start():
    with pytest.raises(ValueError):
        ticks_to_m5_rows(np.empty((0, 5), dtype=np.int64),
                         datetime(2026, 3, 10, 12))          # naive
    with pytest.raises(ValueError):
        ticks_to_m5_rows(np.empty((0, 5), dtype=np.int64),
                         datetime(2026, 3, 10, 12, 30, tzinfo=UTC))  # not on hour


def test_m5_empty_hour_yields_no_rows():
    assert ticks_to_m5_rows(decode_bi5(b""), hour()) == []


# ── price sanity envelopes ──────────────────────────────────────────────────

def test_price_sanity_passes_inside_envelope():
    ok, msg = check_price_sanity(2008, lows=820.0, highs=1010.0)
    assert ok, msg


def test_price_sanity_fails_on_wrong_scale():
    # scale bug (e.g. /100 instead of /1000): 2008 prices appear 10x too big
    ok, _ = check_price_sanity(2008, lows=8_200.0, highs=10_100.0)
    assert not ok
    # scale bug the other way: prices 10x too small
    ok, _ = check_price_sanity(2011, lows=190.0, highs=195.0)
    assert not ok


def test_price_sanity_5pct_tolerance_at_envelope_edge():
    # 2011 top day: high $1920 sits just inside the envelope (+5% pad)
    ok, _ = check_price_sanity(2011, lows=1890.0, highs=1920.0)
    assert ok


def test_price_sanity_fail_closed_on_unknown_year():
    ok, msg = check_price_sanity(1999, lows=1.0, highs=2.0)
    assert not ok and "refusing" in msg


# ── era windows ────────────────────────────────────────────────────────────

def test_eras_do_not_overlap_and_are_ordered():
    assert validate_eras(PROPOSED_ERAS) == []


def test_era_of_year_boundaries():
    assert era_of_year(2008).name == "2005-08_bull"
    assert era_of_year(2011).name == "2011_top"
    assert era_of_year(2026).name == "2024-26_megarun"
    assert era_of_year(1999) is None


def test_split_years_by_era_drops_outside_years():
    grouped = split_years_by_era([2008, 2011, 2020, 1990])
    assert grouped["2005-08_bull"] == [2008]
    assert grouped["2011_top"] == [2011]
    assert grouped["2019-20_covid"] == [2020]
    assert all(1990 not in v for v in grouped.values())


# ── URL construction (month 0-indexed trap) ─────────────────────────────────

def test_url_month_is_zero_indexed():
    assert bi5_url("XAUUSD", 2026, 1, 5, 12) == (
        "https://datafeed.dukascopy.com/datafeed/XAUUSD/2026/00/05/12h_ticks.bi5")
    assert bi5_url("XAUUSD", 2008, 12, 15, 0) == (
        "https://datafeed.dukascopy.com/datafeed/XAUUSD/2008/11/15/00h_ticks.bi5")


def test_daily_url_month_is_zero_indexed():
    assert bi5_url_daily("XAUUSD", 2026, 3, 10) == (
        "https://datafeed.dukascopy.com/datafeed/XAUUSD/2026/02/10_ticks.bi5")


def test_decode_daily_file_ms_span():
    # a daily file's ms offsets run to 86,399,999 — valid only in day mode
    ticks = [tick(65, 900.0, 899.9), tick(86_399_292, 901.0, 900.9)]
    data = encode_bi5(ticks)
    assert decode_bi5(data, max_ms=ds.DAY_MS).shape == (2, 5)
    with pytest.raises(Bi5DecodeError):
        decode_bi5(data)                    # hour mode rejects day offsets
    with pytest.raises(Bi5DecodeError):
        decode_bi5(encode_bi5([tick(86_400_000, 900.0, 899.9)]),
                   max_ms=ds.DAY_MS)        # exactly one day = already outside


def test_daily_ticks_aggregate_to_288_bucket_space():
    # ticks at day start, midday and last minute → 3 bars at :00, 12:00, 23:55
    ticks = [tick(0, 900.0, 899.9), tick(12 * ds.HOUR_MS, 901.0, 900.9),
             tick(23 * ds.HOUR_MS + 55 * 60_000, 902.0, 901.9)]
    rows = ticks_to_m5_rows(decode_bi5(encode_bi5(ticks), max_ms=ds.DAY_MS),
                            datetime(2026, 3, 10, 0, tzinfo=UTC))
    assert [r[0] for r in rows] == ["2026-03-10T00:00:00", "2026-03-10T12:00:00",
                                     "2026-03-10T23:55:00"]


# ── downloader pacer (rate-limit protection) ────────────────────────────────

def test_pacer_penalise_widens_spacing_and_cools_down():
    from scripts.dukascopy.download_ticks import BASE_SPACING
    p = Pacer(spacing=BASE_SPACING, workers=1)
    p.penalise()
    assert p.spacing == pytest.approx(BASE_SPACING * 1.5)
    p.reward()
    assert p.spacing == pytest.approx(BASE_SPACING * 1.5 * 0.8)


def test_pacer_reward_converges_to_floor():
    from scripts.dukascopy.download_ticks import BASE_SPACING
    p = Pacer(spacing=2.0, workers=1)
    for _ in range(200):
        p.reward()
    assert p.spacing == pytest.approx(BASE_SPACING)


def test_pacer_caps_spacing():
    from scripts.dukascopy.download_ticks import MAX_SPACING
    p = Pacer(spacing=0.5, workers=1)
    for _ in range(50):
        p.penalise()
    assert p.spacing == pytest.approx(MAX_SPACING)


# ── downloader host-health gate (block resilience) ─────────────────────────

def test_host_health_marks_down_after_streak_and_resets_on_alive():
    h = HostHealth()
    assert not h.is_down()
    h.note_conn_fail()
    h.note_conn_fail()
    assert not h.is_down()          # two is not yet a verdict
    h.note_conn_fail()
    assert h.is_down()
    h.note_alive()
    assert not h.is_down() and h.down_for() == 0.0


def test_host_health_single_success_resets_the_streak():
    h = HostHealth()
    h.note_conn_fail()
    h.note_conn_fail()
    h.note_alive()                   # an HTTP response (even 429) = host alive
    h.note_conn_fail()
    h.note_conn_fail()
    assert not h.is_down()           # streak was reset — two is not a verdict


# ── downloader append guard (data integrity, live incident 19/11) ──────────

def test_append_guard_skips_already_present_day(tmp_path):
    from scripts.dukascopy import download_ticks as dt
    dt.M5_DIR = tmp_path
    day_rows = [("2026-03-10T12:00:00", 5000.0, 5010.0, 4990.0, 5000.0, 10)]
    assert dt.append_day_bars(2026, day_rows) is True
    path = tmp_path / "XAUUSD_M5_2026.csv"
    content_after_first = path.read_text()
    # the same day (or an earlier one) must NOT be appended again
    assert dt.append_day_bars(2026, day_rows) is False
    assert path.read_text() == content_after_first
    earlier = [("2026-03-09T23:55:00", 4990.0, 5000.0, 4980.0, 4995.0, 5)]
    assert dt.append_day_bars(2026, earlier) is False
    assert path.read_text() == content_after_first
    # a genuinely new later day appends normally
    later = [("2026-03-11T00:00:00", 5001.0, 5011.0, 4991.0, 5001.0, 3)]
    assert dt.append_day_bars(2026, later) is True
    assert "2026-03-11 00:00:00" in path.read_text()


# ── analysis helpers ────────────────────────────────────────────────────────

def _synthetic_bars(n: int = 3_000, seed: int = 7):
    """Deterministic random-walk M5 OHLC frame (no wall-clock dependence)."""
    rng = np.random.default_rng(seed)
    base = datetime(2020, 1, 1, tzinfo=UTC)
    times = [base + timedelta(minutes=5 * i) for i in range(n)]
    steps = rng.normal(0, 1.0, n)
    close = 1900 + np.cumsum(steps)
    open_ = np.roll(close, 1)
    open_[0] = 1900.0
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 0.5, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.5, n))
    return pd.DataFrame({"time": pd.Series(times), "open": open_, "high": high,
                         "low": low, "close": close,
                         "volume": np.ones(n)})


def test_geometry_pct_scales_with_entry_price():
    sys.path.insert(0, str(_ROOT / "scripts" / "dukascopy"))
    import analyze_eras as ae
    g = ae.geometry_for("pct", 10.0, 20.0, entry_price=800.0)
    assert g.tp_dist == pytest.approx(800.0 * 10.0 / 4000.0)
    assert g.sl_dist == pytest.approx(800.0 * 20.0 / 4000.0)
    gf = ae.geometry_for("fixed", 10.0, 20.0, entry_price=800.0)
    assert (gf.tp_dist, gf.sl_dist) == (10.0, 20.0)


def test_era_bounds_from_year_array():
    sys.path.insert(0, str(_ROOT / "scripts" / "dukascopy"))
    import analyze_eras as ae
    years = np.array([2019, 2019, 2020, 2020, 2020, 2021])
    from broky.research.eras import era_of_year
    era = era_of_year(2020)                     # 2019-20_covid
    lo, hi = ae.era_bounds(years, era)
    assert (lo, hi) == (0, 5)                   # 2019 and 2020 bars, 2021 out
    era21 = era_of_year(2021)
    lo, hi = ae.era_bounds(years, era21)
    assert (lo, hi) == (5, 6)


def test_ledger_and_random_baseline_run_on_synthetic_bars():
    sys.path.insert(0, str(_ROOT / "scripts" / "dukascopy"))
    import analyze_eras as ae
    m5 = _synthetic_bars()
    high = m5["high"].to_numpy()
    low = m5["low"].to_numpy()
    open_ = m5["open"].to_numpy()
    ev = all_event_indices(m5)
    keys = ae.event_keys(ev)
    assert "stoch" in keys and "rsi" in keys
    flat = np.zeros(len(m5), dtype=bool)   # no gate for the synthetic run
    L = ae.build_ledger(high, low, open_, flat, ev, keys["stoch"], False,
                        "sell", "pct", 10.0, 20.0, 0, len(m5))
    assert all(len(x) == 3 for x in L)
    assert all(0.0 <= x[0] <= 1.0 for x in L)
    assert all(x[1] <= 100.0 for x in L)      # tp pnl on $100 risk minus spread
    pool = np.arange(len(m5))
    r1 = ae.random_ledger(high, low, open_, flat, "pct", 10.0, 20.0,
                          pool, 50, "sell", 0, len(m5), seed=99)
    r2 = ae.random_ledger(high, low, open_, flat, "pct", 10.0, 20.0,
                          pool, 50, "sell", 0, len(m5), seed=99)
    assert r1 == r2                            # deterministic given the seed
    n, wr, e, bars = ae.stats(L)
    assert n == len(L) and 0.0 <= wr <= 100.0 and bars >= 1


def test_zero_range_windows_do_not_crash_stochastic_events():
    """Causal lock for the 24-year crash (found live 20/11): the live
    stochastic does `.replace(0, pd.NA)` — zero-range 14-bar windows
    (high == low, 45 of them in 24y of Dukascopy feed) upcast it to
    object dtype and rolling().mean() raises DataError. analyze_eras
    patches in a float64-safe version; this test fails if the patch is
    lost or broken."""
    sys.path.insert(0, str(_ROOT / "scripts" / "dukascopy"))
    import analyze_eras as ae          # importing applies the patch
    import broky.betbracket.events as events_mod
    assert events_mod.calculate_stochastic is ae._stoch_float64_safe
    # 60 bars: 20-bar warmup walk, then a 30-bar zero-range stretch
    # (identical high/low/close), then a walk again — the exact shape
    # that crashed the full 24-year run.
    rng = np.random.default_rng(3)
    n = 60
    close = 1900 + np.cumsum(np.concatenate(
        [rng.normal(0, 1.0, 20), np.zeros(30), rng.normal(0, 1.0, 10)]))
    high = close + 0.5
    low = close - 0.5
    # make the middle 30 bars a true zero-range window (flat feed)
    high[20:50] = 1900.0
    low[20:50] = 1900.0
    close[20:50] = 1900.0
    base = datetime(2020, 1, 1, tzinfo=UTC)
    m5 = pd.DataFrame({
        "time": [base + timedelta(minutes=5 * i) for i in range(n)],
        "open": close, "high": high, "low": low, "close": close,
        "volume": np.ones(n),
    })
    ev = all_event_indices(m5)        # must not raise DataError
    keys = ae.event_keys(ev)
    assert "stoch" in keys
    # events fired inside/around the undefined window must not be fabrications
    stoch_idx = ev[keys["stoch"]]
    assert all(isinstance(i, (int, np.integer)) for i in stoch_idx)
