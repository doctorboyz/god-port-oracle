#!/usr/bin/env python3
"""Discover cTrader accounts reachable by the current access token.

Farm-opening chicken-and-egg (23/11 hardening point 1): CTraderBridge's
connect() gate demands CTRADER_ACCOUNT_ID, but the ctidTraderAccountId is
only knowable AFTER connecting. This script runs the discovery flow — app
auth (layer 1) + GET_ACCOUNTS_BY_ACCESS_TOKEN — which needs NO account id,
so a fresh token/environment can be probed before wiring anything.

Prints ctidTraderAccountId / traderLogin / isLive / broker for every
account the token reaches. NEVER prints token values (secrets stay
env-only; output is safe for logs/handoffs).

Exit codes: 0 accounts listed (or none visible — still a healthy probe),
1 discovery failed (API/connect error), 2 not configured (missing env).

Run:  python3 scripts/ctrader_discover.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from ctrader import CTraderApiError, CTraderBridge, CTraderConfig  # noqa: E402


def format_accounts(accounts: list[dict]) -> str:
    """Human table for the discovered accounts — no secret can appear here
    (the formatter only touches the four discovery fields)."""
    if not accounts:
        return "no trading accounts visible for this access token"
    header = f"{'ctidTraderAccountId':>20}  {'traderLogin':>12}  {'live':>5}  broker"
    rows = [
        f"{a['ctidTraderAccountId']:>20}  "
        f"{str(a.get('traderLogin') or '-'):>12}  "
        f"{str(a.get('isLive') or False):>5}  {a.get('broker') or '-'}"
        for a in accounts
    ]
    return "\n".join([header, *rows])


def _load_env_file(path: Path) -> None:
    """Load the host .env (credentials never live in the repo — env-only
    pattern). Exported env WINS over the file (load_dotenv never
    overrides real env). Separate function = test seam."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(path)


def main() -> int:
    _load_env_file(_ROOT / ".env")
    config = CTraderConfig.from_env()
    if not config.is_discoverable:
        missing = [
            key for key, value in (
                ("CTRADER_CLIENT_ID", config.client_id),
                ("CTRADER_CLIENT_SECRET", config.client_secret),
                ("CTRADER_ACCESS_TOKEN", config.access_token),
            ) if not value
        ]
        print(f"ERROR: not configured — missing env: {', '.join(missing)}",
              file=sys.stderr)
        return 2
    print(f"# host: {config.host_type}  (account_id not required for discovery)")
    bridge = CTraderBridge(config)
    try:
        accounts = asyncio.run(bridge.discover_accounts())
    except CTraderApiError as exc:
        print(f"ERROR: discovery failed: {exc}", file=sys.stderr)
        return 1
    print(format_accounts(accounts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
