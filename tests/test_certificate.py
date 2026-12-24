"""Test the handling of certificates with a real TLS server on this computer."""

import asyncio
from pathlib import Path
import ssl

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.openwb2.certificate import (
    async_fetch_certificate,
    fingerprint,
    pinned_context,
)
from custom_components.openwb2.connection import CannotConnectError
from dev.broker import HOST, create_certificate, free_port


def server_context(folder: Path, certificate: str, key: str) -> ssl.SSLContext:
    """Return the settings of a TLS server with this certificate."""
    chain = folder / "chain"
    chain.write_text(certificate + key)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain)
    return context


def shake_hands(server: ssl.SSLContext, client: ssl.SSLContext) -> None:
    """Let a client check the certificate of a server, without a network."""
    to_client, to_server = ssl.MemoryBIO(), ssl.MemoryBIO()
    sides = [
        client.wrap_bio(to_client, to_server, server_hostname=HOST),
        server.wrap_bio(to_server, to_client, server_side=True),
    ]
    while sides:
        for side in list(sides):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                continue
            sides.remove(side)


@pytest.mark.usefixtures("socket_enabled")
async def test_fetch_certificate(tmp_path: Path) -> None:
    """The certificate is read from a server that nobody trusts yet."""
    certificate, key = create_certificate()

    async def close(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.close()

    server = await asyncio.start_server(
        close, HOST, 0, ssl=server_context(tmp_path, certificate, key)
    )
    async with server:
        port = server.sockets[0].getsockname()[1]
        seen = await async_fetch_certificate(HOST, port)
    assert fingerprint(seen) == fingerprint(certificate)


def test_pinned_certificate(tmp_path: Path) -> None:
    """Only the stored certificate is accepted, whatever its host name."""
    certificate, key = create_certificate()
    other, _key = create_certificate()
    server = server_context(tmp_path, certificate, key)
    shake_hands(server, pinned_context(certificate))
    with pytest.raises(ssl.SSLCertVerificationError):
        shake_hands(server, pinned_context(other))


def test_expired_certificate(tmp_path: Path, freezer: FrozenDateTimeFactory) -> None:
    """The stored certificate stays valid; a new one would come with a new key."""
    freezer.move_to("2020-01-01")
    certificate, key = create_certificate()
    shake_hands(server_context(tmp_path, certificate, key), pinned_context(certificate))


@pytest.mark.usefixtures("socket_enabled")
async def test_nothing_answers() -> None:
    """A closed port is reported as our own error."""
    with pytest.raises(CannotConnectError):
        await async_fetch_certificate(HOST, free_port())


def test_fingerprint() -> None:
    """The notation is the one browsers use."""
    text = fingerprint(ssl.DER_cert_to_PEM_cert(b"example"))
    assert text.startswith("50:D8:58:E0")
    assert len(text) == 32 * 3 - 1
