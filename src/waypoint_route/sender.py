"""Send one signed navigation_waypoints_request, with bounded retries.

Note: ``TeslaFleetError`` subclasses ``BaseException``, not ``Exception``, so it
is caught explicitly here. ``LibraryError`` (signing/key problems) is an
``Exception``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp
from cryptography.hazmat.primitives.asymmetric import ec
from tesla_fleet_api import exceptions as tfe
from tesla_fleet_api.tesla.fleet import TeslaFleetApi

from .config import Settings
from .errors import ExitCode, WaypointRouteError
from .places import resolve_stops
from .stops import Stop, encode_waypoints

COMMAND_NAME = "navigation_waypoints_request"

# Signed-command faults that mean the key/identity is not accepted.
_AUTH_FAULTS: tuple[type[BaseException], ...] = (
    tfe.TeslaFleetMessageFaultUnknownKeyId,
    tfe.TeslaFleetMessageFaultInactiveKey,
    tfe.TeslaFleetMessageFaultInsufficientPrivileges,
    tfe.TeslaFleetMessageFaultRemoteAccessDisabled,
    tfe.TeslaFleetMessageFaultRemoteServiceAccessDisabled,
    tfe.TeslaFleetMessageFaultCommandRequiresAccountCredentials,
    tfe.NotOnWhitelistFault,
    tfe.SignedMessageInformationFaultNotOnWhitelist,
    tfe.MissingToken,
)
# Faults reported by the vehicle that are transient.
_TRANSIENT_FAULTS: tuple[type[BaseException], ...] = (
    tfe.TeslaFleetMessageFaultBusy,
    tfe.TeslaFleetMessageFaultTimeout,
)


@dataclass(frozen=True)
class SendResult:
    waypoints: str
    stop_count: int
    region: str
    attempts: int
    reason: str


class _Retryable(Exception):
    def __init__(self, description: str) -> None:
        super().__init__(description)
        self.description = description


def classify(exc: BaseException) -> WaypointRouteError | _Retryable:
    """Map an error raised while sending to a final error or a retryable marker.

    Messages use the exception class name and HTTP status only: library error
    payloads and aiohttp messages can contain URLs with the VIN.
    """
    name = type(exc).__name__
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return _Retryable("request timed out")
    if isinstance(exc, aiohttp.ClientError):
        return _Retryable(f"network error ({name})")
    if isinstance(exc, _AUTH_FAULTS):
        return WaypointRouteError(ExitCode.AUTH, f"vehicle/API did not accept credentials ({name})")
    if isinstance(exc, _TRANSIENT_FAULTS):
        return _Retryable(f"vehicle busy ({name})")
    if isinstance(exc, tfe.TeslaFleetMessageFault):
        return WaypointRouteError(ExitCode.VEHICLE_REJECTED, f"vehicle rejected command ({name})")
    if isinstance(exc, tfe.TeslaFleetError):
        status = exc.status
        if status == 402:
            return WaypointRouteError(
                ExitCode.PAYMENT_REQUIRED, f"payment required / quota exhausted (HTTP 402, {name})"
            )
        if status == 429:
            return WaypointRouteError(ExitCode.RATE_LIMITED, f"rate limited (HTTP 429, {name})")
        if status in (401, 403):
            return WaypointRouteError(
                ExitCode.AUTH, f"authentication/authorization failed (HTTP {status}, {name})"
            )
        if status == 408:
            return _Retryable(f"vehicle offline or asleep (HTTP 408, {name})")
        if status is not None and 500 <= status < 600:
            return _Retryable(f"server error (HTTP {status}, {name})")
        detail = f"HTTP {status}, {name}" if status else name
        return WaypointRouteError(ExitCode.UNEXPECTED, f"Fleet API error ({detail})")
    if isinstance(exc, tfe.LibraryError):
        return WaypointRouteError(ExitCode.CONFIG, f"signing/library error ({name})")
    return WaypointRouteError(ExitCode.UNEXPECTED, f"unexpected error ({name})")


def interpret_response(data: Any) -> str:
    """Return the reason on success; raise on result false or malformed data."""
    response = data.get("response") if isinstance(data, dict) else None
    if not isinstance(response, dict) or "result" not in response:
        raise WaypointRouteError(ExitCode.UNEXPECTED, "unexpected response shape from vehicle")
    reason = str(response.get("reason") or "")
    if response["result"] is not True:
        raise WaypointRouteError(
            ExitCode.VEHICLE_REJECTED,
            f"vehicle rejected command (result false){': ' + reason if reason else ''}",
        )
    return reason


async def _send_once(
    session: aiohttp.ClientSession,
    token: str,
    private_key: ec.EllipticCurvePrivateKey,
    vin: str,
    waypoints: str,
    settings: Settings,
) -> Any:
    # Token is passed as a bare string: TeslaFleetApi uses it as-is and never
    # refreshes it. No partner_login / find_server: the region picks the server.
    api = TeslaFleetApi(
        session,
        access_token=token,
        region=settings.region,  # type: ignore[arg-type]
        charging_scope=False,
        energy_scope=False,
        partner_scope=False,
        user_scope=False,
        vehicle_scope=True,
    )
    api.private_key = private_key  # must be set before createSigned
    vehicle = api.vehicles.createSigned(vin)
    return await vehicle.navigation_waypoints_request(waypoints)


async def send_waypoints(
    *,
    token: str,
    private_key: ec.EllipticCurvePrivateKey,
    vin: str,
    waypoints: str,
    settings: Settings,
    session: aiohttp.ClientSession,
    stop_count: int,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    log: Callable[[str], None] = lambda _msg: None,
) -> SendResult:
    """One logical send; at most ``1 + settings.retries`` attempts.

    402 and 429 stop immediately. Only transient errors are retried.
    """
    max_attempts = 1 + settings.retries
    last: _Retryable | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            async with asyncio.timeout(settings.request_timeout_s):
                data = await _send_once(session, token, private_key, vin, waypoints, settings)
        except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
            raise
        except WaypointRouteError:
            raise
        except BaseException as exc:  # noqa: BLE001 - TeslaFleetError is a BaseException
            outcome = classify(exc)
            if isinstance(outcome, WaypointRouteError):
                raise outcome from None
            last = outcome
            if attempt < max_attempts:
                log(
                    f"attempt {attempt}/{max_attempts} failed: {outcome.description}; "
                    f"retrying in {settings.retry_backoff_s:g}s"
                )
                await sleep(settings.retry_backoff_s)
            continue
        reason = interpret_response(data)
        return SendResult(
            waypoints=waypoints,
            stop_count=stop_count,
            region=settings.region,
            attempts=attempt,
            reason=reason,
        )
    assert last is not None
    raise WaypointRouteError(
        ExitCode.VEHICLE_UNAVAILABLE,
        f"vehicle unavailable after {max_attempts} attempt(s): {last.description}",
    )


async def send_route(
    *,
    token: str,
    private_key: ec.EllipticCurvePrivateKey,
    vin: str,
    stops: list[Stop],
    settings: Settings,
    places_key: str | None = None,
    session: aiohttp.ClientSession | None = None,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    log: Callable[[str], None] = lambda _msg: None,
) -> SendResult:
    """Resolve ``addr:`` stops (if any), then send the waypoints once."""
    own_session = session is None
    if session is None:
        session = aiohttp.ClientSession()
    try:
        place_ids = await resolve_stops(session, places_key, stops, settings)
        return await send_waypoints(
            token=token,
            private_key=private_key,
            vin=vin,
            waypoints=encode_waypoints(place_ids),
            settings=settings,
            session=session,
            stop_count=len(place_ids),
            sleep=sleep,
            log=log,
        )
    finally:
        if own_session:
            await session.close()
