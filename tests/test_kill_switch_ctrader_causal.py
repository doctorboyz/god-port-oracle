"""Job 20 (2026-11-28) — the cTrader-era kill switch, proven causally.

Before this job NO supervisor watched the IC engines at all (the VPS
kill-switch covers the MT5 farm only). This file pins the new layer:

1. COMPOSE CONTRACT — docker-compose.ctrader-demo.yml carries a
   `kill-switch-ic` service whose every KILL_* value is HARD-CODED
   (never ${...}), covers BOTH armed engines IC1+IC2 (Commit B 7/12: IC2
   left dry-run behind), and its env parses into the real KillConfig
   (ISSUE-089: no env echo — the object).
2. WEEKLY DD + CONSECUTIVE LOSSES — the two new triggers, at the values
   the engines already use (weekly 20% = DRAWDOWN_WEEKLY_LIMIT, 3 losses
   = the engine circuit breaker). DD exceeded → fires; below → silent;
   unreadable data → skip, never invent.
3. DB-ONLY OBSERVATION — the proven phase-2 design carried into the
   cTrader venue: no probe_tcp, no rpyc, never account_info.
4. FLATTEN VIA cTrader — act time builds its OWN Open API connection;
   the MT5 path is unreachable for a cTrader target. Fail-loud: a failed
   positions read is "NOT confirmed flat", never a clean 0/0.
5. FAIL-CLOSED BOOT — armed + missing ctid / live host / missing
   credentials refuses to start.
6. --once PRE-FLIGHT — armed, clean DB → 0 triggers, dry_run=False in the
   log, and the log never contains account_info.

No real container, no real DB, no network: the bridge is faked, the
engine DBs are temp sqlite files.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scripts.kill_switch as ks  # noqa: E402
from scripts.kill_switch import (  # noqa: E402
    KillConfig,
    KillState,
    KillSwitchSupervisor,
    Observation,
    evaluate_triggers,
)

COMPOSE = ROOT / "docker-compose.ctrader-demo.yml"

KS_NOW = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)   # ISO week 2026-W01

# ─── helpers ──────────────────────────────────────────────────────────────


def make_ic_config(monkeypatch, tmp_path, **env):
    """KillConfig from env shaped like the kill-switch-ic compose service.

    HERMETIC: every KILL_*/MT5_BRIDGE_*/MT5_SYMBOL_*/CTRADER_* leftover is
    deleted first (same discipline as tests/test_kill_switch.py:make_config).
    """
    for key in list(os.environ):
        if key.startswith(("KILL_", "MT5_BRIDGE_", "MT5_SYMBOL_", "CTRADER_")):
            monkeypatch.delenv(key, raising=False)
    defaults = {
        "KILL_SWITCH_DRY_RUN": "1",
        "KILL_STATE_PATH": str(tmp_path / "state.json"),
        "KILL_DEMO_ACCOUNTS": "",
        "KILL_CENT_ACCOUNTS": "",
        "KILL_REAL_ACCOUNTS": "",
        "KILL_CTRADER_ACCOUNTS": "IC1",
        "CTRADER_ACCOUNT_ID_IC1": "49633503",
        "CTRADER_HOST_TYPE_IC1": "demo",
        "CTRADER_CLIENT_ID": "test-client-id",
        "CTRADER_CLIENT_SECRET": "test-client-secret",
        "CTRADER_ACCESS_TOKEN": "test-access-token",
        "KILL_ENGINE_CONTAINER_IC1": "oracle-engine-ic1",
        # the compose service's own values
        "KILL_DAILY_LOSS_PCT": "10.0",
        "KILL_WEEKLY_LOSS_PCT": "20.0",
        "KILL_DD_PCT": "20.0",
        # Job 23: mirrors the compose service — consec 5 during the demo
        # collection window (revert to 3 when n=30 closes).
        "KILL_CONSEC_LOSSES": "5",
        "KILL_ORDER_RATE_PER_HOUR": "20",
        "KILL_PRICE_DEV_PCT": "1.0",
        "KILL_CONNECTIVITY_MINUTES": "10",
    }
    defaults.update(env)
    for key, value in defaults.items():
        monkeypatch.setenv(key, value)
    return KillConfig.from_env()


def seed_ic_db(tmp_path, name="IC1", equity=2200.0, minutes_ago=1.0,
               peak=None, trades=None, now=KS_NOW):
    """A real sqlite file shaped like an IC engine's DB: the accounts row
    the equity snapshot reads, plus (optionally) closed live_trades rows
    for the loss-streak trigger. trades = [(pnl, exit_time), ...]."""
    path = tmp_path / f"oracle_{name.lower()}.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS accounts ("
        "id INTEGER PRIMARY KEY, name TEXT UNIQUE, balance REAL, leverage INTEGER,"
        "bridge_host TEXT, bridge_port INTEGER, signal_group TEXT, is_active BOOLEAN,"
        "created_at TEXT, current_equity REAL, equity_ts TEXT, peak_equity REAL)"
    )
    ts = (now - timedelta(minutes=minutes_ago)).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO accounts "
        "(id, name, balance, leverage, bridge_host, bridge_port, signal_group,"
        " current_equity, equity_ts, peak_equity) "
        "VALUES (1, ?, 0, 1000, 'x', 0, 'g', ?, ?, ?)",
        (name, equity, ts, peak if peak is not None else equity),
    )
    if trades is not None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS live_trades ("
            "id INTEGER PRIMARY KEY, account_id INTEGER, pnl REAL,"
            " is_open INTEGER, exit_time TEXT)"
        )
        for i, (pnl, exit_time) in enumerate(trades):
            conn.execute(
                "INSERT INTO live_trades (id, account_id, pnl, is_open, exit_time)"
                " VALUES (?, 1, ?, 0, ?)",
                (i + 1, pnl, exit_time),
            )
    conn.commit()
    conn.close()
    return str(path)


def ic_observation(config: KillConfig, equity=None, data_ok=None,
                   db_path=None) -> Observation:
    """An Observation for the config's IC1 target (DB-only shape)."""
    target = next(t for t in config.targets if t.name == "IC1")
    return Observation(
        target=target,
        equity=equity,
        equity_ts=KS_NOW.isoformat(),
        db_peak=equity,
        tcp_ok=False,   # cTrader observation never probes — honesty in shape
        data_ok=(equity is not None) if data_ok is None else data_ok,
    )


class FakeDocker:
    def __init__(self):
        self.stops: list[str] = []

    def stop(self, container, t=30):
        self.stops.append(container)
        return {"success": True, "status": 204}


class FakeCTraderBridge:
    """Stands where CTraderFlattener._build_bridge's real bridge would be:
    real async methods (the flattener submits them as coroutines), plus
    the two sync entry points it calls. No network anywhere.

    connect_failures > 0 makes the next N connects fail with
    last_connect_error (expired_error picks the error class) — the
    token-expiry seam the refresh path reads."""

    def __init__(self, config=None, transport=None):
        self.config = config
        self.tickets = [101, 102]
        self.closed: list[int] = []
        self.connect_calls = 0
        self.connect_failures = 0
        self.expired_error = False
        self.last_connect_error = None
        self.read_fails = False

    def ensure_connected_sync(self, timeout=None):
        self.connect_calls += 1
        if self.connect_failures > 0:
            self.connect_failures -= 1
            if self.expired_error:
                from ctrader.bridge import CTraderApiError
                self.last_connect_error = CTraderApiError(
                    "CH_ACCESS_TOKEN_EXPIRED", "token expired")
            else:
                self.last_connect_error = RuntimeError("network down")
            return False
        self.last_connect_error = None
        return True

    def run_coroutine_sync(self, coro, timeout=None):
        return asyncio.run(coro)

    async def get_open_position_ids(self, symbol=None):
        if self.read_fails:
            raise RuntimeError("reconcile down")
        return [t for t in self.tickets if t not in self.closed]

    async def close_position(self, ticket):
        self.closed.append(ticket)
        return True


def install_fake_bridge(monkeypatch, fake: FakeCTraderBridge):
    """Patch the class the flattener imports (ctrader.bridge.CTraderBridge)
    so BOTH the first build and the post-refresh rebuild land on the fake."""
    def factory(config, transport=None):
        fake.config = config
        return fake
    monkeypatch.setattr("ctrader.bridge.CTraderBridge", factory)
    return fake


def poison_mt5_paths(monkeypatch):
    """Any MT5 touch (bridge dial or TCP probe) from a cTrader cycle is a
    venue leak — make both explode so the tests fail loud if it happens."""
    def boom(*args, **kwargs):
        raise AssertionError("MT5 bridge touched from a cTrader path")
    monkeypatch.setattr(ks.rpyc, "connect", boom)
    monkeypatch.setattr(ks, "probe_tcp", boom)


def install_tg(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(ks, "_send_tg", lambda text: sent.append(text))
    return sent


# ═══ Part 1 — compose contract ═══════════════════════════════════════════


def _compose_doc():
    return yaml.safe_load(COMPOSE.read_text())


def _ks_env(doc):
    entries = doc["services"]["kill-switch-ic"]["environment"]
    return dict(e.split("=", 1) if "=" in e else (e, "")
                for e in entries)


@pytest.fixture(scope="module")
def doc():
    return _compose_doc()


class TestKillSwitchIcComposeContract:

    def test_service_exists_and_runs_the_supervisor(self, doc):
        svc = doc["services"]["kill-switch-ic"]
        assert svc["build"]["dockerfile"] == "Dockerfile"
        assert svc["build"]["context"] == "."
        assert svc["command"] == ["python3", "scripts/kill_switch.py"]
        assert svc["container_name"] == "kill-switch-ic"
        assert svc["restart"] == "unless-stopped"

    def test_armed_hard_coded(self, doc):
        """IC1's engine is ARMED — a dry-run-only supervisor would be
        decoration. The value is hard-coded: a stale host .env must never
        be able to disarm or arm the money-protection layer."""
        env = _ks_env(doc)
        assert env["KILL_SWITCH_DRY_RUN"] == "0"

    def test_mt5_groups_are_empty(self, doc):
        """Defaults would supervise phantom MT5 accounts (B,C,D,P1-P3,A)
        with no DB wiring — their connectivity triggers would fire after
        10 minutes and spam TG. This supervisor watches the cTrader venue
        ONLY, by explicit empty groups."""
        env = _ks_env(doc)
        assert env["KILL_DEMO_ACCOUNTS"] == ""
        assert env["KILL_CENT_ACCOUNTS"] == ""
        assert env["KILL_REAL_ACCOUNTS"] == ""

    def test_covers_every_armed_engine(self, doc):
        """Commit B (7/12, dispatch GATE): IC2 armed (DRY_RUN=0, P33 trend
        on ctid 49633450) — the supervisor now watches BOTH engines. The
        pre-Commit-B lock here was 'nothing arms IC2': that contract was
        superseded by the approved deploy plan, engine flip AND supervisor
        coverage in the same commit (never an armed engine without the
        backstop above it). Dispatch 7/12: IC3 (P21 MR on ctid 49838322)
        joins the same rule — coverage list and engine flip move together."""
        env = _ks_env(doc)
        assert env["KILL_CTRADER_ACCOUNTS"] == "IC1,IC2,IC3"
        # the armed ENGINES are armed too — hard-coded, never ${...}
        for acct in ("ic2", "ic3"):
            engine_env = dict(
                e.split("=", 1) for e in
                doc["services"][f"oracle-engine-{acct}"]["environment"]
            )
            assert engine_env["DRY_RUN"] == "0", (
                f"{acct}: armed engine under the supervisor must stay "
                "hard-coded DRY_RUN=0"
            )

    def test_thresholds_are_the_engines_own_lines(self, doc):
        """ค่าที่ใช้อยู่: daily 10 = DRAWDOWN_DAILY_LIMIT 0.10 · weekly 20
        = DRAWDOWN_WEEKLY_LIMIT 0.20 · dd 20 = DRAWDOWN_ACCOUNT_LIMIT 0.20
        · consec 5 = Job 23 (คุณหมออนุมัติ 6/12 01:40) — คลายจากเส้น
        engine 3→5 เฉพาะช่วงเก็บ demo (n=30): ที่ 3 โอกาสโดน halt ซ้ำ
        66–85% (p_loss 0.45–0.545) · คืนเป็น 3 เมื่อปิดหน้าต่างเก็บ.
        Commit B (7/12): ค่า 5 เป็นสิทธิ์ของ IC1 (ช่วงเก็บ demo) —
        KILL_CONSEC_LOSSES_IC2=3 คือเส้นมาตรฐานของ IC2 (per-account
        override ดู TestPerAccountConsecOverride) · ขยายเพดาน IC2 เกิน
        มาตรฐานต้องขอคุณหมอก่อนเสมอ."""
        env = _ks_env(doc)
        assert env["KILL_DAILY_LOSS_PCT"] == "10.0"
        assert env["KILL_WEEKLY_LOSS_PCT"] == "20.0"
        assert env["KILL_DD_PCT"] == "20.0"
        assert env["KILL_CONSEC_LOSSES"] == "5"
        assert env["KILL_CONSEC_LOSSES_IC2"] == "3"
        # IC3 (dispatch 7/12): the STANDARD 3 line, same as IC2 — widening
        # beyond it requires the human's written approval
        assert env["KILL_CONSEC_LOSSES_IC3"] == "3"

    def test_no_interpolation_outside_credentials(self, doc):
        for e in doc["services"]["kill-switch-ic"]["environment"]:
            if "${" not in e:
                continue
            key = e.split("=", 1)[0]
            assert key in {
                "CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET",
                "CTRADER_ACCESS_TOKEN", "CTRADER_REFRESH_TOKEN",
                "TG_BOT_TOKEN", "TG_CHAT_ID",
            }, f"non-credential key {key} interpolates: {e!r}"

    def test_per_account_wiring(self, doc):
        env = _ks_env(doc)
        assert env["KILL_DB_PATH_IC1"] == "/ksdata/ic1/oracle_ic1.db"
        assert env["KILL_ENGINE_CONTAINER_IC1"] == "oracle-engine-ic1"
        assert env["CTRADER_ACCOUNT_ID_IC1"] == "49633503"
        assert env["CTRADER_HOST_TYPE_IC1"] == "demo"
        # Commit B (7/12): IC2 — DB-only observation + engine stop + the
        # cTrader flatten path, same wiring shape as IC1 (49633450 =
        # account discovery; NEVER the feed account 49609239)
        assert env["KILL_DB_PATH_IC2"] == "/ksdata/ic2/oracle_ic2.db"
        assert env["KILL_ENGINE_CONTAINER_IC2"] == "oracle-engine-ic2"
        assert env["CTRADER_ACCOUNT_ID_IC2"] == "49633450"
        assert env["CTRADER_HOST_TYPE_IC2"] == "demo"
        # IC3 (dispatch 7/12): same wiring shape — DB-only observation, the
        # engine's own container, account discovery's ctid, demo host
        assert env["KILL_DB_PATH_IC3"] == "/ksdata/ic3/oracle_ic3.db"
        assert env["KILL_ENGINE_CONTAINER_IC3"] == "oracle-engine-ic3"
        assert env["CTRADER_ACCOUNT_ID_IC3"] == "49838322"
        assert env["CTRADER_HOST_TYPE_IC3"] == "demo"

    def test_real_account_ctid_absent(self):
        """The REAL cTrader ctid is out of scope in every case — assembled
        so a plain grep of this repo finds zero matches."""
        text = COMPOSE.read_text()
        assert "4959" + "6566" not in text, \
            "real-account ctid leaked into the cTrader kill-switch compose"

    def test_mounts_state_volume_engine_db_and_docker_socket(self, doc):
        vols = doc["services"]["kill-switch-ic"]["volumes"]
        assert "kill-switch-ic-state:/ks/state" in vols
        # engine DB mount is WRITABLE (WAL -shm sidecars — VPS lesson
        # 2026-11-16: a read-only mount made every read CANTOPEN)
        assert "/opt/god-port/data/ic1:/ksdata/ic1" in vols
        assert "/opt/god-port/data/ic2:/ksdata/ic2" in vols, \
            "IC2 is supervised — its engine DB must be mounted the same way"
        assert "/opt/god-port/data/ic3:/ksdata/ic3" in vols, \
            "IC3 is supervised — its engine DB must be mounted the same way"
        assert not any(":ro" in v for v in vols), \
            "read-only engine DB mount breaks WAL reads (2026-11-16 lesson)"
        assert "/var/run/docker.sock:/var/run/docker.sock" in vols
        assert "kill-switch-ic-state" in doc["volumes"]

    def test_service_set_is_additive_only(self, doc):
        assert set(doc["services"]) == {
            "oracle-engine-ic1", "oracle-engine-ic2", "oracle-engine-ic3",
            "kill-switch-ic",
        }, ("the service set is the 3-engine parallel plan + the "
            "supervisor — anything else is out of scope")

    def test_compose_env_parses_into_the_real_config(self, monkeypatch):
        """ISSUE-089: env set ≠ env used — build the config from the
        compose service's own env (credentials resolved empty, the shape
        a fresh host sees) and assert the OBJECT."""
        doc = _compose_doc()
        env = _ks_env(doc)
        for key in list(os.environ):
            if key.startswith(("KILL_", "MT5_BRIDGE_", "MT5_SYMBOL_",
                               "CTRADER_")):
                monkeypatch.delenv(key, raising=False)
        for key, raw in env.items():
            monkeypatch.setenv(key, "" if "${" in raw else raw)
        config = KillConfig.from_env()
        assert config.dry_run is False, "compose says ARMED — config must be"
        assert [t.name for t in config.targets] == ["IC1", "IC2", "IC3"]
        ic1, ic2, ic3 = config.targets
        assert ic1.is_ctrader and ic2.is_ctrader and ic3.is_ctrader
        assert ic1.ctrader_ctid == 49633503
        assert ic2.ctrader_ctid == 49633450, \
            "IC2 trades account discovery's 49633450 — never the feed account"
        assert ic3.ctrader_ctid == 49838322, \
            "IC3 trades the dispatch's 49838322 (login 10145897)"
        assert ic1.ctrader_host_type == "demo"
        assert ic2.ctrader_host_type == "demo"
        assert ic3.ctrader_host_type == "demo"
        assert ic1.group == ks.GROUP_DEMO and ic2.group == ks.GROUP_DEMO
        assert ic3.group == ks.GROUP_DEMO
        assert config.daily_loss_pct == 10.0
        assert config.weekly_loss_pct == 20.0
        assert config.dd_pct == 20.0
        # the global 5 is IC1's Job-23 demo-window relaxation; IC2 and IC3
        # carry their own STANDARD line (3) via the per-account override
        assert config.consec_losses == 5
        assert ic1.consec_losses is None, \
            "IC1 has no override — the global 5 (its own relaxation) applies"
        assert ic2.consec_losses == 3, \
            "IC2 arms at the standard consec line, not IC1's relaxed 5"
        assert ic3.consec_losses == 3, \
            "IC3 arms at the standard consec line (dispatch: เกณฑ์มาตรฐาน)"
        assert ic1.db_path == "/ksdata/ic1/oracle_ic1.db"
        assert ic2.db_path == "/ksdata/ic2/oracle_ic2.db"
        assert ic3.db_path == "/ksdata/ic3/oracle_ic3.db"
        assert ic1.engine_container == "oracle-engine-ic1"
        assert ic2.engine_container == "oracle-engine-ic2"


# ═══ Part 2 — venue config parsing (fail-closed boot) ════════════════════


class TestCtraderVenueParsing:

    def test_ic_target_shape(self, monkeypatch, tmp_path):
        config = make_ic_config(monkeypatch, tmp_path)
        target = config.targets[0]
        assert target.name == "IC1"
        assert target.is_ctrader
        assert target.venue == ks.VENUE_CTRADER
        assert target.group == ks.GROUP_DEMO       # demo policy: flatten+stop
        assert target.bridge_host == "" and target.bridge_port == 0
        assert target.stoppable                     # demo + container wired
        assert target.engine_container == "oracle-engine-ic1"

    def test_new_triggers_default_off(self, monkeypatch, tmp_path):
        """The MT5-era compose is untouched by this job: weekly/consec stay
        disabled unless the env explicitly turns them on."""
        make_ic_config(monkeypatch, tmp_path, KILL_CTRADER_ACCOUNTS="")
        for key in ("KILL_WEEKLY_LOSS_PCT", "KILL_CONSEC_LOSSES"):
            monkeypatch.delenv(key, raising=False)
        config = KillConfig.from_env()
        assert config.weekly_loss_pct == 0.0
        assert config.consec_losses == 0

    def test_missing_ctid_refuses_boot(self, monkeypatch, tmp_path):
        for key in list(os.environ):
            if key.startswith(("KILL_", "CTRADER_")):
                monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("KILL_CTRADER_ACCOUNTS", "IC1")
        monkeypatch.setenv("KILL_STATE_PATH", str(tmp_path / "s.json"))
        with pytest.raises(ValueError, match="ctid"):
            KillConfig.from_env()

    def test_non_numeric_ctid_refuses_boot(self, monkeypatch, tmp_path):
        with pytest.raises(ValueError, match="not a ctid"):
            make_ic_config(monkeypatch, tmp_path,
                           CTRADER_ACCOUNT_ID_IC1="forty-nine")

    def test_live_host_type_refuses_boot(self, monkeypatch, tmp_path):
        with pytest.raises(ValueError, match="DEMO-ONLY"):
            make_ic_config(monkeypatch, tmp_path,
                           CTRADER_HOST_TYPE_IC1="live")

    def test_duplicate_across_groups_refuses_boot(self, monkeypatch, tmp_path):
        with pytest.raises(ValueError, match="more than one kill group"):
            make_ic_config(monkeypatch, tmp_path,
                           KILL_DEMO_ACCOUNTS="IC1")

    def test_malformed_threshold_fails_boot(self, monkeypatch, tmp_path):
        with pytest.raises(ValueError, match="KILL_WEEKLY_LOSS_PCT"):
            make_ic_config(monkeypatch, tmp_path,
                           KILL_WEEKLY_LOSS_PCT="twenty")


# ═══ Part 3 — weekly DD trigger (causal) ═════════════════════════════════


def _iso_week(now: datetime) -> str:
    iso = now.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


class TestWeeklyLossTrigger:
    """Weekly loss vs the first usable equity of the ISO week. Isolation:
    daily/dd/order thresholds pushed to 99 so ONLY weekly can fire."""

    def _config(self, monkeypatch, tmp_path, weekly="20.0"):
        return make_ic_config(monkeypatch, tmp_path,
                              KILL_DAILY_LOSS_PCT="99",
                              KILL_DD_PCT="99",
                              KILL_ORDER_RATE_PER_HOUR="9999",
                              KILL_WEEKLY_LOSS_PCT=weekly)

    def test_fires_when_weekly_dd_exceeded(self, monkeypatch, tmp_path):
        config = self._config(monkeypatch, tmp_path)
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["week"] = {"week": _iso_week(KS_NOW), "start_equity": 2200.0}
        state.save()
        obs = ic_observation(config, equity=1700.0)   # -22.7% from week start
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert [t.type for _, t in fired] == ["weekly_loss"], \
            "22.7% weekly loss vs a 20% line must fire weekly_loss"
        assert "22.73" in fired[0][1].reason

    def test_silent_below_threshold(self, monkeypatch, tmp_path):
        config = self._config(monkeypatch, tmp_path)
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["week"] = {"week": _iso_week(KS_NOW), "start_equity": 2200.0}
        state.save()
        obs = ic_observation(config, equity=2150.0)   # -2.3%
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "2.3% weekly loss must stay silent at a 20% line"

    def test_disabled_never_fires(self, monkeypatch, tmp_path):
        config = self._config(monkeypatch, tmp_path, weekly="0")
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["week"] = {"week": _iso_week(KS_NOW), "start_equity": 2200.0}
        state.save()
        obs = ic_observation(config, equity=100.0)     # -95%
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "weekly_loss=0 must keep the trigger OFF"

    def test_stale_data_never_fires(self, monkeypatch, tmp_path):
        config = self._config(monkeypatch, tmp_path)
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["week"] = {"week": _iso_week(KS_NOW), "start_equity": 2200.0}
        state.save()
        obs = ic_observation(config, equity=1700.0, data_ok=False)
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "a stale equity stamp is not usable data"

    def test_new_iso_week_rebaselines(self, monkeypatch, tmp_path):
        """Rollover is the causal seam: last week's -95% baseline must not
        fire this week — the first usable equity of the NEW week wins."""
        config = self._config(monkeypatch, tmp_path)
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["week"] = {"week": "2025-W52", "start_equity": 2200.0}
        state.save()
        obs = ic_observation(config, equity=2100.0)
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == []
        assert state.account("IC1")["week"] == {
            "week": _iso_week(KS_NOW), "start_equity": 2100.0,
        }, "the new ISO week must re-baseline from the first usable equity"

    def test_fires_once_then_dedup(self, monkeypatch, tmp_path):
        config = self._config(monkeypatch, tmp_path)
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["week"] = {"week": _iso_week(KS_NOW), "start_equity": 2200.0}
        state.save()
        obs = ic_observation(config, equity=1700.0)
        first = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        for _, trigger in first:
            state.record_trigger("IC1", trigger.type, trigger.reason,
                                 trigger.details)
        state.save()
        second = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert [t.type for _, t in first] == ["weekly_loss"]
        assert second == [], "a fired trigger is the dedup — never re-fires"


# ═══ Part 4 — consecutive losses trigger (causal) ════════════════════════


class TestConsecLossesTrigger:

    def _config(self, monkeypatch, tmp_path, db, consec="3"):
        return make_ic_config(monkeypatch, tmp_path,
                             KILL_DAILY_LOSS_PCT="99",
                             KILL_DD_PCT="99",
                             KILL_ORDER_RATE_PER_HOUR="9999",
                             KILL_WEEKLY_LOSS_PCT="0",
                             KILL_CONSEC_LOSSES=consec,
                             KILL_DB_PATH_IC1=db)

    def _trades(self, pnls):
        base = KS_NOW - timedelta(hours=1)
        return [(p, (base + timedelta(minutes=i)).isoformat())
                for i, p in enumerate(pnls)]

    def test_fires_on_three_loss_streak(self, monkeypatch, tmp_path):
        db = seed_ic_db(tmp_path, trades=self._trades([-3.0, -4.0, -5.0]))
        config = self._config(monkeypatch, tmp_path, db)
        state = KillState(config.state_path).load()
        obs = ic_observation(config, equity=2200.0)
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert [t.type for _, t in fired] == ["consec_losses"]
        assert fired[0][1].details["streak"] == 3

    def test_silent_on_two_loss_streak(self, monkeypatch, tmp_path):
        db = seed_ic_db(tmp_path, trades=self._trades([-3.0, -4.0]))
        config = self._config(monkeypatch, tmp_path, db)
        state = KillState(config.state_path).load()
        obs = ic_observation(config, equity=2200.0)
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "streak 2 < 3 must stay silent"

    def test_streak_broken_by_win_is_silent(self, monkeypatch, tmp_path):
        db = seed_ic_db(tmp_path, trades=self._trades([-3.0, 2.0, -5.0, -4.0]))
        config = self._config(monkeypatch, tmp_path, db)
        state = KillState(config.state_path).load()
        obs = ic_observation(config, equity=2200.0)
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "the newest WIN breaks the streak — no trigger"

    def test_missing_db_skips_never_invents(self, monkeypatch, tmp_path):
        config = self._config(monkeypatch, tmp_path,
                              str(tmp_path / "nonexistent.db"))
        state = KillState(config.state_path).load()
        obs = ic_observation(config, equity=2200.0)
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "unreadable DB must SKIP the trigger, not guess"

    def test_db_without_live_trades_table_skips(self, monkeypatch, tmp_path):
        db = seed_ic_db(tmp_path, trades=None)   # accounts row only
        config = self._config(monkeypatch, tmp_path, db)
        state = KillState(config.state_path).load()
        obs = ic_observation(config, equity=2200.0)
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "no live_trades table (fresh DB) → skip"

    def test_disabled_never_fires(self, monkeypatch, tmp_path):
        db = seed_ic_db(tmp_path,
                        trades=self._trades([-3.0, -4.0, -5.0, -6.0]))
        config = self._config(monkeypatch, tmp_path, db, consec="0")
        state = KillState(config.state_path).load()
        obs = ic_observation(config, equity=2200.0)
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "consec=0 must keep the trigger OFF"


# ═══ Part 4b — per-account consec override (Commit B, causal) ═════════════


class TestPerAccountConsecOverride:
    """Commit B (7/12): ONE supervisor, TWO lines. The global
    KILL_CONSEC_LOSSES=5 is IC1's Job-23 demo-window relaxation (REVERT
    GATE noted in the compose); IC2 arms at the STANDARD 3. The per-account
    KILL_CONSEC_LOSSES_{name} override is the mechanism — an armed engine
    must sit under its own backstop line, and neither account may inherit
    the other's special permission silently.

    Causal seam: the SAME engine DB streak (3 losses) fires IC2 (line 3)
    and stays silent for IC1 (line 5) in the SAME evaluate_triggers call.
    """

    def _config(self, monkeypatch, tmp_path, db, **env):
        return make_ic_config(monkeypatch, tmp_path,
                             KILL_DAILY_LOSS_PCT="99",
                             KILL_DD_PCT="99",
                             KILL_ORDER_RATE_PER_HOUR="9999",
                             KILL_WEEKLY_LOSS_PCT="0",
                             # the Job-23 global (IC1's relaxation)
                             KILL_CONSEC_LOSSES="5",
                             KILL_DB_PATH_IC1=db, **env)

    def _trades(self, pnls):
        base = KS_NOW - timedelta(hours=1)
        return [(p, (base + timedelta(minutes=i)).isoformat())
                for i, p in enumerate(pnls)]

    def _obs_for(self, config, name, equity=2200.0):
        target = next(t for t in config.targets if t.name == name)
        return Observation(
            target=target,
            equity=equity,
            equity_ts=KS_NOW.isoformat(),
            db_peak=equity,
            tcp_ok=False,
            data_ok=True,
        )

    def test_override_3_fires_where_global_5_stays_silent(
            self, monkeypatch, tmp_path):
        """THE RED-proof case: with KILL_CONSEC_LOSSES_IC1=3 set, a 3-loss
        streak must fire. Before Commit B this env had no reader — the
        trigger silently used the global 5 and stayed quiet."""
        db = seed_ic_db(tmp_path, trades=self._trades([-3.0, -4.0, -5.0]))
        config = self._config(monkeypatch, tmp_path, db,
                             KILL_CONSEC_LOSSES_IC1="3")
        state = KillState(config.state_path).load()
        obs = self._obs_for(config, "IC1")
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert [t.type for _, t in fired] == ["consec_losses"], \
            "per-account 3 must beat the global 5 at a 3-loss streak"
        assert fired[0][1].details["streak"] == 3
        assert ">= 3" in fired[0][1].reason, \
            "the reason must cite the account's OWN line, not the global"

    def test_no_override_falls_back_to_global(self, monkeypatch, tmp_path):
        db = seed_ic_db(tmp_path, trades=self._trades([-3.0, -4.0, -5.0]))
        config = self._config(monkeypatch, tmp_path, db)
        state = KillState(config.state_path).load()
        obs = self._obs_for(config, "IC1")
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], "no override → streak 3 < global 5 → silent"

    def test_override_0_disables_for_that_account(self, monkeypatch,
                                                  tmp_path):
        db = seed_ic_db(tmp_path,
                        trades=self._trades([-3.0] * 9))
        config = self._config(monkeypatch, tmp_path, db,
                             KILL_CONSEC_LOSSES_IC1="0")
        state = KillState(config.state_path).load()
        obs = self._obs_for(config, "IC1")
        fired = evaluate_triggers(config, state, {"IC1": obs}, KS_NOW)
        assert fired == [], \
            "explicit per-account 0 = OFF for that account even under global 5"

    def test_malformed_override_refuses_boot(self, monkeypatch, tmp_path):
        with pytest.raises(ValueError, match="KILL_CONSEC_LOSSES_IC1"):
            self._config(monkeypatch, tmp_path, str(tmp_path / "x.db"),
                         KILL_CONSEC_LOSSES_IC1="three")

    def test_two_accounts_two_lines_in_one_cycle(self, monkeypatch,
                                                  tmp_path):
        """The compose's real shape: global 5, IC1 inherits it, IC2
        overrides to 3 — one cycle, each account judged on its own line."""
        db1 = seed_ic_db(tmp_path, name="IC1",
                         trades=self._trades([-3.0, -4.0, -5.0]))
        db2 = seed_ic_db(tmp_path, name="IC2",
                         trades=self._trades([-3.0, -4.0, -5.0]))
        config = make_ic_config(
            monkeypatch, tmp_path,
            KILL_DAILY_LOSS_PCT="99", KILL_DD_PCT="99",
            KILL_ORDER_RATE_PER_HOUR="9999", KILL_WEEKLY_LOSS_PCT="0",
            KILL_CONSEC_LOSSES="5",
            KILL_CTRADER_ACCOUNTS="IC1,IC2",
            CTRADER_ACCOUNT_ID_IC2="49633450",
            CTRADER_HOST_TYPE_IC2="demo",
            KILL_DB_PATH_IC1=db1,
            KILL_DB_PATH_IC2=db2,
            KILL_CONSEC_LOSSES_IC2="3",
        )
        assert config.targets[1].consec_losses == 3
        assert config.targets[0].consec_losses is None
        state = KillState(config.state_path).load()
        obs = {"IC1": self._obs_for(config, "IC1"),
               "IC2": self._obs_for(config, "IC2")}
        fired = evaluate_triggers(config, state, obs, KS_NOW)
        assert [o.target.name for o, _ in fired] == ["IC2"], \
            "the SAME 3-loss streak: IC2 (line 3) fires, IC1 (line 5) silent"


# ═══ Part 5 — DB-only observation (the proven design, venue-carried) ═════


class TestDbOnlyObservation:

    def test_observe_reads_db_and_touches_no_bridge(self, monkeypatch,
                                                    tmp_path):
        db = seed_ic_db(tmp_path, equity=2200.0)
        config = make_ic_config(monkeypatch, tmp_path, KILL_DB_PATH_IC1=db)
        poison_mt5_paths(monkeypatch)   # probe_tcp / rpyc.connect explode
        target = config.targets[0]
        obs = ks._observe(target, KS_NOW, config.connectivity_minutes)
        assert obs.equity == 2200.0
        assert obs.data_ok is True
        assert obs.tcp_ok is False       # never probed — honest shape
        assert obs.mid is None           # no tick cross-check on this venue

    def test_stale_stamp_marks_data_unusable(self, monkeypatch, tmp_path):
        db = seed_ic_db(tmp_path, equity=2200.0, minutes_ago=60.0)
        config = make_ic_config(monkeypatch, tmp_path, KILL_DB_PATH_IC1=db)
        poison_mt5_paths(monkeypatch)
        obs = ks._observe(config.targets[0], KS_NOW,
                          config.connectivity_minutes)
        assert obs.data_ok is False, "a 60-min-old stamp is a dead engine"
        assert obs.equity == 2200.0     # kept for alert context


# ═══ Part 6 — act path: flatten via cTrader, engine stop ═════════════════


class TestArmedActPath:

    def _armed(self, monkeypatch, tmp_path, equity=800.0, db=None, **env):
        db = db or seed_ic_db(tmp_path, equity=equity)
        env.setdefault("KILL_SWITCH_DRY_RUN", "0")
        config = make_ic_config(monkeypatch, tmp_path,
                               KILL_DB_PATH_IC1=db, **env)
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["day"] = {"date": KS_NOW.strftime("%Y-%m-%d"),
                       "start_equity": 1000.0}   # daily -20% ≥ 10 → fires
        acct["week"] = {"week": _iso_week(KS_NOW), "start_equity": 1000.0}
        acct["peak_equity"] = 1000.0
        state.save()
        return config, state

    def test_armed_cycle_flattens_via_ctrader_and_stops_engine(
            self, monkeypatch, tmp_path):
        config, state = self._armed(monkeypatch, tmp_path)
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)   # any MT5 touch = venue leak
        sent = install_tg(monkeypatch)
        docker = FakeDocker()

        sup = KillSwitchSupervisor(config, state, docker=docker)
        alerts = sup.cycle(now=KS_NOW)

        assert len(alerts) == 1
        assert "daily_loss" in alerts[0]["triggers"]
        assert fake.closed == [101, 102], \
            "both open positions must close over the cTrader bridge"
        assert docker.stops == ["oracle-engine-ic1"], \
            "the ARMED engine container must stop (demo policy)"
        assert not any("[DRY-RUN]" in m for m in sent)
        # the flatten connection carries the boot-validated wiring
        assert fake.config.account_id == 49633503
        assert fake.config.host_type == "demo"

    def test_flatten_uses_one_cached_connection_not_one_per_cycle(
            self, monkeypatch, tmp_path):
        """Block-enforcement re-checks every cycle; the connection must be
        built ONCE (sync-loop hot-path rule), not per cycle."""
        config, state = self._armed(monkeypatch, tmp_path)
        fake = FakeCTraderBridge()
        builds: list[str] = []
        monkeypatch.setattr(
            ks.CTraderFlattener, "_build_bridge",
            lambda self: (builds.append("IC1"), fake)[1])
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        sup.cycle(now=KS_NOW)
        sup.cycle(now=KS_NOW + timedelta(seconds=30))
        sup.cycle(now=KS_NOW + timedelta(seconds=60))
        assert builds == ["IC1"], \
            "one bridge build for the supervisor's lifetime, not per cycle"

    def test_connect_failure_reports_not_confirmed_flat(
            self, monkeypatch, tmp_path, caplog):
        config, state = self._armed(monkeypatch, tmp_path)
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        fake.connect_failures = 99   # every connect fails, no retry path
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        docker = FakeDocker()
        sup = KillSwitchSupervisor(config, state, docker=docker)
        with caplog.at_level(logging.ERROR, logger="kill_switch"):
            alerts = sup.cycle(now=KS_NOW)
        assert alerts[0]["actions"][0].startswith("flatten: READ-FAILED"), \
            "a failed connect must NEVER read as a clean flatten"
        assert "NOT confirmed flat" in alerts[0]["actions"][0]
        assert fake.closed == []       # nothing was closable — say so
        assert docker.stops == ["oracle-engine-ic1"], \
            "engine stop still happens: the container is the certain action"

    def test_positions_read_failure_reports_not_confirmed_flat(
            self, monkeypatch, tmp_path):
        config, state = self._armed(monkeypatch, tmp_path)
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        fake.read_fails = True          # reconcile down after connect OK
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        alerts = sup.cycle(now=KS_NOW)
        assert "NOT confirmed flat" in alerts[0]["actions"][0]

    def test_flat_account_reports_zero_zero(self, monkeypatch, tmp_path):
        config, state = self._armed(monkeypatch, tmp_path)
        install_fake_bridge(monkeypatch, FakeCTraderBridge()).tickets = []
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        alerts = sup.cycle(now=KS_NOW)
        assert alerts[0]["actions"][0] == "flatten: 0 closed, 0 failed"

    def test_block_enforcement_reflattens_new_positions(
            self, monkeypatch, tmp_path, caplog):
        """After the kill, any position the (stopped) engine managed to
        reopen gets closed again silently every cycle."""
        config, state = self._armed(monkeypatch, tmp_path)
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        sup.cycle(now=KS_NOW)
        fake.tickets = [777]            # something reopened behind the kill
        with caplog.at_level(logging.INFO, logger="kill_switch"):
            sup.cycle(now=KS_NOW + timedelta(seconds=30))
        assert fake.closed == [101, 102, 777]
        assert "BLOCK-enforcement" in caplog.text

    def test_dry_run_never_connects_never_stops(self, monkeypatch, tmp_path):
        config, state = self._armed(monkeypatch, tmp_path,
                                    KILL_SWITCH_DRY_RUN="1")
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)
        sent = install_tg(monkeypatch)
        docker = FakeDocker()
        sup = KillSwitchSupervisor(config, state, docker=docker)
        alerts = sup.cycle(now=KS_NOW)
        assert alerts and alerts[0]["dry_run"] is True
        assert fake.connect_calls == 0, "dry-run must never connect"
        assert fake.closed == []
        assert docker.stops == []
        assert all("[DRY-RUN]" in m for m in sent)


# ═══ Part 7 — token expiry refresh (the long-lived supervisor seam) ══════


class TestTokenExpiryRefresh:
    """A supervisor that only wakes weeks after boot hits exactly the
    CH_ACCESS_TOKEN_EXPIRED failure mode. One refresh + one retry —
    anything else stays READ-FAILED (loud), never a silent flat."""

    def _armed(self, monkeypatch, tmp_path):
        db = seed_ic_db(tmp_path, equity=800.0)
        config = make_ic_config(monkeypatch, tmp_path,
                               KILL_SWITCH_DRY_RUN="0",
                               KILL_DB_PATH_IC1=db)
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["day"] = {"date": KS_NOW.strftime("%Y-%m-%d"),
                       "start_equity": 1000.0}
        acct["week"] = {"week": _iso_week(KS_NOW), "start_equity": 1000.0}
        acct["peak_equity"] = 1000.0
        state.save()
        return config, state

    def _patch_refresh(self, monkeypatch, result=None, error=None):
        import ctrader.tokens as tokens_mod
        calls: list[object] = []

        def fake_refresh(config, http_post=None):
            calls.append(config)
            if error is not None:
                raise error
            return result or {"access_token": "fresh-token",
                              "refresh_token": None, "refreshed_at": 1.0}
        monkeypatch.setattr(tokens_mod, "refresh_access_token", fake_refresh)
        return calls

    def test_expired_token_refreshes_then_flatten_completes(
            self, monkeypatch, tmp_path):
        config, state = self._armed(monkeypatch, tmp_path)
        monkeypatch.setenv("CTRADER_REFRESH_TOKEN", "refresh-secret")
        cache = tmp_path / "token_cache.json"
        monkeypatch.setenv("CTRADER_TOKEN_CACHE", str(cache))
        calls = self._patch_refresh(monkeypatch)
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        fake.connect_failures = 1        # first connect: expired token
        fake.expired_error = True
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        docker = FakeDocker()

        KillSwitchSupervisor(config, state,
                             docker=docker).cycle(now=KS_NOW)

        assert len(calls) == 1, "exactly ONE refresh on expiry"
        assert fake.closed == [101, 102], \
            "after the refresh the flatten must complete"
        assert docker.stops == ["oracle-engine-ic1"]
        assert fake.config.access_token == "fresh-token", \
            "the rebuilt bridge must carry the refreshed token"
        assert cache.exists(), "refreshed token persisted for next boot"
        import json as _json
        assert _json.loads(cache.read_text())["access_token"] == "fresh-token"
        assert (cache.stat().st_mode & 0o777) == 0o600, \
            "token cache is 0600 (tokens.py contract)"

    def test_non_expiry_failure_never_refreshes(self, monkeypatch, tmp_path):
        config, state = self._armed(monkeypatch, tmp_path)
        monkeypatch.setenv("CTRADER_REFRESH_TOKEN", "refresh-secret")
        calls = self._patch_refresh(monkeypatch)
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        fake.connect_failures = 99       # network down, not expiry
        fake.expired_error = False
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        alerts = sup.cycle(now=KS_NOW)
        assert calls == [], "a network failure must not burn a refresh"
        assert "NOT confirmed flat" in alerts[0]["actions"][0]

    def test_expired_without_refresh_token_stays_loud(self, monkeypatch,
                                                      tmp_path):
        config, state = self._armed(monkeypatch, tmp_path)
        monkeypatch.delenv("CTRADER_REFRESH_TOKEN", raising=False)
        calls = self._patch_refresh(monkeypatch)
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        fake.connect_failures = 99
        fake.expired_error = True
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        alerts = sup.cycle(now=KS_NOW)
        assert calls == []
        assert "NOT confirmed flat" in alerts[0]["actions"][0]

    def test_refresh_failure_stays_loud(self, monkeypatch, tmp_path):
        from ctrader.tokens import TokenRefreshError
        config, state = self._armed(monkeypatch, tmp_path)
        monkeypatch.setenv("CTRADER_REFRESH_TOKEN", "refresh-secret")
        self._patch_refresh(monkeypatch,
                            error=TokenRefreshError("HTTP 400"))
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        fake.connect_failures = 99
        fake.expired_error = True
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        alerts = sup.cycle(now=KS_NOW)
        assert "NOT confirmed flat" in alerts[0]["actions"][0]

    def test_cache_wins_over_env_on_build(self, monkeypatch, tmp_path):
        """ctrader.tokens boot order: a token another process refreshed is
        newer than the host .env — the flattener must honor the cache."""
        import json as _json
        config, state = self._armed(monkeypatch, tmp_path)
        cache = tmp_path / "token_cache.json"
        cache.write_text(_json.dumps(
            {"access_token": "cached-token", "refresh_token": "cached-r",
             "refreshed_at": 1.0}))
        monkeypatch.setenv("CTRADER_TOKEN_CACHE", str(cache))
        fake = install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)
        install_tg(monkeypatch)
        KillSwitchSupervisor(config, state, docker=FakeDocker()).cycle(
            now=KS_NOW)
        assert fake.config.access_token == "cached-token"


# ═══ Part 8 — fail-closed armed boot ══════════════════════════════════════


class TestArmedBootFailClosed:

    def test_armed_without_credentials_refuses_to_start(
            self, monkeypatch, tmp_path):
        config = make_ic_config(monkeypatch, tmp_path,
                                KILL_SWITCH_DRY_RUN="0",
                                KILL_DB_PATH_IC1=str(tmp_path / "oracle_ic1.db"))
        monkeypatch.delenv("CTRADER_CLIENT_ID", raising=False)
        state = KillState(config.state_path).load()
        with pytest.raises(ValueError, match="CTRADER_CLIENT_ID"):
            KillSwitchSupervisor(config, state)

    def test_armed_without_db_wiring_refuses_to_start(
            self, monkeypatch, tmp_path):
        config = make_ic_config(monkeypatch, tmp_path,
                                KILL_SWITCH_DRY_RUN="0")
        assert all(t.db_path is None for t in config.targets)
        state = KillState(config.state_path).load()
        with pytest.raises(ValueError, match="KILL_DB_PATH"):
            KillSwitchSupervisor(config, state)

    def test_dry_run_without_credentials_boots(self, monkeypatch, tmp_path):
        """Dry-run alerts-only is allowed through the gap on purpose — its
        alerts are how the operator notices a missing credential."""
        config = make_ic_config(monkeypatch, tmp_path,
                                KILL_SWITCH_DRY_RUN="1")
        monkeypatch.delenv("CTRADER_ACCESS_TOKEN", raising=False)
        state = KillState(config.state_path).load()
        assert KillSwitchSupervisor(config, state) is not None


# ═══ Part 9 — bridge strict positions read (fail-loud seam) ══════════════


class TestBridgeOpenPositionIds:
    """get_positions collapses 'read failed' and 'no positions' into []
    (engine parity) — the flatten path must NEVER collapse them. The
    strict variant is the seam the kill switch reads through."""

    def _bridge(self):
        from ctrader import CTraderConfig
        from ctrader.bridge import CTraderBridge
        return CTraderBridge(CTraderConfig(
            name="ks-test", client_id="cid", client_secret="sec",
            access_token="tok", account_id=49633503,
        ))

    @staticmethod
    def _positions():
        return [
            {"positionId": 101, "tradeData": {"symbolId": 7, "volume": 100}},
            {"positionId": 202, "tradeData": {"symbolId": 9, "volume": 100}},
        ]

    def test_all_positions_when_symbol_is_none(self, monkeypatch):
        bridge = self._bridge()

        async def fake_reconcile():
            return self._positions()
        monkeypatch.setattr(bridge, "_reconcile", fake_reconcile)
        assert asyncio.run(bridge.get_open_position_ids()) == [101, 202]

    def test_symbol_filter(self, monkeypatch):
        bridge = self._bridge()
        bridge._symbol_ids["xauusd"] = 7     # connect() stores lowercase keys

        async def fake_reconcile():
            return self._positions()
        monkeypatch.setattr(bridge, "_reconcile", fake_reconcile)
        assert asyncio.run(
            bridge.get_open_position_ids("XAUUSD")) == [101]

    def test_read_failure_is_none_not_empty_list(self, monkeypatch):
        """THE causal seam: on the same failure get_positions answers []
        (engine parity) while the strict read answers None — flatten can
        tell 'cannot confirm' from 'confirmed flat'."""
        from ctrader.bridge import CTraderApiError
        bridge = self._bridge()

        async def broken_reconcile():
            raise CTraderApiError("TIMEOUT", "reconcile timed out")
        monkeypatch.setattr(bridge, "_reconcile", broken_reconcile)
        assert asyncio.run(bridge.get_open_position_ids()) is None
        assert asyncio.run(bridge.get_positions()) == [], \
            "flip-proof: engine parity contract on get_positions is intact"

    def test_unknown_symbol_is_read_failure(self, monkeypatch):
        bridge = self._bridge()

        async def fake_reconcile():
            return self._positions()
        monkeypatch.setattr(bridge, "_reconcile", fake_reconcile)
        assert asyncio.run(
            bridge.get_open_position_ids("NOPE")) is None, \
            "unresolvable symbol = the read is broken, not 'no positions'"

    def test_flat_account_is_empty_list(self, monkeypatch):
        bridge = self._bridge()

        async def empty_reconcile():
            return []
        monkeypatch.setattr(bridge, "_reconcile", empty_reconcile)
        assert asyncio.run(bridge.get_open_position_ids()) == []


# ═══ Part 10 — --once pre-flight (done-criteria 3) ═══════════════════════


class TestOncePreFlight:
    """The deploy runbook's gate: ARMED + a clean DB → 0 triggers, the log
    states dry_run=False, and the log NEVER contains account_info."""

    def _preflight_env(self, monkeypatch, tmp_path, db):
        make_ic_config(monkeypatch, tmp_path,
                        KILL_SWITCH_DRY_RUN="0",
                        KILL_DB_PATH_IC1=db)

    def test_clean_db_zero_triggers_and_the_log_proves_it(
            self, monkeypatch, tmp_path, caplog):
        # clean = the engine has not stamped yet (file absent on a fresh
        # volume): every DB-based trigger skips, connectivity anchors at
        # boot → 0 triggers, exit 0
        db = str(tmp_path / "clean" / "oracle_ic1.db")   # does not exist
        self._preflight_env(monkeypatch, tmp_path, db)
        poison_mt5_paths(monkeypatch)
        caplog.set_level(logging.INFO)
        argv = ["--once", "--state", str(tmp_path / "state.json")]
        assert ks.main(argv) == 0
        assert "dry_run=False" in caplog.text, \
            "the once-cycle log must state the arm state explicitly"
        assert "0 trigger(s) fired" in caplog.text
        assert "account_info" not in caplog.text, \
            "the supervisor must never read equity over any bridge"

    def test_once_on_live_shaped_db_is_also_quiet(self, monkeypatch,
                                                  tmp_path, caplog):
        """A healthy stamped DB (equity at baseline) must also produce 0
        triggers — the pre-flight must be repeatable after the engines
        have run for weeks. The stamp must be fresh vs the REAL clock
        (main() cycles at datetime.now, not the test clock)."""
        db = seed_ic_db(tmp_path, equity=2200.0,
                        now=datetime.now(timezone.utc))
        self._preflight_env(monkeypatch, tmp_path, db)
        poison_mt5_paths(monkeypatch)
        caplog.set_level(logging.INFO)
        argv = ["--once", "--state", str(tmp_path / "state.json")]
        assert ks.main(argv) == 0
        assert "0 trigger(s) fired" in caplog.text
        assert "account_info" not in caplog.text
