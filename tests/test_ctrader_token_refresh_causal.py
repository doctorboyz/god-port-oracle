"""Causal proof: token auto-refresh keeps the fetcher alive past token death.

Farm-opening gotcha (dispatch 23/11, point 2): cTrader access tokens live
~30 days; the fetcher's CH_ACCESS_TOKEN_EXPIRED path froze the feed until a
human refreshed by hand. The flow pinned here (mock transport + mock HTTP,
zero network):

1. RED core: an expired-token connect triggers ONE OAuth refresh
   (grant_type=refresh_token with client_id/secret/refresh_token), the
   new token is PERSISTED to the cache file (0600) and the retry connects
   with the NEW token on the wire.
2. Cache wins over env at boot: a feed constructed with a cache present
   uses the cached access token, not the env one.
3. Refresh failure (or no refresh token configured) freezes the feed
   fail-loud — no fallback, and zero further wire traffic.
4. The refresh failure message never carries token values.
5. ctrader.tokens unit surface: cache save/load round-trip, malformed
   cache is loud-but-nonfatal, HTTP error → secret-free TokenRefreshError.
"""

from __future__ import annotations

import logging
import stat

import pytest

from ctrader.tokens import (
    TokenRefreshError,
    default_cache_path,
    load_cached_token,
    refresh_access_token,
    save_token_cache,
)

import scripts.paper_feed_fetcher as pff
from ctrader import messages as msg

from tests.test_ctrader_bridge import FakeTransport, make_config
from tests.test_paper_feed_ctrader_causal import (
    _connected_transport,
    _wire_bars,
)


def _refreshable_config(**overrides) -> "pff.CTraderConfig":
    base = dict(refresh_token="test-refresh-token")
    base.update(overrides)
    return make_config(**base)


def _expired_then_ok_transport(bars_start="2026-11-23 02:00") -> FakeTransport:
    """Account auth answers EXPIRED once, then succeeds (default replies)."""
    transport = _connected_transport()
    from tests.test_ctrader_bridge import error_res
    transport.replies[msg.ACCOUNT_AUTH_REQ] = [
        error_res("CH_ACCESS_TOKEN_EXPIRED", "access token expired"),
    ]
    _wire_bars(transport, bars_start, 3)
    return transport


class TestTokenRefreshUnit:
    def test_cache_round_trip_and_permissions(self, tmp_path):
        path = default_cache_path(tmp_path)
        save_token_cache(path, "NEW-ACCESS", "NEW-REFRESH", refreshed_at=123.5)

        assert path.name == "ctrader-token-cache.json"
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o600, f"cache holds credentials — found {oct(mode)}"
        cached = load_cached_token(path)
        assert cached["access_token"] == "NEW-ACCESS"
        assert cached["refresh_token"] == "NEW-REFRESH"
        assert cached["refreshed_at"] == 123.5
        tmp_mode = stat.S_IMODE((tmp_path / "ctrader-token-cache.json.tmp").stat().st_mode) \
            if (tmp_path / "ctrader-token-cache.json.tmp").exists() else None
        assert tmp_mode is None, "tmp file must be replaced away (atomic)"

    def test_missing_cache_returns_none(self, tmp_path):
        assert load_cached_token(default_cache_path(tmp_path)) is None

    def test_malformed_cache_is_loud_but_nonfatal(self, tmp_path, caplog):
        path = default_cache_path(tmp_path)
        path.write_text("{not-json")
        caplog.set_level("WARNING")
        assert load_cached_token(path) is None, "env token still usable"
        assert "malformed" in caplog.text

    def test_refresh_success_shape(self):
        def fake_post(url, form):
            assert url == "https://openapi.ctrader.com/apps/token"
            assert form["grant_type"] == "refresh_token"
            assert form["refresh_token"] == "test-refresh-token"
            assert form["client_id"] == "test-client-id"
            assert form["client_secret"] == "test-client-secret"
            return {"access_token": "NEW-ACCESS", "refresh_token": "ROTATED",
                    "expires_in": 2592000}

        payload = refresh_access_token(_refreshable_config(), http_post=fake_post)
        assert payload["access_token"] == "NEW-ACCESS"
        assert payload["refresh_token"] == "ROTATED"
        assert payload["expires_in"] == 2592000
        assert payload["refreshed_at"] > 0

    def test_refresh_without_refresh_token_refuses_before_http(self):
        with pytest.raises(TokenRefreshError) as exc:
            refresh_access_token(make_config(), http_post=lambda *a: pytest.fail(
                "no refresh token configured — the HTTP call must never fire"))
        assert "CTRADER_REFRESH_TOKEN" in exc.value.reason

    @pytest.mark.parametrize("failure", [
        {"status": 400},  # HTTPError
        {"body": "not json"},  # non-JSON
        {"json": {"error": "invalid_grant"}},  # no access_token
        {"json": {"access_token": ""}},  # empty access_token
    ])
    def test_refresh_failures_are_secret_free(self, failure):
        from urllib.error import HTTPError
        import io

        def fake_post(url, form):
            if "status" in failure:
                raise HTTPError(url, failure["status"], "Bad Request", {},
                                io.BytesIO(b"error body"))
            if "body" in failure:
                raise ValueError("expecting value")
            return failure["json"]

        with pytest.raises(TokenRefreshError) as exc:
            refresh_access_token(_refreshable_config(), http_post=fake_post)
        msg_text = exc.value.reason
        assert "test-refresh-token" not in msg_text
        assert "test-client-secret" not in msg_text
        assert "test-client-id" not in msg_text


class TestFeedRefreshFlow:
    def test_expired_token_refreshes_and_retries_with_new_token(
        self, tmp_path, caplog,
    ):
        caplog.set_level(logging.INFO)
        transport = _expired_then_ok_transport()
        config = _refreshable_config()
        cache = default_cache_path(tmp_path)

        def fake_refresh(cfg):
            assert cfg is config, "the refresh must price the CURRENT config"
            return {"access_token": "NEW-ACCESS", "refresh_token": None,
                    "refreshed_at": 1795500000.0}

        feed = pff.CTraderFeed(config, transport=transport,
                                token_cache_path=cache, token_refresh=fake_refresh)
        df = feed.fetch("M5", 3)

        assert df is not None and len(df) == 3, "retry must deliver real bars"
        assert feed._auth_dead is False
        # The RETRY carried the refreshed token on the wire
        auth_reqs = transport.sent_of(msg.ACCOUNT_AUTH_REQ)
        assert len(auth_reqs) == 2, "exactly one expired connect + one retry"
        assert auth_reqs[0].payload["accessToken"] == "test-access-token"
        assert auth_reqs[1].payload["accessToken"] == "NEW-ACCESS"
        # Persisted for the next boot, 0600
        cached = load_cached_token(cache)
        assert cached["access_token"] == "NEW-ACCESS"
        assert stat.S_IMODE(cache.stat().st_mode) == 0o600
        assert "NEW-ACCESS" not in caplog.text, "token values never logged"
        assert "refreshed at" in caplog.text

    def test_cache_wins_over_env_at_boot(self, tmp_path, caplog):
        caplog.set_level(logging.INFO)
        cache = default_cache_path(tmp_path)
        save_token_cache(cache, "CACHED-ACCESS", "CACHED-REFRESH", refreshed_at=1.0)

        feed = pff.CTraderFeed(_refreshable_config(), token_cache_path=cache)

        assert feed._config.access_token == "CACHED-ACCESS"
        assert feed._config.refresh_token == "CACHED-REFRESH"
        assert "CACHED-ACCESS" not in caplog.text, "token values never logged"
        assert "cached access token" in caplog.text

    def test_no_refresh_token_freezes_loud(self, caplog):
        transport = _expired_then_ok_transport()
        feed = pff.CTraderFeed(make_config(), transport=transport,
                               token_refresh=lambda cfg: pytest.fail(
                                   "no refresh configured — HTTP must never fire"))
        caplog.set_level("ERROR")

        assert feed.fetch("M5", 3) is None
        assert feed._auth_dead is True
        assert "CH_ACCESS_TOKEN_EXPIRED" in caplog.text
        assert "CTRADER_REFRESH_TOKEN" in caplog.text, "remediation must be named"
        sent_after = len(transport.sent_messages)
        assert feed.fetch("M5", 3) is None
        assert len(transport.sent_messages) == sent_after, "frozen = no wire traffic"

    def test_failed_refresh_freezes_loud_without_secrets(self, tmp_path, caplog):
        transport = _expired_then_ok_transport()
        cache = default_cache_path(tmp_path)

        def failing_refresh(cfg):
            raise TokenRefreshError("token endpoint returned HTTP 400")

        feed = pff.CTraderFeed(_refreshable_config(), transport=transport,
                               token_cache_path=cache, token_refresh=failing_refresh)
        caplog.set_level("ERROR")

        assert feed.fetch("M5", 3) is None
        assert feed._auth_dead is True
        assert "HTTP 400" in caplog.text
        assert "test-refresh-token" not in caplog.text
        assert "test-client-secret" not in caplog.text
        assert not cache.exists(), "a failed refresh must not persist anything"

    def test_other_auth_dead_codes_do_not_attempt_refresh(self, caplog):
        transport = _connected_transport()
        from tests.test_ctrader_bridge import error_res
        transport.replies[msg.ACCOUNT_AUTH_REQ] = [
            error_res("CH_ACCESS_TOKEN_INVALID", "token invalid"),
        ]
        config = _refreshable_config()
        feed = pff.CTraderFeed(config, transport=transport,
                               token_refresh=lambda cfg: pytest.fail(
                                   "CH_ACCESS_TOKEN_INVALID is not curable by refresh"))
        caplog.set_level("ERROR")

        assert feed.fetch("M5", 3) is None
        assert feed._auth_dead is True
        assert "CH_ACCESS_TOKEN_INVALID" in caplog.text


class TestComposeRefreshTokenWiring:
    """The compose must pass the host's refresh token to paper-fetcher —
    a missing pipe end is the ISSUE-100 disease (the reader exists in the
    container, nothing sets it)."""

    def test_fetcher_service_carries_refresh_token(self):
        import pathlib
        compose = pathlib.Path("docker-compose.paper-farm.yml").read_text()
        fetcher_block = compose.split("oracle-engine-farm1:")[0]
        assert "CTRADER_REFRESH_TOKEN=${CTRADER_REFRESH_TOKEN:-}" in fetcher_block
        # env-coverage direction B: the key is READ by the fetcher corpus
        assert "CTRADER_REFRESH_TOKEN" in pff._CTRADER_ENV_KEYS
