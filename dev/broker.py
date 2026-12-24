"""A throw-away MQTT broker in a container, reachable from this computer only.

The image must exist locally, nothing is downloaded. Certificate, passwords and
container are created at the start and removed at the end.
"""

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
import time
from types import TracebackType
from typing import Self

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .roles import Role, find_role, plugin_role

IMAGE = "eclipse-mosquitto:2.0.22"
HOST = "127.0.0.1"
SIMULATOR = "simulator"


def free_port() -> int:
    """Return a port that is free right now."""
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port: int = probe.getsockname()[1]
        return port


def create_certificate(host: str = "openwb.example.com") -> tuple[str, str]:
    """Return a new self-signed certificate and its key, as PEM texts.

    Like openWB's, it is issued for a host name, not for an address.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, host)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    return (
        certificate.public_bytes(serialization.Encoding.PEM).decode(),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    )


@dataclass
class Broker:
    """A Mosquitto broker with one plain and one TLS port.

    ``accounts`` may do everything, unless ``roles`` says which roles from ``roles.py``
    each of them has. Then the broker checks them like the one of openWB. If ``anonymous_topics`` is set, clients
    without a login get only these topics, and like on openWB nothing tells them
    about it. Otherwise ``allow_anonymous`` decides about them.
    """

    plain_port: int = field(default_factory=free_port)
    tls_port: int = field(default_factory=free_port)
    accounts: dict[str, str] = field(default_factory=dict)
    allow_anonymous: bool = True
    anonymous_topics: Sequence[str] | None = None
    prefix: str = "openWB"
    roles: Mapping[str, Sequence[str]] | None = None

    def __post_init__(self) -> None:
        """Choose a name for the container and create the simulator's login."""
        self.name = f"ha-openwb2-test-{secrets.token_hex(4)}"
        self.simulator_password = secrets.token_hex(16)

    def __enter__(self) -> Self:
        """Start the broker and wait until it answers."""
        self._folder = tempfile.TemporaryDirectory(prefix="ha-openwb2-")
        # The broker runs as another user and has to read this folder.
        Path(self._folder.name).chmod(0o755)
        self.new_certificate()
        self._write("mosquitto.conf", self._config())
        self._write("passwords", self._passwords())
        self._write("acl", self._acl())
        self._write("security.json", self._security())
        try:
            _docker(
                "run",
                "--detach",
                "--pull=never",
                f"--name={self.name}",
                f"--publish={HOST}:{self.plain_port}:1883",
                f"--publish={HOST}:{self.tls_port}:8883",
                f"--volume={self._folder.name}:/mosquitto/config:ro",
                "--memory=64m",
                IMAGE,
            )
            self._wait()
        except BaseException:
            self._remove()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Remove the container and all files."""
        self._remove()

    def _remove(self) -> None:
        # The image declares volumes; --volumes removes those of this container.
        _docker("rm", "--force", "--volumes", self.name)
        self._folder.cleanup()

    def stop(self) -> None:
        """Stop the broker. It keeps its retained messages."""
        _docker("stop", self.name)

    def start(self) -> None:
        """Start the broker again, on the same ports."""
        _docker("start", self.name)
        self._wait()

    def pause(self) -> None:
        """Let the broker hang: connections stay open, but nothing answers."""
        _docker("pause", self.name)

    def unpause(self) -> None:
        """Let the broker go on."""
        _docker("unpause", self.name)

    def new_certificate(self) -> str:
        """Create another certificate, used from the next start on."""
        certificate, key = create_certificate()
        self._write("server.crt", certificate)
        self._write("server.key", key)
        return certificate

    def set_accounts(self, accounts: dict[str, str]) -> None:
        """Change the accounts, used from the next start on."""
        self.accounts = accounts
        self._write("passwords", self._passwords())
        self._write("acl", self._acl())

    def set_roles(self, roles: Mapping[str, Sequence[str]]) -> None:
        """Change the roles of the accounts, used from the next start on."""
        self.roles = roles
        self._write("security.json", self._security())

    def _write(self, name: str, content: str) -> None:
        file = Path(self._folder.name) / name
        file.write_text(content, encoding="utf-8")
        file.chmod(0o644)

    def _config(self) -> str:
        return "\n".join(
            (
                "listener 1883",
                "listener 8883",
                "certfile /mosquitto/config/server.crt",
                "keyfile /mosquitto/config/server.key",
                "per_listener_settings false",
                f"allow_anonymous {str(self.allow_anonymous).lower()}",
                *(
                    (
                        "password_file /mosquitto/config/passwords",
                        "acl_file /mosquitto/config/acl",
                    )
                    if self.roles is None
                    else (
                        "plugin /usr/lib/mosquitto_dynamic_security.so",
                        "plugin_opt_config_file /mosquitto/config/security.json",
                    )
                ),
                "persistence true",
                "persistence_location /mosquitto/data/",
                "",
            )
        )

    def _passwords(self) -> str:
        accounts = {**self.accounts, SIMULATOR: self.simulator_password}
        return "".join(
            f"{name}:{_hash(password)}\n" for name, password in accounts.items()
        )

    def _acl(self) -> str:
        if self.anonymous_topics is None:
            lines = ["topic readwrite #"]
        else:
            lines = [
                f"topic read {self.prefix}/{topic}" for topic in self.anonymous_topics
            ]
        for name in (*self.accounts, SIMULATOR):
            lines += [f"user {name}", "topic readwrite #"]
        return "\n".join((*lines, ""))

    def _security(self) -> str:
        """Return the configuration of the dynamic security plugin."""
        given = {**(self.roles or {}), SIMULATOR: [SIMULATOR]}
        names = {name for roles in given.values() for name in roles} - {SIMULATOR}
        basic = "basic-system-data"
        accounts = {**self.accounts, SIMULATOR: self.simulator_password}
        clients = []
        for account, password in accounts.items():
            _, _, rounds, salt, digest = _hash(password).split("$")
            clients.append(
                {
                    "username": account,
                    "password": digest,
                    "salt": salt,
                    "iterations": int(rounds),
                    "roles": [{"rolename": name} for name in given.get(account, ())],
                }
            )
        return json.dumps(
            {
                "defaultACLAccess": {
                    "publishClientSend": False,
                    "publishClientReceive": False,
                    "subscribe": True,
                    "unsubscribe": True,
                },
                "clients": clients,
                "groups": [
                    {
                        "groupname": "all",
                        "roles": [{"rolename": basic}],
                        "clients": [{"username": account} for account in accounts],
                    }
                ],
                "anonymousGroup": "all",
                "roles": [
                    plugin_role(SIMULATOR, Role(write=["#"], read=["#"]), self.prefix),
                    *(
                        plugin_role(name, find_role(name), self.prefix)
                        for name in sorted(names | {basic})
                    ),
                ],
            }
        )

    def _wait(self) -> None:
        for _ in range(100):
            try:
                # Docker accepts connections before the broker does, so only an
                # answer over TLS shows that it is up.
                ssl.get_server_certificate((HOST, self.tls_port), timeout=2)
            except OSError:
                time.sleep(0.1)
            else:
                return
        raise RuntimeError("The broker does not start")


def _hash(password: str) -> str:
    """Hash a password in the format of Mosquitto's password file."""
    salt, rounds = secrets.token_bytes(12), 101
    digest = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, rounds)
    return "$".join(
        (
            "",
            "7",
            str(rounds),
            base64.b64encode(salt).decode(),
            base64.b64encode(digest).decode(),
        )
    )


def _docker(*arguments: str) -> None:
    subprocess.run(  # noqa: S603 - fixed command, names come from this file
        ["docker", *arguments],  # noqa: S607 - Docker is wherever PATH says
        check=True,
        capture_output=True,
        text=True,
    )
