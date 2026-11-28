"""CTraderConfig — env-only credentials for the cTrader Open API adapter.

The MT5 bridge pattern applies here too: credentials live in the VPS .env
(never in the repo, never in code). CTraderBridge.from_env() reads:

    CTRADER_NAME           label for this account (e.g. ctrader-demo-1)
    CTRADER_CLIENT_ID      OAuth application client id
    CTRADER_CLIENT_SECRET  OAuth application client secret
    CTRADER_ACCESS_TOKEN   per-account access token (scope=trading)
    CTRADER_REFRESH_TOKEN  OAuth refresh token (auto-refresh, 23/11 — optional
                           for connect, required for token auto-refresh)
    CTRADER_ACCOUNT_ID     ctidTraderAccountId (e.g. 6194964)
    CTRADER_HOST_TYPE      demo | live (default demo — real account 6194964
                           must stay untouched until adapter passes demo)
    CTRADER_SYMBOL         default trading symbol name (default XAUUSD)
"""

import os
from typing import Optional

from pydantic import BaseModel, Field


class CTraderConfig(BaseModel):
    """Connection + identity for one cTrader account (env-only)."""

    name: str = "ctrader"
    client_id: str = ""
    client_secret: str = ""
    access_token: str = ""
    # OAuth refresh token (auto-refresh flow, hardening 23/11): present in
    # the host .env as CTRADER_REFRESH_TOKEN. NOT required for connect —
    # is_configured deliberately excludes it (a missing refresh token
    # must not disable a perfectly valid access token).
    refresh_token: str = ""
    account_id: int = 0  # ctidTraderAccountId
    host_type: str = Field(default="demo", pattern="^(demo|live)$")
    symbol: str = "XAUUSD"
    transport_mode: str = Field(default="json", pattern="^(json|protobuf)$")

    # Timing knobs (seconds) — small enough for tests to shrink.
    request_timeout: float = 10.0
    heartbeat_interval: float = 20.0  # SDK behavior: heartbeat when idle >20s
    # Historical data rate limit: 5 req/s — pause between trendbar chunks.
    trendbar_min_interval: float = 0.2
    # Wall-clock budget for ONE get_candles trendbar fetch (all requests
    # combined). Per-request timeouts are clamped to the budget's
    # remainder inside the fetch, so a walk can never overrun into the
    # sync wrapper's request_timeout * 2 deadline (killed mid-walk =
    # zero bars, the D1 x 500 bug 20/11). Default leaves 5s headroom
    # under 2 x request_timeout = 20s.
    trendbar_fetch_budget: float = 15.0

    @property
    def is_configured(self) -> bool:
        """True when enough credentials exist to attempt a real connection."""
        return bool(self.client_id and self.client_secret and self.access_token and self.account_id)

    @property
    def is_discoverable(self) -> bool:
        """True when enough credentials exist for ACCOUNT DISCOVERY only.

        Chicken-and-egg fix (farm-opening gotcha, 23/11): is_configured
        demands account_id — but the ctidTraderAccountId is only KNOWABLE
        after connecting (GET_ACCOUNTS_BY_ACCESS_TOKEN). Discovery needs
        app credentials + access token and NOT an account id.
        """
        return bool(self.client_id and self.client_secret and self.access_token)

    @classmethod
    def from_env(cls, env: Optional[dict[str, str]] = None) -> "CTraderConfig":
        """Build config from the environment (or an injected env mapping)."""
        source = os.environ if env is None else env

        def _int(key: str) -> int:
            raw = (source.get(key) or "").strip()
            try:
                return int(raw)
            except ValueError:
                return 0

        return cls(
            name=(source.get("CTRADER_NAME") or "ctrader").strip(),
            client_id=(source.get("CTRADER_CLIENT_ID") or "").strip(),
            client_secret=(source.get("CTRADER_CLIENT_SECRET") or "").strip(),
            access_token=(source.get("CTRADER_ACCESS_TOKEN") or "").strip(),
            refresh_token=(source.get("CTRADER_REFRESH_TOKEN") or "").strip(),
            account_id=_int("CTRADER_ACCOUNT_ID"),
            host_type=(source.get("CTRADER_HOST_TYPE") or "demo").strip().lower() or "demo",
            symbol=(source.get("CTRADER_SYMBOL") or "XAUUSD").strip() or "XAUUSD",
        )

    @property
    def can_refresh(self) -> bool:
        """True when an OAuth refresh can be attempted (client app + refresh
        token). A refresh without all three can never succeed — callers
        use this to fail loud instead of firing a doomed HTTP POST."""
        return bool(self.client_id and self.client_secret and self.refresh_token)

    def redacted(self) -> dict[str, str]:
        """Human-readable summary with secrets masked (for logs/handoffs)."""
        def mask(value: str) -> str:
            if not value:
                return "<unset>"
            return f"{value[:3]}...{value[-3:]} ({len(value)} chars)"

        return {
            "name": self.name,
            "client_id": mask(self.client_id),
            "client_secret": mask(self.client_secret),
            "access_token": mask(self.access_token),
            "refresh_token": mask(self.refresh_token),
            "account_id": str(self.account_id or "<unset>"),
            "host_type": self.host_type,
            "symbol": self.symbol,
            "configured": str(self.is_configured),
        }
