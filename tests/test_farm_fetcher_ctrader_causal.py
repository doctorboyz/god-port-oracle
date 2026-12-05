"""Causal proof: the generator must own the cTrader-era fetcher block (5/12).

Hypothesis
----------
The IC Markets cTrader era (feed switch 2026-11-23) lives in the deployed
docker-compose.paper-farm.yml ONLY as a hand-edit: the CTRADER_* credentials
block was pasted in on the VPS and the P11/P16 kill was trimmed by hand. The
generator (scripts/paper_farm_apply.py) still emitted the pre-era fetcher —
so the NEXT legitimate `paper_farm_apply.py` regen would silently:

- strip every CTRADER_* line → the recreated fetcher boots tokenless →
  fail-loud feed freeze (the engines' stale guard blocks trading) — the
  exact outage class the 23/11 hand-edit was rushed in to fix; or
- resurrect the killed clones if anyone re-lists them (a bare STRATEGY_ID
  line with no knobs, or stale env from a pre-kill copy).

Causal proof
------------
- build_compose on the REAL farm_variants.yml must emit the CTRADER_* block
  in the fetcher (source=ctrader era), so a regen is era-safe.
- farm_variants.yml feed.source must BE the era (ctrader) — the yml is the
  source of truth the dispatch tells us to regenerate from; bridge there
  would point the fetcher at the dead Exness bridge on the next regen.
- a group variant with no `variants:` entry must FAIL LOUD, never emit a
  bare line (the P11/P16 kill is enforced by a check, not by memory).
- no env key may appear twice in the fetcher service (the deployed
  hand-edit carried a duplicated HEARTBEAT_MAX_AGE_SECONDS — duplicate env
  lines leave the winner to docker compose's undefined behavior).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.paper_farm_apply import build_compose  # noqa: E402

VARIANTS_FILE = ROOT / "farm_variants.yml"

# The cTrader credentials block the fetcher needs (23/11 era, Job 22 5/12
# ports it from the VPS hand-edit into the generator). Runtime values
# interpolate from the HOST .env at deploy time — never baked in the repo.
CTRADER_FETCHER_BLOCK = [
    "CTRADER_CLIENT_ID=${CTRADER_CLIENT_ID:-}",
    "CTRADER_CLIENT_SECRET=${CTRADER_CLIENT_SECRET:-}",
    "CTRADER_ACCESS_TOKEN=${CTRADER_ACCESS_TOKEN:-}",
    "CTRADER_REFRESH_TOKEN=${CTRADER_REFRESH_TOKEN:-}",
    "CTRADER_ACCOUNT_ID=${CTRADER_ACCOUNT_ID:-0}",
    "CTRADER_HOST_TYPE=${CTRADER_HOST_TYPE:-demo}",
    "CTRADER_NAME=${CTRADER_NAME:-ctrader-paper}",
    "CTRADER_SYMBOL=${CTRADER_SYMBOL:-XAUUSD}",
]


def _load_cfg() -> dict:
    return yaml.safe_load(VARIANTS_FILE.read_text())


def _fetcher_env() -> list[str]:
    return build_compose(_load_cfg())["services"]["paper-fetcher"]["environment"]


class TestFetcherCtraderEraCausal:

    def test_fetcher_emits_ctrader_credentials_block(self):
        env = _fetcher_env()
        for line in CTRADER_FETCHER_BLOCK:
            assert line in env, (
                f"regen would strip {line.split('=')[0]} from the fetcher — "
                "the cTrader era lives only in the VPS hand-edit today; the "
                "recreated fetcher would boot tokenless and freeze the feed "
                "(era 2026-11-23, ported to the generator 5/12)"
            )

    def test_fetcher_source_is_ctrader(self):
        assert "FEED_SOURCE=ctrader" in _fetcher_env(), (
            "the deployed fetcher runs FEED_SOURCE=ctrader (IC Markets era, "
            "2026-11-23) — a regen emitting anything else switches eras "
            "against the feed's own history stamps"
        )

    def test_yml_feed_source_matches_deployed_era(self):
        cfg = _load_cfg()
        assert str(cfg["feed"]["source"]).strip().lower() == "ctrader", (
            "farm_variants.yml is the source of truth the dispatch regenerates "
            "from — feed.source must BE the cTrader era, or the next regen "
            "points the fetcher back at the dead Exness bridge"
        )

    def test_fetcher_env_has_no_duplicate_keys(self):
        env = _fetcher_env()
        keys = [e.split("=", 1)[0] for e in env]
        dupes = {k for k in keys if keys.count(k) > 1}
        assert not dupes, (
            f"duplicate env keys in the fetcher ({sorted(dupes)}) — the "
            "deployed hand-edit carried HEARTBEAT_MAX_AGE_SECONDS twice; "
            "duplicate env lines leave the winner undefined in docker compose"
        )

    def test_fetcher_heartbeat_is_three_polls(self):
        env = _fetcher_env()
        cfg = _load_cfg()
        poll = int(cfg["feed"]["poll_interval"])
        assert f"HEARTBEAT_MAX_AGE_SECONDS={3 * poll}" in env, (
            "ISSUE-092: fetcher heartbeat ceiling = 3× the poll interval"
        )

    def test_dead_variant_in_group_fails_loud(self):
        # The P11/P16 kill (140e8a6, GATE 5/12/69 คุณหมออนุมัติ) is enforced
        # by a CHECK, not by memory: listing a variant with no `variants:`
        # entry must abort the regen, never emit a bare STRATEGY_ID line
        # (a resurrected half-wired clone is worse than a loud error).
        cfg = _load_cfg()
        cfg["groups"][0]["variants"] = list(cfg["groups"][0]["variants"]) + ["P11"]
        with pytest.raises(ValueError, match="P11"):
            build_compose(cfg)

    def test_bridge_source_still_selectable_for_rollback(self):
        # Rollback path (yfinance/bridge eras switch on the fetcher's own):
        # keep the legacy bridge block emitting exactly as before.
        cfg = _load_cfg()
        cfg["feed"] = {**cfg["feed"], "source": "bridge"}
        env = build_compose(cfg)["services"]["paper-fetcher"]["environment"]
        assert "PAPER_BRIDGE_HOST=vpsdeluna" in env
        assert "PAPER_BRIDGE_PORT=5012" in env
        assert not any(e.startswith("CTRADER_CLIENT_ID") for e in env), (
            "bridge-era rollback must not carry a tokenless CTRADER_* block"
        )
