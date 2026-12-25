#!/usr/bin/env python3
"""PURE BET ENGINE v2 — spec-driven reversal trigger (1 position, per account).

Spec via environment:
  TRIGGER   : RSI_LT30 | RSI_GT65 | BB_HIGH | BB_LOW
  SIDE      : BUY | SELL
  H4_COND   : h4up | h4down | none
  TP_K/SL_K : TP/SL in 1-day-vol units (default 2.0 / 1.0)
  LOT       : lots (default 0.01)
Execution: trigger on the last CLOSED M5 bar -> MARKET order immediately,
TP/SL placed with the order (broker-side), time-stop closes after 288 bars
(1 trading day). One position at a time. Cost realized via live spread.
Guard: stop new entries if equity < 60% of initial. Max spread 0.60.
DB: /opt/god-port/data/purebet/<ACCT_TAG>/engine.db
"""
import asyncio
import os
import sqlite3
import sys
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
TRIGGER = os.environ.get("TRIGGER", "RSI_LT30")
SIDE = os.environ.get("SIDE", "BUY")
H4_COND = os.environ.get("H4_COND", "none")
H4_EMA = 20
VOL_BARS = 288
TIME_STOP = 288
MAX_SPREAD = 0.60
EQUITY_FLOOR_PCT = 0.60
LOOP_SEC = 45
ACCT = os.environ.get("ACCT_TAG", "r1")
ACCOUNT_ID = int(os.environ.get("ACCOUNT_ID", "0"))
DB_DIR = Path(f"/opt/god-port/data/purebet/{ACCT}")
DB = DB_DIR / "engine.db"


def log(msg):
    print(f"{datetime.now(timezone.utc).isoformat()[:19]}Z [{ACCT}] {msg}", flush=True)


def db():
    DB_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.execute(
        "CREATE TABLE IF NOT EXISTS trades ("
        "id INTEGER PRIMARY KEY, opened_at TEXT, side TEXT, trigger TEXT, "
        "entry REAL, lots REAL, tp REAL, sl REAL, closed_at TEXT, "
        "exit_reason TEXT, pnl REAL)"
    )
    c.execute("CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT)")
    return c


def open_trade(c, side, entry, tp, sl):
    c.execute(
        "INSERT INTO trades (opened_at, side, trigger, entry, lots, tp, sl) "
        "VALUES (?,?,?,?,?,?,?)",
        (datetime.now(timezone.utc).isoformat(), side, TRIGGER, entry, LOT, tp, sl),
    )
    c.commit()


def close_trade(c, reason, pnl):
    c.execute(
        "UPDATE trades SET closed_at=?, exit_reason=?, pnl=? WHERE closed_at IS NULL",
        (datetime.now(timezone.utc).isoformat(), reason, round(pnl, 2)),
    )
    c.commit()


def current_open(c):
    return c.execute(
        "SELECT id, side, entry, opened_at FROM trades WHERE closed_at IS NULL "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()


def compute(bars):
    """Indicators on CLOSED M5 bars (drop the newest, possibly forming)."""
    if len(bars) < VOL_BARS + 1:
        return None
    o, h, l, cl = (bars[k].to_numpy()[:-1] for k in ("open", "high", "low", "close"))
    c = cl
    delta = np.diff(c, prepend=c[0])
    up = np.where(delta > 0, delta, 0.0)
    dn = np.where(delta < 0, -delta, 0.0)
    au = pd.Series(up).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    ad = pd.Series(dn).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    rsi = 100 - 100 / (1 + np.divide(au, np.maximum(ad, 1e-12)))
    ma20 = pd.Series(c).rolling(20, min_periods=20).mean().to_numpy()
    sd20 = pd.Series(c).rolling(20, min_periods=20).std().to_numpy()
    bb_hi = ma20 + 2 * sd20
    bb_lo = ma20 - 2 * sd20
    vol = float(np.std(c[-VOL_BARS:]))
    if vol <= 0:
        return None
    last = -1
    fire = {
        "RSI_LT30": bool(rsi[last] < 30),
        "RSI_GT65": bool(rsi[last] > 65),
        "BB_HIGH": bool(c[last] >= bb_hi[last]),
        "BB_LOW": bool(c[last] <= bb_lo[last]),
    }[TRIGGER]
    return {"vol": vol, "fire": fire, "close": float(c[last])}


async def h4_ok(bridge) -> bool:
    if H4_COND == "none":
        return True
    h4 = await bridge.get_candles(SYMBOL, "H4", 40)
    if h4 is None or len(h4) < H4_EMA + 2:
        return False
    closes = h4["close"].to_numpy()[:-1]  # completed buckets only
    ema = pd.Series(closes).ewm(span=H4_EMA, adjust=False).mean().to_numpy()
    st = 1 if closes[-1] > ema[-1] else (-1 if closes[-1] < ema[-1] else 0)
    return (st > 0) if H4_COND == "h4up" else (st < 0)


async def cycle(bridge, c):
    info = await bridge.get_account_info()
    row = c.execute("SELECT v FROM state WHERE k='init_balance'").fetchone()
    init = float(row[0]) if row and row[0] else info.balance
    c.execute("INSERT OR REPLACE INTO state VALUES ('init_balance', ?)", (str(init),))
    c.commit()

    bars = await bridge.get_candles(SYMBOL, "M5", 400)
    ind = compute(bars) if bars is not None else None
    if ind is None:
        return
    pos = await bridge.get_positions(SYMBOL)
    t = current_open(c)

    if pos and t:
        opened = datetime.fromisoformat(t[3])
        age_min = (datetime.now(timezone.utc) - opened).total_seconds() / 60
        if age_min > TIME_STOP * 5:
            ok = await bridge.close_position(pos[0]["ticket"])
            erow = c.execute("SELECT v FROM state WHERE k='entry_balance'").fetchone()
            entry_bal = float(erow[0]) if erow and erow[0] else 0.0
            close_trade(c, "time1d", info.balance - entry_bal if entry_bal else 0.0)
            log(f"exit time1d ticket={pos[0]['ticket']} ok={ok}")
        return
    if not pos and t:
        erow = c.execute("SELECT v FROM state WHERE k='entry_balance'").fetchone()
        entry_bal = float(erow[0]) if erow and erow[0] else 0.0
        close_trade(c, "broker", info.balance - entry_bal if entry_bal else 0.0)
        log(f"closed by broker (TP/SL) pnl~{info.balance - entry_bal:+.2f}")
        return
    if not ind["fire"] or not (await h4_ok(bridge)):
        return
    if info.equity < init * EQUITY_FLOOR_PCT:
        log(f"guard: equity {info.equity:.0f} < floor — no entries")
        return
    quote = await bridge.get_quote(SYMBOL)
    if quote is None:
        ok = await bridge.subscribe_spots(SYMBOL)
        log(f"quote stale — resubscribe ok={ok}")
        await asyncio.sleep(3)
        quote = await bridge.get_quote(SYMBOL)
        if quote is None:
            log("still no quote — skip cycle")
            return
    spread = quote[1] - quote[0]
    if spread > MAX_SPREAD:
        return
    d = 1 if SIDE == "BUY" else -1
    ref = ind["close"]
    tp = ref + d * TP_K * ind["vol"]
    sl = ref - d * SL_K * ind["vol"]
    res = await bridge.send_order(SYMBOL, SIDE, LOT, stop_loss=sl, take_profit=tp)
    if res and res.success:
        c.execute("INSERT OR REPLACE INTO state VALUES ('entry_balance', ?)", (str(info.balance),))
        open_trade(c, SIDE, res.price or ref, tp, sl)
        log(f"OPEN {SIDE} {LOT} {TRIGGER} entry~{res.price or ref:.2f} tp={tp:.2f} sl={sl:.2f} vol={ind['vol']:.2f}")
    else:
        log(f"order fail: {getattr(res, 'error', 'None')}")


async def sleep_until_next_bar():
    """Wake just after each M5 bar closes — EA-grade reaction time."""
    now = datetime.now(timezone.utc)
    sec_in_bucket = (now.minute % 5) * 60 + now.second
    secs = 300 - sec_in_bucket + 2
    await asyncio.sleep(max(2, secs))


async def main():
    cfg = CTraderConfig(
        name=f"pb2-{ACCT}",
        client_id=os.environ["CTRADER_CLIENT_ID"],
        client_secret=os.environ["CTRADER_CLIENT_SECRET"],
        access_token=os.environ["CTRADER_ACCESS_TOKEN"],
        account_id=ACCOUNT_ID,
        host_type="demo",
    )
    bridge = CTraderBridge(cfg)
    c = db()
    log(f"engine2 spec={TRIGGER} {SIDE} h4={H4_COND} tp={TP_K} sl={SL_K} lot={LOT}")
    hb = 5  # first heartbeat ~1 bar in, then every ~30 min (6 bars x 5 min)
    while True:
        try:
            healthy = await bridge.health_check()
            if not healthy:
                ok = await bridge.connect()
                if not ok:
                    log("connect fail — retry")
                    await asyncio.sleep(LOOP_SEC)
                    continue
                log("reconnected — skip one cycle to let spot quotes flow")
                await asyncio.sleep(LOOP_SEC)
                continue
            await cycle(bridge, c)
            hb += 1
            if hb >= 6:
                hb = 0
                try:
                    bars = await bridge.get_candles(SYMBOL, "M5", 400)
                    cc = bars["close"].to_numpy()[:-1] if bars is not None else []
                    lastpx = float(cc[-1]) if len(cc) else float("nan")
                except Exception:
                    lastpx = float("nan")
                pos = current_open(c)
                log(f"heartbeat price={lastpx:.2f} pos={'open' if pos else 'flat'} trades={c.execute('SELECT COUNT(*) FROM trades').fetchone()[0]}")
        except Exception as exc:  # noqa: BLE001
            log(f"cycle error: {exc!r}")
            try:
                await bridge.disconnect()
            except Exception:
                pass
        await sleep_until_next_bar()


if __name__ == "__main__":
    asyncio.run(main())
