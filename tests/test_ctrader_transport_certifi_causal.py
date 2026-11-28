"""Causal proof: certifi soft-fallback heals the macOS host probe disease.

Dispatch 23/11 (hardening point 4): TcpNewlineTransport._open_streams used
``ssl=True`` — on macOS hosts whose default trust store cannot verify
ctraderapi.com the probe dies with SSLCertVerificationError (Docker never
shows it — the container image carries a complete trust store).

Pinned here against a mock open_connection (zero network):

1. RED core: cert verification failure + certifi importable → exactly ONE
   retry, and the retry passes an explicit SSLContext built from
   certifi.where() — the default-context attempt alone keeps failing.
2. certifi ABSENT → the original SSLCertVerificationError propagates
   (fail-loud as before — no insecure downgrade), and no second attempt.
3. A non-verification failure (connection refused) never triggers the
   retry — it is not a trust-store problem.
4. Control: a healthy default trust store connects on the FIRST attempt
   with ssl=True and no certifi lookup at all.
"""

from __future__ import annotations

import asyncio
import ssl

import pytest

import ctrader.transport as transport_mod
from ctrader.transport import TcpNewlineTransport


class FakeOpen:
    """Scripted asyncio.open_connection — records every attempt.

    The transport calls it as (host, port, ssl=...) — ssl is a KEYWORD.
    """

    def __init__(self, results: list[BaseException | tuple]) -> None:
        self._results = results
        self.calls: list[ssl.SSLContext | bool] = []

    async def __call__(self, host: str, port: int, ssl=None, **kwargs):
        self.calls.append(ssl)
        outcome = self._results[min(len(self.calls) - 1, len(self._results) - 1)]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def reader_writer() -> tuple:
    """Minimal stream pair — open_connection's success shape."""
    return (object(), object())


class TestCertifiSoftFallback:
    def test_cert_verify_failure_retries_once_with_certifi(
        self, monkeypatch, tmp_path, reader_writer,
    ):
        # certifi.where() must return a REAL loadable CA path —
        # ssl.create_default_context(cafile=...) parses the PEM eagerly
        # (a comment-only file raises SSLError 136 NO_CERTIFICATE_OR_CRL_
        # FOUND), so mint a throwaway self-signed cert to chew on.
        import subprocess
        cafile = tmp_path / "cacert.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", "/dev/null",
             "-out", str(cafile), "-days", "1", "-nodes", "-subj", "/CN=fake-ca"],
            check=True, capture_output=True,
        )

        fake = FakeOpen([
            ssl.SSLCertVerificationError("certificate verify failed"),
            reader_writer,
        ])
        monkeypatch.setattr(transport_mod.asyncio, "open_connection", fake)
        monkeypatch.setattr(transport_mod, "_certifi_cafile", lambda: str(cafile))

        t = TcpNewlineTransport("demo.ctraderapi.com", 5036)

        async def run():
            return await t._open_streams()

        got = asyncio.run(run())

        assert got is reader_writer
        assert len(fake.calls) == 2, "exactly one default attempt + one certifi retry"
        assert fake.calls[0] is True, "first attempt keeps ssl=True (default context)"
        ctx = fake.calls[1]
        assert isinstance(ctx, ssl.SSLContext), "retry must pass an explicit SSLContext"
        assert ctx.verify_mode == ssl.CERT_REQUIRED, "never downgrade verification"

    def test_no_certifi_keeps_original_failure(self, monkeypatch):
        fake = FakeOpen([ssl.SSLCertVerificationError("certificate verify failed")])
        monkeypatch.setattr(transport_mod.asyncio, "open_connection", fake)
        monkeypatch.setattr(transport_mod, "_certifi_cafile", lambda: None)

        t = TcpNewlineTransport("demo.ctraderapi.com", 5036)

        async def run():
            await t._open_streams()

        with pytest.raises(ssl.SSLCertVerificationError):
            asyncio.run(run())
        assert len(fake.calls) == 1, "no certifi → no retry, fail-loud as before"

    def test_non_verification_error_never_retries(self, monkeypatch):
        fake = FakeOpen([ConnectionRefusedError("refused")])
        monkeypatch.setattr(transport_mod.asyncio, "open_connection", fake)

        t = TcpNewlineTransport("demo.ctraderapi.com", 5036)

        async def run():
            await t._open_streams()

        with pytest.raises(ConnectionRefusedError):
            asyncio.run(run())
        assert len(fake.calls) == 1, "connection refused is not a trust-store problem"

    def test_healthy_default_connects_without_certifi_lookup(
        self, monkeypatch, reader_writer,
    ):
        fake = FakeOpen([reader_writer])
        monkeypatch.setattr(transport_mod.asyncio, "open_connection", fake)
        looked_up = []
        monkeypatch.setattr(
            transport_mod, "_certifi_cafile",
            lambda: looked_up.append(1) or "/should/not/be/used",
        )

        t = TcpNewlineTransport("demo.ctraderapi.com", 5036)

        async def run():
            return await t._open_streams()

        assert asyncio.run(run()) is reader_writer
        assert fake.calls == [True], "first attempt with the default context wins"
        assert not looked_up, "certifi must not be touched when the default works"

    def test_certifi_absent_returns_none(self, monkeypatch):
        """The guarded import seam itself: ImportError → None (never raises)."""
        import builtins

        real_import = builtins.__import__

        def no_certifi(name, *args, **kwargs):
            if name == "certifi":
                raise ImportError("no certifi")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_certifi)
        assert transport_mod._certifi_cafile() is None
