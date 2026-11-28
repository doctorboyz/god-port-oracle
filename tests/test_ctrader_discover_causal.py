"""Causal proof: account discovery works WITHOUT a known account_id.

Farm-opening gotcha (dispatch 23/11, point 1): CTraderConfig.is_configured
demands account_id before any connect — but learning the ctidTraderAccountId
REQUIRES connecting first. Hermes had to hand-write a probe that bypassed
the bridge entirely.

Pinned here (mock transport, zero network):

1. RED core: a config with account_id=0 discovers accounts — app auth
   exactly once, NO account auth, NO symbol/spot traffic (discovery is a
   strictly smaller handshake than connect()).
2. Normalization: entries map to ctidTraderAccountId / traderLogin /
   isLive / broker; a ctid-less junk entry is dropped, not passed on.
3. Not discoverable (missing app creds) → CTraderApiError naming the
   missing env keys, with the transport never touched.
4. The wire answering an error (e.g. CH_ACCESS_TOKEN_EXPIRED) → the API
   error propagates and the connection is torn down.
5. CLI: format_accounts renders rows and NEVER a token value.
"""

from __future__ import annotations

import asyncio

import pytest

from ctrader import CTraderApiError, CTraderBridge, CTraderConfig
from ctrader import messages as msg

from tests.test_ctrader_bridge import FakeTransport, make_config


def _two_accounts_payload() -> dict:
    return {"ctidTraderAccount": [
        {"ctidTraderAccountId": 49633503, "traderLogin": 2048155, "isLive": False},
        {"ctidTraderAccountId": 49633450, "traderLogin": 2048147, "isLive": False},
    ]}


class TestDiscoverAccounts:
    def test_discovers_with_account_id_zero(self):
        """The chicken-and-egg pin: config has NO account id (0)."""
        transport = FakeTransport()
        transport.replies[msg.GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ] = [
            _two_accounts_payload(),
        ]
        bridge = CTraderBridge(make_config(account_id=0), transport=transport)

        accounts = asyncio.run(bridge.discover_accounts())

        assert [a["ctidTraderAccountId"] for a in accounts] == [49633503, 49633450]
        assert accounts[0]["traderLogin"] == 2048155
        assert accounts[0]["isLive"] is False
        # Discovery is a strictly smaller handshake than connect():
        assert len(transport.sent_of(msg.APPLICATION_AUTH_REQ)) == 1
        assert transport.sent_of(msg.ACCOUNT_AUTH_REQ) == [], "no account auth"
        assert transport.sent_of(msg.SYMBOLS_LIST_REQ) == [], "no symbol load"
        assert transport.sent_of(msg.SUBSCRIBE_SPOTS_REQ) == [], "no spot subscribe"
        assert not transport.connected, "discovery must close the connection"

    def test_junk_entry_without_ctid_is_dropped(self):
        transport = FakeTransport()
        transport.replies[msg.GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ] = [
            {"ctidTraderAccount": [
                {"ctidTraderAccountId": 123, "traderLogin": 1, "isLive": True},
                {"traderLogin": 99},  # no ctid — unusable
            ]},
        ]
        bridge = CTraderBridge(make_config(account_id=0), transport=transport)

        accounts = asyncio.run(bridge.discover_accounts())

        assert len(accounts) == 1
        assert accounts[0]["ctidTraderAccountId"] == 123
        assert accounts[0]["isLive"] is True
        assert accounts[0]["broker"] == ""

    def test_not_discoverable_names_missing_env_keys(self):
        transport = FakeTransport()
        bridge = CTraderBridge(
            make_config(account_id=0, client_id="", access_token=""),
            transport=transport,
        )

        with pytest.raises(CTraderApiError) as exc:
            asyncio.run(bridge.discover_accounts())

        assert exc.value.code == "DISCOVER_NOT_CONFIGURED"
        assert "CTRADER_CLIENT_ID" in exc.value.description
        assert "CTRADER_ACCESS_TOKEN" in exc.value.description
        assert not transport.sent_messages, "refused before any wire traffic"
        assert not transport.connected

    def test_expired_token_error_propagates_and_tears_down(self):
        from tests.test_ctrader_bridge import error_res

        transport = FakeTransport()
        transport.replies[msg.GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ] = [
            error_res("CH_ACCESS_TOKEN_EXPIRED", "token expired"),
        ]
        bridge = CTraderBridge(make_config(account_id=0), transport=transport)

        with pytest.raises(CTraderApiError) as exc:
            asyncio.run(bridge.discover_accounts())

        assert exc.value.code == "CH_ACCESS_TOKEN_EXPIRED"
        assert not transport.connected, "error path must still disconnect"

    def test_discovery_config_property_split(self):
        """is_discoverable vs is_configured: the split IS the fix —
        a token without account_id can discover but not connect."""
        config = CTraderConfig(
            client_id="cid", client_secret="sec", access_token="tok",
        )
        assert config.account_id == 0
        assert config.is_discoverable is True
        assert config.is_configured is False


class TestDiscoverCLI:
    def test_format_rows_and_no_token_leak(self):
        from scripts.ctrader_discover import format_accounts

        secret = "SUPER-SECRET-ACCESS-TOKEN"
        accounts = [{"ctidTraderAccountId": 49633503, "traderLogin": 2048155,
                     "isLive": False, "broker": ""}]
        out = format_accounts(accounts)
        assert "49633503" in out and "2048155" in out
        assert secret not in out, "formatter can never see a token — pin it"

    def test_format_empty_list_is_not_an_error(self):
        from scripts.ctrader_discover import format_accounts

        assert "no trading accounts" in format_accounts([])

    def test_main_exit_2_when_not_configured(self, monkeypatch, capsys):
        for key in ("CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET",
                    "CTRADER_ACCESS_TOKEN", "CTRADER_ACCOUNT_ID",
                    "CTRADER_REFRESH_TOKEN"):
            monkeypatch.delenv(key, raising=False)
        import scripts.ctrader_discover as cli

        # Neutralize the host .env convenience: the repo's own .env carries
        # real credentials (env-only pattern) — this pin is about the
        # missing-env failure shape, not the host box.
        monkeypatch.setattr(cli, "_load_env_file", lambda path: None)

        assert cli.main() == 2
        assert "missing env" in capsys.readouterr().err

    def test_env_file_loads_credentials(self, tmp_path):
        """The host .env convenience: creds live in the file, never in the
        repo — the CLI must be able to run without manual `source .env`."""
        import os

        import scripts.ctrader_discover as cli

        env_file = tmp_path / ".env"
        env_file.write_text("CTRADER_CLIENT_ID=from-file\n")
        os.environ.pop("CTRADER_CLIENT_ID", None)
        try:
            cli._load_env_file(env_file)
            assert os.environ.get("CTRADER_CLIENT_ID") == "from-file"
        finally:
            os.environ.pop("CTRADER_CLIENT_ID", None)

    def test_main_prints_rows_never_token(self, monkeypatch, capsys):
        monkeypatch.setenv("CTRADER_CLIENT_ID", "cid")
        monkeypatch.setenv("CTRADER_CLIENT_SECRET", "sec")
        monkeypatch.setenv("CTRADER_ACCESS_TOKEN", "SECRET-TOKEN-XYZ")
        import scripts.ctrader_discover as cli

        # main() drives bridge.discover_accounts() through asyncio.run —
        # stub the runner to hand back a real discovery result.
        def fake_run(coro):
            coro.close()  # consume the stubbed coroutine — no RuntimeWarning
            return _two_accounts_payload()["ctidTraderAccount"]
        monkeypatch.setattr(cli.asyncio, "run", fake_run)

        # Neutralize the host .env (same reason as the exit-2 test above):
        # the repo's own .env carries REAL credentials — main() here must
        # not import them into the TEST process env (the leak pin at the
        # end of this test proves the neutralization actually holds).
        monkeypatch.setattr(cli, "_load_env_file", lambda path: None)

        import os
        before = {k for k in os.environ if k.startswith("CTRADER_")}
        assert cli.main() == 0
        out = capsys.readouterr().out
        assert "49633503" in out and "49633450" in out
        assert "SECRET-TOKEN-XYZ" not in out, "token must never reach stdout"
        # The host .env carries REAL credentials — main() must not import
        # them into the TEST process env (they would persist for the
        # whole pytest session). Job 17 review, 28/11.
        leaked = {k for k in os.environ if k.startswith("CTRADER_")} - before
        assert not leaked, (
            f"main() leaked .env credentials into the process env: "
            f"{sorted(leaked)}"
        )
