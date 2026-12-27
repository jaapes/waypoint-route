"""Settings with defaults, a JSON config file, and an append-only change log."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tesla_fleet_api.const import SERVERS

from .errors import ExitCode, WaypointRouteError

CONFIG_ENV = "WAYPOINT_ROUTE_CONFIG"
CHANGE_LOG_NAME = "config-changes.jsonl"
MAX_WHO_LEN = 64


@dataclass(frozen=True)
class Settings:
    """All tunable limits. Every field is editable via ``config set``."""

    region: str = "na"
    max_stops: int = 10
    request_timeout_s: float = 30.0
    retries: int = 1
    retry_backoff_s: float = 2.0
    place_id_min_len: int = 4
    place_id_max_len: int = 512
    places_timeout_s: float = 10.0
    address_max_len: int = 256
    secret_max_bytes: int = 16384
    key_file_require_private_mode: bool = True


# (type, min, max) bounds per key; ``None`` means unbounded on that side.
_BOUNDS: dict[str, tuple[type, float | None, float | None]] = {
    "max_stops": (int, 1, 100),
    "request_timeout_s": (float, 1, 600),
    "retries": (int, 0, 10),
    "retry_backoff_s": (float, 0, 300),
    "place_id_min_len": (int, 1, 4096),
    "place_id_max_len": (int, 1, 4096),
    "places_timeout_s": (float, 1, 120),
    "address_max_len": (int, 1, 4096),
    "secret_max_bytes": (int, 64, 1048576),
}

SETTING_KEYS = tuple(f.name for f in fields(Settings))


def coerce_value(key: str, raw: Any, exit_code: ExitCode = ExitCode.USAGE) -> Any:
    """Validate and convert ``raw`` (str from CLI or JSON value) for ``key``."""

    def fail(why: str) -> WaypointRouteError:
        return WaypointRouteError(exit_code, f"invalid value for {key}: {why}")

    if key not in SETTING_KEYS:
        raise WaypointRouteError(
            exit_code, f"unknown setting {key!r}; known: {', '.join(SETTING_KEYS)}"
        )
    if key == "region":
        if not isinstance(raw, str) or raw not in SERVERS:
            raise fail(f"must be one of {', '.join(SERVERS)}")
        return raw
    if key == "key_file_require_private_mode":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and raw.lower() in ("true", "false", "1", "0"):
            return raw.lower() in ("true", "1")
        raise fail("must be true or false")
    typ, lo, hi = _BOUNDS[key]
    if isinstance(raw, bool):
        raise fail(f"must be a {typ.__name__}")
    try:
        if typ is int:
            if isinstance(raw, float) and not raw.is_integer():
                raise ValueError
            value: Any = int(raw)
        else:
            value = float(raw)
    except (TypeError, ValueError):
        raise fail(f"must be a {typ.__name__}") from None
    if value != value or (lo is not None and value < lo) or (hi is not None and value > hi):
        raise fail(f"must be between {lo} and {hi}")
    return value


def validate_settings(settings: Settings, exit_code: ExitCode = ExitCode.USAGE) -> Settings:
    """Cross-field checks."""
    if settings.place_id_min_len > settings.place_id_max_len:
        raise WaypointRouteError(
            exit_code, "place_id_min_len must not exceed place_id_max_len"
        )
    return settings


def with_overrides(settings: Settings, overrides: dict[str, Any]) -> Settings:
    """Apply CLI overrides (values already strings or typed); ``None`` is skipped."""
    changes = {k: coerce_value(k, v) for k, v in overrides.items() if v is not None}
    return validate_settings(replace(settings, **changes))


def default_config_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get(CONFIG_ENV)
    if env:
        return Path(env)
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "waypoint-route" / "config.json"


def change_log_path(config_path: Path) -> Path:
    return config_path.parent / CHANGE_LOG_NAME


def _read_raw(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise WaypointRouteError(
            ExitCode.CONFIG, f"cannot read config file {path}: {type(e).__name__}"
        ) from None
    if not isinstance(data, dict):
        raise WaypointRouteError(ExitCode.CONFIG, f"config file {path} must hold a JSON object")
    return data


def load_settings(path: Path) -> Settings:
    """Load settings, falling back to defaults for keys not in the file."""
    raw = _read_raw(path)
    values = {k: coerce_value(k, v, ExitCode.CONFIG) for k, v in raw.items()}
    return validate_settings(Settings(**values), ExitCode.CONFIG)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def validate_who(who: str | None) -> str:
    if who is None or not who.strip():
        raise WaypointRouteError(ExitCode.USAGE, "--by WHO is required and must not be empty")
    who = who.strip()
    if len(who) > MAX_WHO_LEN or not who.isprintable():
        raise WaypointRouteError(
            ExitCode.USAGE, f"--by must be printable and at most {MAX_WHO_LEN} characters"
        )
    return who


def set_setting(
    path: Path, key: str, raw_value: str, who: str, now: datetime | None = None
) -> dict[str, Any]:
    """Write one setting and append a change record. Returns the record."""
    who = validate_who(who)
    new_value = coerce_value(key, raw_value)
    current = load_settings(path)
    old_value = getattr(current, key)
    validate_settings(replace(current, **{key: new_value}))

    raw = _read_raw(path)
    raw[key] = new_value
    _atomic_write(path, json.dumps(raw, indent=2, sort_keys=True) + "\n")

    record = {
        "timestamp": (now or datetime.now(UTC)).isoformat().replace("+00:00", "Z"),
        "key": key,
        "old": old_value,
        "new": new_value,
        "by": who,
    }
    with open(change_log_path(path), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
    return record


def settings_dict(settings: Settings) -> dict[str, Any]:
    return asdict(settings)
