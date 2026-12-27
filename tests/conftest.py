"""Shared fixtures. All fixtures are obviously fake; tests never touch the network."""

from __future__ import annotations

import io
import os
import socket
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

FAKE_VIN = "TESTV1NFAKE000001"
FAKE_TOKEN = "fake-access-token-AAAABBBBCCCCDDDD"
FAKE_PLACES_KEY = "fake-places-key-ZZZZYYYYXXXX"


def write_private(path: Path, data: bytes | str, mode: int = 0o600) -> Path:
    if isinstance(data, str):
        data = data.encode()
    path.write_bytes(data)
    os.chmod(path, mode)
    return path


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path, monkeypatch):
    """Point config at a temp dir so tests never read a real user config."""
    monkeypatch.setenv("WAYPOINT_ROUTE_CONFIG", str(tmp_path / "cfg" / "config.json"))


@pytest.fixture
def key_file(tmp_path) -> Path:
    # The test creates a throwaway key; the tool itself never writes keys.
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return write_private(tmp_path / "fake_key.pem", pem)


@pytest.fixture
def token_file(tmp_path) -> Path:
    return write_private(tmp_path / "access.token", FAKE_TOKEN + "\n")


@pytest.fixture
def places_key_file(tmp_path) -> Path:
    return write_private(tmp_path / "places.key", FAKE_PLACES_KEY + "\n")


class NetworkBlocked(AssertionError):
    pass


@pytest.fixture
def no_network(monkeypatch):
    """Fail loudly on any attempt to open a socket or resolve a name."""
    calls: list[str] = []

    def deny(name):
        def _deny(*args, **kwargs):
            calls.append(name)
            raise NetworkBlocked(f"network access attempted via {name}")

        return _deny

    monkeypatch.setattr(socket.socket, "connect", deny("socket.connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", deny("socket.connect_ex"))
    monkeypatch.setattr(socket, "create_connection", deny("socket.create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", deny("socket.getaddrinfo"))
    import aiohttp

    monkeypatch.setattr(aiohttp.ClientSession, "_request", deny("aiohttp.ClientSession._request"))
    monkeypatch.setattr(aiohttp.ClientSession, "__init__", deny("aiohttp.ClientSession.__init__"))
    return calls


class Run:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err

    @property
    def both(self) -> str:
        return self.out + self.err


@pytest.fixture
def run_cli():
    from waypoint_route.cli import main

    def _run(argv: list[str], stdin: bytes = b"") -> Run:
        out, err = io.StringIO(), io.StringIO()
        code = main(argv, stdin=io.BytesIO(stdin), stdout=out, stderr=err)
        return Run(int(code), out.getvalue(), err.getvalue())

    return _run
