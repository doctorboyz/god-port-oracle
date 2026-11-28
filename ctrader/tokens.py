"""OAuth token refresh + on-volume cache for the cTrader Open API.

Hardening point 2 (farm opening 23/11): access tokens live ~30 days; the
farm's fetcher must not die silently the day the token expires. On
CH_ACCESS_TOKEN_EXPIRED the caller (scripts/paper_feed_fetcher.py — the
ONLY production consumer) refreshes via POST openapi.ctrader.com/apps/token
with grant_type=refresh_token, persists the new token to a cache file on
the feed volume, and retries the connection.

Rules (dispatch 23/11):
- Cache file permissions 0600 — it stores credentials.
- Token values are NEVER logged ("refreshed at <ts>" only).
- Refresh failure is FAIL-LOUD: the caller freezes the feed (no yfinance
  fallback, engines' stale guard blocks trading meanwhile) — never a
  silent downgrade to a dead token.
- Boot order: cache wins over env (a refreshed token must survive the
  restart that follows it).

This module never talks to the network by itself in tests: the HTTP call
is an injected seam (`http_post`), unit tests drive a fake. The default
implementation is stdlib-only (urllib — no new dependency).
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib import request as urllib_request
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

from .config import CTraderConfig
from .endpoints import EndPoints

logger = logging.getLogger(__name__)

DEFAULT_CACHE_FILENAME = "ctrader-token-cache.json"

# http_post seam contract: (url, form_dict) -> parsed-JSON dict.
# Raises on any transport/HTTP failure (the caller converts that to
# TokenRefreshError with a clean, secret-free message).
HttpPost = Callable[[str, dict[str, str]], dict[str, Any]]


class TokenRefreshError(Exception):
    """The OAuth refresh cannot produce a usable access token."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def default_cache_path(feed_dir: Path | str) -> Path:
    """Cache location on the feed volume (visible to the fetcher container)."""
    return Path(feed_dir) / DEFAULT_CACHE_FILENAME


def load_cached_token(path: Path | None) -> Optional[dict[str, Any]]:
    """Cached token payload, or None when absent/malformed.

    Malformed cache is LOUD but non-fatal: the env token still exists, and
    refusing to boot on a corrupt cache would freeze a healthy farm. The
    cache content never reaches the log (may hold credentials).
    """
    if path is None:
        return None
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("ctrader token cache unreadable (%s) — using env token", exc)
        return None
    except ValueError as exc:
        logger.warning("ctrader token cache malformed (%s) — using env token", exc)
        return None
    if not isinstance(data, dict) or not data.get("access_token"):
        logger.warning("ctrader token cache has no access_token — using env token")
        return None
    return data


def save_token_cache(
    path: Path,
    access_token: str,
    refresh_token: Optional[str] = None,
    refreshed_at: Optional[float] = None,
) -> None:
    """Persist the refreshed token 0600, atomically (tmp + replace).

    The file is created with 0600 from the first byte (os.open with mode,
    not chmod-after-write — no window where the token sits world-readable).
    Never logs token values.
    """
    payload = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "refreshed_at": float(refreshed_at if refreshed_at is not None else time.time()),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    data = json.dumps(payload, indent=2) + "\n"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data.encode())
    finally:
        os.close(fd)
    os.replace(tmp, path)  # atomic — a crash never leaves a half-written cache


def _default_http_post(url: str, form: dict[str, str]) -> dict[str, Any]:
    """stdlib-only POST (form-encoded) returning the parsed JSON body."""
    body = urlencode(form).encode()
    req = urllib_request.Request(
        url, data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib_request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def refresh_access_token(
    config: CTraderConfig,
    http_post: Optional[HttpPost] = None,
) -> dict[str, Any]:
    """Exchange the refresh token for a fresh access token.

    Returns {"access_token", "refresh_token" (may be None — backend keeps
    the old one), "expires_in" (optional), "refreshed_at": epoch}.

    Failures raise TokenRefreshError with a SECRET-FREE reason (HTTP
    status / field name — never the token values, never the raw body,
    which could embed echoes of what we sent). The caller freezes the
    feed on failure: no fallback, no retry loop here.
    """
    if not config.can_refresh:
        raise TokenRefreshError(
            "no refresh token configured (CTRADER_REFRESH_TOKEN) — "
            "cannot auto-refresh"
        )
    form = {
        "grant_type": "refresh_token",
        "refresh_token": config.refresh_token,
        "client_id": config.client_id,
        "client_secret": config.client_secret,
    }
    post = http_post if http_post is not None else _default_http_post
    try:
        response = post(EndPoints.TOKEN_URI, form)
    except HTTPError as exc:
        raise TokenRefreshError(f"token endpoint returned HTTP {exc.code}") from exc
    except (URLError, OSError) as exc:
        raise TokenRefreshError(f"token endpoint unreachable: {exc}") from exc
    except ValueError as exc:
        raise TokenRefreshError(f"token endpoint response not JSON: {exc}") from exc
    if not isinstance(response, dict):
        raise TokenRefreshError("token endpoint response is not a JSON object")
    access_token = str(response.get("access_token") or "").strip()
    if not access_token:
        # Body could echo our request (incl. secrets) — never log it raw.
        raise TokenRefreshError("token endpoint response carried no access_token")
    new_refresh = str(response.get("refresh_token") or "").strip() or None
    return {
        "access_token": access_token,
        "refresh_token": new_refresh,
        "expires_in": response.get("expires_in"),
        "refreshed_at": time.time(),
    }


__all__ = [
    "DEFAULT_CACHE_FILENAME",
    "HttpPost",
    "TokenRefreshError",
    "default_cache_path",
    "load_cached_token",
    "refresh_access_token",
    "save_token_cache",
]
