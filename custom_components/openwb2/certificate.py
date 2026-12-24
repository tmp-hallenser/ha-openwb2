"""TLS certificates of a broker.

openWB's certificate is self-signed and issued for its host name, so the usual
checks fail. Instead, the certificate seen during setup is the only one trusted.
"""

import asyncio
import hashlib
import ssl

from .connection import CannotConnectError

TIMEOUT = 10

# OpenSSL's X509_V_FLAG_NO_CHECK_TIME; Python has no name for it.
_IGNORE_VALIDITY_PERIOD = 0x200000


async def async_fetch_certificate(host: str, port: int) -> str:
    """Return the certificate a server shows, as PEM text. Sends no login."""

    def fetch() -> str:
        return ssl.get_server_certificate((host, port), timeout=TIMEOUT)

    try:
        return await asyncio.get_running_loop().run_in_executor(None, fetch)
    except (OSError, ValueError) as err:
        raise CannotConnectError(f"No TLS connection: {err}") from err


def fingerprint(certificate: str) -> str:
    """Return the SHA-256 fingerprint in the notation browsers use."""
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate)).digest()
    return digest.hex(":").upper()


def pinned_context(certificate: str) -> ssl.SSLContext:
    """Return a context that accepts exactly one certificate. Blocks."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.load_verify_locations(cadata=certificate)
    # The certificate may have an issuer that is not known here, and a known
    # certificate does not become wrong by its age or by a wrong clock.
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.verify_flags |= ssl.VerifyFlags(_IGNORE_VALIDITY_PERIOD)
    return context
