"""Dukascopy historical tick feed (.bi5) → M5 bars (offline research).

Multi-era bet study (Hermes invest scope 18/11 2026): 20 years of
XAUUSD tick data from Dukascopy so the bet formulas can be tested
across regimes, separating entry edge from era drift. stdlib + numpy
only — no new dependencies (repo rule).

Feed facts (verified empirically 19/11 2026, probe files + decode):
- Endpoint https://datafeed.dukascopy.com/datafeed/XAUUSD/{YYYY}/{MM-1}/{DD}/{HH}h_ticks.bi5
  — MONTH IS 0-INDEXED (January = 00). Hour files cover [HH:00, HH:59.999] UTC.
- .bi5 payload = raw LZMA stream; every tick = 20 bytes, 5 × big-endian
  int32: (ms-offset from hour start, ASK, BID, volAsk, volBid).
- PRICE_SCALE = 1000 (raw 5175635 → $5175.635). Proved both ways:
  decoded 2026-03-10 12:00 hour spans $5162.2-$5189.3 while the Exness
  M5 bars for the same hour span $5162.604-$5189.35 — cents apart.
- Timezone: feed hours are UTC — the 12h file matches Exness 12:00-13:00
  UTC bars with no shift (no offset needed).
- Hours with no ticks (weekend / daily halt) return 404 or an empty
  body — they simply produce no bars. No synthetic bars are EVER
  fabricated (repo rule from the fetcher work).
- Rate limiting: the host answers 429 with a JSON error body under
  bursty load — the downloader must pace itself and back off.

Bars are built from the BID/ASK MID (same series the live bet contract
anchors to). `volume` in the output CSV is the TICK COUNT of the bar
(Dukascopy per-tick volumes are in an opaque unit; tick count is the
honest activity measure). Exness-style CSV columns keep every
downstream consumer identical: time,open,high,low,close,volume.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np

# Raw .bi5 int price → dollars (verified: see module docstring).
PRICE_SCALE = 1000.0

# One .bi5 record = 5 × big-endian int32 = 20 bytes:
# (ms offset from hour start, ask, bid, volAsk, volBid)
RECORD_BYTES = 20
RECORD_FIELDS = 5

# M5 bucket length in milliseconds.
M5_MS = 5 * 60 * 1000
HOUR_MS = 60 * 60 * 1000
DAY_MS = 24 * HOUR_MS

BASE_URL = "https://datafeed.dukascopy.com/datafeed"

# Era price sanity (done-criteria #1): plausible XAUUSD dollar ranges
# per sample year. If decoded bars land far outside these, the scale or
# the decode is wrong and the pipeline must refuse to walk on.
# Ranges are deliberately wide (they describe the whole year, and the
# sampled day only needs to fall somewhere inside the year's envelope).
ERA_PRICE_SANITY = {
    2003: (300.0, 440.0),   # gold's 2003 run: ~$345 Jan → ~$415 Dec
    2004: (350.0, 480.0),   # consolidation year: ~$375-455
    2005: (400.0, 550.0),
    2006: (520.0, 750.0),
    2007: (600.0, 850.0),
    2008: (680.0, 1030.0),
    2009: (700.0, 1250.0),
    2010: (1050.0, 1430.0),
    2011: (1300.0, 1950.0),
    2012: (1540.0, 1800.0),
    2013: (1200.0, 1700.0),
    2014: (1120.0, 1400.0),   # Nov 2014 dip touched ~$1,131 (real low $1,131.60 on Nov 7)
    2015: (1050.0, 1300.0),
    2016: (1050.0, 1380.0),
    2017: (1150.0, 1360.0),
    2018: (1160.0, 1360.0),
    2019: (1250.0, 1560.0),
    2020: (1450.0, 2080.0),
    2021: (1650.0, 2000.0),   # real 2021 range: $1,684 low → $1,954 Jan peak ($1,977 touched)
    2022: (1610.0, 2070.0),
    2023: (1810.0, 2150.0),
    2024: (2000.0, 2800.0),
    2025: (2550.0, 4700.0),   # late-2025 run reached ~$4,550 (probed vs Exness 19/11)
    2026: (3800.0, 5700.0),
}


class Bi5DecodeError(ValueError):
    """Raised when a .bi5 payload cannot be decoded into valid ticks."""


def bi5_url(symbol: str, year: int, month: int, day: int, hour: int) -> str:
    """Feed URL for one hour file. `month` is 1-12 (converted to 0-indexed)."""
    return f"{BASE_URL}/{symbol}/{year:04d}/{month - 1:02d}/{day:02d}/{hour:02d}h_ticks.bi5"


def bi5_url_daily(symbol: str, year: int, month: int, day: int) -> str:
    """Feed URL for one DAILY tick file (probed 19/11/2026 — exists back
    to 2003 for XAUUSD; carries the identical tick stream as the 24
    hourly files at 1/24th the request count). `month` is 1-12 → 0-indexed."""
    return f"{BASE_URL}/{symbol}/{year:04d}/{month - 1:02d}/{day:02d}_ticks.bi5"


def decode_bi5(data: bytes, max_ms: int = HOUR_MS) -> np.ndarray:
    """Decode one .bi5 file into an (n, 5) int64 tick array.

    Columns: (ms_offset, ask_raw, bid_raw, vol_ask, vol_bid). `max_ms`
    selects the file flavour: HOUR_MS for `{DD}/{HH}h_ticks.bi5` (offset
    from the hour start) or DAY_MS for `{DD}_ticks.bi5` (offset from
    the day start — probed identical stream to the hourly files).
    Raises Bi5DecodeError on any structural problem (bad LZMA,
    truncated record, ms offset outside the file's span, non-positive
    prices, bid > ask, non-monotonic ms). Empty files decode to (0, 5).
    """
    if not data:
        return np.empty((0, RECORD_FIELDS), dtype=np.int64)
    try:
        raw = lzma_decompress(data)
    except Exception as exc:  # noqa: BLE001 — any LZMA failure is fatal here
        raise Bi5DecodeError(f"lzma decompress failed: {exc}") from exc
    if len(raw) == 0:
        return np.empty((0, RECORD_FIELDS), dtype=np.int64)
    if len(raw) % RECORD_BYTES != 0:
        raise Bi5DecodeError(f"payload {len(raw)} bytes is not a multiple of {RECORD_BYTES}")
    arr = np.frombuffer(raw, dtype=">i4").astype(np.int64).reshape(-1, RECORD_FIELDS)
    if arr.size == 0:
        return np.empty((0, RECORD_FIELDS), dtype=np.int64)
    ms = arr[:, 0]
    if ms.size and (ms.min() < 0 or ms.max() >= max_ms):
        raise Bi5DecodeError(
            f"ms offset outside [0, {max_ms}): {ms.min()}..{ms.max()}")
    if np.any(np.diff(ms) < 0):
        raise Bi5DecodeError("ms offsets are not chronological within the file")
    ask, bid = arr[:, 1], arr[:, 2]
    if ask.min() <= 0 or bid.min() <= 0:
        raise Bi5DecodeError("non-positive raw price in feed")
    if np.any(bid > ask):
        raise Bi5DecodeError("bid above ask in feed")
    return arr


def lzma_decompress(data: bytes) -> bytes:
    """Raw LZMA decompress (stdlib; isolated for tests to stub failures)."""
    import lzma

    return lzma.decompress(data)


def ticks_to_m5_rows(arr: np.ndarray, hour_start: datetime) -> list[tuple]:
    """Aggregate one file's ticks into M5 bar rows.

    `hour_start` must be a timezone-aware UTC datetime at an exact hour
    boundary — the START OF THE FILE'S SPAN: the hour's 00:00 for an
    hourly file, the day's 00:00 for a daily file (ms offsets are
    measured from the same origin, so the same math covers both).
    Every tick belongs to the bar
    [hour_start + k*5min, hour_start + (k+1)*5min) for k = ms // 300000.
    Bars with no ticks do not exist (no fabrication). Returns rows of
    (iso_time, open, high, low, close, tick_count) with prices as the
    bid/ask mid in dollars. Ticks are aggregated in file order (which
    decode_bi5 guarantees is chronological): first tick = open, last =
    close.
    """
    if hour_start.utcoffset() != timedelta(0):
        raise ValueError("hour_start must be timezone-aware UTC")
    if hour_start.minute or hour_start.second or hour_start.microsecond:
        raise ValueError("hour_start must sit on an exact hour boundary")
    rows: list[tuple] = []
    if arr.shape[0] == 0:
        return rows
    mid = (arr[:, 1] + arr[:, 2]) / (2.0 * PRICE_SCALE)
    bucket = (arr[:, 0] // M5_MS).astype(np.int64)
    for k in np.unique(bucket):
        sel = bucket == k
        seg = mid[sel]
        bar_time = hour_start.timestamp() + int(k) * 300
        iso = datetime.fromtimestamp(bar_time, tz=timezone.utc).isoformat().replace("+00:00", "")
        rows.append((iso, float(seg[0]), float(seg.max()), float(seg.min()),
                     float(seg[-1]), int(sel.sum())))
    return rows


def check_price_sanity(year: int, lows: float, highs: float,
                       tolerance: float = 0.05) -> tuple[bool, str]:
    """Sanity-check decoded bar prices against the era envelope.

    `tolerance` widens the window by 5% on each side so a genuine
    extreme day at the year's edge still passes. Returns (ok, message).
    A year not in the table fails closed: refuse rather than guess.
    """
    if year not in ERA_PRICE_SANITY:
        return False, f"no sanity envelope defined for {year} — refusing"
    lo, hi = ERA_PRICE_SANITY[year]
    pad = (hi - lo) * tolerance
    if lows >= lo - pad and highs <= hi + pad:
        return True, f"ok: {lows:.1f}..{highs:.1f} within {lo:.0f}..{hi:.0f} (+/-5%)"
    return False, (
        f"price {lows:.1f}..{highs:.1f} outside era envelope {lo:.0f}..{hi:.0f} "
        "— scale/decode suspect, STOP"
    )


def encode_bi5(ticks: list[tuple[int, int, int, int, int]]) -> bytes:
    """Synthetic .bi5 encoder — TEST FIXTURE HELPER ONLY.

    Mirrors decode_bi5 exactly (LZMA-compressed big-endian 5×int32) so
    the decode path can be tested without the network.
    """
    import lzma

    raw = b"".join(struct_pack_i5(*t) for t in ticks)
    return lzma.compress(raw)


def struct_pack_i5(a: int, b: int, c: int, d: int, e: int) -> bytes:
    """Pack one 5×int32 big-endian record (test fixture helper)."""
    import struct

    return struct.pack(">5i", a, b, c, d, e)
