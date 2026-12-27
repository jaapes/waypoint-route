"""waypoint-route: send one signed navigation_waypoints_request via the Fleet API."""

__version__ = "0.1.0"

from .config import Settings, load_settings  # noqa: E402
from .errors import ExitCode, WaypointRouteError  # noqa: E402
from .inputs import load_private_key, validate_vin  # noqa: E402
from .sender import SendResult, send_route, send_waypoints  # noqa: E402
from .stops import Stop, encode_waypoints, parse_stops  # noqa: E402

__all__ = [
    "ExitCode",
    "SendResult",
    "Settings",
    "Stop",
    "WaypointRouteError",
    "__version__",
    "encode_waypoints",
    "load_private_key",
    "load_settings",
    "parse_stops",
    "send_route",
    "send_waypoints",
    "validate_vin",
]
