"""Era windows for the multi-era bet study (offline research).

Era windows are proposed from market history (per done-criteria #2)
and then REPORTED against the observed data (yearly high/low computed
from the actual Dukascopy bars) — the study never trusts the labels
blindly, it prints the observed drift next to the proposed name.

Windows are [start_year, end_year] INCLUSIVE, and must not overlap —
`validate_eras` enforces it so a bar can never belong to two eras.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Era:
    name: str
    start: int          # first year (inclusive)
    end: int            # last year (inclusive)
    label: str          # proposed regime characterisation

    def contains(self, year: int) -> bool:
        return self.start <= year <= self.end


# Proposed era windows (Hermes brief 18/11/2026). The feed turned out to
# start in 2003 (probed 19/11), so the first window is extended by an
# early-accumulation era; 2008 = earliest priority-download year.
PROPOSED_ERAS: tuple[Era, ...] = (
    Era("2003-04_early", 2003, 2004, "early feed years, gold $350-450 accumulation"),
    Era("2005-08_bull", 2005, 2008, "post-2001 bull run, GFC crash inside 2008"),
    Era("2009-10_recover", 2009, 2010, "QE recovery grind higher"),
    Era("2011_top", 2011, 2011, "all-time top ~$1900 September 2011"),
    Era("2012-15_bear", 2012, 2015, "bear market off the 2011 top"),
    Era("2016-18_grind", 2016, 2018, "range grind, low realised vol"),
    Era("2019-20_covid", 2019, 2020, "covid crash + dash-for-cash + run to $2075"),
    Era("2021-22_chop", 2021, 2022, "chop, then inflation spike and fade"),
    Era("2023_run", 2023, 2023, "fresh leg up, breakout above $2000"),
    Era("2024-26_megarun", 2024, 2026, "parabolic mega run $2000→$5500+"),
)


def validate_eras(eras: tuple[Era, ...]) -> list[str]:
    """Return a list of problems (empty list = valid).

    Checks: non-overlapping windows, start <= end, strictly ordered.
    """
    problems: list[str] = []
    for era in eras:
        if era.start > era.end:
            problems.append(f"{era.name}: start {era.start} > end {era.end}")
    for a, b in zip(eras, eras[1:]):
        if b.start <= a.end:
            problems.append(f"{b.name} overlaps {a.name} ({b.start} <= {a.end})")
        if b.start < a.start:
            problems.append(f"{b.name} starts before {a.name} — not ordered")
    return problems


def era_of_year(year: int, eras: tuple[Era, ...] = PROPOSED_ERAS) -> Era | None:
    """Era a calendar year belongs to (None when outside every window)."""
    for era in eras:
        if era.contains(year):
            return era
    return None


def split_years_by_era(years: list[int],
                       eras: tuple[Era, ...] = PROPOSED_ERAS) -> dict[str, list[int]]:
    """Group calendar years by era name (years outside eras are dropped)."""
    out: dict[str, list[int]] = {}
    for era in eras:
        out[era.name] = sorted(y for y in years if era.contains(y))
    return {k: v for k, v in out.items() if v}
