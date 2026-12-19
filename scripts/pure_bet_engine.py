#!/usr/bin/env python3
"""PURE BET ENGINE — v3 winner spec, one position, per demo account.

Spec (from cross-search winners, 23.5y splits):
  entry : flat + h4 close>EMA20 + last-4-M5-bars all down  -> BUY
          flat + h4 close<EMA20 + last-4-M5-bars all down  -> SELL
  size  : lots from env LOT (default 0.01), XAUUSD
  TP/SL : 2x / 1x rolling-288-bar close std (vol), placed with the order
  exit  : h4 state flips against position -> close at market
          (TP/SL live at broker; no local overrides)
  guard : stop new entries if equity < 60% of initial balance
DB: /opt/god-port/data/purebet/<ACCT_TAG>/engine.db (trades + state)
Run: one process per account (systemd unit pure-bet-a/b/c).
"""
import asyncio
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, "/opt/god-port-oracle")
from ctrader import CTraderBridge  # noqa: E402
from ctrader.config import CTraderConfig  # noqa: E402

SYMBOL = "XAUUSD"
LOT = float(os.environ.get("LOT", "0.01"))
TP_K = float(os.environ.get("TP_K", "2.0"))
SL_K = float(os.environ.get("SL_K", "1.0"))
H4_EMA = 20
VOL_BARS = 288
MAX_SPREAD = 0.60
EQUITY_FLOOR_PCT = 0.60
LOOP_SEC = 60
ACCT = os.environ.get("ACCT_TAG", "a")
ACCOUNT_ID = int(os.environ.get("ACCOUNT_ID", "0"))
DB_DIR = Path(f"/opt/god-port/data/purebet/{ACCT}")
DB = DB_DIR / "engine.db"


def log(msg: str) -> None:
    print(f"{datetime.now(timezone.utc).isoformat()[:19]}Z [{ACCT}] {msg}", flush=True)


def db() -> sqlite3.Connection:
    DB_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.execute(
        "CREATE TABLE IF NOT EXISTS trades ("
        "id INTEGER PRIMARY KEY, opened_at TEXT, direction TEXT, entry REAL, "
        "lots REAL, tp REAL, sl REAL, closed_at TEXT, exit_reason TEXT, pnl REAL)"
    )
    c.execute("CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT)")
    return c


def open_trade(c, d, entry, tp, sl):
    c.execute(
        "INSERT INTO trades (opened_at, direction, entry, lots, tp, sl) VALUES (?,?,?,?,?,?)",
        (datetime.now(timezone.utc).isoformat(), d, entry, LOT, tp, sl),
    )
    c.commit()


def close_trade(c, reason, pnl):
    c.execute(
        "UPDATE trades SET closed_at=?, exit_reason=?, pnl=? WHERE closed_at IS NULL",
        (datetime.now(timezone.utc).isoformat(), reason, round(pnl, 2)),
    )
    c.commit()


def current_open(c):
    row = c.execute(
        "SELECT id, direction, entry, opened_at FROM trades WHERE closed_at IS NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row


def compute(bars: pd.DataFrame):
    """Returns (vol, pattern0000_bool, h4_state) from CLOSED M5 bars."""
    c = bars["close"].to_numpy()
    if len(c) < VOL_BARS:
        return None, None, None
    vol = float(np.std(c[-VOL_BARS:]))
    o = bars["open"].to_numpy()
    bits = []
    for i in range(-4, 0):
        bits.append(1 if c[i] > o[i] else (0 if c[i] < o[i] else bits[-1] if bits else 1))
    pattern0 = all(b == 0 for b in bits)
    return vol, pattern0, c[-1]


async def h4_state(bridge) -> int:
    h4 = await bridge.get_candles(SYMBOL, "H4", 40)
    if h4 is None or len(h4) < H4_EMA + 2:
        return 0
    # drop the newest bar (possibly still forming) -> previous COMPLETED bucket only
    closes = h4["close"].to_numpy()[:-1]
    ema = pd.Series(closes).ewm(span=H4_EMA, adjust=False).mean().to_numpy()
    return 1 if closes[-1] > ema[-1] else (-1 if closes[-1] < ema[-1] else 0)


async def cycle(bridge, c) -> None:
    info = await bridge.get_account_info()
    row = c.execute("SELECT v FROM state WHERE k='init_balance'").fetchone()
    init = float(row[0]) if row and row[0] else info.balance
    c.execute("INSERT OR REPLACE INTO state VALUES ('init_balance', ?)", (str(init),))
    c.commit()

    bars = await bridge.get_candles(SYMBOL, "M5", 400)
    if bars is None or len(bars) < VOL_BARS:
        return
    vol, pattern0, last_close = compute(bars)
    if vol is None or vol <= 0:
        return
    st = await h4_state(bridge)

    pos = await bridge.get_positions(SYMBOL)
    row = current_open(c)

    # ---- exits ----
    if pos and row:
        d = 1 if row[1] == "BUY" else -1
        if st != 0 and st != d:
            ok = await bridge.close_position(pos[0]["ticket"])
            close_trade(c, "h4flip", 0.0)
            log(f"exit h4flip dir={row[1]} ticket={pos[0]['ticket']} ok={ok}")
            return
        opened = datetime.fromisoformat(row[3])
        if (datetime.now(timezone.utc) - opened).total_seconds() > 3 * 86400:
            ok = await bridge.close_position(pos[0]["ticket"])
            close_trade(c, "time3d", 0.0)
            log(f"exit time3d ticket={pos[0]['ticket']} ok={ok}")
            return
        return
    if not pos and row:
        # broker closed it (SL/TP): record with balance-based pnl
        now_bal = info.balance
        erow = c.execute("SELECT v FROM state WHERE k='entry_balance'").fetchone()
        entry_bal = float(erow[0]) if erow and erow[0] else 0.0
        pnl = (now_bal - entry_bal) if entry_bal else 0.0
        close_trade(c, "broker", pnl)
        log(f"closed by broker (SL/TP) pnl~{pnl:+.2f}")
        return

    # ---- entries ----
    if not pattern0 or st == 0:
        return
    if info.equity < init * EQUITY_FLOOR_PCT:
        log(f"guard: equity {info.equity:.0f} < floor {init * EQUITY_FLOOR_PCT:.0f} — no new entries")
        return
    spread = await bridge.get_spread(SYMBOL)
    if spread is not None and spread > MAX_SPREAD:
        return
    direction = "BUY" if st > 0 else "SELL"
    d = 1 if direction == "BUY" else -1
    entry_ref = last_close
    tp = entry_ref + d * TP_K * vol
    sl = entry_ref - d * SL_K * vol
    res = await bridge.send_order(SYMBOL, direction, LOT, stop_loss=sl, take_profit=tp)
    if res and res.success:
        c.execute("INSERT OR REPLACE INTO state VALUES ('entry_balance', ?)", (str(info.balance),))
        open_trade(c, direction, res.price or entry_ref, tp, sl)
        log(f"OPEN {direction} {LOT} entry~{res.price or entry_ref:.2f} tp={tp:.2f} sl={sl:.2f} vol={vol:.2f}")
    else:
        log(f"order fail: {getattr(res, 'error', 'None')}")


async def main() -> None:
    cfg = CTraderConfig(
        name=f"purebet-{ACCT}",
        client_id=os.environ["CTRADER_CLIENT_ID"],
        client_secret=os.environ["CTRADER_CLIENT_SECRET"],
        access_token=os.environ["CTRADER_ACCESS_TOKEN"],
        account_id=ACCOUNT_ID,
        host_type="demo",
    )
    bridge = CTraderBridge(cfg)
    c = db()
    while True:
        try:
            healthy = await bridge.health_check()
            if not healthy:
                ok = await bridge.connect()
                if not ok:
                    log("connect fail — retry in 60s")
                    await asyncio.sleep(LOOP_SEC)
                    continue
            await cycle(bridge, c)
        except Exception as exc:  # noqa: BLE001
            log(f"cycle error: {exc!r}")
            try:
                await bridge.disconnect()
            except Exception:
                pass
        await asyncio.sleep(LOOP_SEC)


if __name__ == "__main__":
    asyncio.run(main())
