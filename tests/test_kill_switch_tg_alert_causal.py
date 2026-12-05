"""Job 22 (2026-12-06), Task B — kill-switch TG alerts must be VISIBLE.

The 1/12 IC1 kill fired twice (consec_losses 11:42:18, connectivity
11:52:10) with TG_BOT_TOKEN/TG_CHAT_ID present, yet the log carried ZERO
telegram lines — not "not configured", not "send failed", not a success.
_send_tg discards TelegramNotifier.send()'s bool, so a silent success and
a swallowed failure are indistinguishable from "never called". The
operator could not tell whether the alert left the building (GATE 5/12).

This file pins:

1. TRIGGER → SEND, every venue (cTrader + MT5), dry-run AND armed — the
   real _send_tg path (only the notifier is faked; no network).
2. SEND RESULT IS LOGGED — success gets its own line; a False return is
   a warning; missing config stays the existing info line.
3. --once PRE-FLIGHT prints the alert path so a deploy runbook can see
   telegram configured/not BEFORE trusting the cycle.

Harness reused from tests/test_kill_switch_ctrader_causal.py (same fake
bridge, same poison-MT5 discipline).
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scripts.kill_switch as ks  # noqa: E402
from scripts.kill_switch import KillState, KillSwitchSupervisor  # noqa: E402

from tests.test_kill_switch_ctrader_causal import (  # noqa: E402
    FakeCTraderBridge,
    FakeDocker,
    KS_NOW,
    install_fake_bridge,
    make_ic_config,
    poison_mt5_paths,
    seed_ic_db,
)

KS_LOGGER = "kill_switch"


# ─── the notifier fake — the only thing between _send_tg and the wire ────


class FakeNotifier:
    """Records sends; the return value is per-test configurable."""

    send_calls: list[tuple[str, str, str]] = []   # (token, chat_id, text)
    return_value = True

    def __init__(self, token, chat_id):
        self.token = token
        self.chat_id = chat_id

    def send(self, text):
        type(self).send_calls.append((self.token, self.chat_id, text))
        return type(self).return_value


@pytest.fixture()
def tg_configured(monkeypatch):
    """TG env present + the notifier faked at the import seam _send_tg uses."""
    FakeNotifier.send_calls = []
    FakeNotifier.return_value = True
    monkeypatch.setenv("TG_BOT_TOKEN", "test-bot-token")
    monkeypatch.setenv("TG_CHAT_ID", "test-chat-id")
    monkeypatch.setattr(
        "metty.notify.telegram_bot.TelegramNotifier", FakeNotifier)
    return FakeNotifier


@pytest.fixture()
def tg_absent(monkeypatch):
    """Hermetic: strip every TG_*/TELEGRAM_* so "not configured" is honest."""
    for key in list(os.environ):
        if key.startswith(("TG_", "TELEGRAM_")):
            monkeypatch.delenv(key, raising=False)
    return None


def _armed_ic_config(monkeypatch, tmp_path, db):
    """Armed IC1 config whose daily baseline guarantees daily_loss fires."""
    config = make_ic_config(
        monkeypatch, tmp_path,
        KILL_SWITCH_DRY_RUN="0",
        KILL_DB_PATH_IC1=db,
        KILL_DAILY_LOSS_PCT="10.0",
    )
    state = KillState(config.state_path).load()
    acct = state.account("IC1")
    acct["day"] = {"date": KS_NOW.strftime("%Y-%m-%d"), "start_equity": 1000.0}
    state.save()
    return config, state


# ─── 1. trigger → send, every venue, both modes ────────────────────────────


class TestTriggerSendsTelegram:
    def test_armed_ctrader_trigger_sends_tg(
            self, monkeypatch, tmp_path, tg_configured):
        """THE causal core: a cTrader-venue trigger must reach the notifier
        AND the success must be visible in the log."""
        db = seed_ic_db(tmp_path, equity=800.0)   # daily -20% ≥ 10 → fires
        config, state = _armed_ic_config(monkeypatch, tmp_path, db)
        install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)

        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        alerts = sup.cycle(now=KS_NOW)

        assert len(alerts) == 1, "the trigger must still fire (no behavior change)"
        assert len(FakeNotifier.send_calls) == 1, (
            "a fired trigger on venue ctrader must send exactly one TG alert"
        )
        token, chat_id, text = FakeNotifier.send_calls[0]
        assert token == "test-bot-token" and chat_id == "test-chat-id"
        assert "IC1" in text and "daily_loss" in text

    def test_armed_ctrader_trigger_success_is_logged(
            self, monkeypatch, tmp_path, tg_configured, caplog):
        """Job 22's actual hole: success used to be silent — the log line
        is the only way an operator can prove the alert left."""
        db = seed_ic_db(tmp_path, equity=800.0)
        config, state = _armed_ic_config(monkeypatch, tmp_path, db)
        install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)

        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        with caplog.at_level(logging.INFO, logger=KS_LOGGER):
            sup.cycle(now=KS_NOW)

        assert "SENT" in caplog.text, (
            "a successful TG send must leave its own log line — a silent "
            "success is indistinguishable from never-called (1/12 IC1)"
        )

    def test_send_failure_is_logged_not_swallowed(
            self, monkeypatch, tmp_path, tg_configured, caplog):
        """send() returning False (API error / rate-limit) must surface as
        a KS warning — the old code discarded the bool entirely."""
        db = seed_ic_db(tmp_path, equity=800.0)
        config, state = _armed_ic_config(monkeypatch, tmp_path, db)
        install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)
        FakeNotifier.return_value = False

        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        with caplog.at_level(logging.WARNING, logger=KS_LOGGER):
            sup.cycle(now=KS_NOW)

        assert len(FakeNotifier.send_calls) == 1, "the send was attempted"
        assert "FAILED" in caplog.text, (
            "a failed send must be visible — silently dropping the bool "
            "is how the 1/12 alert vanished without a trace"
        )

    def test_dry_run_trigger_also_sends_tg(
            self, monkeypatch, tmp_path, tg_configured):
        """Dry-run still alerts (that is its whole job) — and stays
        labeled [DRY-RUN] in the message."""
        db = seed_ic_db(tmp_path, equity=800.0)
        config = make_ic_config(
            monkeypatch, tmp_path,
            KILL_SWITCH_DRY_RUN="1",
            KILL_DB_PATH_IC1=db,
            KILL_DAILY_LOSS_PCT="10.0",
        )
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["day"] = {"date": KS_NOW.strftime("%Y-%m-%d"), "start_equity": 1000.0}
        state.save()
        install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)

        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        alerts = sup.cycle(now=KS_NOW)

        assert alerts and alerts[0]["dry_run"] is True
        assert len(FakeNotifier.send_calls) == 1
        assert "[DRY-RUN]" in FakeNotifier.send_calls[0][2]

    def test_mt5_venue_trigger_also_sends_tg(
            self, monkeypatch, tmp_path, tg_configured, caplog):
        """Venue coverage: the alert path is one seam for every venue —
        an MT5 demo target firing in dry-run must alert too."""
        db = seed_ic_db(tmp_path, name="B", equity=800.0)
        config = make_ic_config(
            monkeypatch, tmp_path,
            KILL_SWITCH_DRY_RUN="1",
            KILL_CTRADER_ACCOUNTS="",
            KILL_DEMO_ACCOUNTS="B",
            KILL_DB_PATH_B=db,
            KILL_DAILY_LOSS_PCT="10.0",
            KILL_PRICE_DEV_PCT="0",   # dry-run MT5 must not probe a bridge
        )
        state = KillState(config.state_path).load()
        acct = state.account("B")
        acct["day"] = {"date": KS_NOW.strftime("%Y-%m-%d"), "start_equity": 1000.0}
        state.save()
        # hermetic: the MT5 connectivity probe is a real TCP dial in
        # production — a test must not open sockets
        monkeypatch.setattr(ks, "probe_tcp", lambda *a, **kw: False)

        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        with caplog.at_level(logging.INFO, logger=KS_LOGGER):
            alerts = sup.cycle(now=KS_NOW)

        assert len(alerts) == 1, "the MT5 demo trigger must fire"
        assert len(FakeNotifier.send_calls) == 1, (
            "venue mt5 must ride the same alert path"
        )
        assert "B" in FakeNotifier.send_calls[0][2]

    def test_not_configured_logs_and_skips_send(
            self, monkeypatch, tmp_path, tg_absent, caplog):
        """CONTROL: missing config keeps the existing honest info line —
        the alert is skipped, nothing silently pretends to send."""
        db = seed_ic_db(tmp_path, equity=800.0)
        config = make_ic_config(
            monkeypatch, tmp_path,
            KILL_SWITCH_DRY_RUN="1",
            KILL_DB_PATH_IC1=db,
            KILL_DAILY_LOSS_PCT="10.0",
        )
        state = KillState(config.state_path).load()
        acct = state.account("IC1")
        acct["day"] = {"date": KS_NOW.strftime("%Y-%m-%d"), "start_equity": 1000.0}
        state.save()
        install_fake_bridge(monkeypatch, FakeCTraderBridge())
        poison_mt5_paths(monkeypatch)

        sup = KillSwitchSupervisor(config, state, docker=FakeDocker())
        with caplog.at_level(logging.INFO, logger=KS_LOGGER):
            sup.cycle(now=KS_NOW)

        assert "not configured" in caplog.text
        # no notifier may be built at all when config is missing


# ─── 2. --once pre-flight prints the alert path ──────────────────────────


class TestOncePreFlightAlertPath:
    def test_once_prints_telegram_configured(
            self, monkeypatch, tmp_path, tg_configured, caplog):
        db = str(tmp_path / "clean" / "oracle_ic1.db")   # absent = clean
        make_ic_config(monkeypatch, tmp_path,
                       KILL_SWITCH_DRY_RUN="0",
                       KILL_DB_PATH_IC1=db)
        poison_mt5_paths(monkeypatch)
        caplog.set_level(logging.INFO)
        argv = ["--once", "--state", str(tmp_path / "state.json")]
        assert ks.main(argv) == 0

        assert "dry_run=False" in caplog.text   # the existing pre-flight line
        assert "alert path" in caplog.text and "configured" in caplog.text, (
            "the once-cycle log must state the alert path — the runbook "
            "greps for it before trusting '0 triggers'"
        )
        assert "NOT CONFIGURED" not in caplog.text

    def test_once_prints_not_configured_when_tg_missing(
            self, monkeypatch, tmp_path, tg_absent, caplog):
        db = str(tmp_path / "clean" / "oracle_ic1.db")
        make_ic_config(monkeypatch, tmp_path,
                       KILL_SWITCH_DRY_RUN="0",
                       KILL_DB_PATH_IC1=db)
        poison_mt5_paths(monkeypatch)
        caplog.set_level(logging.INFO)
        argv = ["--once", "--state", str(tmp_path / "state.json")]
        assert ks.main(argv) == 0

        assert "alert path" in caplog.text and "NOT CONFIGURED" in caplog.text, (
            "an unarmed alert path must be visible at pre-flight too — "
            "a trigger on such a box can only ever log"
        )
