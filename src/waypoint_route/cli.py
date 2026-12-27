"""Command-line interface for waypoint-route."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import sys
from collections.abc import Sequence
from typing import Any, NoReturn, TextIO

from . import __version__
from .config import (
    SETTING_KEYS,
    Settings,
    change_log_path,
    default_config_path,
    load_settings,
    set_setting,
    settings_dict,
    with_overrides,
)
from .errors import EXIT_CODE_HELP, ExitCode, WaypointRouteError
from .inputs import (
    decode_secret,
    load_private_key,
    read_from_fd,
    read_from_private_file,
    read_from_stdin,
    validate_vin,
)
from .places import missing_key_message
from .redact import RedactingFilter, Redactor
from .sender import COMMAND_NAME, send_route
from .stops import encode_preview, parse_stops, stops_from_lines

PROG = "waypoint-route"
SUBCOMMANDS = ("send", "config")
# Options that would put a secret on argv. Rejected before argparse runs so the
# value is never echoed in an "unrecognized arguments" message.
FORBIDDEN_ARGV_OPTIONS = ("--token", "--access-token", "--places-key", "--api-key", "--key")

DESCRIPTION = """\
Send ONE signed navigation_waypoints_request to a vehicle via the Fleet API.
Stops are Google Maps place IDs (optionally prefixed 'refId:'), in order; the
last stop is the final destination. One-shot: no polling, no scheduling.
"""

TOKEN_HELP = """\
token input (never on argv; exactly one):
  --token-stdin        read the OAuth access token from stdin
  --token-fd N         read it from an inherited file descriptor
  --token-file PATH    read it from a file with mode 0600 or stricter
The token is used as-is; it is never refreshed, stored, logged or echoed.
"""


class _Parser(argparse.ArgumentParser):
    """ArgumentParser whose errors exit 2 and never echo unknown argument values."""

    def error(self, message: str) -> NoReturn:
        if message.startswith("unrecognized arguments"):
            message = "unrecognized arguments (values not shown)"
        self.print_usage(sys.stderr)
        self.exit(ExitCode.USAGE, f"{self.prog}: error: {message}\n")


def _add_source(group: Any, name: str, what: str, allow_argv: bool = False) -> None:
    if allow_argv:
        group.add_argument(f"--{name}", metavar=name.upper(), help=f"{what} on argv")
    group.add_argument(f"--{name}-stdin", action="store_true", help=f"read {what} from stdin")
    group.add_argument(f"--{name}-fd", type=int, metavar="N", help=f"read {what} from fd N")
    group.add_argument(
        f"--{name}-file", metavar="PATH", help=f"read {what} from a file (mode 0600 or stricter)"
    )


def build_parser() -> argparse.ArgumentParser:
    fmt = argparse.RawDescriptionHelpFormatter
    parser = _Parser(
        prog=PROG,
        description=DESCRIPTION,
        epilog="Run 'waypoint-route send --help' for send options.\n\n" + EXIT_CODE_HELP,
        formatter_class=fmt,
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="{send,config}")

    send = sub.add_parser(
        "send",
        help="send the route (default)",
        description=DESCRIPTION,
        epilog=TOKEN_HELP + "\n" + EXIT_CODE_HELP,
        formatter_class=fmt,
        allow_abbrev=False,
    )
    send.add_argument("stops", nargs="*", metavar="STOP", help="ordered stops; last is destination")
    send.add_argument("--stop", action="append", default=[], help="add a stop (repeatable)")
    send.add_argument("--stops-stdin", action="store_true", help="read stops, one per line, from stdin")
    send.add_argument("--key-file", required=True, metavar="PATH", help="existing EC P-256 private key (PEM)")
    _add_source(send.add_argument_group("access token"), "token", "the access token")
    _add_source(send.add_argument_group("VIN"), "vin", "the VIN", allow_argv=True)
    _add_source(send.add_argument_group("Google Places key (for addr: stops)"), "places-key", "the Places API key")
    send.add_argument("--dry-run", action="store_true", help="validate and print the request; no network")
    send.add_argument("--config", metavar="PATH", help="config file path")
    ov = send.add_argument_group("setting overrides")
    ov.add_argument("--region", help="na, eu or cn")
    ov.add_argument("--max-stops", dest="max_stops")
    ov.add_argument("--timeout", dest="request_timeout_s", metavar="SECONDS", help="per-attempt request timeout")
    ov.add_argument("--retries", dest="retries", help="extra attempts for transient errors")
    ov.add_argument("--retry-backoff", dest="retry_backoff_s", metavar="SECONDS")
    ov.add_argument("--place-id-min-len", dest="place_id_min_len")
    ov.add_argument("--place-id-max-len", dest="place_id_max_len")
    ov.add_argument("--places-timeout", dest="places_timeout_s", metavar="SECONDS")
    ov.add_argument("--address-max-len", dest="address_max_len")

    cfg = sub.add_parser("config", help="show/set config, show change log", allow_abbrev=False)
    cfg.add_argument("--config", metavar="PATH", help="config file path")
    cfg_sub = cfg.add_subparsers(dest="config_command", metavar="{show,set,log}", required=True)
    cfg_sub.add_parser("show", help="print effective settings")
    cs = cfg_sub.add_parser("set", help="set KEY VALUE and log the change", allow_abbrev=False)
    cs.add_argument("key", choices=SETTING_KEYS, metavar="KEY", help=", ".join(SETTING_KEYS))
    cs.add_argument("value", metavar="VALUE")
    cs.add_argument("--by", required=True, metavar="WHO", help="who made the change (for the log)")
    cfg_sub.add_parser("log", help="print the config change log")
    return parser


OVERRIDE_DESTS = (
    "region",
    "max_stops",
    "request_timeout_s",
    "retries",
    "retry_backoff_s",
    "place_id_min_len",
    "place_id_max_len",
    "places_timeout_s",
    "address_max_len",
)


def _check_forbidden_argv(argv: Sequence[str]) -> None:
    for arg in argv:
        if arg == "--":
            break
        name = arg.split("=", 1)[0]
        if name in FORBIDDEN_ARGV_OPTIONS:
            raise WaypointRouteError(
                ExitCode.USAGE,
                f"{name} is not accepted on the command line; secrets must come from "
                "--token-stdin / --token-fd / --token-file (or the --places-key-* equivalents)",
            )


def _normalize_argv(argv: Sequence[str]) -> list[str]:
    argv = list(argv)
    if not argv or argv[0] in ("-h", "--help", "--version"):
        return argv
    if argv[0] not in SUBCOMMANDS:
        return ["send", *argv]
    return argv


class _Stdin:
    """Ensures stdin is consumed by at most one input."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._owner: str | None = None

    def read(self, what: str, limit: int) -> bytes:
        if self._owner is not None:
            raise WaypointRouteError(
                ExitCode.USAGE, f"stdin is already used for {self._owner}; cannot also read {what}"
            )
        self._owner = what
        return read_from_stdin(what, limit, self._stream)


def _read_source(args: Any, prefix: str, what: str, settings: Settings, stdin: _Stdin, required: bool) -> str | None:
    dest = prefix.replace("-", "_")
    chosen = [
        name
        for name, present in (
            ("stdin", getattr(args, f"{dest}_stdin")),
            ("fd", getattr(args, f"{dest}_fd") is not None),
            ("file", getattr(args, f"{dest}_file") is not None),
            ("argv", getattr(args, dest, None) is not None),
        )
        if present
    ]
    if len(chosen) > 1:
        raise WaypointRouteError(ExitCode.USAGE, f"give exactly one source for {what}")
    if not chosen:
        if required:
            raise WaypointRouteError(
                ExitCode.USAGE,
                f"{what} is required (--{prefix}-stdin, --{prefix}-fd or --{prefix}-file)",
            )
        return None
    limit = settings.secret_max_bytes
    source = chosen[0]
    if source == "argv":
        return str(getattr(args, dest))
    if source == "stdin":
        data = stdin.read(what, limit)
    elif source == "fd":
        data = read_from_fd(getattr(args, f"{dest}_fd"), what, limit)
    else:
        data = read_from_private_file(getattr(args, f"{dest}_file"), what, limit)
    return decode_secret(data, what)


def _emit(stream: TextIO, redactor: Redactor, text: str) -> None:
    stream.write(redactor(text) + "\n")
    stream.flush()


def _install_log_redaction(redactor: Redactor) -> None:
    """Library warnings go to stderr through the redactor; debug is never enabled."""
    for name in ("tesla_fleet_api", "aiohttp"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        handler = logging.StreamHandler(sys.stderr)
        handler.addFilter(RedactingFilter(redactor))
        handler.setLevel(logging.WARNING)
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING)
        logger.propagate = False


def _run_send(args: Any, stdin_stream: Any, stdout: TextIO, stderr: TextIO, redactor: Redactor) -> int:
    settings = with_overrides(
        load_settings(default_config_path(args.config)),
        {k: getattr(args, k) for k in OVERRIDE_DESTS},
    )
    stdin = _Stdin(stdin_stream)

    # Secrets first, so they are registered with the redactor before anything
    # else can fail and print a message.
    token = _read_source(args, "token", "access token", settings, stdin, required=True)
    redactor.add(token)
    places_key = _read_source(args, "places-key", "Places API key", settings, stdin, required=False)
    redactor.add(places_key)
    raw_vin = _read_source(args, "vin", "VIN", settings, stdin, required=True)
    assert raw_vin is not None and token is not None
    redactor.add_vin(raw_vin.strip())
    vin = validate_vin(raw_vin)
    redactor.add_vin(vin)

    sources = [bool(args.stops), bool(args.stop), bool(args.stops_stdin)]
    if sum(sources) > 1:
        raise WaypointRouteError(
            ExitCode.USAGE, "give stops in one way only: positional, --stop, or --stops-stdin"
        )
    if args.stops_stdin:
        data = stdin.read("stops", 1024 * 1024)
        raw_stops = stops_from_lines(data.decode("utf-8", errors="strict"))
    else:
        raw_stops = list(args.stops or args.stop)
    stops = parse_stops(raw_stops, settings)
    needs_resolution = [i for i, s in enumerate(stops, start=1) if s.needs_resolution]
    if needs_resolution and not places_key:
        raise WaypointRouteError(ExitCode.USAGE, missing_key_message())

    private_key = load_private_key(args.key_file, settings.key_file_require_private_mode)

    if args.dry_run:
        out = {
            "dry_run": True,
            "command": COMMAND_NAME,
            "waypoints": encode_preview(stops),
            "stop_count": len(stops),
            "region": settings.region,
            "vin": "[REDACTED-VIN]",
            "address_resolution_needed": bool(needs_resolution),
            "unresolved_stops": needs_resolution,
            "token": "present",
            "private_key": "loaded (EC P-256)",
        }
        _emit(stdout, redactor, json.dumps(out, indent=2))
        return ExitCode.OK

    result = asyncio.run(
        send_route(
            token=token,
            private_key=private_key,
            vin=vin,
            stops=stops,
            settings=settings,
            places_key=places_key,
            log=lambda msg: _emit(stderr, redactor, f"{PROG}: {msg}"),
        )
    )
    out = {
        "ok": True,
        "command": COMMAND_NAME,
        "waypoints": result.waypoints,
        "stop_count": result.stop_count,
        "region": result.region,
        "attempts": result.attempts,
        "reason": result.reason,
    }
    _emit(stdout, redactor, json.dumps(out, indent=2))
    return ExitCode.OK


def _run_config(args: Any, stdout: TextIO, redactor: Redactor) -> int:
    path = default_config_path(args.config)
    if args.config_command == "show":
        out = {"config_path": str(path), "settings": settings_dict(load_settings(path))}
        _emit(stdout, redactor, json.dumps(out, indent=2))
    elif args.config_command == "set":
        record = set_setting(path, args.key, args.value, args.by)
        _emit(stdout, redactor, json.dumps(record, sort_keys=True))
    else:
        log_path = change_log_path(path)
        if log_path.exists():
            stdout.write(log_path.read_text(encoding="utf-8"))
            stdout.flush()
    return ExitCode.OK


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: Any = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    stdin_stream = stdin if stdin is not None else sys.stdin.buffer
    redactor = Redactor()
    _install_log_redaction(redactor)
    try:
        _check_forbidden_argv(argv)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            args = build_parser().parse_args(_normalize_argv(argv))
        if args.command is None:
            build_parser().print_help(stdout)
            return ExitCode.USAGE
        if args.command == "config":
            return _run_config(args, stdout, redactor)
        return _run_send(args, stdin_stream, stdout, stderr, redactor)
    except WaypointRouteError as e:
        _emit(stderr, redactor, f"{PROG}: error: {e.message}")
        return e.exit_code
    except SystemExit as e:  # argparse --help / usage errors
        return int(e.code) if isinstance(e.code, int) else ExitCode.USAGE
    except KeyboardInterrupt:
        _emit(stderr, redactor, f"{PROG}: interrupted")
        return 130
    except BaseException as e:  # noqa: BLE001 - incl. BaseException-derived library errors
        _emit(stderr, redactor, f"{PROG}: unexpected error ({type(e).__name__})")
        return ExitCode.UNEXPECTED


def entrypoint() -> NoReturn:
    sys.exit(main())
