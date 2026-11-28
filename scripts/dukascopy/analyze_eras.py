#!/usr/bin/env python3
"""Multi-era bet study on Dukascopy XAUUSD M5 bars (offline research).

Mirrors the MC method of 18/11 (mc_premium_data_20261118.py) — bar-mode
pes resolution, the same event library, the same h4_ema FLAT gate — but
splits the ledger BY ERA and adds random-entry baselines per era, to
answer the question the single-era MC could not:

    is the champion/BET-RF/BET-SF edge a real ENTRY edge, rent from a
    drifting era, or regime-conditional?

Geometry: two modes, per the Hermes brief.
- pct (MAIN): distances scale with the entry bar's open price — the
  champion ratios anchored at $4,000 (T10:S20 → tp 0.25%, sl 0.50%;
  T12:S6 → 0.30%/0.15%; T12:S12 → 0.30%/0.30%). Gold cost $700 in
  2008 and $5,500 in 2026 — a fixed-$10 TP is a different bet in each
  era; the %-scaled geometry keeps the bet identical in proportion.
- fixed (REFERENCE): the literal dollar distances, for the recent
  eras where the formulas were actually tuned.

Read-only reuse of the live machinery (no new state code):
broky.betbracket.events.all_event_indices,
broky.betbracket.bracket.resolve_bracket_on_bars (+OUTCOME_TP),
broky.betbracket.htf.build_detector_states,
broky.bet.contract.BetGeometry.

Usage:
    python3 scripts/dukascopy/analyze_eras.py                # full study
    python3 scripts/dukascopy/analyze_eras.py --geom fixed   # reference mode
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from broky.bet.contract import BetGeometry  # noqa: E402
from broky.betbracket.bracket import OUTCOME_TP, resolve_bracket_on_bars  # noqa: E402
from broky.betbracket.events import all_event_indices  # noqa: E402
from broky.betbracket.htf import build_detector_states  # noqa: E402
from broky.research.eras import PROPOSED_ERAS, validate_eras  # noqa: E402
import broky.betbracket.events as _events  # noqa: E402 (research-only patch, see below)


def _stoch_float64_safe(high, low, close, k_period=14, d_period=3, slowing=3):
    """Stochastic identical to broky.indicators.stochastic.calculate_stochastic
    but dtype-safe on zero-range windows.

    The live version does `(hh - ll).replace(0, pd.NA)`: when the data
    actually CONTAINS a zero-range window (14 M5 bars where high == low —
    45 such windows exist in 24 years of Dukascopy feed, e.g. stuck quiet
    periods in the low-price 2000s) the replace() upcasts the series to
    object and pandas' rolling().mean() refuses object dtype
    (DataError). Replacing 0 with np.nan instead keeps float64 and is
    semantically identical: undefined stochastic fires no event either
    way. THIS PROCESS-ONLY PATCH is research-scoped (the broky/ file is
    IRON-locked and untouched); the live farm code is unaffected.
    """
    lowest_low = low.rolling(window=k_period).min()
    highest_high = high.rolling(window=k_period).max()
    denom = (highest_high - lowest_low).where(lambda s: s != 0, np.nan)
    raw_k = 100 * (close - lowest_low) / denom
    k_line = raw_k.rolling(window=slowing).mean()
    d_line = k_line.rolling(window=d_period).mean()
    import broky.indicators.stochastic as _stoch
    return _stoch.StochasticResult(k_line=k_line, d_line=d_line)


_events.calculate_stochastic = _stoch_float64_safe

M5_DIR = _ROOT / "data" / "research" / "dukascopy" / "m5"
EXNESS_M5 = _ROOT / "data" / "paper-feed" / "ticks" / "XAUUSD_M5_full.csv"
OUT_REPORT = _ROOT / "ψ" / "outbox"

# Strategy set — exactly the three formulas under live consideration.
# pct ratios derive from the dollar geometry the formulas were tuned
# with, anchored at the $4,000 price era where they were born.
ANCHOR_PRICE = 4000.0
STRATEGIES = (
    # name, event key substring, tp$, sl$, gate, side
    ("CHAMP StochRev-SELL T10:S20 (no gate)", "stoch", 10.0, 20.0, False, "sell"),
    ("BET-RF RSIRev-SELL T12:S6 @FLAT", "rsi", 12.0, 6.0, True, "sell"),
    ("BET-SF StochRev-SELL T12:S12 @FLAT", "stoch", 12.0, 12.0, True, "sell"),
)

WARMUP_BARS = 300          # indicator + gate warmup (same as the MC script)
RNG_SEED = 42              # random-entry baselines (deterministic, no wall-clock)
RAND_DRAWS = 10            # draws per random baseline — mean±σ (single draws
                           # flip sign at era n≈200-2400; see _rand_pool note)


def load_bars(paths: list[Path]) -> pd.DataFrame:
    """Concatenate year CSVs into one continuous ascending M5 frame."""
    frames = [pd.read_csv(p) for p in paths]
    if not frames:
        raise SystemExit("no Dukascopy M5 CSVs found — run download_ticks.py first")
    m5 = pd.concat(frames, ignore_index=True)
    m5["time"] = pd.to_datetime(m5["time"], utc=True)
    m5 = m5.sort_values("time").reset_index(drop=True)
    if not m5["time"].is_monotonic_increasing:
        raise SystemExit("bars are not time-ascending after concat")
    return m5


def event_keys(ev: dict[str, list[int]]) -> dict[str, str]:
    """Map strategy tags to real event-type keys (stoch → stoch_reversal)."""
    out = {}
    for k in ev:
        kl = k.lower()
        if "stoch" in kl:
            out["stoch"] = k
        if "rsi" in kl:
            out["rsi"] = k
    return out


def geometry_for(mode: str, tp_usd: float, sl_usd: float,
                 entry_price: float) -> BetGeometry:
    """One strategy's geometry at one entry — pct-scaled or fixed-$."""
    if mode == "pct":
        return BetGeometry(tp_dist=entry_price * (tp_usd / ANCHOR_PRICE),
                           sl_dist=entry_price * (sl_usd / ANCHOR_PRICE))
    return BetGeometry(tp_dist=tp_usd, sl_dist=sl_usd)


def build_ledger(high, low, open_, flat, ev, ev_key, gate, side,
                 mode, tp_usd, sl_usd, idx_lo, idx_hi) -> list[tuple]:
    """Resolve every event of one strategy inside [idx_lo, idx_hi)."""
    out = []
    for i in ev[ev_key]:
        if i < idx_lo or i >= idx_hi or i < WARMUP_BARS or i + 1 >= len(open_):
            continue
        if gate and not flat[i]:
            continue
        geom = geometry_for(mode, tp_usd, sl_usd, float(open_[i + 1]))
        r = resolve_bracket_on_bars(ev_key, i, high, low, open_, geom)
        if r is None:
            continue
        sr = getattr(r, side)
        if sr.outcome_pes is None:
            continue
        out.append((1.0 if sr.outcome_pes == OUTCOME_TP else 0.0,
                    float(sr.pnl_pes_usd), int(sr.bars_to_finish)))
    return out


def random_ledger(high, low, open_, flat, mode, tp_usd, sl_usd,
                   pool: np.ndarray, count: int, side: str,
                   idx_lo: int, idx_hi: int, seed: int) -> list[tuple]:
    """Random entries with identical geometry/pool — the era's baseline."""
    pool = pool[(pool >= max(idx_lo, WARMUP_BARS)) & (pool < idx_hi)]
    if len(pool) == 0:
        return []
    rng = np.random.default_rng(seed)
    chosen = rng.choice(pool, size=min(count, len(pool)), replace=False)
    out = []
    for i in sorted(int(x) for x in chosen):
        if i + 1 >= len(open_):
            continue
        geom = geometry_for(mode, tp_usd, sl_usd, float(open_[i + 1]))
        r = resolve_bracket_on_bars("random", i, high, low, open_, geom)
        if r is None:
            continue
        sr = getattr(r, side)
        if sr.outcome_pes is None:
            continue
        out.append((1.0 if sr.outcome_pes == OUTCOME_TP else 0.0,
                    float(sr.pnl_pes_usd), int(sr.bars_to_finish)))
    return out


def stats(L: list[tuple]) -> tuple[int, float, float, float]:
    """n, WR%, E$/bet ($100 risk), median bars-to-resolve."""
    if not L:
        return 0, float("nan"), float("nan"), float("nan")
    w = np.array([x[0] for x in L])
    p = np.array([x[1] for x in L])
    b = np.array([x[2] for x in L])
    return len(L), 100.0 * w.mean(), float(p.mean()), float(np.median(b))


def era_bounds(years: np.ndarray, era) -> tuple[int, int]:
    """iloc range [lo, hi) of an era inside the ascending bar frame."""
    lo_year, hi_year = era.start, era.end
    mask = (years >= lo_year) & (years <= hi_year)
    if not mask.any():
        return 0, 0
    lo = int(np.argmax(mask))
    hi = len(mask) - int(np.argmax(mask[::-1]))
    return lo, hi


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--geom", choices=["pct", "fixed"], default="pct")
    ap.add_argument("--report-date", default="2026-11-19")
    args = ap.parse_args()

    problems = validate_eras(PROPOSED_ERAS)
    if problems:
        raise SystemExit(f"era windows invalid: {problems}")

    paths = sorted(M5_DIR.glob("XAUUSD_M5_*.csv"))
    m5 = load_bars(paths)
    years = m5["time"].dt.year.to_numpy()
    print(f"bars={len(m5)} span {m5['time'].iloc[0]} → {m5['time'].iloc[-1]} "
          f"years {sorted(set(years.tolist()))}")

    high = m5["high"].to_numpy()
    low = m5["low"].to_numpy()
    open_ = m5["open"].to_numpy()

    states = build_detector_states(m5)
    flat = np.array([str(s).upper() == "FLAT" for s in states["h4_ema"]])
    print(f"FLAT bars: {flat.sum()} ({100 * flat.mean():.1f}%)")

    ev = all_event_indices(m5)
    keys = event_keys(ev)
    flat_idx_all = np.flatnonzero(flat)
    all_idx = np.arange(len(m5))

    # ── era table ─────────────────────────────────────────────────────────
    lines: list[str] = []
    lines.append(f"# Dukascopy XAUUSD multi-era bet study ({args.geom} geometry)\n")
    lines.append(f"Source: Dukascopy historical tick feed → M5 UTC bars "
                 f"(bid/ask mid). Bars: {len(m5)}. Mode: {args.geom}.\n")
    lines.append("\n## Yearly envelope (observed)\n")
    lines.append("| year | bars | low | high | drift% | close |")
    lines.append("|---|---|---|---|---|---|")
    for y in sorted(set(years.tolist())):
        sel = years == y
        sub = m5[sel]
        first = sub["close"].iloc[0]
        last = sub["close"].iloc[-1]
        lines.append(f"| {y} | {int(sel.sum())} | {sub['low'].min():.1f} | "
                     f"{sub['high'].max():.1f} | {100 * (last / first - 1):+.1f}% | {last:.1f} |")

    verdict_rows: list[str] = []
    summary: list[dict] = []

    for era in PROPOSED_ERAS:
        lo, hi = era_bounds(years, era)
        if lo == hi:
            continue
        sub = m5.iloc[lo:hi]
        drift = 100 * (sub["close"].iloc[-1] / sub["close"].iloc[0] - 1)
        ret5 = sub["close"].pct_change()
        vol = 100 * float(ret5.std())
        flat_pct = 100 * float(flat[lo:hi].mean())
        lines.append("")
        lines.append(f"\n## Era {era.name} — {era.label}")
        lines.append(f"bars={hi - lo} observed drift {drift:+.1f}% · "
                      f"M5 ret σ {vol:.3f}%/bar · FLAT-gate {flat_pct:.1f}% "
                      f"(h4_ema eps was calibrated on 2025-26 — the band "
                      f"width shifts by era and is itself part of the verdict)")

        for name, tag, tp_usd, sl_usd, gate, side in STRATEGIES:
            L = build_ledger(high, low, open_, flat, ev, keys[tag], gate,
                             side, args.geom, tp_usd, sl_usd, lo, hi)
            n, wr, e, bars = stats(L)
            # random baselines, same count, same era pool — MEAN over
            # RAND_DRAWS seeded draws: a single draw at n≈200-2400 flips
            # sign on tiny data changes (live: BET-RF 2011_top read
            # +$9.57 with one seed, -$10.09 with another draw after 14
            # bars were repaired) — per-era edge from ONE draw is noise.
            def _rand_pool(pool, pool_off: int):
                wrs, es = [], []
                for d in range(RAND_DRAWS):
                    r = random_ledger(high, low, open_, flat, args.geom, tp_usd,
                                      sl_usd, pool, n, side, lo, hi,
                                      seed=RNG_SEED + era.start + pool_off + d)
                    _, w_, e_, _ = stats(r)
                    wrs.append(w_)
                    es.append(e_)
                wr_m = float(np.mean(wrs))
                e_m = float(np.mean(es))
                e_sd = float(np.std(es))
                return wr_m, e_m, e_sd

            wrf, erf, erf_sd = _rand_pool(flat_idx_all, 0)
            wra, era_, era_sd = _rand_pool(all_idx, 10_000)
            edge_pp = (wr - wrf) if n else float("nan")
            edge_usd = (e - erf) if n else float("nan")
            verdict_rows.append(
                f"| {era.name} | {name.split(' ')[0]} | {n} | {wr:.1f} | {e:+.2f} | "
                f"{wrf:.1f} | {erf:+.2f}±{erf_sd:.2f} | {wra:.1f} | "
                f"{era_:+.2f}±{era_sd:.2f} | {edge_pp:+.1f} | {edge_usd:+.2f} | "
                f"{bars:.0f} |")
            summary.append(dict(era=era.name, strat=name, n=n, wr=wr, e=e,
                                wrf=wrf, erf=erf, erf_sd=erf_sd, wra=wra,
                                era_=era_, era_sd=era_sd,
                                edge_pp=edge_pp, edge_usd=edge_usd, bars=bars))
            print(f"  {era.name} · {name}: n={n} WR={wr:.1f}% E={e:+.2f} "
                  f"| randFLAT WR={wrf:.1f}% E={erf:+.2f}±{erf_sd:.2f} "
                  f"| randALL WR={wra:.1f}% E={era_:+.2f}±{era_sd:.2f} "
                  f"| edge {edge_pp:+.1f}pp {edge_usd:+.2f}$ | {bars:.0f} bars")

    lines.append("\n\n## Era × strategy verdict table\n")
    lines.append("| era | strat | n | WR% | E$ | randFLAT WR% | randFLAT E$ | "
                 "randALL WR% | randALL E$ | edge pp | edge $ | med bars |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    lines.extend(verdict_rows)

    # ── reproduction check (champion, fixed-$, on the Exness overlap) ─────
    if EXNESS_M5.exists():
        ex = pd.read_csv(EXNESS_M5)
        ex["time"] = pd.to_datetime(ex["time"], utc=True)
        lo_t, hi_t = ex["time"].iloc[0], ex["time"].iloc[-1]
        duk = m5[(m5["time"] >= lo_t) & (m5["time"] <= hi_t)].reset_index(drop=True)
        if len(duk) > 50_000:
            ev_d = all_event_indices(duk)
            kd = event_keys(ev_d)
            Ld = build_ledger(duk["high"].to_numpy(), duk["low"].to_numpy(),
                              duk["open"].to_numpy(),
                              np.array([False] * len(duk)), ev_d, kd["stoch"],
                              False, "sell", "fixed", 10.0, 20.0, 0, len(duk))
            _, wr_d, _, _ = stats(Ld)
            ev_e = all_event_indices(ex)
            ke = event_keys(ev_e)
            Le = build_ledger(ex["high"].to_numpy(), ex["low"].to_numpy(),
                              ex["open"].to_numpy(),
                              np.array([False] * len(ex)), ev_e, ke["stoch"],
                              False, "sell", "fixed", 10.0, 20.0, 0, len(ex))
            _, wr_e, _, _ = stats(Le)
            lines.append(f"\n\n## Reproduction check (champion T10:S20 fixed-$, "
                         f"overlap {lo_t.date()} → {hi_t.date()})\n")
            lines.append(f"- Exness bars WR: {wr_e:.1f}% (reference)")
            lines.append(f"- Dukascopy bars WR: {wr_d:.1f}% "
                         f"(Δ {wr_d - wr_e:+.1f}pp — venue tolerance ±3pp)")
            print(f"reproduction: exness WR={wr_e:.1f}% dukascopy WR={wr_d:.1f}%")
        else:
            lines.append(f"\n\n## Reproduction check — SKIPPED "
                         f"(only {len(duk)} Dukascopy bars overlap Exness)")

    suffix = "" if args.geom == "pct" else "_fixedusd"
    out = OUT_REPORT / f"bet_dukascopy_multiera{suffix}_{args.report_date}.md"
    out.write_text("\n".join(lines))
    print(f"\nreport → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
