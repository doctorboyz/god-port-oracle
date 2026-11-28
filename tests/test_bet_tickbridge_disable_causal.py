"""Causal proof tests — Job 21 (A): the bet engine's dead tick bridge.

Evidence (Hermes, VPS docker logs 28/11): `bridge connect vpsdeluna:5012
failed` fires EVERY cycle of oracle-engine-farmbet — the farm moved to the
VPS and the era moved to cTrader (23/11), so the MT5 bridge hostname
vpsdeluna is unreachable from the container. The bets themselves are fine
(1,248 rows in bet_bets; every one resolves by the bar-conservative walk)
— the bridge attempts are pure log spam plus a wasted rpyc connect
timeout per cycle.

What the bet engine uses the bridge for (read from the code, Job 21):
- TickFeed.ticks_since → tick-precise resolution of OPEN bets (preferred),
  with the bar-conservative walk as fallback;
- TickFeed.mid → entry mid for NEW bets, with the last closed bar's close
  as fallback.

Both fallbacks are the LIVE behavior today (the bridge never connects),
so disabling the attempts changes no observable bet behavior.

Fix under test (Job 21, 2026-11-28)
----------------------------------
`BET_TICK_BRIDGE_ENABLED` (default "0"): the tick bridge stops trying.
"1" restores today's behavior (connect + ticks) unchanged — for the day
Hermes points BET_BRIDGE_HOST at a reachable path (see the handoff:
mt5q container 8001 on the same docker network, or the host gateway).

Causal proofs
-------------
- Default (unset): TickFeed is disabled — rpyc.connect is NEVER called,
  mid() → None (entry falls back to the last close), ticks_since → None
  (resolution falls back to bars).
- BET_TICK_BRIDGE_ENABLED=1: the connect attempt happens again (control).
- Disabled feed: an open bet still resolves by bars (collection behavior
  unchanged), and a new bet still opens at the last closed bar's close.

This file FAILS (RED) before the fix, PASSES (GREEN) after.
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from broky.bet import store  # noqa: E402
from broky.bet.contract import BetGeometry, open_bet  # noqa: E402
from broky.bet.engine import CellSpec  # noqa: E402
from scripts import bet_engine  # noqa: E402

UTC = timezone.utc


class _FakeRoot:
    def __init__(self) -> None:
        self.ticks_requested: list[tuple] = []

    def initialize(self):
        return True

    def symbol_select(self, symbol, enable=True):
        return True

    def symbol_info(self, symbol):
        return {"name": symbol}

    def symbol_info_tick(self, symbol):
        return {"bid": 4009.90, "ask": 4010.10}

    def copy_ticks_from(self, symbol, from_epoch, count, flags):
        self.ticks_requested.append((symbol, from_epoch, count, flags))
        return [
            {"time": 1794411635, "bid": 4005.956, "ask": 4006.124,
             "time_msc": 1794411635738},
        ]


class _FakeConn:
    def __init__(self) -> None:
        self.root = _FakeRoot()

    def close(self):
        pass


def _spec() -> CellSpec:
    return CellSpec(
        cell_id="BET-B6", family="B",
        geometry=BetGeometry(tp_dist=6.0, sl_dist=12.0),
        seed_balance=1000.0, risk_fraction=0.015,
        spread_cost_per_oz=0.20, gate=None,
    )


def _m5(rows: int = 100) -> pd.DataFrame:
    now = datetime.now(UTC).replace(tzinfo=None)
    idx = pd.date_range(now - timedelta(minutes=5 * (rows - 1)), periods=rows, freq="5min")
    closes = pd.Series([4000.0 + (i % 7) * 0.1 for i in range(rows)], index=idx)
    return pd.DataFrame({
        "open": closes, "high": closes + 0.3, "low": closes - 0.3,
        "close": closes, "volume": [100.0] * rows,
    })


class TestTickBridgeDisabledByDefault:
    def test_default_disabled_no_connect_attempt(self, monkeypatch):
        monkeypatch.delenv("BET_TICK_BRIDGE_ENABLED", raising=False)
        connect_calls: list = []
        monkeypatch.setattr(
            "rpyc.connect", lambda *a, **k: connect_calls.append((a, k)) or _FakeConn(),
        )
        f = bet_engine.TickFeed()
        assert f.enabled is False, (
            "the dead bridge (era ic-ctrader) must be off by default — "
            "BET_TICK_BRIDGE_ENABLED=1 opts back in"
        )
        assert f.mid() is None, "disabled → no mid (entry falls back to close)"
        assert f.ticks_since(0) is None, "disabled → no ticks (bars resolve)"
        assert connect_calls == [], (
            "disabled tick bridge must not attempt rpyc.connect — the "
            "VPS logs show one failed attempt per cycle as pure spam"
        )

    def test_enabled_restores_the_bridge(self, monkeypatch):
        monkeypatch.setenv("BET_TICK_BRIDGE_ENABLED", "1")
        monkeypatch.setattr("rpyc.connect", lambda *a, **k: _FakeConn())
        f = bet_engine.TickFeed()
        assert f.enabled is True
        mid = f.mid()
        assert mid == pytest.approx(4010.0), "live mid = (bid+ask)/2"
        ticks = f.ticks_since(0)
        assert ticks, "enabled bridge materializes ticks (unchanged behavior)"

    def test_disabled_resolution_still_advances_by_bars(self, tmp_path):
        """Guard: collection behavior unchanged — an open bet resolves by
        the bar-conservative walk while the bridge is off."""
        conn = store.connect(tmp_path / f"bet-{uuid.uuid4().hex[:8]}.db")
        spec = _spec()
        store.seed_cells(conn, [spec])
        entry_ts = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=30)
        bet = open_bet(
            cell_id=spec.cell_id, direction="BUY",
            signal_ts=entry_ts - timedelta(minutes=5), entry_ts=entry_ts,
            entry_price=4010.0, geometry=spec.geometry,
            risk_amount=15.0, spread_cost_per_oz=spec.spread_cost_per_oz,
        )
        store.insert_bet(conn, bet)
        row = store.get_open_bet(conn, spec.cell_id)

        m5 = _m5()
        m5.loc[m5.index[-1], "low"] = 3990.0  # below SL 3998 → resolves
        resolved = bet_engine.resolve_open_bet(
            conn, spec, row, m5, bet_engine.TickFeed(),  # default = disabled
        )
        assert resolved is True, (
            "with the bridge off the bar walk must still resolve open bets "
            "— this is the live VPS behavior the fix must not change"
        )
        assert store.get_open_bet(conn, spec.cell_id) is None

    def test_disabled_entry_falls_back_to_last_close(self, monkeypatch, tmp_path):
        """Guard: a new bet still opens when the bridge is off — filled at
        the last closed bar's close (the live fallback), not a bridge mid."""
        monkeypatch.delenv("BET_TICK_BRIDGE_ENABLED", raising=False)
        monkeypatch.setattr(bet_engine, "_now_utc", lambda: datetime.now(UTC).replace(tzinfo=None))
        conn = store.connect(tmp_path / f"bet-{uuid.uuid4().hex[:8]}.db")
        spec = _spec()
        store.seed_cells(conn, [spec])
        m5 = _m5()
        m5.iloc[-1, m5.columns.get_loc("close")] = 4010.00  # breakout fires BUY
        m5.iloc[-1, m5.columns.get_loc("high")] = 4010.50
        m5.iloc[-1, m5.columns.get_loc("low")] = 4009.50
        m5.iloc[-1, m5.columns.get_loc("open")] = 4009.00

        bet_engine.try_open_bet(
            conn, spec, m5, bet_engine.TickFeed(), {},
        )
        rows = conn.execute(
            "SELECT entry_price FROM bet_bets ORDER BY id DESC LIMIT 1"
        ).fetchall()
        assert rows, "a bet must still open with the bridge off"
        last_close = float(m5["close"].iloc[-1])
        assert rows[0][0] == pytest.approx(last_close), (
            "entry fills at the last closed bar's close — the live fallback"
        )