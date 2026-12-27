"""Parsing, validating and encoding ordered stops."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Settings
from .errors import ExitCode, WaypointRouteError

REF_PREFIX = "refId:"
ADDR_PREFIX = "addr:"
_PLACE_ID_CHARS = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class Stop:
    """A stop: either a place ID, or free text that must be resolved first."""

    place_id: str | None = None
    address: str | None = None

    @property
    def needs_resolution(self) -> bool:
        return self.place_id is None


def validate_place_id(value: str, settings: Settings, position: int | None = None) -> str:
    where = f"stop {position}: " if position is not None else ""
    if not (settings.place_id_min_len <= len(value) <= settings.place_id_max_len):
        raise WaypointRouteError(
            ExitCode.USAGE,
            f"{where}place ID length must be {settings.place_id_min_len}"
            f"..{settings.place_id_max_len} characters",
        )
    if not _PLACE_ID_CHARS.fullmatch(value):
        raise WaypointRouteError(
            ExitCode.USAGE,
            f"{where}place ID may only contain letters, digits, '_' and '-' "
            f"(use the addr: prefix for free text)",
        )
    return value


def parse_stop(raw: str, settings: Settings, position: int) -> Stop:
    text = raw.strip()
    if text.startswith(ADDR_PREFIX):
        address = text[len(ADDR_PREFIX):].strip()
        if not address:
            raise WaypointRouteError(ExitCode.USAGE, f"stop {position}: empty addr: text")
        if len(address) > settings.address_max_len or not address.isprintable():
            raise WaypointRouteError(
                ExitCode.USAGE,
                f"stop {position}: addr: text must be printable and at most "
                f"{settings.address_max_len} characters",
            )
        return Stop(address=address)
    if text.startswith(REF_PREFIX):
        text = text[len(REF_PREFIX):]
    return Stop(place_id=validate_place_id(text, settings, position))


def parse_stops(raw_stops: list[str], settings: Settings) -> list[Stop]:
    """Parse stops in order. The last stop is the final destination."""
    if not raw_stops:
        raise WaypointRouteError(ExitCode.USAGE, "at least one stop is required")
    if len(raw_stops) > settings.max_stops:
        raise WaypointRouteError(
            ExitCode.USAGE,
            f"{len(raw_stops)} stops given; max_stops is {settings.max_stops}",
        )
    return [parse_stop(s, settings, i) for i, s in enumerate(raw_stops, start=1)]


def stops_from_lines(text: str) -> list[str]:
    """One stop per line; blank lines and lines starting with '#' are ignored."""
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def encode_waypoints(place_ids: list[str]) -> str:
    """Encode as ``refId:<id>,refId:<id>`` preserving order."""
    return ",".join(f"{REF_PREFIX}{pid}" for pid in place_ids)


def encode_preview(stops: list[Stop]) -> str:
    """Encoding for dry-run; unresolved address stops become a placeholder."""
    return ",".join(
        f"{REF_PREFIX}{s.place_id}" if s.place_id else f"{REF_PREFIX}<unresolved:{i}>"
        for i, s in enumerate(stops, start=1)
    )
