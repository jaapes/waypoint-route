"""Optional free-text -> place ID resolution via Google Places API (New) Text Search."""

from __future__ import annotations

import asyncio

import aiohttp

from .config import Settings
from .errors import ExitCode, WaypointRouteError
from .stops import Stop, validate_place_id

SEARCH_TEXT_URL = "https://places.googleapis.com/v1/places:searchText"


def _fail(msg: str) -> WaypointRouteError:
    return WaypointRouteError(ExitCode.ADDRESS_RESOLUTION, msg)


async def resolve_address(
    session: aiohttp.ClientSession, api_key: str, text: str, settings: Settings, position: int
) -> str:
    headers = {
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": "places.id",
        "Content-Type": "application/json",
    }
    body = {"textQuery": text, "pageSize": 1}
    try:
        async with asyncio.timeout(settings.places_timeout_s):
            # allow_redirects=False: never forward the X-Goog-Api-Key header to
            # another host. A 3xx is treated like any other non-200 response.
            async with session.post(
                SEARCH_TEXT_URL, json=body, headers=headers, allow_redirects=False
            ) as resp:
                if resp.status == 429:
                    # Places API quota, not the vehicle/Fleet API quota (exit 5).
                    # Fail immediately; no retry.
                    raise _fail(f"stop {position}: Places API rate or quota limit reached (HTTP 429)")
                if resp.status != 200:
                    raise _fail(f"stop {position}: Places API returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
    except TimeoutError:
        raise _fail(f"stop {position}: Places API timed out") from None
    except aiohttp.ClientError as e:
        raise _fail(f"stop {position}: Places API request failed ({type(e).__name__})") from None
    except ValueError:
        raise _fail(f"stop {position}: Places API returned invalid JSON") from None
    places = data.get("places") if isinstance(data, dict) else None
    if not places or not isinstance(places[0], dict) or not places[0].get("id"):
        raise _fail(f"stop {position}: no place found for addr: text")
    try:
        return validate_place_id(str(places[0]["id"]), settings, position)
    except WaypointRouteError:
        raise _fail(f"stop {position}: Places API returned an invalid place ID") from None


async def resolve_stops(
    session: aiohttp.ClientSession, api_key: str | None, stops: list[Stop], settings: Settings
) -> list[str]:
    """Return place IDs in the original order, resolving ``addr:`` stops."""
    if any(s.needs_resolution for s in stops) and not api_key:
        raise WaypointRouteError(ExitCode.USAGE, missing_key_message())
    out: list[str] = []
    for i, stop in enumerate(stops, start=1):
        if stop.place_id is not None:
            out.append(stop.place_id)
        else:
            assert api_key is not None and stop.address is not None
            out.append(await resolve_address(session, api_key, stop.address, settings, i))
    return out


def missing_key_message() -> str:
    return (
        "addr: stops need a Google Places API key via --places-key-stdin, "
        "--places-key-fd or --places-key-file; or pass place IDs instead"
    )
