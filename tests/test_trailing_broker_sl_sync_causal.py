"""Job 22 (2026-12-06), Task A — trailing bar-close: broker SL sync.

The divergence GATE caught (5/12, first breach — 22.2% vs the 20% line):
demo IC1 positions died at their ORIGINAL broker SL on intrabar reversals
while their paper twins exited at trailing_tp with profit. The engine
evaluates trailing once per cycle (300s); the broker only knows the SL
from entry time, so between cycles a reversal rides the full old SL.

This file pins the surgical unlock (dispatch Job 22):

1. FLAG DEFAULT OFF — no TRAILING_BROKER_SL_SYNC_* → ZERO amend calls,
   legacy behavior byte-for-byte (farms share this codebase untouched).
2. FLAG ON + BROKER ORDER — every evaluation where the trailing level arms
   or MOVES pushes the level down as the broker SL.
3. DEDUP — an unchanged level (same MFE peak) does not re-amend.
4. PAPER GUARD — no ticket / dry_run never amends even with the flag on.
5. ADAPTER SURFACE — CTraderEngineAdapter.amend_position_sl_sync delegates
   to CTraderBridge.amend_position_sltp on the persistent loop.
6. COMPOSE CONTRACT — oracle-engine-ic1 carries TRAILING_BROKER_SL_SYNC_IC1=1
   hard-coded; IC2 carries none; the paper farm compose carries none.

No real bridge, no network: MT5Bridge is faked at the module seam (the
same seam the cTrader wiring injects through in production).
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import metty.bridge.client as bridge_client  # noqa: E402
from metty.core.db import init_db, insert_live_trade  # noqa: E402
from metty.execution.live_trader import LiveTrader  # noqa: E402

COMPOSE_IC = ROOT / "docker-compose.ctrader-demo.yml"
COMPOSE_FARM = ROOT / "docker-compose.paper-farm.yml"

ENTRY = 2000.0
# armed mfe=5.0 (0.25% ≥ 0.20% activation) → BUY trail = 2005 * 0.999
TRAIL_LEVEL = 2002.995
TRAIL_LEVEL_2DP = 2002.99   # round(2002.995, 2) — the broker-SL precision


# ─── fake bridge (module seam — where the engine constructs MT5Bridge) ───


class FakeBridge:
    """Records amends; the vanish check sees the position as still open
    (the common case inside the divergence window)."""

    amend_calls: list[tuple[int, float]] = []
    close_calls: list[int] = []
    fail_amends = False   # pins the broker-rejection path when True

    def __init__(self, config=None):
        self.config = config

    # sync surface (vanish check + the Job 22 trailing sync)
    def position_exists_sync(self, ticket):
        return True

    def amend_position_sl_sync(self, ticket, stop_loss, take_profit=None):
        type(self).amend_calls.append((int(ticket), float(stop_loss)))
        return not type(self).fail_amends

    # async close surface (the exit path's connect/close/disconnect idiom)
    async def connect(self):
        return True

    async def close_position_with_fill(self, ticket):
        type(self).close_calls.append(int(ticket))
        return True, TRAIL_LEVEL_2DP

    async def disconnect(self):
        return None


@pytest.fixture()
def fake_bridge(monkeypatch):
    """Install the fake at the seam AND reset the shared recording."""
    FakeBridge.amend_calls = []
    FakeBridge.close_calls = []
    FakeBridge.fail_amends = False
    monkeypatch.setattr(bridge_client, "MT5Bridge", FakeBridge)
    return FakeBridge


# ─── harness ──────────────────────────────────────────────────────────────


def _seed_open_trade(tmp_path, ticket=777001, dry_run=False):
    """LiveTrader on a tmp DB holding one armed BUY with a broker ticket.

    SL/TP sit far away (1980/2100) so the candle decides the exit —
    the same shape as the ISSUE-052 trailing tests.
    """
    db_path = str(tmp_path / "test.db")
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO accounts (id, name, balance, leverage, bridge_host, "
        "bridge_port, signal_group) VALUES (1, 'A', 500.0, 100, "
        "'localhost', 5005, 'A')"
    )
    conn.commit()
    conn.close()

    t = LiveTrader(account="A", dry_run=dry_run, db_path=db_path)
    t.risk.partial_tp_enabled = False
    t.risk.time_stop_bars = 288

    now = datetime.now(timezone.utc)
    trade_id = insert_live_trade(
        account_id=1, timestamp=(now - timedelta(hours=2)).isoformat(),
        direction="BUY", entry_price=ENTRY,
        stop_loss=1980.0, take_profit=2100.0,
        lot_size=0.05, confidence=0.70,
        regime="trending", session="london", d1_trend="bullish",
        reason="test", ticket=ticket, symbol="XAUUSD",
        trading_mode="swing", strategy_id="test",
        tp1_price=0.0, tp_level=1,
        db_path=db_path,
    )
    # seed MFE at 5.0 so trailing is ARMED from the first evaluated candle
    t._mfe_mae_state[trade_id] = {"mfe": 5.0, "mae": 0.0, "entry_price": ENTRY}
    return t


def _candles(high, low, close):
    """One M5 candle — mfe grows with `high`, exit decided by `close`."""
    now = datetime.now(timezone.utc)
    m5 = pd.DataFrame({
        "open": [close], "high": [high], "low": [low], "close": [close],
        "timestamp": [now],
    })
    return {"M5": m5}


# ─── 1. flag plumbing ─────────────────────────────────────────────────────


class TestFlagPlumbing:
    def test_default_off_without_env(self, tmp_path, fake_bridge, monkeypatch):
        monkeypatch.delenv("TRAILING_BROKER_SL_SYNC_A", raising=False)
        monkeypatch.delenv("TRAILING_BROKER_SL_SYNC", raising=False)
        t = _seed_open_trade(tmp_path)
        assert t._trailing_broker_sl_sync is False, (
            "no TRAILING_BROKER_SL_SYNC_* env → the feature must be OFF "
            "(legacy behavior is the default, byte-for-byte)"
        )

    def test_per_account_flag_on(self, tmp_path, fake_bridge, monkeypatch):
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path)
        assert t._trailing_broker_sl_sync is True

    def test_global_flag_fallback(self, tmp_path, fake_bridge, monkeypatch):
        monkeypatch.delenv("TRAILING_BROKER_SL_SYNC_A", raising=False)
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC", "1")
        t = _seed_open_trade(tmp_path)
        assert t._trailing_broker_sl_sync is True

    def test_flag_off_for_other_account(self, tmp_path, fake_bridge, monkeypatch):
        """The knob is per-account: a flag for IC1 must NOT switch account A on."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_IC1", "1")
        monkeypatch.delenv("TRAILING_BROKER_SL_SYNC", raising=False)
        t = _seed_open_trade(tmp_path)
        assert t._trailing_broker_sl_sync is False


# ─── 2. the causal core: flag decides the amend ────────────────────────────


class TestTrailingBrokerSync:
    def _no_exit_cycle(self, t):
        """Candle holds above the trail: no exit, position stays open —
        exactly the cycle where the broker SL must already have moved."""
        return t._monitor_positions(_candles(high=2005.0, low=2003.5, close=2004.0))

    def test_flag_on_syncs_trailing_level_to_broker(
            self, tmp_path, fake_bridge, monkeypatch):
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path, ticket=777001)
        closed = self._no_exit_cycle(t)

        assert closed == [], "close=2004 > trail 2002.995 → no exit this cycle"
        assert FakeBridge.amend_calls == [(777001, TRAIL_LEVEL_2DP)], (
            "an armed broker trade must have its broker SL amended to the "
            "trailing level (round 2dp) on the evaluation cycle"
        )

    def test_flag_off_never_amends_control(
            self, tmp_path, fake_bridge, monkeypatch):
        """CONTROL (causal): identical cycle, flag off → zero amends.

        Must stay green before AND after the feature — this is the
        default-path contract the farms run on."""
        monkeypatch.delenv("TRAILING_BROKER_SL_SYNC_A", raising=False)
        monkeypatch.delenv("TRAILING_BROKER_SL_SYNC", raising=False)
        t = _seed_open_trade(tmp_path, ticket=777001)
        closed = self._no_exit_cycle(t)

        assert closed == []
        assert FakeBridge.amend_calls == [], (
            "flag off → no modify-order side effects at all"
        )

    def test_level_moves_amend_again(
            self, tmp_path, fake_bridge, monkeypatch):
        """"ทุกครั้งที่ระดับเลื่อน": a new MFE peak moves the trail → the
        broker SL follows on that same evaluation."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path, ticket=777001)
        self._no_exit_cycle(t)                       # peak 2005 → 2002.995
        t._monitor_positions(
            _candles(high=2006.0, low=2004.5, close=2005.5))  # peak 2006

        assert FakeBridge.amend_calls == [
            (777001, TRAIL_LEVEL_2DP),
            (777001, 2003.99),   # round(2006 * (1 - 0.10/100), 2) = 2003.994
        ], "a moved trail level must reach the broker on the same cycle"

    def test_unchanged_level_does_not_re_amend(
            self, tmp_path, fake_bridge, monkeypatch):
        """DEDUP: same MFE peak → same level → no duplicate amend (a
        300s-cycle engine would otherwise spam the broker ~288×/day)."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path, ticket=777001)
        self._no_exit_cycle(t)
        self._no_exit_cycle(t)
        self._no_exit_cycle(t)

        assert FakeBridge.amend_calls == [(777001, TRAIL_LEVEL_2DP)], (
            "an unchanged trail level must amend exactly once"
        )

    def test_paper_trade_without_ticket_never_amends(
            self, tmp_path, fake_bridge, monkeypatch):
        """PAPER GUARD: flag on, but the trade has no broker ticket → no
        amend (paper behavior untouched by the flag)."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path, ticket=None, dry_run=True)
        closed = t._monitor_positions(
            _candles(high=2005.0, low=2003.5, close=2004.0))
        assert closed == []
        assert FakeBridge.amend_calls == []

    def test_exit_cycle_still_closes_position(
            self, tmp_path, fake_bridge, monkeypatch):
        """Behavior parity with the flag on: price crossing the trail still
        exits via trailing_tp — the sync never changes the engine's own
        exit logic, it only mirrors the level to the broker."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path, ticket=777001)
        closed = t._monitor_positions(
            _candles(high=2005.0, low=2002.0, close=2002.50))  # ≤ trail

        assert len(closed) == 1
        assert closed[0]["exit_reason"] == "trailing_tp"
        assert closed[0]["pnl"] > 0

    def test_exit_cycle_sends_no_amend(
            self, tmp_path, fake_bridge, monkeypatch):
        """The CLOSING cycle sends no amend: the trail level already sits
        on the wrong side of price (the broker would reject it) and the
        position closes this cycle — there is no next cycle to retry."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path, ticket=777001)
        closed = t._monitor_positions(
            _candles(high=2005.0, low=2002.0, close=2002.50))  # ≤ trail

        assert len(closed) == 1
        assert FakeBridge.amend_calls == [], (
            "no amend on the closing cycle — a rejected amend there is a "
            "wasted API call plus a false 'retrying next cycle' warning"
        )

    def test_sell_syncs_trailing_level(
            self, tmp_path, fake_bridge, monkeypatch):
        """SELL parity: the trough-based trail lands as the broker SL
        ABOVE price — a sign slip in a future refactor of the SELL branch
        must not reach a live broker with zero test resistance."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        db_path = str(tmp_path / "sell.db")
        init_db(db_path)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO accounts (id, name, balance, leverage, bridge_host, "
            "bridge_port, signal_group) VALUES (1, 'A', 500.0, 100, "
            "'localhost', 5005, 'A')"
        )
        conn.commit()
        conn.close()

        t = LiveTrader(account="A", dry_run=False, db_path=db_path)
        t.risk.partial_tp_enabled = False
        t.risk.time_stop_bars = 288
        now = datetime.now(timezone.utc)
        trade_id = insert_live_trade(
            account_id=1, timestamp=(now - timedelta(hours=2)).isoformat(),
            direction="SELL", entry_price=ENTRY,
            stop_loss=2020.0, take_profit=1900.0,
            lot_size=0.05, confidence=0.70,
            regime="trending", session="london", d1_trend="bearish",
            reason="test", ticket=777002, symbol="XAUUSD",
            trading_mode="swing", strategy_id="test",
            tp1_price=0.0, tp_level=1,
            db_path=db_path,
        )
        # armed: mfe=5.0 → trough 1995 → trail = 1995 * (1 + 0.10/100) = 1996.995
        t._mfe_mae_state[trade_id] = {"mfe": 5.0, "mae": 0.0, "entry_price": ENTRY}
        # low 1995 grows mfe; close 1996.5 < trail 1996.99 → survives, syncs
        closed = t._monitor_positions(
            _candles(high=1998.0, low=1995.0, close=1996.5))

        assert closed == []
        assert FakeBridge.amend_calls == [(777002, 1996.99)], (
            "SELL trail (above price) must reach the broker as the SL"
        )

    def test_clamp_never_widens_past_original_sl(
            self, tmp_path, fake_bridge, monkeypatch):
        """An absurd knob combo (trail% > activation% → armed level BELOW
        the entry SL) must be clamped to the trade's own SL — the sync may
        only ever TIGHTEN the broker stop, never widen the priced risk."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path, ticket=777003)
        t.risk.trailing_trail_pct = 50.0   # level = peak*0.5 = 1002.5 — absurd
        closed = self._no_exit_cycle(t)

        assert closed == []
        assert FakeBridge.amend_calls == [(777003, 1980.0)], (
            "the pushed level must clamp to the original SL (1980), not "
            "the absurd 1002.5"
        )

    def test_rejected_amend_not_recorded_retries_next_cycle(
            self, tmp_path, fake_bridge, monkeypatch):
        """Broker rejection (cross-context review MEDIUM): the failed
        level is NOT recorded — the same level retries next cycle; the
        successful retry then records it and dedup takes over."""
        monkeypatch.setenv("TRAILING_BROKER_SL_SYNC_A", "1")
        t = _seed_open_trade(tmp_path, ticket=777001)

        FakeBridge.fail_amends = True
        self._no_exit_cycle(t)
        assert len(FakeBridge.amend_calls) == 1, "the amend was attempted"
        assert t._trailing_sl_synced == {}, (
            "a REJECTED level must not be recorded — the retry depends on it"
        )

        FakeBridge.fail_amends = False
        self._no_exit_cycle(t)
        assert len(FakeBridge.amend_calls) == 2, "the same level must retry"
        assert t._trailing_sl_synced == {777001: 2002.99}
        self._no_exit_cycle(t)   # now dedup holds
        assert len(FakeBridge.amend_calls) == 2


# ─── 3. adapter surface (cTrader venue — what IC1 actually runs) ──────────


class FakeCTraderBridgeForAmend:
    """Persistent-loop stand-in: records the coroutine submission."""

    def __init__(self, config=None, transport=None):
        self.config = config
        self.amend_calls: list[tuple] = []

    def ensure_connected_sync(self, timeout=None):
        return True

    def run_coroutine_sync(self, coro, timeout=None):
        return asyncio.run(coro)

    async def amend_position_sltp(self, ticket, stop_loss=None, take_profit=None):
        self.amend_calls.append((int(ticket), stop_loss, take_profit))
        return True


class TestAdapterAmendSurface:
    def test_adapter_exposes_amend_position_sl_sync(self):
        from ctrader.engine_adapter import CTraderEngineAdapter
        assert hasattr(CTraderEngineAdapter, "amend_position_sl_sync"), (
            "the engine calls bridge.amend_position_sl_sync — the cTrader "
            "adapter must carry it or IC1's sync silently no-ops"
        )

    def test_adapter_delegates_to_bridge_amend_sltp(self, monkeypatch):
        import ctrader.engine_adapter as adapter_mod
        from ctrader.config import CTraderConfig
        from ctrader.engine_adapter import CTraderEngineAdapter

        fake = FakeCTraderBridgeForAmend()
        monkeypatch.setattr(adapter_mod, "CTraderBridge",
                             lambda config, transport=None: fake)
        config = CTraderConfig(
            name="ctrader-ic1", client_id="cid", client_secret="sec",
            access_token="tok", account_id=49633503, host_type="demo",
        )
        adapter = CTraderEngineAdapter(config, account="IC1")

        ok = adapter.amend_position_sl_sync(777001, TRAIL_LEVEL_2DP)

        assert ok is True
        assert fake.amend_calls == [(777001, TRAIL_LEVEL_2DP, None)], (
            "the adapter must pass (ticket, sl, tp=None) through to "
            "amend_position_sltp on the persistent loop"
        )

    def test_adapter_returns_false_when_disconnected(self, monkeypatch):
        import ctrader.engine_adapter as adapter_mod
        from ctrader.config import CTraderConfig
        from ctrader.engine_adapter import CTraderEngineAdapter

        class DeadBridge(FakeCTraderBridgeForAmend):
            def ensure_connected_sync(self, timeout=None):
                return False

        monkeypatch.setattr(adapter_mod, "CTraderBridge",
                             lambda config, transport=None: DeadBridge())
        config = CTraderConfig(
            name="ctrader-ic1", client_id="cid", client_secret="sec",
            access_token="tok", account_id=49633503, host_type="demo",
        )
        adapter = CTraderEngineAdapter(config, account="IC1")
        assert adapter.amend_position_sl_sync(777001, TRAIL_LEVEL_2DP) is False


# ─── 4. compose contract ─────────────────────────────────────────────────


def _svc_env(doc, service):
    entries = doc["services"][service]["environment"]
    return dict(e.split("=", 1) if "=" in e else (e, "")
                for e in entries)


@pytest.fixture(scope="module")
def ic_doc():
    return yaml.safe_load(COMPOSE_IC.read_text())


class TestComposeContract:
    def test_ic1_carries_the_flag_hard_coded(self, ic_doc):
        env = _svc_env(ic_doc, "oracle-engine-ic1")
        assert env.get("TRAILING_BROKER_SL_SYNC_IC1") == "1", (
            "IC1 must opt in — this is the whole point of the re-arm prep"
        )
        assert "TRAILING_BROKER_SL_SYNC_IC1" in ic_doc["services"][
            "oracle-engine-ic1"]["environment"][0] or any(
            e.startswith("TRAILING_BROKER_SL_SYNC_IC1=1")
            for e in ic_doc["services"]["oracle-engine-ic1"]["environment"]
        ), "hard-coded =1, never ${...} interpolation"

    def test_ic2_does_not_carry_the_flag(self, ic_doc):
        env = _svc_env(ic_doc, "oracle-engine-ic2")
        assert "TRAILING_BROKER_SL_SYNC_IC2" not in env, (
            "IC2 stays on legacy engine-only trailing — arming it is a "
            "separate decision after its own verification pass"
        )

    def test_ic3_does_not_carry_the_flag(self, ic_doc):
        """Dispatch 7/12: IC3 (P21) wires the same policy as IC2 — trailing
        bar-close broker sync is earned per-engine after its own
        verification pass, never inherited at wiring time."""
        env = _svc_env(ic_doc, "oracle-engine-ic3")
        assert "TRAILING_BROKER_SL_SYNC_IC3" not in env, (
            "IC3 stays on engine-only trailing — arming it is a separate "
            "decision after its own verification pass"
        )

    def test_paper_farm_compose_untouched(self):
        text = COMPOSE_FARM.read_text()
        assert "TRAILING_BROKER_SL_SYNC" not in text, (
            "the farms share this codebase — the flag must stay unset "
            "there or their behavior changes silently"
        )

    def test_compose_key_has_a_reader(self):
        """ISSUE-100 class guard, direction A: the new compose key must be
        read by production code (the f-string template in live_trader)."""
        corpus = "\n".join(
            p.read_text(errors="replace")
            for sub in ("metty", "broky", "shared", "scripts")
            for p in (ROOT / sub).rglob("*.py")
        )
        assert 'f"TRAILING_BROKER_SL_SYNC_{' in corpus, (
            "compose writes TRAILING_BROKER_SL_SYNC_IC1 but no code reads "
            "the template — a silent no-op (the margin-gate bug class)"
        )
