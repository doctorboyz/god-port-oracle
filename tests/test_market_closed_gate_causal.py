"""Causal proof tests — Job 18: no entries/order_send while the market is shut.

Evidence (VPS oracle_ic1.db rejected_signals, 2026-11): engine IC1
(cTrader, preset P22 swing, armed) racked up 70×
`MARKET_CLOSED Trading is not available` + 26× `SYMBOL_HAS_HOLIDAY`
rejections — the engine kept generating entries and firing order_send into
a closed market, cycle after cycle.

Hypothesized cause
------------------
run_once has NO market-session gate before the entry path, and no latch
after the broker answers "market closed / holiday" — so every cycle while
the market was shut recomputed an entry and sent a doomed order.

Fix under test (Job 18, 2026-11-28)
-----------------------------------
1. Gate before signal generation (entry path only — position management
   runs BEFORE it and is never touched): market closed → no entry
   computation, no order_send, ONE log line per closed episode, and NO
   rejected_signals rows (that table is for real rejections, not for a
   closed-market echo).
2. Broker MARKET_CLOSED / SYMBOL_HAS_HOLIDAY order rejection → latch
   "closed" until the NEXT calendar session opens (a closed→open edge of
   shared.market_calendar releases it) — never re-fire into the same shut
   session.
3. The IC Markets calendar is the shared one (shared/market_calendar.py,
   feed="ic") — moved from scripts/farm_watchdog.py so the engine and the
   watchdog read ONE calendar (no second hand-written copy).

Causal proofs
-------------
- Closed market (Saturday) → run_once: 0 order_send, 0 signal generation,
  0 new trades, 0 rejected rows, exactly 1 gate log per episode.
- Open market (Wednesday midday) → same setup still orders (control).
- Broker MARKET_CLOSED / SYMBOL_HAS_HOLIDAY rejection → next cycles hold
  (no re-fire); a closed→open session edge releases the latch and the
  order goes again.
- Open position + closed market → SL exit STILL executes (management is
  before the gate) while no NEW entry is computed.
- feed resolution: IC1 (ACCOUNT_TYPE_IC1=ctrader) → "ic";
  MARKET_CALENDAR_FEED_{ACC} env wins; MT5 live default → "exness";
  dry-run stays ungated unless MARKET_CLOSED_GATE_PAPER=1 (paper farm
  behavior unchanged).

This file FAILS (RED) before the fix, PASSES (GREEN) after.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from metty.core.db import (  # noqa: E402
    get_open_trades,
    init_db,
    insert_account,
    insert_live_trade,
)
from metty.core.models import OrderResult  # noqa: E402
from metty.execution.live_trader import LiveTrader, RiskConfig  # noqa: E402
from shared.models import Signal, SignalType  # noqa: E402

UTC = timezone.utc

# Fixed absolute instants (IC calendar, winter UTC): 2026-11-28 is a
# Saturday (closed on every calendar); 2026-11-25 a Wednesday (open except
# the 22:00-23:00 halt).
SAT_NOON = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
WED_NOON = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
WED_HALTED = datetime(2026, 11, 25, 22, 30, tzinfo=UTC)
WED_REOPEN = datetime(2026, 11, 25, 23, 30, tzinfo=UTC)


# ─── fixtures / harness ─────────────────────────────────────────────────────


@pytest.fixture()
def farm_db(tmp_path):
    db = tmp_path / "market_gate_test.db"
    init_db(db)
    insert_account(
        name="IC1", balance=1000.0, leverage=2000,
        bridge_host="none", bridge_port=8001, signal_group="portfolio",
        db_path=db,
    )
    return db


@pytest.fixture()
def restore_bridge():
    """The factory injection rebinds metty.bridge.client.MT5Bridge for the
    whole PROCESS (wiring 20/11 rule: one engine account per process) —
    force-restore it after each test so later suites see the real class."""
    import metty.bridge.client as client_mod
    saved_cls = client_mod.MT5Bridge
    saved_factory = getattr(client_mod, "_injected_bridge_factory", None)
    yield
    client_mod.MT5Bridge = saved_cls
    if saved_factory is None:
        if hasattr(client_mod, "_injected_bridge_factory"):
            del client_mod._injected_bridge_factory
    else:
        client_mod._injected_bridge_factory = saved_factory


# One module-level factory for the whole file: the wiring guard raises if a
# *different* factory is installed twice in one process, so every test here
# installs the SAME function and only rebinds the bridge it returns.
_FAKE_STATE: dict = {}


def _factory(mt5_config):  # noqa: ANN001
    return _FAKE_STATE["bridge"]


class FakeCTraderBridge:
    """cTrader-shaped fake at the engine's injection point (the same surface
    CTraderEngineAdapter exposes: sync wrappers + async order paths)."""

    def __init__(self, m5: pd.DataFrame | None = None) -> None:
        self._m5 = m5
        self.send_calls: list[dict] = []
        self.close_calls: list[int] = []
        self.order_results: list[OrderResult] = []

    # sync surface -----------------------------------------------------
    def fetch_candles_sync(self, symbol="XAUUSD", timeframe="M5", count=500):
        if timeframe == "M5" and self._m5 is not None:
            return self._m5
        return pd.DataFrame()

    def fetch_account_info_sync(self):
        return SimpleNamespace(
            balance=1000.0, equity=1000.0,
            margin=10.0, free_margin=990.0,
        )

    def get_spread_sync(self, symbol="XAUUSD"):
        return 20.0

    def get_quote_sync(self, symbol="XAUUSD"):
        return (4009.90, 4010.10)

    def position_exists_sync(self, ticket):
        return False

    # async surface ----------------------------------------------------
    async def connect(self):
        return True

    async def disconnect(self):
        return None

    async def send_order(self, symbol, direction, lots,
                          stop_loss=None, take_profit=None):
        self.send_calls.append({
            "symbol": symbol, "direction": direction, "lots": lots,
            "sl": stop_loss, "tp": take_profit,
        })
        if self.order_results:
            return self.order_results.pop(0)
        return OrderResult(success=True, ticket=777, price=4010.10)

    async def close_position_with_fill(self, ticket):
        self.close_calls.append(ticket)
        return True, 4010.0

    async def close_position(self, ticket):
        ok, _fill = await self.close_position_with_fill(ticket)
        return ok


def _write_m5(data_dir: Path, last_close: float = 4010.0) -> pd.DataFrame:
    """M5 fixture: 120 bars ending now; last close = `last_close`
    (mid-range default; below SL for the exit test)."""
    now = datetime.now(UTC).replace(tzinfo=None)
    n = 120
    idx = pd.date_range(now - timedelta(minutes=5 * (n - 1)), periods=n, freq="5min")
    closes = pd.Series([4000.0 + i * 0.1 for i in range(n)], index=idx)
    closes.iloc[-1] = last_close
    df = pd.DataFrame({
        "open": closes, "high": closes + 0.05, "low": closes - 0.05,
        "close": closes, "volume": [100.0] * n,
    })
    df.index.name = "date"
    df.to_csv(data_dir / "XAUUSD_M5.csv", header=False, float_format="%.3f")
    return df


def _make_ic1(monkeypatch, tmp_path, db, fake: FakeCTraderBridge,
              dry_run: bool = False) -> LiveTrader:
    monkeypatch.setenv("ACCOUNTS", "IC1")
    monkeypatch.setenv("ACCOUNT_TYPE_IC1", "ctrader")
    monkeypatch.setenv("ML_FILTER_ENABLED", "0")
    monkeypatch.setenv("MOCK_SPREAD_POINTS", "20")
    monkeypatch.setenv("INITIAL_EQUITY_IC1", "1000")
    monkeypatch.setenv("MT5_BRIDGE_MAX_RETRIES", "1")
    monkeypatch.setenv("MT5_BRIDGE_RETRY_DELAY", "0")
    _FAKE_STATE["bridge"] = fake
    t = LiveTrader(
        account="IC1", db_path=db, data_dir=tmp_path, dry_run=dry_run,
        risk_config=RiskConfig(risk_per_trade=0.01),
        bridge_factory=_factory,
    )
    return t


def _freeze_gate(monkeypatch, t: LiveTrader, now: datetime) -> None:
    """Freeze the gate clock (raising=False: pre-fix it is simply unused)."""
    monkeypatch.setattr(t, "_gate_now", lambda: now, raising=False)


def _force_signal(monkeypatch, t: LiveTrader, direction: str = "BUY") -> list:
    """Spy-wrapped forced actionable signal — the spy count proves the gate
    stopped the cycle BEFORE entry computation."""
    calls: list = []

    def _gen(candles):
        calls.append(candles)
        return Signal(
            signal_type=SignalType.BUY if direction == "BUY" else SignalType.SELL,
            confidence=0.65, price=4010.0,
            timestamp=datetime.now(UTC),
            indicators={"trend_alignment": 1}, regime="ranging",
        )

    monkeypatch.setattr(t, "_generate_signal", _gen)
    monkeypatch.setattr(t, "_get_calendar", lambda: [])
    return calls


def _rejected_count(db) -> int:
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT COUNT(*) FROM rejected_signals").fetchone()[0]
    finally:
        con.close()


def _open_trade(db, t: LiveTrader, direction: str = "BUY") -> int:
    return insert_live_trade(
        account_id=t.account_id,
        timestamp=datetime.now(UTC).isoformat(),
        direction=direction,
        entry_price=4000.0,
        stop_loss=3990.0,
        take_profit=4020.0,
        lot_size=0.05,
        confidence=0.65,
        regime="ranging",
        session="asian",
        strategy_id="swing-P22",
        spread_at_entry=20.0,
        ticket=777,
        db_path=db,
    )


# ─── 1. closed market → no entry, no order, no spam ────────────────────────


class TestClosedMarketBlocksEntry:
    def test_no_signal_no_order_no_rejected_spam(
        self, monkeypatch, tmp_path, farm_db, caplog, restore_bridge,
    ):
        m5 = _write_m5(tmp_path)
        fake = FakeCTraderBridge(m5=m5)
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=False)
        _freeze_gate(monkeypatch, t, SAT_NOON)  # Saturday — market shut
        sig_calls = _force_signal(monkeypatch, t, "BUY")

        with caplog.at_level(logging.WARNING, logger="metty.execution.live_trader"):
            r1 = t.run_once()
            r2 = t.run_once()

        # 0 order_send — the incident (70× MARKET_CLOSED) is impossible now
        assert fake.send_calls == [], (
            f"market closed → order_send must never fire, got {fake.send_calls}"
        )
        # 0 entry computation — the gate sits BEFORE signal generation
        assert sig_calls == [], "market closed → no entry/signal computation"
        # 0 broker-rejection rows — a closed market is not a signal rejection
        assert _rejected_count(farm_db) == 0, (
            "the gate must not spam rejected_signals — that table is for "
            "real rejections, not the closed-market echo"
        )
        assert not get_open_trades(t.account_id, farm_db), "no trade may open"
        # both cycles skip with the market_closed reason
        for r in (r1, r2):
            assert r.get("action") == "skip", f"closed market must skip, got {r}"
            assert "market_closed" in (r.get("reason") or ""), (
                f"skip reason must say market_closed, got {r}"
            )
        # ONE log line per closed episode — not one per cycle
        gate_logs = [
            r for r in caplog.records
            if "market_closed" in (r.getMessage() or "")
        ]
        assert len(gate_logs) == 1, (
            f"gate must log once per episode, got {len(gate_logs)}: "
            f"{[r.getMessage() for r in caplog.records]}"
        )


# ─── 2. open market control → orders still fire ────────────────────────────


class TestOpenMarketControl:
    def test_open_market_still_orders(self, monkeypatch, tmp_path, farm_db,
                                      restore_bridge):
        m5 = _write_m5(tmp_path)
        fake = FakeCTraderBridge(m5=m5)
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=False)
        _freeze_gate(monkeypatch, t, WED_NOON)  # Wednesday midday — open
        _force_signal(monkeypatch, t, "BUY")

        r = t.run_once()

        assert len(fake.send_calls) == 1, (
            f"open market must fire exactly one order, got {fake.send_calls}"
        )
        assert get_open_trades(t.account_id, farm_db), (
            f"open market must open the trade (got result {r})"
        )


# ─── 3. holiday latch → release at the next session ────────────────────────


class TestHolidayLatch:
    @pytest.mark.parametrize("broker_error", [
        "MARKET_CLOSED Trading is not available",
        "SYMBOL_HAS_HOLIDAY",
    ])
    def test_rejection_latches_until_next_session(
        self, monkeypatch, tmp_path, farm_db, broker_error, restore_bridge,
    ):
        m5 = _write_m5(tmp_path)
        fake = FakeCTraderBridge(m5=m5)
        fake.order_results = [OrderResult(success=False, error=broker_error)]
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=False)
        _freeze_gate(monkeypatch, t, WED_NOON)  # calendar says OPEN...
        _force_signal(monkeypatch, t, "BUY")

        # Cycle 1: calendar open, broker says closed/holiday — one real
        # rejection row is the record of what the broker actually said.
        r1 = t.run_once()
        assert r1.get("action") == "order_failed", (
            f"broker rejection must surface as order_failed, got {r1}"
        )
        assert len(fake.send_calls) == 1
        assert _rejected_count(farm_db) == 1, (
            "the ONE broker rejection stays on the record — exactly one row"
        )

        # Cycle 2: same session, latch on → NO second order fired.
        r2 = t.run_once()
        assert len(fake.send_calls) == 1, (
            "latch must hold the order path for the rest of the shut session"
        )
        assert _rejected_count(farm_db) == 1, (
            "held cycles must not add rejected rows — that is the spam"
        )
        assert "market_closed" in (r2.get("reason") or ""), (
            f"latched cycle must say market_closed, got {r2}"
        )

        # Cycle 3: inside the daily halt — still closed (edge state seen).
        _freeze_gate(monkeypatch, t, WED_HALTED)
        r3 = t.run_once()
        assert len(fake.send_calls) == 1
        assert "market_closed" in (r3.get("reason") or "")

        # Cycle 4: next session open (closed→open edge) → latch releases,
        # the order fires again, the trade opens.
        _freeze_gate(monkeypatch, t, WED_REOPEN)
        r4 = t.run_once()
        assert len(fake.send_calls) == 2, (
            f"new session must release the latch and re-fire, got "
            f"{fake.send_calls} (result {r4})"
        )
        assert get_open_trades(t.account_id, farm_db), (
            "released latch must let the trade through"
        )


# ─── 4. position management untouched while closed ─────────────────────────


class TestExitsStillManagedWhileClosed:
    def test_sl_exit_runs_and_no_new_entry(
        self, monkeypatch, tmp_path, farm_db, restore_bridge,
    ):
        # Last close 3980 < SL 3990 → the monitor must close on this cycle
        m5 = _write_m5(tmp_path, last_close=3980.0)
        fake = FakeCTraderBridge(m5=m5)
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=False)
        _freeze_gate(monkeypatch, t, SAT_NOON)  # closed market
        sig_calls = _force_signal(monkeypatch, t, "BUY")
        _open_trade(farm_db, t, "BUY")  # open BUY riding into the weekend

        r = t.run_once()

        # The exit fired at the broker (management runs BEFORE the gate)
        assert fake.close_calls, (
            "SL exit must execute while the market is closed — the gate "
            "may never touch position management"
        )
        assert not get_open_trades(t.account_id, farm_db), (
            "the SL-hit trade must be closed in DB"
        )
        # ...and the entry path stayed gated
        assert fake.send_calls == [], "no NEW order may fire while closed"
        assert sig_calls == [], "no entry computation while closed"
        assert "market_closed" in (r.get("reason") or "")


# ─── 5. feed resolution + paper-mode default ──────────────────────────────


class TestFeedResolution:
    def test_ic1_resolves_ic_calendar(self, monkeypatch, tmp_path, farm_db,
                                      restore_bridge):
        fake = FakeCTraderBridge(m5=_write_m5(tmp_path))
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=False)
        assert t._calendar_feed == "ic", (
            "IC1 (cTrader/IC Markets) must price the gate with the IC calendar"
        )

    def test_env_feed_override_wins(self, monkeypatch, tmp_path, farm_db,
                                    restore_bridge):
        monkeypatch.setenv("MARKET_CALENDAR_FEED_IC1", "exness")
        fake = FakeCTraderBridge(m5=_write_m5(tmp_path))
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=False)
        assert t._calendar_feed == "exness"

    def test_mt5_live_defaults_to_exness(self, monkeypatch, tmp_path,
                                        restore_bridge):
        # P11 WITHOUT a cTrader ACCOUNT_TYPE → MT5 bridge → Exness calendar
        p11_db = tmp_path / "p11_gate_test.db"
        init_db(p11_db)
        insert_account(
            name="P11", balance=100.0, leverage=2000,
            bridge_host="none", bridge_port=8001, signal_group="portfolio",
            db_path=p11_db,
        )
        monkeypatch.setenv("ACCOUNTS", "P11")
        monkeypatch.delenv("ACCOUNT_TYPE_P11", raising=False)
        _FAKE_STATE["bridge"] = FakeCTraderBridge(m5=_write_m5(tmp_path))
        t = LiveTrader(
            account="P11", db_path=p11_db, data_dir=tmp_path, dry_run=False,
            risk_config=RiskConfig(risk_per_trade=0.01),
            bridge_factory=_factory,
        )
        assert t._calendar_feed == "exness"

    def test_gate_off_kill_switch(self, monkeypatch, tmp_path, farm_db,
                                  restore_bridge):
        monkeypatch.setenv("MARKET_CLOSED_GATE_IC1", "0")
        fake = FakeCTraderBridge(m5=_write_m5(tmp_path))
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=False)
        assert t._market_gate_enabled is False

    def test_paper_mode_ungated_by_default(
        self, monkeypatch, tmp_path, farm_db, restore_bridge,
    ):
        """Dry-run stays ungated unless MARKET_CLOSED_GATE_PAPER=1 — the
        paper farm's league stats keep their existing weekend semantics
        (the pre-close window rules the farm; this gate rules the broker)."""
        fake = FakeCTraderBridge(m5=_write_m5(tmp_path))
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=True)
        _freeze_gate(monkeypatch, t, SAT_NOON)
        assert t._market_gate_enabled is False
        sig_calls = _force_signal(monkeypatch, t, "BUY")

        r = t.run_once()

        assert sig_calls, "paper mode default: the cycle must still run"
        assert "market_closed" not in (r.get("reason") or ""), (
            f"paper mode default must stay ungated, got {r}"
        )

    def test_paper_mode_opt_in_gates(
        self, monkeypatch, tmp_path, farm_db, restore_bridge,
    ):
        monkeypatch.setenv("MARKET_CLOSED_GATE_PAPER", "1")
        fake = FakeCTraderBridge(m5=_write_m5(tmp_path))
        t = _make_ic1(monkeypatch, tmp_path, farm_db, fake, dry_run=True)
        _freeze_gate(monkeypatch, t, SAT_NOON)
        sig_calls = _force_signal(monkeypatch, t, "BUY")

        r = t.run_once()

        assert sig_calls == [], "opted-in paper mode must gate the entry path"
        assert "market_closed" in (r.get("reason") or ""), (
            f"opted-in paper mode must say market_closed, got {r}"
        )


# ─── 6. the IC calendar lives in shared (Job 18 criterion 2) ───────────────


class TestICalendarSingleSource:
    """The engine's gate and the watchdog must read ONE calendar: the IC
    hours moved to shared/market_calendar.py (feed="ic") — nobody keeps a
    second hand-written copy."""

    def test_ic_feed_exists_and_matches_farm_opening_spec(self):
        from shared.market_calendar import market_open
        # Sat closed; Sun 23:00 open, no evening halt; Mon-Thu 22:00-23:00
        # halt; Fri closes 22:00 (21:55 last open bar) — the 23/11 dispatch.
        assert market_open(datetime(2026, 11, 21, 12, 0, tzinfo=UTC), feed="ic") is False
        assert market_open(datetime(2026, 11, 22, 22, 59, tzinfo=UTC), feed="ic") is False
        assert market_open(datetime(2026, 11, 22, 23, 0, tzinfo=UTC), feed="ic") is True
        assert market_open(datetime(2026, 11, 23, 21, 55, tzinfo=UTC), feed="ic") is True
        assert market_open(datetime(2026, 11, 23, 22, 30, tzinfo=UTC), feed="ic") is False
        assert market_open(datetime(2026, 11, 23, 23, 0, tzinfo=UTC), feed="ic") is True
        assert market_open(datetime(2026, 11, 20, 21, 55, tzinfo=UTC), feed="ic") is True
        assert market_open(datetime(2026, 11, 20, 22, 0, tzinfo=UTC), feed="ic") is False

    def test_watchdog_uses_the_shared_calendar(self):
        """farm_watchdog must delegate to shared/market_calendar.py — no
        local _ic_market_open copy (grep-level guard: the symbol is gone)."""
        import scripts.farm_watchdog as wd
        assert not hasattr(wd, "_ic_market_open"), (
            "the IC calendar moved to shared/market_calendar.py — "
            "scripts/farm_watchdog.py must not keep a copy"
        )