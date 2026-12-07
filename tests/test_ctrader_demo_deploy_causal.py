"""Causal proof: the cTrader demo deploy (oracle-engine-ic1/ic2, IC Markets).

Wiring stage 2 (20/11): the same IC_EXPECT spec drives BOTH the compose-file
contract and the LiveTrader runtime object, so file and process cannot drift
apart. Everything proven from real artifacts — YAML + constructed objects +
the real sizing call — never os.environ echo.

Commit B (7/12): the two engines stopped being clones. IC1 keeps the P22
champion (MR axis) untouched; IC2 now runs P33 — the trend-lock variant from
farm_variants.yml (RR 2.5 / TS48 / trailing TP on, farm hour gates, farm2
process mode TRENDING_HARD_BLOCK=0) — ARMED (DRY_RUN=0) on ctid 49633450
under the dispatch's approved parallel plan, with the kill-switch supervisor
covering it from the same commit (never an armed engine without a backstop).

Dispatch 7/12 (parallel plan, third engine): IC3 runs P21 — the second MR
engine (P20+TS24: RR 1.20 / Boll 0.85 / hour gates open / TS 24, trailing
TP OFF — the common default P21 never overrides) on ctid 49838322, seeded
$2,200 uniform with IC1 so the 3-way comparison shares sizing. Two pins
IC3 carries that IC1 predates: RANGING_HARD_BLOCK=0 (FARM_MODE_ENV — MR
trades ARE ranging trades, ISSUE-099) and MARKET_CLOSED_GATE_IC3=1 (armed
engine, never disarmed by a stray host env). Start gate: the account's real
balance must read 2,200 before the container starts (dispatch item 3).

Danger points this file pins:

1. DRY_RUN HARD-CODED per service (no ${...}): each flip to live is a
   deliberate compose edit after Hermes verifies simulated trades — the
   stale-host-.env bug class must not be able to arm the engine.
2. USD face-value baselines: the cTrader bridge reports USD on these demo
   accounts, so INITIAL_EQUITY_IC1=2200 is in the SAME unit the equity
   stamp compares against (P0 lesson: wrong unit = dead DD layer at boot).
3. Sizing is the dispatch's formula: lot = equity×0.005÷(SL×100) with the
   0.01-granularity floor — both engines seed $2,200 (Commit B: IC2 moved
   off the $500 regime-hit floor), so at SL$6 raw 0.0183 floors to 0.01
   and at SL$4 raw 0.0275 floors to 0.02.
4. Bridge selection is the SINGLE runner point: ACCOUNT_TYPE_ICn=ctrader
   (per-account, env-wins) selects the cTrader path; anything else keeps
   MT5 — accounts A/P1 must be untouched by default.
5. The REAL-account ctid must never appear (out of scope in every
   case — demo only). The literal is assembled at runtime so a plain
   grep of this repo's additions finds zero matches.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

COMPOSE = ROOT / "docker-compose.ctrader-demo.yml"

# ── The cTrader-demo contract (single source of truth) ──────────────────
# usd = face value the bridge reports (USD demo accounts).
# ctid = ctidTraderAccountId on the IC Markets demo server (19/11 session).
# IC1: ARMED 20/11 (P22 champion mirror) — untouched by every commit since.
# IC2: ARMED 7/12 (Commit B, dispatch GATE "go" 5/12) on P33 — seed/sizing
# follows IC1 ($2,200 · risk 0.5%) so sizing clears the min-lot floor;
# Hermes verifies boot + market-hours gate + cycle on the deploy itself.
IC_EXPECT = {
    "IC1": {"usd": 2200, "ctid": "49633503", "strategy_id": "mr-bet-p22-IC1",
            "dry_run": "0", "swing_max_spread": "50",
            "rr_ratio": "1.20", "time_stop_bars": "12", "mr_boll": "0.85",
            "entry_hours": "", "blocked_hours": "",
            "trailing_tp_enabled": "1",
            "trending_hard_block": "1", "ranging_hard_block": None,
            "market_closed_gate": None, "mr_mode": True},
    "IC2": {"usd": 2200, "ctid": "49633450", "strategy_id": "trend-p33-IC2",
            "dry_run": "0", "swing_max_spread": "50",
            "rr_ratio": "2.5", "time_stop_bars": "48", "mr_boll": "0.70",
            "entry_hours": "6,8,18,19,20", "blocked_hours": "3,4,5,9,14",
            "trailing_tp_enabled": "1",
            "trending_hard_block": "0", "ranging_hard_block": "0",
            "market_closed_gate": "1", "mr_mode": False},
    # Dispatch 7/12 — the third engine (approved parallel plan): P21 is the
    # second MR variant (P20+TS24, NO trailing — common 0). Seed $2,200
    # uniform with IC1 (the dispatch's 3-way comparison requirement).
    "IC3": {"usd": 2200, "ctid": "49838322", "strategy_id": "mr-bet-p21-IC3",
            "dry_run": "0", "swing_max_spread": "50",
            "rr_ratio": "1.20", "time_stop_bars": "24", "mr_boll": "0.85",
            "entry_hours": "", "blocked_hours": "",
            "trailing_tp_enabled": "0",
            "trending_hard_block": "1", "ranging_hard_block": "0",
            "market_closed_gate": "1", "mr_mode": True},
}

# Knobs IDENTICAL on every engine (the shared chassis). Per-account values
# (strategy, spread gate, seed) and the per-AXIS/per-VARIANT knobs
# (RR/TS/boll/hour gates/trailing/mode flags) live in IC_EXPECT — the
# engines diverged, so a single shared matrix can no longer describe them.
# None = per-account value (usd below).
IC_KNOBS = {
    "ATR_MULTIPLIER": "2.0",
    "MIN_CONFIDENCE": "0.55",
    "BUY_MIN_CONFIDENCE": "0.55",
    "CIRCUIT_BREAKER_COOLDOWN_MINUTES": "1440",
    "RISK_PER_TRADE": "0.005",
    "PARTIAL_TP_ENABLED": "0",
    "TP1_RATIO": "0.5",
    "RR_SCALE_IN": "2.5",
    "MR_COST_MULT": "3.0",
    "SL_CAP": "12.0",
    "MAX_POSITIONS": "1",
    "MAX_POSITIONS_CAP": "1",
    "MIN_POSITIONS": "1",
    "EQUITY_PER_POSITION": None,   # per-account = usd
    "INITIAL_BALANCE": None,       # per-account = usd
    "INITIAL_EQUITY": None,        # per-account = usd
    "LEVERAGE": "1000",
    "SIGNAL_GROUP": "portfolio",
    "MT5_SYMBOL": "XAUUSD",        # cTrader serves the bare name
    "DRAWDOWN_DAILY_LIMIT": "0.10",
    "DRAWDOWN_WEEKLY_LIMIT": "0.20",
    "DRAWDOWN_ACCOUNT_LIMIT": "0.20",
    "DRAWDOWN_COOLDOWN_HOURS": "4",
}

# Global (non-suffixed) engine env. TRENDING_HARD_BLOCK left OUT: it is
# process-global but per-AXIS now (IC1 MR-only=1, IC2 trend=0) and comes
# from the spec. Same for the mode pins only IC2 carries.
IC_GLOBALS = {
    "TRADING_PHASE": "trade",
    "SCALP_ENABLED": "0",
    "M5_SCALP_ENABLED": "0",
    "SESSION_CONFIDENCE_MULT_DISABLED": "1",
    "REGIME_VOLATILE_SKIP": "1",
    "H4_USE_CLOSED_BAR_ONLY": "1",
    "ML_FILTER_ENABLED": "0",
    "LEARNING_MODE": "0",
    "TRADE_BLOCKER_DAILY_LIMIT": "10",
    "TRADE_BLOCKER_WEEKLY_LIMIT": "30",
    "TRADE_BLOCKER_HARD_MAX_LOTS": "0.05",
    "MT5_AUTO_LOGIN": "0",
    "SEED_DEFAULT_ACCOUNTS": "0",
}

# cTrader wiring keys (per-account, suffixed) — the runner's selection point.
IC_CTRADER_KEYS = {
    "ACCOUNT_TYPE": "ctrader",
    "CTRADER_ACCOUNT_ID": None,     # per-account ctid
    "CTRADER_HOST_TYPE": "demo",
    "CTRADER_SYMBOL": "XAUUSD",
}

# Keys that MUST be hard-coded — ${VAR} here lets a stale host .env win.
# TRENDING_HARD_BLOCK / RANGING_HARD_BLOCK / MARKET_CLOSED_GATE are mode
# pins (per-axis, Commit B) — same hard-code rule as every other knob.
_NO_INTERPOLATION_KEYS = set(IC_KNOBS) | {
    "DRY_RUN", "ACCOUNT_TYPE", "CTRADER_ACCOUNT_ID", "CTRADER_HOST_TYPE",
    "CTRADER_SYMBOL", "ACCOUNTS", "MT5_AUTO_LOGIN", "SEED_DEFAULT_ACCOUNTS",
    "ML_FILTER_ENABLED", "TRADE_BLOCKER_DAILY_LIMIT",
    "TRADE_BLOCKER_WEEKLY_LIMIT", "TRADE_BLOCKER_HARD_MAX_LOTS",
    "TRENDING_HARD_BLOCK", "RANGING_HARD_BLOCK", "MARKET_CLOSED_GATE",
    "ENTRY_HOURS", "BLOCKED_HOURS", "RR_RATIO", "MR_BOLL_THRESHOLD",
    "TIME_STOP_BARS", "STRATEGY_ID",
} | set(IC_GLOBALS)

# Only credentials may interpolate (host .env, never in this repo).
_ALLOWED_INTERPOLATION = {"CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET",
                          "CTRADER_ACCESS_TOKEN", "TG_BOT_TOKEN", "TG_CHAT_ID"}

_SL_DISTANCE = 6.0     # champion ATR 2.0 on realistic XAUUSD M5 ATR + spread
_ENTRY_PRICE = 2700.0

# cTrader wiring keys that carry the _ICn suffix (per-account); the rest of
# IC_CTRADER_KEYS (CTRADER_SYMBOL) is shared/global in the compose.
_SUFFIXED_CTRADER_KEYS = {"ACCOUNT_TYPE", "CTRADER_ACCOUNT_ID",
                          "CTRADER_HOST_TYPE"}
# Per-account ENGINE knobs (Commit B / IC3 dispatch): they carry the _ICn
# suffix in the compose but live in the spec now, not IC_KNOBS — they must
# still be suffixed when building the expected env.
_SUFFIXED_ENGINE_KNOBS = {"STRATEGY_ID", "SWING_MAX_SPREAD", "RR_RATIO",
                          "MR_BOLL_THRESHOLD", "TIME_STOP_BARS",
                          "ENTRY_HOURS", "BLOCKED_HOURS",
                          "MARKET_CLOSED_GATE", "TRAILING_TP_ENABLED"}


def _compose_doc():
    return yaml.safe_load(COMPOSE.read_text())


def _service_env(doc, acct):
    return doc["services"][f"oracle-engine-{acct.lower()}"]["environment"]


def _expected_env(acct, spec):
    usd = str(spec["usd"])
    env = {
        **IC_GLOBALS,
        "TRENDING_HARD_BLOCK": spec["trending_hard_block"],
        "DRY_RUN": spec["dry_run"],
        "ACCOUNTS": acct,
        **{k: (usd if v is None else v) for k, v in IC_KNOBS.items()},
        **{k: (spec["ctid"] if v is None else v)
           for k, v in IC_CTRADER_KEYS.items()},
        # ── per-axis / per-account knobs (Commit B split the axes) ──
        "STRATEGY_ID": spec["strategy_id"],
        "SWING_MAX_SPREAD": spec["swing_max_spread"],
        "RR_RATIO": spec["rr_ratio"],
        "TIME_STOP_BARS": spec["time_stop_bars"],
        "MR_BOLL_THRESHOLD": spec["mr_boll"],
        "ENTRY_HOURS": spec["entry_hours"],
        "BLOCKED_HOURS": spec["blocked_hours"],
        # P21 (IC3) diverged trailing from the chassis: per-VARIANT knob now
        "TRAILING_TP_ENABLED": spec["trailing_tp_enabled"],
    }
    # Mode pins only one axis carries (None = the key is absent).
    if spec["ranging_hard_block"] is not None:
        env["RANGING_HARD_BLOCK"] = spec["ranging_hard_block"]
    if spec["market_closed_gate"] is not None:
        env["MARKET_CLOSED_GATE"] = spec["market_closed_gate"]
    suffixed = {
        f"{k}_{acct}"
        if k in IC_KNOBS or k in _SUFFIXED_CTRADER_KEYS
        or k in _SUFFIXED_ENGINE_KNOBS
        else k: v
        for k, v in env.items()
    }
    return suffixed


# ═══ Part 1 — compose-file contract ═════════════════════════════════════


class TestComposeContract:

    @pytest.fixture(scope="class")
    def doc(self):
        return _compose_doc()

    def test_champion_knob_matrix(self, doc):
        for acct, spec in IC_EXPECT.items():
            env = dict(
                e.split("=", 1) if "=" in e else (e, "")
                for e in _service_env(doc, acct)
            )
            for key, want in _expected_env(acct, spec).items():
                assert env.get(key) == want, (
                    f"{acct}: {key}={env.get(key)!r} expected {want!r}"
                )

    def test_no_interpolation_outside_credentials(self, doc):
        """${...} on ANY non-credential key = stale host .env wins = the
        exact bug class this deploy must not repeat."""
        for acct in IC_EXPECT:
            for e in _service_env(doc, acct):
                if "${" not in e:
                    continue
                key = e.split("=", 1)[0]
                assert key in _ALLOWED_INTERPOLATION, (
                    f"{acct}: non-credential key {key} interpolates: {e!r}"
                )

    def test_dry_run_hard_coded_demo_stage(self, doc):
        for acct, spec in IC_EXPECT.items():
            want = f"DRY_RUN={spec['dry_run']}"
            assert any(e == want for e in _service_env(doc, acct)), (
                f"{acct}: requires {want} hard-coded (never ${{...}})"
            )

    def test_real_account_ctid_absent(self):
        """The REAL cTrader ctid is out of scope in every case — demo only.
        It must not appear anywhere this job adds."""
        text = COMPOSE.read_text()
        real_ctid = "4959" + "6566"  # assembled: repo grep must stay clean
        assert real_ctid not in text, "real-account ctid leaked into demo compose"

    def test_ranging_hard_block_axis_shape(self, doc):
        """IC1 (P22 MR) keeps RANGING_HARD_BLOCK absent — entries live in
        RANGING regimes. IC2 (P33 trend) PINS it =0 like the farm's
        FARM_MODE_ENV: the image can carry a Real-A-era /app/.env with
        RANGING_HARD_BLOCK=1 (load_dotenv fills unset keys at boot) — an
        explicit 0 in the process env beats it (ISSUE-099 class). IC3 (P21
        MR) pins =0 for the SAME reason — P21 enters in ranging, and the
        pin postdates IC1's wiring (IC1 stays untouched; the pin is the
        current source-of-truth shape for every NEW engine)."""
        ic1 = dict(e.split("=", 1) for e in _service_env(doc, "IC1"))
        assert "RANGING_HARD_BLOCK" not in ic1, \
            "IC1 (MR) must stay free to enter ranging regimes"
        ic2 = dict(e.split("=", 1) for e in _service_env(doc, "IC2"))
        assert ic2["RANGING_HARD_BLOCK"] == "0", \
            "IC2 (trend) must pin RANGING_HARD_BLOCK=0 (farm parity)"
        ic3 = dict(e.split("=", 1) for e in _service_env(doc, "IC3"))
        assert ic3["RANGING_HARD_BLOCK"] == "0", \
            "IC3 (MR) must pin RANGING_HARD_BLOCK=0 (ISSUE-099 guard)"

    def test_market_hours_gate_wiring(self, doc):
        """Commit B (7/12): IC2 armed → the market-hours gate (c36cede)
        matters. Gate defaults ON for live engines (dry_run=False), but
        compose policy is HARD-CODE the value so a stray host
        MARKET_CLOSED_GATE=0 can never disarm an armed engine. IC1 rides
        the default (unset) exactly as it has since c36cede — its gate is
        proven by the deploy verification, not by an env line."""
        ic1 = dict(e.split("=", 1) for e in _service_env(doc, "IC1"))
        assert "MARKET_CLOSED_GATE_IC1" not in ic1, \
            "IC1 rides the default-on gate — do not pin it mid-deploy"
        ic2 = dict(e.split("=", 1) for e in _service_env(doc, "IC2"))
        assert ic2["MARKET_CLOSED_GATE_IC2"] == "1", \
            "IC2 must hard-code the gate on (never ${...}, never unset)"
        ic3 = dict(e.split("=", 1) for e in _service_env(doc, "IC3"))
        assert ic3["MARKET_CLOSED_GATE_IC3"] == "1", \
            "IC3 must hard-code the gate on (armed engine, dispatch item)"

    def test_ic2_is_p33_line_by_line(self, doc):
        """IC2 = P33 เป๊ะตาม farm_variants.yml — the file is the source of
        truth (dispatch 7/12): knobs from variants.P33.env, hour gates from
        common, process mode from groups.farm2.mode_env. Deliberate IC-era
        deltas: spread 50 (26/11 IC1 lesson — demo spread ~40 pts), seed
        $2,200 (follow IC1 sizing), MR_BOLL 0.70 written explicitly (the
        farm leaves it unset = the same 0.70 default, hard-coded here per
        compose policy so a stray host env can never win)."""
        variants = yaml.safe_load((ROOT / "farm_variants.yml").read_text())
        p33 = variants["variants"]["P33"]["env"]
        common = variants["common"]
        farm2_mode = next(
            g["mode_env"] for g in variants["groups"] if g["name"] == "farm2")
        ic2 = dict(e.split("=", 1) for e in _service_env(doc, "IC2"))
        assert ic2["RR_RATIO_IC2"] == p33["RR_RATIO"]
        assert ic2["TIME_STOP_BARS_IC2"] == p33["TIME_STOP_BARS"]
        assert ic2["TRAILING_TP_ENABLED_IC2"] == p33["TRAILING_TP_ENABLED"]
        assert ic2["ENTRY_HOURS_IC2"] == common["ENTRY_HOURS"]
        assert ic2["BLOCKED_HOURS_IC2"] == common["BLOCKED_HOURS"]
        assert ic2["ATR_MULTIPLIER_IC2"] == common["ATR_MULTIPLIER"]
        assert ic2["RISK_PER_TRADE_IC2"] == common["RISK_PER_TRADE"]
        assert ic2["CIRCUIT_BREAKER_COOLDOWN_MINUTES_IC2"] == \
            common["CIRCUIT_BREAKER_COOLDOWN_MINUTES"]
        assert ic2["TRENDING_HARD_BLOCK"] == farm2_mode["TRENDING_HARD_BLOCK"]
        # deliberate deltas vs the farm — each one carries its why
        assert ic2["SWING_MAX_SPREAD_IC2"] == "50", \
            "IC demo spread ~40 pts (26/11 IC1 lesson): 30 cuts real signals"
        assert ic2["MR_BOLL_THRESHOLD_IC2"] == "0.70", \
            "farm P33 leaves it unset = the 0.70 live default — explicit here"
        # NOT mirrored from the farm: the farm is brokerless paper at $100
        # seed — IC2 is a $2,200 demo account (dispatch: seed/sizing ตามแบบ IC1)

    def test_ic3_is_p21_line_by_line(self, doc):
        """IC3 = P21 เป๊ะตาม farm_variants.yml — the file is the source of
        truth (dispatch 7/12): knobs from variants.P21.env, what P21 leaves
        unset from common (trailing TP=0, the exact P21/P22 divergence —
        P21 = P20+TS24 with NO trailing), process mode from FARM_MODE_ENV
        (farm1 = MR-only TRENDING_HARD_BLOCK=1 + RANGING_HARD_BLOCK=0 pin).
        Deliberate IC-era deltas: spread 50 (26/11 IC1 lesson — demo spread
        ~40 pts), seed $2,200 (dispatch: uniform with IC1 for the 3-way
        sizing comparison)."""
        variants = yaml.safe_load((ROOT / "farm_variants.yml").read_text())
        p21 = variants["variants"]["P21"]["env"]
        common = variants["common"]
        ic3 = dict(e.split("=", 1) for e in _service_env(doc, "IC3"))
        assert ic3["RR_RATIO_IC3"] == p21["RR_RATIO"]
        assert ic3["MR_BOLL_THRESHOLD_IC3"] == p21["MR_BOLL_THRESHOLD"]
        assert ic3["TIME_STOP_BARS_IC3"] == p21["TIME_STOP_BARS"]
        assert ic3["ENTRY_HOURS_IC3"] == p21["ENTRY_HOURS"]
        assert ic3["BLOCKED_HOURS_IC3"] == p21["BLOCKED_HOURS"]
        # P21 leaves TRAILING_TP_ENABLED unset → the common 0 applies —
        # pinned explicitly here so a stray host env can never win
        assert "TRAILING_TP_ENABLED" not in p21, \
            "P21 is the no-trailing variant — if the farm file grew the " \
            "key, this compose line and this test must move together"
        assert ic3["TRAILING_TP_ENABLED_IC3"] == common["TRAILING_TP_ENABLED"]
        assert ic3["ATR_MULTIPLIER_IC3"] == common["ATR_MULTIPLIER"]
        assert ic3["RISK_PER_TRADE_IC3"] == common["RISK_PER_TRADE"]
        assert ic3["CIRCUIT_BREAKER_COOLDOWN_MINUTES_IC3"] == \
            common["CIRCUIT_BREAKER_COOLDOWN_MINUTES"]
        # farm1 carries no mode_env → the process mode is FARM_MODE_ENV
        # (scripts/paper_farm_apply.py): MR-only + the ranging pin
        assert ic3["TRENDING_HARD_BLOCK"] == "1", \
            "P21 is a farm1 (MR axis) variant — TRENDING_HARD_BLOCK=1"
        assert ic3["RANGING_HARD_BLOCK"] == "0", \
            "FARM_MODE_ENV pins RANGING_HARD_BLOCK=0 (MR trades ARE " \
            "ranging trades, ISSUE-099)"
        # deliberate deltas vs the farm — each one carries its why
        assert ic3["SWING_MAX_SPREAD_IC3"] == "50", \
            "IC demo spread ~40 pts (26/11 IC1 lesson): 30 cuts real signals"
        # NOT mirrored from the farm: the farm is brokerless paper at $100
        # seed — IC3 is a $2,200 demo account (dispatch: uniform with IC1)

    def test_one_account_per_container(self, doc):
        """The bridge factory is a process-wide seam — one engine account
        per process by construction (the runner guard is the backstop)."""
        for acct in IC_EXPECT:
            env = dict(e.split("=", 1) for e in _service_env(doc, acct))
            assert env["ACCOUNTS"] == acct, (
                f"{acct}: ACCOUNTS={env['ACCOUNTS']!r} — one account per container"
            )

    def test_no_mt5_terminal_coupling(self, doc):
        """These engines have no MT5 behind them: auto-login and A/B/C
        seeding must stay off so boot never reaches for a terminal that
        is not there."""
        for acct in IC_EXPECT:
            env = dict(e.split("=", 1) for e in _service_env(doc, acct))
            assert env["MT5_AUTO_LOGIN"] == "0"
            assert env["SEED_DEFAULT_ACCOUNTS"] == "0"

    def test_usd_face_value_baselines(self, doc):
        """The cTrader bridge reports USD equity — baselines must be USD
        face value or the account DD line is dead at boot (P0 lesson)."""
        for acct, spec in IC_EXPECT.items():
            env = dict(e.split("=", 1) for e in _service_env(doc, acct))
            assert env[f"INITIAL_EQUITY_{acct}"] == str(spec["usd"])
            assert env[f"INITIAL_BALANCE_{acct}"] == str(spec["usd"])
            assert env[f"EQUITY_PER_POSITION_{acct}"] == str(spec["usd"])

    def test_builds_from_repo_dockerfile(self, doc):
        """Both engines build the farm image from THIS repo (no stale
        prebuilt image: the wiring ships in the engine container)."""
        for acct in IC_EXPECT:
            svc = doc["services"][f"oracle-engine-{acct.lower()}"]
            assert svc["build"]["dockerfile"] == "Dockerfile"
            assert svc["build"]["context"] == "."


# ═══ Part 2 — object-level: env → LiveTrader attributes ═════════════════


_ENV_TO_CLEAR = list(IC_GLOBALS) + [
    "TRENDING_HARD_BLOCK", "RANGING_HARD_BLOCK", "MARKET_CLOSED_GATE",
    "ACCOUNTS", "MOCK_SPREAD_POINTS", "RR_RATIO", "MR_BOLL_THRESHOLD",
    "TIME_STOP_BARS", "ENTRY_HOURS", "BLOCKED_HOURS", "STRATEGY_ID",
    "SWING_MAX_SPREAD", "TRAILING_TP_ENABLED",
]


def _apply_env(monkeypatch, acct, spec):
    for k in _ENV_TO_CLEAR:
        monkeypatch.delenv(k, raising=False)
    for k in list(IC_KNOBS) + list(IC_CTRADER_KEYS) + \
            ["MARKET_CLOSED_GATE", "MOCK_SPREAD_POINTS",
             "TRAILING_TP_ENABLED"]:
        monkeypatch.delenv(f"{k}_{acct}", raising=False)
        monkeypatch.delenv(k, raising=False)
    for key, want in _expected_env(acct, spec).items():
        monkeypatch.setenv(key, want)


@pytest.fixture()
def ic_db(tmp_path):
    from metty.core.db import init_db, insert_account
    db = tmp_path / "oracle_ic.db"
    init_db(db)
    for acct, spec in IC_EXPECT.items():
        insert_account(
            name=acct, balance=float(spec["usd"]), leverage=1000,
            bridge_host=f"mt5{acct.lower()}", bridge_port=8001,
            signal_group="portfolio", db_path=db,
        )
    return db


class TestChampionKnobsOnLiveObject:
    """Set the compose env → construct the REAL LiveTrader → its own
    attributes must carry the champion values (ISSUE-089: no env echo)."""

    @pytest.mark.parametrize("acct", list(IC_EXPECT))
    def test_knobs_land_on_trader(self, monkeypatch, ic_db, acct):
        import broky.signals.generator as gen_mod
        # TRENDING_HARD_BLOCK is read from the module at init — mirror the
        # per-AXIS process mode the container would boot with.
        monkeypatch.setattr(gen_mod, "TRENDING_HARD_BLOCK",
                            IC_EXPECT[acct]["trending_hard_block"] == "1")
        monkeypatch.setattr(gen_mod, "RANGING_HARD_BLOCK", False)
        monkeypatch.setattr(gen_mod, "SESSION_CONFIDENCE_MULT_DISABLED", True)
        monkeypatch.setattr(gen_mod, "REGIME_VOLATILE_SKIP", True)

        _apply_env(monkeypatch, acct, IC_EXPECT[acct])
        from metty.execution.live_trader import LiveTrader
        t = LiveTrader(account=acct, db_path=ic_db, dry_run=True)

        spec = IC_EXPECT[acct]
        assert t.strategy_id == spec["strategy_id"]
        assert t.risk.atr_multiplier == 2.0
        assert t.risk.risk_reward_ratio == float(spec["rr_ratio"]), (
            f"{acct}: RR {t.risk.risk_reward_ratio} != compose "
            f"{spec['rr_ratio']} — the axis knob must land on the trader"
        )
        assert t.risk.min_confidence == 0.55
        assert t._buy_min_confidence == 0.55
        assert t.risk.time_stop_bars == int(spec["time_stop_bars"]), (
            f"{acct}: TS {t.risk.time_stop_bars} != compose "
            f"{spec['time_stop_bars']}"
        )
        assert t.risk.trailing_tp_enabled is (
            spec["trailing_tp_enabled"] == "1"
        ), (f"{acct}: trailing {t.risk.trailing_tp_enabled} != compose "
            f"{spec['trailing_tp_enabled']} — the variant knob must land")
        assert t.risk.risk_per_trade == 0.005
        assert t.risk.partial_tp_enabled is False
        assert t._mr_boll_threshold == float(spec["mr_boll"]), (
            f"{acct}: MR boll {t._mr_boll_threshold} != compose "
            f"{spec['mr_boll']}"
        )
        assert t._max_spread_points == int(spec["swing_max_spread"]), (
            f"{acct}: swing spread gate {t._max_spread_points} != "
            f"{spec['swing_max_spread']} (compose knob must land on the trader)"
        )
        assert t._mr_mode is spec["mr_mode"], (
            f"{acct}: mr_mode {t._mr_mode} != axis mode "
            f"{spec['mr_mode']} — TRENDING_HARD_BLOCK drift"
        )
        assert t._ml_enabled is False
        assert t.learning_mode is False
        assert t.max_positions == 1
        assert t._max_positions_cap == 1
        assert t._equity_per_position == float(spec["usd"])
        assert t.symbol == "XAUUSD", "cTrader serves the bare symbol name"
        # market-hours gate: IC2 pins it on explicitly (armed engine);
        # IC1 rides the default (dry_run in this test → off)
        assert t._market_gate_enabled is (
            spec["market_closed_gate"] == "1"
        ), f"{acct}: market gate state wrong for this axis"

    @pytest.mark.parametrize("acct", list(IC_EXPECT))
    def test_dd_baseline_usd_on_object(self, monkeypatch, ic_db, acct):
        """INITIAL_EQUITY must reach DrawdownProtector in USD — the same
        unit the bridge equity stamp writes (2200 → blocks at 1760)."""
        _apply_env(monkeypatch, acct, IC_EXPECT[acct])
        from metty.execution.live_trader import LiveTrader
        t = LiveTrader(account=acct, db_path=ic_db, dry_run=True)
        initial = t._drawdown_protector._state.initial_equity
        assert initial == float(IC_EXPECT[acct]["usd"]), (
            f"{acct}: DD baseline {initial} is not the USD balance — "
            "wrong-unit baseline kills the account DD layer at boot"
        )

    @pytest.mark.parametrize("acct", list(IC_EXPECT))
    def test_trade_blocker_gates_from_env(self, monkeypatch, ic_db, acct):
        _apply_env(monkeypatch, acct, IC_EXPECT[acct])
        from metty.execution.live_trader import LiveTrader
        t = LiveTrader(account=acct, db_path=ic_db, dry_run=True)
        assert t._trade_blocker.max_sl_distance_price == 12.0
        assert t._trade_blocker.tp_cost_mult == 3.0
        assert t._trade_blocker.hard_max_lots == 0.05

    def test_circuit_breaker_cooldown(self, monkeypatch, ic_db):
        """CB cooldown 1440 min — the champion's one-shot-per-day circuit."""
        _apply_env(monkeypatch, "IC1", IC_EXPECT["IC1"])
        from metty.execution.live_trader import LiveTrader
        t = LiveTrader(account="IC1", db_path=ic_db, dry_run=True)
        assert t.circuit_breaker._cooldown_minutes == 1440


# ═══ Part 3 — USD sizing math (the dispatch formula) ═══════════════════


def _sizing():
    from broky.risk import sizing
    return sizing


class TestUsdSizingMath:
    """The dispatch formula: lot = equity×risk ÷ (SL×100), floored at
    0.01-granularity (risk_per_trade_size does math.floor(lots*100)/100
    then clamps [0.01, 10]) — proven through BOTH the library call and
    the real LiveTrader._calculate_lots the loop uses."""

    def test_ic1_raw_formula_value(self):
        """IC1 SL$6: raw risk budget 2200×0.005/(6×100) = 0.018333 — the
        dispatch's 0.0183 is THIS value (pre-floor)."""
        raw = IC_EXPECT["IC1"]["usd"] * 0.005 / (_SL_DISTANCE * 100)
        assert abs(raw - 0.018333) < 1e-6

    def test_ic1_sl6_ships_floored_min_lot(self):
        """Floor granularity: raw 0.0183 → 0.01 shipped (the 0.01 floor
        the engine applies — acceptance: 'floored ตาม SL จริงของไม้นั้น')."""
        lots = _sizing().risk_per_trade_size(2200.0, 0.005, _ENTRY_PRICE,
                                             _ENTRY_PRICE - _SL_DISTANCE)
        assert lots == 0.01

    def test_ic1_sl12_min_clamp(self):
        """SL$12: raw 0.00917 → floor 0.00 → min-clamp 0.01."""
        lots = _sizing().risk_per_trade_size(2200.0, 0.005, _ENTRY_PRICE,
                                             _ENTRY_PRICE - 12.0)
        assert lots == 0.01

    def test_ic2_seed_matches_ic1_sizing(self):
        """Commit B (7/12): IC2 seeds $2,200 like IC1 (dispatch: seed/sizing
        ตามแบบ IC1) — the old $500 spec left every trade riding the min-lot
        floor (~1.2%/trade at SL$6, an off-spec risk). Same equity + same
        risk → same lots on both engines. IC3 (dispatch 7/12) joins the
        same $2,200 uniformity: the 3-engine comparison shares sizing."""
        for acct in ("IC2", "IC3"):
            for sl in (6.0, 4.0):
                ic1 = _sizing().risk_per_trade_size(
                    2200.0, 0.005, _ENTRY_PRICE, _ENTRY_PRICE - sl)
                other = _sizing().risk_per_trade_size(
                    float(IC_EXPECT[acct]["usd"]), 0.005, _ENTRY_PRICE,
                    _ENTRY_PRICE - sl)
                assert ic1 == other, (
                    f"SL${sl}: {acct} lots {other} != IC1 {ic1} — "
                    "seed/risk drift"
                )
        # at SL$4 the shared $2,200 seed must clear the 0.01 floor
        assert _sizing().risk_per_trade_size(
            2200.0, 0.005, _ENTRY_PRICE, _ENTRY_PRICE - 4.0) == 0.02

    @pytest.mark.parametrize("sl,want", [(6.0, 0.01), (12.0, 0.01),
                                         (4.0, 0.02), (3.0, 0.03)])
    def test_ic2_formula_with_floor_every_case(self, sl, want):
        """IC2 ($2,200 · 0.5%): lot = 11/(SL×100) with the 0.01-granularity
        floor + min clamp — the exact dispatch formula at the new seed."""
        lots = _sizing().risk_per_trade_size(2200.0, 0.005, _ENTRY_PRICE,
                                             _ENTRY_PRICE - sl)
        assert lots == want, f"SL${sl}: {lots} != {want}"

    def test_engine_calculate_lots_matches_formula(self, monkeypatch, ic_db):
        """The REAL method the loop calls must agree with the formula +
        floor — sizing exercised through LiveTrader._calculate_lots."""
        _apply_env(monkeypatch, "IC1", IC_EXPECT["IC1"])
        from metty.execution.live_trader import LiveTrader
        t = LiveTrader(account="IC1", db_path=ic_db, dry_run=True)
        lots = t._calculate_lots(2200.0, _ENTRY_PRICE,
                                 _ENTRY_PRICE - _SL_DISTANCE, 2.0)
        raw = 2200.0 * 0.005 / (_SL_DISTANCE * 100)
        expected = max(0.01, min(10.0, float(int(raw * 100)) / 100))
        assert lots == expected, (
            f"engine lots {lots} != formula-with-floor {expected}"
        )

    def test_sl_cap_blocks_the_tight_sl_the_formula_allows(self):
        """SL_CAP 12.0 must reach the real TradeBlocker and refuse SL
        distances beyond the cap (the floor's safety partner)."""
        from broky.risk.trade_blocker import TradeBlocker, BlockInput
        tb = TradeBlocker(hard_max_lots=0.05, max_sl_distance_price=12.0,
                          tp_cost_mult=3.0)
        blocked = tb.check(BlockInput(
            open_positions=0, max_positions=1, daily_trades_today=0,
            weekly_trades_this_week=0, lots=0.01, risk_pct=0.005,
            sl_distance_pct=20.0 / _ENTRY_PRICE * 100,
            sl_distance_price=20.0,
            tp_distance_price=20.0 * 1.2,
            spread_price=0.30, equity=2200.0,
            margin_required=0.5, free_margin=2000.0, learning_mode=False,
        ))
        assert blocked.blocked, "SL cap 12.0 must refuse a $20 stop distance"


# ═══ Part 4 — runner bridge selection (the single point) ═══════════════


class TestRunnerSelection:
    """ACCOUNT_TYPE_{acct}=ctrader → the cTrader factory; everything else
    → MT5 untouched. Per-account ctid env-wins. Fail-loud on missing
    config. Demo-only. Zero network (transport is lazy)."""

    @pytest.mark.parametrize("value,expected", [
        ("ctrader", True), ("CTrader", True), (" ctrader ", True),
        ("", False), ("real", False), ("demo", False), ("cent_real", False),
    ])
    def test_is_ctrader_account_truth_table(self, monkeypatch, value, expected):
        monkeypatch.setenv("ACCOUNT_TYPE_IC1", value)
        import scripts.oracle_runner as runner
        assert runner._is_ctrader_account("IC1") is expected

    def test_unset_account_type_is_mt5(self, monkeypatch):
        monkeypatch.delenv("ACCOUNT_TYPE_P1", raising=False)
        import scripts.oracle_runner as runner
        assert runner._is_ctrader_account("P1") is False

    def _ctrader_env(self, monkeypatch, ctid="49633503"):
        monkeypatch.setenv("ACCOUNT_TYPE_IC1", "ctrader")
        monkeypatch.setenv("CTRADER_CLIENT_ID", "test-client-id")
        monkeypatch.setenv("CTRADER_CLIENT_SECRET", "test-client-secret")
        monkeypatch.setenv("CTRADER_ACCESS_TOKEN", "test-access-token")
        monkeypatch.setenv("CTRADER_ACCOUNT_ID_IC1", ctid)
        monkeypatch.setenv("CTRADER_HOST_TYPE_IC1", "demo")
        monkeypatch.setenv("CTRADER_SYMBOL", "XAUUSD")

    def test_factory_builds_adapter_with_per_account_ctid(self, monkeypatch):
        self._ctrader_env(monkeypatch)
        import scripts.oracle_runner as runner
        from ctrader import CTraderEngineAdapter
        factory = runner._build_ctrader_bridge_factory("IC1")
        adapter = factory(SimpleNamespace(name="IC1"))
        assert isinstance(adapter, CTraderEngineAdapter)
        assert adapter.account == "IC1"
        assert adapter.bridge.config.account_id == 49633503, (
            "per-account CTRADER_ACCOUNT_ID_IC1 must reach the bridge config"
        )
        assert adapter.bridge.config.host_type == "demo"

    def test_per_account_ctid_env_wins(self, monkeypatch):
        """CTRADER_ACCOUNT_ID_IC1 beats the shared CTRADER_ACCOUNT_ID —
        one process, one engine account, but the shared value exists for
        single-engine setups."""
        self._ctrader_env(monkeypatch, ctid="49633503")
        monkeypatch.setenv("CTRADER_ACCOUNT_ID", "11111111")
        import scripts.oracle_runner as runner
        factory = runner._build_ctrader_bridge_factory("IC1")
        adapter = factory(SimpleNamespace(name="IC1"))
        assert adapter.bridge.config.account_id == 49633503, (
            "shared ctid won over the per-account value — env-wins broken"
        )

    def test_missing_per_account_ctid_falls_back_to_shared(self, monkeypatch):
        self._ctrader_env(monkeypatch)
        monkeypatch.delenv("CTRADER_ACCOUNT_ID_IC1", raising=False)
        monkeypatch.setenv("CTRADER_ACCOUNT_ID", "49633450")
        import scripts.oracle_runner as runner
        factory = runner._build_ctrader_bridge_factory("IC1")
        adapter = factory(SimpleNamespace(name="IC1"))
        assert adapter.bridge.config.account_id == 49633450

    @pytest.mark.parametrize("missing", [
        "CTRADER_ACCOUNT_ID_IC1", "CTRADER_CLIENT_ID",
        "CTRADER_ACCESS_TOKEN",
    ])
    def test_missing_config_fails_loud_at_boot(self, monkeypatch, missing):
        """The heartbeat lie the dispatch forbids: a silently-degraded
        engine stamping paper equity. Missing config = RuntimeError at
        factory BUILD time, not None equity at cycle time."""
        self._ctrader_env(monkeypatch)
        monkeypatch.delenv(missing, raising=False)
        import scripts.oracle_runner as runner
        with pytest.raises(RuntimeError):
            runner._build_ctrader_bridge_factory("IC1")

    def test_live_host_type_refused(self, monkeypatch):
        """Engine wiring for LIVE cTrader accounts is out of scope until
        the kill switch is rebuilt — the runner refuses, loudly."""
        self._ctrader_env(monkeypatch)
        monkeypatch.setenv("CTRADER_HOST_TYPE_IC1", "live")
        import scripts.oracle_runner as runner
        with pytest.raises(RuntimeError, match="DEMO-ONLY"):
            runner._build_ctrader_bridge_factory("IC1")

    def test_factory_guards_account_mismatch(self, monkeypatch):
        """The factory only serves the account it was built for — a
        mismatched config is a wiring bug, refuse it."""
        self._ctrader_env(monkeypatch)
        import scripts.oracle_runner as runner
        from ctrader import CTraderApiError
        factory = runner._build_ctrader_bridge_factory("IC1")
        with pytest.raises(CTraderApiError):
            factory(SimpleNamespace(name="IC2"))


# ═══ Part 5 — seeder: compose boot can reach a seeded IC row ═══════════


class TestICSeeder:
    """_seed_ctrader_accounts must produce the accounts row the DB gate
    requires — with per-account env, idempotently."""

    def _env(self, monkeypatch, tmp_db):
        from metty.core.db import init_db
        init_db(tmp_db)
        monkeypatch.setenv("INITIAL_BALANCE_IC1", "2200")
        monkeypatch.setenv("LEVERAGE_IC1", "1000")
        monkeypatch.setenv("MT5_BRIDGE_IC1_HOST", "mt5ic1")
        monkeypatch.setenv("MT5_BRIDGE_IC1_PORT", "8001")
        monkeypatch.setenv("SIGNAL_GROUP_IC1", "portfolio")

    def test_seeds_ic_row(self, monkeypatch, tmp_path):
        db = tmp_path / "oracle_ic.db"
        self._env(monkeypatch, db)
        import scripts.oracle_runner as runner
        from metty.core.db import get_connection
        runner._seed_ctrader_accounts(["IC1"], db)
        conn = get_connection(db)
        try:
            row = conn.execute(
                "SELECT name, balance, leverage FROM accounts WHERE name='IC1'"
            ).fetchone()
        finally:
            conn.close()
        assert row is not None, "seeder must produce the IC1 row the DB gate needs"
        assert row[1] == 2200.0

    def test_seeding_twice_is_idempotent(self, monkeypatch, tmp_path):
        """restart: unless-stopped + an existing volume → the seeder runs
        again on every boot; it must not duplicate or crash."""
        db = tmp_path / "oracle_ic.db"
        self._env(monkeypatch, db)
        import scripts.oracle_runner as runner
        runner._seed_ctrader_accounts(["IC1"], db)
        runner._seed_ctrader_accounts(["IC1"], db)
        from metty.core.db import get_connection
        conn = get_connection(db)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM accounts WHERE name='IC1'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert count == 1


class TestICSeederSeedColumns:
    """Sync-loop dispatch (20/11) seed nits, as RULES:

    - baseline_balance = deposit face value — the DD-line anchor. The
      VPS IC1 row was seeded with it EMPTY (dead-layer class the cent
      lesson warns about): an empty baseline kills drawdown math from
      the first cycle.
    - peak_equity = deposit face value — kill-switch dd_from_peak reads
      max(kill-state peak, accounts.peak_equity); a NULL peak means the
      high-water mark starts at zero and the switch is blind. P-account
      enrollment seeds peak = baseline (generate_variants.enroll_accounts)
      — IC rows must follow the SAME rule.
    - broker_server = "IC Markets cTrader" (was the Exness-MT5 default
      on IC rows — cosmetic but wrong).
    - Backfill is idempotent and NEVER clobbers real data on the existing
      VPS row.
    """

    def _row(self, db):
        from metty.core.db import get_connection
        conn = get_connection(db)
        try:
            return conn.execute(
                "SELECT broker_server, baseline_balance, peak_equity "
                "FROM accounts WHERE name='IC1'"
            ).fetchone()
        finally:
            conn.close()

    def _env(self, monkeypatch, tmp_db):
        from metty.core.db import init_db
        init_db(tmp_db)
        monkeypatch.setenv("INITIAL_BALANCE_IC1", "2200")
        monkeypatch.setenv("LEVERAGE_IC1", "1000")
        monkeypatch.setenv("MT5_BRIDGE_IC1_HOST", "mt5ic1")
        monkeypatch.setenv("MT5_BRIDGE_IC1_PORT", "8001")
        monkeypatch.setenv("SIGNAL_GROUP_IC1", "portfolio")

    def test_new_row_gets_full_seed_columns(self, monkeypatch, tmp_path):
        db = tmp_path / "oracle_ic.db"
        self._env(monkeypatch, db)
        import scripts.oracle_runner as runner
        runner._seed_ctrader_accounts(["IC1"], db)
        server, baseline, peak = self._row(db)
        assert server == "IC Markets cTrader"
        assert baseline == 2200.0, "baseline = deposit face value (DD anchor)"
        assert peak == 2200.0, "peak = deposit face value (kill-switch rule)"

    def test_backfills_existing_vps_row_with_empty_seed_columns(self, monkeypatch, tmp_path):
        """The REAL IC1 row on the VPS today: Exness default server, no
        baseline, no peak. A restart with the fixed seeder must repair it
        without dropping/recreating the row."""
        db = tmp_path / "oracle_ic.db"
        self._env(monkeypatch, db)
        from metty.core.db import insert_account
        insert_account(name="IC1", balance=2200.0, leverage=1000,
                       bridge_host="mt5ic1", bridge_port=8001,
                       signal_group="portfolio", db_path=db)  # legacy shape
        import scripts.oracle_runner as runner
        runner._seed_ctrader_accounts(["IC1"], db)
        server, baseline, peak = self._row(db)
        assert server == "IC Markets cTrader"
        assert baseline == 2200.0
        assert peak == 2200.0

    def test_backfill_never_clobbers_real_values(self, monkeypatch, tmp_path):
        """Existing data wins: a row with a real baseline/peak and a
        non-default broker_server must be untouched by the seeder."""
        db = tmp_path / "oracle_ic.db"
        self._env(monkeypatch, db)
        from metty.core.db import get_connection, insert_account
        insert_account(name="IC1", balance=2200.0, leverage=1000,
                       bridge_host="mt5ic1", bridge_port=8001,
                       signal_group="portfolio",
                       broker_server="Custom Broker", db_path=db)
        conn = get_connection(db)
        conn.execute(
            "UPDATE accounts SET baseline_balance = 999.0, peak_equity = 1234.0 "
            "WHERE name = 'IC1'"
        )
        conn.commit()
        conn.close()

        import scripts.oracle_runner as runner
        runner._seed_ctrader_accounts(["IC1"], db)
        server, baseline, peak = self._row(db)
        assert server == "Custom Broker", "real server wins"
        assert baseline == 999.0, "real baseline wins"
        assert peak == 1234.0, "real high-water mark wins"
