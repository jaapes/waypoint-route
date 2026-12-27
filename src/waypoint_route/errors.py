"""Exit codes and the single exception type used by waypoint-route."""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """Process exit codes. Documented in the README and in ``--help``."""

    OK = 0
    UNEXPECTED = 1
    USAGE = 2
    AUTH = 3
    PAYMENT_REQUIRED = 4
    RATE_LIMITED = 5
    VEHICLE_REJECTED = 6
    VEHICLE_UNAVAILABLE = 7
    CONFIG = 8
    ADDRESS_RESOLUTION = 9


EXIT_CODE_HELP = """\
exit codes:
  0  success (or dry-run ok)
  1  unexpected error
  2  usage / input validation error
  3  authentication/authorization error (401/403, key not accepted)
  4  quota / payment required (402) - never retried
  5  rate limited (429) - never retried
  6  vehicle rejected command (result false)
  7  vehicle unavailable (offline/asleep/timeout/5xx after retries)
  8  configuration or key file error
  9  address resolution error
"""


class WaypointRouteError(Exception):
    """An error with an exit code and a message that is safe to print.

    Messages must never contain the token, key material, Places API key or VIN.
    Callers still pass them through a :class:`~waypoint_route.redact.Redactor`
    before printing, as defence in depth.
    """

    def __init__(self, exit_code: ExitCode, message: str) -> None:
        super().__init__(message)
        self.exit_code = ExitCode(exit_code)
        self.message = message

    def __str__(self) -> str:
        return self.message
