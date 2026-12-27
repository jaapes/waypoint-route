import json

from conftest import FAKE_PLACES_KEY, FAKE_TOKEN, FAKE_VIN
from waypoint_route import places, sender
from waypoint_route.errors import ExitCode


def _argv(key_file, token_file, *stops, extra=()):
    return ["--dry-run", "--key-file", str(key_file), "--token-file", str(token_file), "--vin", FAKE_VIN, *extra, *stops]


def test_dry_run_prints_request_and_makes_no_network_calls(run_cli, key_file, token_file, no_network, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("must not send in dry-run")

    monkeypatch.setattr(sender, "TeslaFleetApi", boom)
    r = run_cli(_argv(key_file, token_file, "FAKE_PLACE_A", "refId:FAKE_PLACE_B", "FAKE_PLACE_C", extra=["--region", "eu"]))
    assert r.code == 0, r.err
    assert no_network == []
    out = json.loads(r.out)
    assert out["command"] == "navigation_waypoints_request"
    assert out["waypoints"] == "refId:FAKE_PLACE_A,refId:FAKE_PLACE_B,refId:FAKE_PLACE_C"
    assert out["stop_count"] == 3
    assert out["region"] == "eu"
    assert out["dry_run"] is True
    for secret in (FAKE_TOKEN, FAKE_VIN, str(key_file.read_text())[30:60]):
        assert secret not in r.both


def test_dry_run_with_addr_stop_does_not_call_google(run_cli, key_file, token_file, places_key_file, no_network, monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("must not resolve in dry-run")

    monkeypatch.setattr(places, "resolve_address", boom)
    r = run_cli(
        _argv(key_file, token_file, "FAKE_PLACE_A", "addr:1 Fake Street, Testville", extra=["--places-key-file", str(places_key_file)])
    )
    assert r.code == 0, r.err
    assert no_network == []
    out = json.loads(r.out)
    assert out["address_resolution_needed"] is True
    assert out["unresolved_stops"] == [2]
    assert out["waypoints"] == "refId:FAKE_PLACE_A,refId:<unresolved:2>"
    assert FAKE_PLACES_KEY not in r.both
    assert "Fake Street" not in r.both


def test_addr_without_places_key_rejected(run_cli, key_file, token_file, no_network):
    r = run_cli(_argv(key_file, token_file, "addr:1 Fake Street"))
    assert r.code == ExitCode.USAGE
    assert "Places API key" in r.err


def test_dry_run_still_validates_key_file(run_cli, token_file, tmp_path, no_network):
    r = run_cli(_argv(tmp_path / "missing.pem", token_file, "FAKE_PLACE_A"))
    assert r.code == ExitCode.CONFIG


def test_stops_from_stdin_and_repeated_option(run_cli, key_file, token_file, no_network):
    r = run_cli(_argv(key_file, token_file, extra=["--stops-stdin"]), stdin=b"FAKE_PLACE_B\nFAKE_PLACE_A\n")
    assert r.code == 0, r.err
    assert json.loads(r.out)["waypoints"] == "refId:FAKE_PLACE_B,refId:FAKE_PLACE_A"
    r = run_cli(_argv(key_file, token_file, extra=["--stop", "FAKE_PLACE_C", "--stop", "FAKE_PLACE_A"]))
    assert json.loads(r.out)["waypoints"] == "refId:FAKE_PLACE_C,refId:FAKE_PLACE_A"


def test_mixed_stop_sources_rejected(run_cli, key_file, token_file):
    r = run_cli(_argv(key_file, token_file, "FAKE_PLACE_A", extra=["--stop", "FAKE_PLACE_B"]))
    assert r.code == ExitCode.USAGE


def test_cli_max_stops_override(run_cli, key_file, token_file):
    r = run_cli(_argv(key_file, token_file, "FAKE_PLACE_A", "FAKE_PLACE_B", extra=["--max-stops", "1"]))
    assert r.code == ExitCode.USAGE
    assert "max_stops is 1" in r.err


def test_invalid_region_rejected(run_cli, key_file, token_file):
    assert run_cli(_argv(key_file, token_file, "FAKE_PLACE_A", extra=["--region", "xx"])).code == ExitCode.USAGE


def test_explicit_send_subcommand(run_cli, key_file, token_file, no_network):
    assert run_cli(["send", *_argv(key_file, token_file, "FAKE_PLACE_A")]).code == 0
