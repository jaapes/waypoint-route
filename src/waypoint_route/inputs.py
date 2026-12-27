"""Reading secrets (stdin / fd / 0600 file), VIN validation and key loading.

Nothing in this module ever writes a file. The private key is loaded with
``cryptography`` directly; ``TeslaFleetApi.get_private_key`` is deliberately
NOT used because it creates a new key when the path does not exist.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from typing import BinaryIO

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .errors import ExitCode, WaypointRouteError

VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


def _usage(msg: str) -> WaypointRouteError:
    return WaypointRouteError(ExitCode.USAGE, msg)


def _read_limited(stream: BinaryIO, limit: int, what: str) -> bytes:
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise _usage(f"{what} input exceeds {limit} bytes")
    return data


def read_from_stdin(what: str, limit: int, stdin: BinaryIO | None = None) -> bytes:
    stream = stdin if stdin is not None else sys.stdin.buffer
    return _read_limited(stream, limit, what)


def read_from_fd(fd: int, what: str, limit: int) -> bytes:
    if fd < 0 or fd in (1, 2):
        raise _usage(f"{what} file descriptor must be 0 or >= 3")
    try:
        with os.fdopen(fd, "rb", closefd=fd != 0) as stream:
            return _read_limited(stream, limit, what)
    except OSError as e:
        raise _usage(f"cannot read {what} from fd {fd}: {e.strerror or type(e).__name__}") from None


def check_private_mode(st: os.stat_result, what: str, path: str, exit_code: ExitCode) -> None:
    if not stat.S_ISREG(st.st_mode):
        raise WaypointRouteError(exit_code, f"{what} file {path} is not a regular file")
    if st.st_mode & 0o077:
        raise WaypointRouteError(
            exit_code,
            f"{what} file {path} is accessible by group/other "
            f"(mode {stat.S_IMODE(st.st_mode):04o}); run: chmod 600 {path}",
        )


def read_from_private_file(
    path: str,
    what: str,
    limit: int,
    exit_code: ExitCode = ExitCode.USAGE,
    require_private: bool = True,
) -> bytes:
    """Open, then fstat the opened file (no TOCTOU), then read."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        raise WaypointRouteError(exit_code, f"{what} file {path} does not exist") from None
    except OSError as e:
        raise WaypointRouteError(
            exit_code, f"cannot open {what} file {path}: {e.strerror or type(e).__name__}"
        ) from None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if require_private:
            check_private_mode(st, what, path, exit_code)
        elif not stat.S_ISREG(st.st_mode):
            raise WaypointRouteError(exit_code, f"{what} file {path} is not a regular file")
        return _read_limited(stream, limit, what)


def decode_secret(data: bytes, what: str) -> str:
    """Strip surrounding whitespace; require a single non-empty token."""
    try:
        text = data.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise _usage(f"{what} is not valid UTF-8") from None
    if not text:
        raise _usage(f"{what} is empty")
    if any(c.isspace() for c in text) or not text.isprintable():
        raise _usage(f"{what} must be a single line without inner whitespace")
    return text


def validate_vin(vin: str) -> str:
    vin = vin.strip().upper()
    if not VIN_RE.fullmatch(vin):
        # Never echo the value.
        raise _usage("VIN is invalid: need 17 characters from A-Z/0-9 excluding I, O, Q")
    return vin


def load_private_key(path: str, require_private_mode: bool = True) -> ec.EllipticCurvePrivateKey:
    """Load an existing EC P-256 private key from a PEM file. Never creates one."""
    pem = read_from_private_file(
        path, "private key", 64 * 1024, ExitCode.CONFIG, require_private_mode
    )
    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except (ValueError, TypeError) as e:
        # Do not include library error text: it could quote key material.
        raise WaypointRouteError(
            ExitCode.CONFIG,
            f"private key file {path} is not an unencrypted PEM private key ({type(e).__name__})",
        ) from None
    finally:
        del pem
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        raise WaypointRouteError(
            ExitCode.CONFIG, f"private key file {path} must hold an EC P-256 (secp256r1) key"
        )
    return key
