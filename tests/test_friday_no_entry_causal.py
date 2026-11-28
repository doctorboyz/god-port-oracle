"""Causal proof tests — Job 21 (B): Friday no-entry cutoff before the close.

Evidence (Hermes weekly report 28/11, VPS bet_bets): the bet engine's last
bet entered 2026-11-27T19:45:53 UTC — minutes before the Friday close —
paying the spread (-$0.2/oz) with essentially no bars left before the
weekend. Tail-of-Friday entries are pure spread churn: they cannot resolve
before the market shuts and ride the weekend gap instead.

Hypothesized cause
------------------
Neither the bet engine nor the live engines consult the Friday close when
OPENING positions — the paper farm's flat cutoff (WEEKEND_PRECLOSE 20:30,
dry-run only) is a fixed wall-clock hh:mm inherited from the exness era,
and the bet engine / live engines have no Friday cutoff at all.

Fix under test (Job 21, 2026-11-28)
-----------------------------------
1. shared/market_calendar.py gains ``friday_no_entry_active(t, feed,
   lead_minutes)``: True inside Friday's no-entry window [close − lead,
   end of Friday], per ERA, from the ONE shared calendar (close constants
   cme=16:00 Chicago local, exness=21:00 UTC, ic=22:00 UTC — Job 21
   extends the existing constants, it does NOT re-derive them anywhere).
2. scripts/bet_engine.py blocks NEW BETS inside the window (entry only —
   resolution of open bets never consults it). Lead minutes configurable
   per era: FRIDAY_NO_ENTRY_MINUTES_{FEED} > FRIDAY_NO_ENTRY_MINUTES,
   default 60, <=0 disables. Calendar feed: MARKET_CALENDAR_FEED env >
   the fetcher's era marker (ctrader → ic, exness → exness) > exness.
3. metty/execution/live_trader.py blocks NEW ENTRIES inside the same
   window right after the Job 18 market gate — BEFORE signal generation
   (one log per Friday episode, zero rejected_signals rows — a policy
   skip, not a rejection), for LIVE and PAPER alike; open-position
   management runs before it and is untouched.

Causal proofs
-------------
- IC era, Friday 21:35 UTC (default 60 → cutoff 21:00, close 22:00):
  bet engine opens NO bet on a firing signal; live IC1 sends NO order and
  computes NO signal; the skip logs ONCE per episode.
- Before the cutoff (20:55): both engines still open — control.
- Brief scenario at knob 145 (cutoff exactly 19:35): 19:35 blocked,
  19:34 allowed — the lead is configurable per era.
- Open bet inside the window: resolution STILL advances (SL resolves by
  bars); open live position in the window: SL exit STILL executes.
- Paper farm engine (dry-run, exness feed): 20:15 Friday blocked — before
  the pre-close wall (20:30), the era gate covers the gap preclose misses.

This file FAILS (RED) before the fix, PASSES (GREEN) after.
"""

from __future__ import annotations

import logging
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from broky.bet import store  # noqa: E402
from broky.bet.contract import BetGeometry, open_bet  # noqa: E402
from broky.bet.engine import CellSpec  # noqa: E402
from metty.core.db import get_open_trades, init_db, insert_account, insert_live_trade  # noqa: E402
from metty.core.models import OrderResult  # noqa: E402
from metty.execution.live_trader import LiveTrader, RiskConfig  # noqa: E402
from shared.market_calendar import friday_no_entry_active  # noqa: E402
from shared.models import Signal, SignalType  # noqa: E402
from scripts import bet_engine  # noqa: E402

UTC = timezone.utc

# Fixed absolute instants. 2026-11-27 is a FRIDAY. IC era (winter UTC):
# Friday last bar opens 21:55, weekend from 22:00 → close = 22:00 UTC.
FRI = datetime(2026, 11, 27, tzinfo=UTC)
FRI_1934 = datetime(2026, 11, 27, 19, 34, tzinfo=UTC)
FRI_1935 = datetime(2026, 11, 27, 19, 35, tzinfo=UTC)
FRI_2015 = datetime(2026, 11, 27, 20, 15, tzinfo=UTC)
FRI_2055 = datetime(2026, 11, 27, 20, 55, tzinfo=UTC)
FRI_2135 = datetime(2026, 11, 27, 21, 35, tzinfo=UTC)
FRI_2200 = datetime(2026, 11, 27, 22, 0, tzinfo=UTC)
SAT_1200 = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
WED_1200 = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


# ─── 1. shared calendar window (per era, from the ONE calendar) ───────────


class TestCalendarFridayNoEntryWindow:
    def test_ic_default_60_blocks_from_2100(self):
        # 21:00 (cutoff 22:00 − 60) .. end of Friday — inclusive at the cutoff
        assert friday_no_entry_active(FRI_2135, feed="ic") is True
        assert friday_no_entry_active(FRI_2200, feed="ic") is True
        assert friday_no_entry_active(FRI_2055, feed="ic") is False

    def test_ic_brief_scenario_knob_145(self):
        # cutoff 22:00 − 145 min = exactly 19:35 → the brief's scenario
        assert friday_no_entry_active(
            FRI_1935, feed="ic", lead_minutes=145,
        ) is True
        assert friday_no_entry_active(
            FRI_1934, feed="ic", lead_minutes=145,
        ) is False

    def test_exness_cutoff_2000(self):
        # exness close 21:00 UTC → default cutoff 20:00
        assert friday_no_entry_active(FRI_2015, feed="exness") is True
        assert friday_no_entry_active(
            datetime(2026, 11, 27, 19, 55, tzinfo=UTC), feed="exness",
        ) is False

    def test_cme_chicago_local_cutoff(self):
        # CME Friday close 16:00 America/Chicago (winter CST = UTC−6):
        # cutoff 15:00 local = 21:00 UTC
        assert friday_no_entry_active(
            datetime(2026, 11, 27, 21, 30, tzinfo=UTC), feed="cme",
        ) is True
        assert friday_no_entry_active(
            datetime(2026, 11, 27, 20, 55, tzinfo=UTC), feed="cme",
        ) is False

    def test_non_friday_never_blocked(self):
        assert friday_no_entry_active(SAT_1200, feed="ic") is False
        assert friday_no_entry_active(WED_1200, feed="ic") is False

    def test_zero_or_negative_lead_disables(self):
        assert friday_no_entry_active(FRI_2135, feed="ic", lead_minutes=0) is False
        assert friday_no_entry_active(FRI_2135, feed="ic", lead_minutes=-5) is False


# ─── 2. bet engine: entry blocked, resolution free ────────────────────────


class _FakeFeed:
    """TickFeed stand-in whose mid is always available."""

    def __init__(self) -> None:
        self.ticks_calls: list[int] = []

    def mid(self) -> float:
        return 4010.10

    def ticks_since(self, from_epoch: int):
        self.ticks_calls.append(from_epoch)
        return None


def _m5_ending(last_bar: datetime, breakout: bool = True) -> pd.DataFrame:
    """100 closed M5 bars ending ON `last_bar`; last bar breakout-fires.

    Naive index — production parses the feed CSV without tz. Family B
    (breakout) fires BUY when the last close strictly exceeds the prior
    bars' max high — quiet 4000.00 bars, then a 4010.00 close.
    """
    last_bar = last_bar.replace(tzinfo=None)
    n = 100
    idx = pd.date_range(
        last_bar - timedelta(minutes=5 * (n - 1)), periods=n, freq="5min",
    )
    closes = pd.Series([4000.0 + (i % 7) * 0.1 for i in range(n)], index=idx)
    highs = closes + 0.3
    lows = closes - 0.3
    if breakout:
        closes.iloc[-1] = 4010.00
        highs.iloc[-1] = 4010.50
        lows.iloc[-1] = 4009.50
    df = pd.DataFrame({
        "open": closes, "high": highs, "low": lows, "close": closes,
        "volume": [100.0] * n,
    })
    return df


def _spec() -> CellSpec:
    return CellSpec(
        cell_id="BET-B6", family="B",
        geometry=BetGeometry(tp_dist=6.0, sl_dist=12.0),
        seed_balance=1000.0, risk_fraction=0.015,
        spread_cost_per_oz=0.20, gate=None,
    )


@pytest.fixture()
def bet_db(tmp_path):
    conn = store.connect(tmp_path / f"bet-{uuid.uuid4().hex[:8]}.db")
    store.seed_cells(conn, [_spec()])
    return conn


def _bet_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM bet_bets").fetchone()[0]


class TestBetEngineFridayNoEntry:
    def test_window_blocks_new_bet(
        self, monkeypatch, bet_db, caplog,
    ):
        monkeypatch.setenv("MARKET_CALENDAR_FEED", "ic")
        monkeypatch.setattr(bet_engine, "_now_utc", lambda: FRI_2135.replace(tzinfo=None))
        m5 = _m5_ending(FRI_2135 - timedelta(minutes=5))  # last bar 21:30
        feed = _FakeFeed()
        last_signal_bar: dict = {}

        with caplog.at_level(logging.INFO, logger="bet_engine"):
            bet_engine.try_open_bet(bet_db, _spec(), m5, feed, last_signal_bar)

        # the signal DID fire (control below proves the fixture) — the gate
        # must swallow it: no bet row, no last-bar mark
        assert _bet_count(bet_db) == 0, (
            "friday no-entry window must block new bets — a tail-of-Friday "
            "bet pays the spread and rides the weekend"
        )
        assert last_signal_bar == {}, "blocked signal must not mark the bar"
        skips = [
            r for r in caplog.records
            if "friday no-entry" in (r.getMessage() or "")
        ]
        assert skips, "the block must be auditable in the log"

    def test_before_cutoff_still_opens(self, monkeypatch, bet_db):
        monkeypatch.setenv("MARKET_CALENDAR_FEED", "ic")
        monkeypatch.setattr(bet_engine, "_now_utc", lambda: FRI_2055.replace(tzinfo=None))
        m5 = _m5_ending(FRI_2055 - timedelta(minutes=5))  # last bar 20:50
        last_signal_bar: dict = {}
        bet_engine.try_open_bet(bet_db, _spec(), m5, _FakeFeed(), last_signal_bar)
        assert _bet_count(bet_db) == 1, (
            "before the cutoff the same signal must still open — the gate "
            "guards ONLY the tail of Friday"
        )

    def test_brief_scenario_knob_145_blocks_1935(self, monkeypatch, bet_db):
        monkeypatch.setenv("MARKET_CALENDAR_FEED", "ic")
        monkeypatch.delenv("FRIDAY_NO_ENTRY_MINUTES", raising=False)
        monkeypatch.setenv("FRIDAY_NO_ENTRY_MINUTES", "145")
        monkeypatch.setattr(bet_engine, "_now_utc", lambda: FRI_1935.replace(tzinfo=None))
        m5 = _m5_ending(FRI_1935 - timedelta(minutes=5))
        bet_engine.try_open_bet(bet_db, _spec(), m5, _FakeFeed(), {})
        assert _bet_count(bet_db) == 0, "19:35 with lead 145 (cutoff 19:35) must block"

    def test_knob_per_era_overrides_global(self, monkeypatch, bet_db):
        monkeypatch.setenv("MARKET_CALENDAR_FEED", "ic")
        monkeypatch.setenv("FRIDAY_NO_ENTRY_MINUTES", "10")     # cutoff 21:50
        monkeypatch.setenv("FRIDAY_NO_ENTRY_MINUTES_IC", "145")  # cutoff 19:35
        monkeypatch.setattr(bet_engine, "_now_utc", lambda: FRI_1935.replace(tzinfo=None))
        m5 = _m5_ending(FRI_1935 - timedelta(minutes=5))
        bet_engine.try_open_bet(bet_db, _spec(), m5, _FakeFeed(), {})
        assert _bet_count(bet_db) == 0, (
            "the per-era knob must win over the global one"
        )

    def test_zero_minutes_disables_the_gate(self, monkeypatch, bet_db):
        monkeypatch.setenv("MARKET_CALENDAR_FEED", "ic")
        monkeypatch.setenv("FRIDAY_NO_ENTRY_MINUTES", "0")
        monkeypatch.setattr(bet_engine, "_now_utc", lambda: FRI_2135.replace(tzinfo=None))
        m5 = _m5_ending(FRI_2135 - timedelta(minutes=5))
        bet_engine.try_open_bet(bet_db, _spec(), m5, _FakeFeed(), {})
        assert _bet_count(bet_db) == 1, "lead 0 = kill switch — entries resume"

    def test_open_bet_resolution_not_locked(self, monkeypatch, bet_db):
        """A bet opened BEFORE the window still resolves DURING it."""
        monkeypatch.setenv("MARKET_CALENDAR_FEED", "ic")
        monkeypatch.setattr(bet_engine, "_now_utc", lambda: FRI_2135.replace(tzinfo=None))
        spec = _spec()
        entry_ts = FRI_2135.replace(tzinfo=None) - timedelta(minutes=10)  # 21:25
        bet = open_bet(
            cell_id=spec.cell_id, direction="BUY",
            signal_ts=entry_ts - timedelta(minutes=5), entry_ts=entry_ts,
            entry_price=4010.0, geometry=spec.geometry,
            risk_amount=15.0, spread_cost_per_oz=spec.spread_cost_per_oz,
        )
        bet_id = store.insert_bet(bet_db, bet)
        row = store.get_open_bet(bet_db, spec.cell_id)
        assert row is not None and row["id"] == bet_id

        # bar AFTER entry hits SL 3998 (4010 − 12)
        m5 = _m5_ending(FRI_2135.replace(tzinfo=None) - timedelta(minutes=5))
        m5.loc[m5.index[-1], "low"] = 3990.0

        resolved = bet_engine.resolve_open_bet(bet_db, spec, row, m5, _FakeFeed())
        assert resolved is True, "SL inside the window must still resolve"
        assert store.get_open_bet(bet_db, spec.cell_id) is None


# ─── 3. live/farm engines: entry blocked, exit free ────────────────────────
# Harness mirrors tests/test_market_closed_gate_causal.py (Job 18).


_FAKE_STATE: dict = {}


def _factory(mt5_config):  # noqa: ANN001
    return _FAKE_STATE["bridge"]


class FakeCTraderBridge:
    def __init__(self, m5: pd.DataFrame | None = None) -> None:
        self._m5 = m5
        self.send_calls: list[dict] = []
        self.close_calls: list[int] = []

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
        return OrderResult(success=True, ticket=777, price=4010.10)

    async def close_position_with_fill(self, ticket):
        self.close_calls.append(ticket)
        return True, 4010.0

    async def close_position(self, ticket):
        ok, _fill = await self.close_position_with_fill(ticket)
        return ok


@pytest.fixture()
def restore_bridge():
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


def _write_m5(data_dir: Path, last_close: float = 4010.0) -> pd.DataFrame:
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


@pytest.fixture()
def engine_db(tmp_path):
    db = tmp_path / "friday_gate_test.db"
    init_db(db)
    insert_account(
        name="IC1", balance=1000.0, leverage=2000,
        bridge_host="none", bridge_port=8001, signal_group="portfolio",
        db_path=db,
    )
    return db


def _make_ic1(monkeypatch, tmp_path, db, fake: FakeCTraderBridge,
              dry_run: bool = False, feed: str = "ic") -> LiveTrader:
    monkeypatch.setenv("ACCOUNTS", "IC1")
    monkeypatch.setenv("ACCOUNT_TYPE_IC1", "ctrader")
    monkeypatch.setenv("MARKET_CALENDAR_FEED", feed)
    monkeypatch.setenv("ML_FILTER_ENABLED", "0")
    monkeypatch.setenv("MOCK_SPREAD_POINTS", "20")
    monkeypatch.setenv("INITIAL_EQUITY_IC1", "1000")
    monkeypatch.setenv("MT5_BRIDGE_MAX_RETRIES", "1")
    monkeypatch.setenv("MT5_BRIDGE_RETRY_DELAY", "0")
    monkeypatch.delenv("FRIDAY_NO_ENTRY_MINUTES", raising=False)
    monkeypatch.delenv("FRIDAY_NO_ENTRY_MINUTES_IC", raising=False)
    _FAKE_STATE["bridge"] = fake
    return LiveTrader(
        account="IC1", db_path=db, data_dir=tmp_path, dry_run=dry_run,
        risk_config=RiskConfig(risk_per_trade=0.01),
        bridge_factory=_factory,
    )


def _freeze_gate(monkeypatch, t: LiveTrader, now: datetime) -> None:
    monkeypatch.setattr(t, "_gate_now", lambda: now, raising=False)


def _force_signal(monkeypatch, t: LiveTrader, direction: str = "BUY") -> list:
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


class TestLiveTraderFridayNoEntry:
    def test_window_blocks_order_and_signal(
        self, monkeypatch, tmp_path, engine_db, caplog, restore_bridge,
    ):
        m5 = _write_m5(tmp_path)
        fake = FakeCTraderBridge(m5=m5)
        t = _make_ic1(monkeypatch, tmp_path, engine_db, fake, dry_run=False)
        _freeze_gate(monkeypatch, t, FRI_2135)  # Friday 21:35 — IC window
        sig_calls = _force_signal(monkeypatch, t, "BUY")

        with caplog.at_level(logging.WARNING, logger="metty.execution.live_trader"):
            r1 = t.run_once()
            r2 = t.run_once()

        assert fake.send_calls == [], "window must block order_send entirely"
        assert sig_calls == [], "window must sit BEFORE entry computation"
        assert not get_open_trades(t.account_id, engine_db), "no trade may open"
        for r in (r1, r2):
            assert r.get("action") == "skip"
            assert "friday_no_entry" in (r.get("reason") or ""), (
                f"skip reason must name the friday gate, got {r}"
            )
        gate_logs = [
            r for r in caplog.records
            if "friday_no_entry" in (r.getMessage() or "").lower()
        ]
        assert len(gate_logs) == 1, (
            f"one log per episode, not per cycle — got "
            f"{[r.getMessage() for r in caplog.records]}"
        )

    def test_before_cutoff_still_orders(self, monkeypatch, tmp_path, engine_db,
                                        restore_bridge):
        m5 = _write_m5(tmp_path)
        fake = FakeCTraderBridge(m5=m5)
        t = _make_ic1(monkeypatch, tmp_path, engine_db, fake, dry_run=False)
        _freeze_gate(monkeypatch, t, FRI_2055)  # before the 21:00 cutoff
        _force_signal(monkeypatch, t, "BUY")

        r = t.run_once()

        assert len(fake.send_calls) == 1, (
            f"before the cutoff the same signal must order — got {fake.send_calls}"
        )
        assert r.get("action") != "skip" or "friday_no_entry" not in (r.get("reason") or "")

    def test_open_position_exit_still_runs_in_window(
        self, monkeypatch, tmp_path, engine_db, restore_bridge,
    ):
        m5 = _write_m5(tmp_path, last_close=3985.0)  # below SL 3990
        fake = FakeCTraderBridge(m5=m5)
        t = _make_ic1(monkeypatch, tmp_path, engine_db, fake, dry_run=False)
        _freeze_gate(monkeypatch, t, FRI_2135)
        _force_signal(monkeypatch, t, "BUY")
        insert_live_trade(
            account_id=t.account_id,
            timestamp=datetime.now(UTC).isoformat(),
            direction="BUY", entry_price=4000.0,
            stop_loss=3990.0, take_profit=4020.0,
            lot_size=0.05, confidence=0.65, regime="ranging",
            session="asian", strategy_id="swing-P22",
            spread_at_entry=20.0, ticket=4242, db_path=engine_db,
        )

        t.run_once()

        assert fake.close_calls == [4242], (
            "management runs BEFORE the gate — an open position's SL exit "
            "must still execute inside the window"
        )
        assert fake.send_calls == [], "while no NEW entry may open"

    def test_paper_opt_in_gated_before_preclose_wall(
        self, monkeypatch, tmp_path, engine_db, restore_bridge,
    ):
        """Paper farm opts IN (FRIDAY_NO_ENTRY_GATE_PAPER=1): 20:15 Friday,
        exness feed — BEFORE the 20:30 preclose wall. The era-calibrated
        gate then covers the stretch preclose misses."""
        monkeypatch.setenv("FRIDAY_NO_ENTRY_GATE_PAPER", "1")
        m5 = _write_m5(tmp_path)
        fake = FakeCTraderBridge(m5=m5)
        t = _make_ic1(monkeypatch, tmp_path, engine_db, fake,
                      dry_run=True, feed="exness")
        _freeze_gate(monkeypatch, t, FRI_2015)  # exness cutoff 20:00
        _force_signal(monkeypatch, t, "BUY")

        r = t.run_once()

        assert not get_open_trades(t.account_id, engine_db), (
            "opted-in paper engines must be held inside the window — no "
            "trade may open"
        )
        assert "friday_no_entry" in (r.get("reason") or ""), (
            f"expected the era-gate skip, got {r}"
        )

    def test_paper_default_stays_ungated_preclose_owns_fridays(
        self, monkeypatch, tmp_path, engine_db, restore_bridge,
    ):
        """Default (no opt-in): paper behavior unchanged — the pre-close
        wall (WEEKEND_PRECLOSE 20:30) owns paper Fridays, exactly as
        before Job 21 (mirror of Job 18's paper-default for the market
        gate). 20:15 is before the wall → the entry still goes through."""
        monkeypatch.delenv("FRIDAY_NO_ENTRY_GATE_PAPER", raising=False)
        m5 = _write_m5(tmp_path)
        fake = FakeCTraderBridge(m5=m5)
        t = _make_ic1(monkeypatch, tmp_path, engine_db, fake,
                      dry_run=True, feed="exness")
        _freeze_gate(monkeypatch, t, FRI_2015)  # before the 20:30 wall
        _force_signal(monkeypatch, t, "BUY")

        r = t.run_once()

        # paper entries record a dry-run trade (no broker send) — the
        # control is the trade OPENING, not send_calls
        assert get_open_trades(t.account_id, engine_db), (
            "paper default must keep trading before the pre-close wall — "
            f"Job 21 changes LIVE engines (and the bet engine), not the "
            f"paper farm's own weekend policy; got {r}"
        )