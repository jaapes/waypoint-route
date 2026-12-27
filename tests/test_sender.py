import asyncio
import json
from dataclasses import replace

import aiohttp
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from tesla_fleet_api import exceptions as tfe
from tesla_fleet_api.tesla import oauth
from tesla_fleet_api.tesla.fleet import TeslaFleetApi
from tesla_fleet_api.tesla.vehicle.signed import VehicleSigned

from conftest import FAKE_TOKEN, FAKE_VIN
from waypoint_route import sender
from waypoint_route.config import Settings
from waypoint_route.errors import ExitCode, WaypointRouteError

OK = {"response": {"result": True, "reason": ""}}
KEY = ec.generate_private_key(ec.SECP256R1())


class FakeApi:
    """Stands in for TeslaFleetApi; records constructor args and calls."""

    instances: list["FakeApi"] = []
    script: list = []
    calls: list[str] = []

    def __init__(self, session, access_token=None, region=None, **kwargs):
        self.session, self.access_token_arg, self.region = session, access_token, region
        self.private_key = None
        FakeApi.instances.append(self)
        api = self

        class Vehicles:
            def createSigned(self, vin):
                assert api.private_key is not None, "private_key must be set before createSigned"
                return FakeVehicle(vin)

        self.vehicles = Vehicles()


class FakeVehicle:
    def __init__(self, vin):
        self.vin = vin

    async def navigation_waypoints_request(self, waypoints):
        FakeApi.calls.append(waypoints)
        item = FakeApi.script.pop(0) if FakeApi.script else OK
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return await item()
        return item


@pytest.fixture
def fake_api(monkeypatch):
    FakeApi.instances, FakeApi.script, FakeApi.calls = [], [], []
    monkeypatch.setattr(sender, "TeslaFleetApi", FakeApi)

    def no_oauth(*a, **k):
        raise AssertionError("TeslaFleetOAuth must never be used")

    monkeypatch.setattr(oauth.TeslaFleetOAuth, "__init__", no_oauth)
    monkeypatch.setattr(oauth.TeslaFleetOAuth, "refresh_access_token", no_oauth)
    return FakeApi


sleeps: list[float] = []


async def fake_sleep(s):
    sleeps.append(s)


def send(settings=None, **kw):
    sleeps.clear()
    return asyncio.run(
        sender.send_waypoints(
            token=FAKE_TOKEN,
            private_key=KEY,
            vin=FAKE_VIN,
            waypoints="refId:FAKE_PLACE_A,refId:FAKE_PLACE_B",
            settings=settings or Settings(),
            session=object(),
            stop_count=2,
            sleep=fake_sleep,
            **kw,
        )
    )


def code_of(fn) -> ExitCode:
    with pytest.raises(WaypointRouteError) as e:
        fn()
    return e.value.exit_code


def test_success_passes_bare_string_token_and_no_refresh(fake_api):
    res = send()
    assert res.attempts == 1
    api = fake_api.instances[0]
    assert type(api.access_token_arg) is str and api.access_token_arg == FAKE_TOKEN
    assert not callable(api.access_token_arg)
    assert api.region == "na"
    assert fake_api.calls == ["refId:FAKE_PLACE_A,refId:FAKE_PLACE_B"]


def test_real_library_objects_build_signed_vehicle_without_network(no_network):
    async def build():
        api = TeslaFleetApi(_DummySession(),access_token=FAKE_TOKEN, region="na")
        api.private_key = KEY
        v = api.vehicles.createSigned(FAKE_VIN)
        assert isinstance(v, VehicleSigned)
        assert await api.access_token() == FAKE_TOKEN
        assert not isinstance(api, oauth.TeslaFleetOAuth)

    asyncio.run(build())
    assert no_network == []


class _DummySession:
    pass


def test_source_never_uses_oauth_or_key_creation():
    import pathlib

    src = pathlib.Path(sender.__file__).parent
    text = "\n".join(p.read_text() for p in src.glob("*.py"))
    for forbidden in ("TeslaFleetOAuth", ".get_private_key(", ".partner_login(", ".find_server(", ".refresh_access_token("):
        assert forbidden not in text


def test_402_stops_immediately_no_retry(fake_api):
    fake_api.script = [tfe.PaymentRequired(), OK]
    assert code_of(lambda: send(replace(Settings(), retries=3))) == ExitCode.PAYMENT_REQUIRED
    assert len(fake_api.calls) == 1
    assert sleeps == []


def test_429_stops_immediately_no_retry(fake_api):
    fake_api.script = [tfe.RateLimited(), OK]
    assert code_of(lambda: send(replace(Settings(), retries=3))) == ExitCode.RATE_LIMITED
    assert len(fake_api.calls) == 1
    assert sleeps == []


def test_other_402_subclass_by_status(fake_api):
    fake_api.script = [tfe.InsufficientCredits()]
    assert code_of(send) == ExitCode.PAYMENT_REQUIRED


@pytest.mark.parametrize("exc", [tfe.InvalidToken(), tfe.OAuthExpired(), tfe.Forbidden(), tfe.InvalidScope(), tfe.TeslaFleetMessageFaultUnknownKeyId()])
def test_auth_errors(fake_api, exc):
    fake_api.script = [exc]
    assert code_of(send) == ExitCode.AUTH
    assert len(fake_api.calls) == 1


def test_result_false_is_failure(fake_api):
    fake_api.script = [{"response": {"result": False, "reason": "not_supported"}}]
    with pytest.raises(WaypointRouteError) as e:
        send()
    assert e.value.exit_code == ExitCode.VEHICLE_REJECTED
    assert "not_supported" in e.value.message
    assert len(fake_api.calls) == 1


def test_malformed_response_is_unexpected(fake_api):
    fake_api.script = [{"weird": 1}]
    assert code_of(send) == ExitCode.UNEXPECTED


@pytest.mark.parametrize(
    "exc",
    [tfe.VehicleOffline(), tfe.InternalServerError(), tfe.BadGateway(), tfe.ServiceUnavailable(), tfe.GatewayTimeout(), aiohttp.ClientConnectionError("x"), TimeoutError()],
)
def test_transient_errors_retried_and_bounded(fake_api, exc):
    fake_api.script = [exc] * 10
    s = replace(Settings(), retries=2, retry_backoff_s=0.5)
    assert code_of(lambda: send(s)) == ExitCode.VEHICLE_UNAVAILABLE
    assert len(fake_api.calls) == 3
    assert sleeps == [0.5, 0.5]


def test_retries_zero_means_single_attempt(fake_api):
    fake_api.script = [tfe.VehicleOffline(), OK]
    assert code_of(lambda: send(replace(Settings(), retries=0))) == ExitCode.VEHICLE_UNAVAILABLE
    assert len(fake_api.calls) == 1


def test_transient_then_success(fake_api):
    fake_api.script = [tfe.VehicleOffline(), OK]
    res = send(replace(Settings(), retries=1))
    assert res.attempts == 2
    assert len(fake_api.calls) == 2


def test_per_attempt_timeout_enforced(fake_api):
    async def slow():
        await asyncio.sleep(5)
        return OK

    fake_api.script = [slow, slow]
    s = replace(Settings(), retries=1, request_timeout_s=0.05)
    assert code_of(lambda: send(s)) == ExitCode.VEHICLE_UNAVAILABLE
    assert len(fake_api.calls) == 2


def test_other_message_fault_is_rejection(fake_api):
    fake_api.script = [tfe.TeslaFleetMessageFaultInvalidCommand()]
    assert code_of(send) == ExitCode.VEHICLE_REJECTED


def test_error_messages_do_not_leak_payload(fake_api):
    fake_api.script = [tfe.InvalidRequest({"error": f"bad vehicle {FAKE_VIN} token {FAKE_TOKEN}"})]
    with pytest.raises(WaypointRouteError) as e:
        send()
    assert FAKE_VIN not in e.value.message and FAKE_TOKEN not in e.value.message


# --- through the CLI --------------------------------------------------------

def _cli(key_file, token_file, *extra):
    return ["--key-file", str(key_file), "--token-file", str(token_file), "--vin", FAKE_VIN, "--retry-backoff", "0", *extra]


@pytest.mark.parametrize(
    "script,code",
    [
        ([OK], 0),
        ([tfe.PaymentRequired()], 4),
        ([tfe.RateLimited()], 5),
        ([tfe.InvalidToken()], 3),
        ([{"response": {"result": False, "reason": "x"}}], 6),
        ([tfe.VehicleOffline()] * 5, 7),
        ([RuntimeError("boom")], 1),
    ],
)
def test_cli_exit_codes(run_cli, key_file, token_file, fake_api, script, code):
    fake_api.script = list(script)
    r = run_cli(_cli(key_file, token_file, "FAKE_PLACE_A", "FAKE_PLACE_B"))
    assert r.code == code, r.err
    assert FAKE_TOKEN not in r.both and FAKE_VIN not in r.both


def test_cli_success_output_and_vin_redaction(run_cli, key_file, token_file, fake_api):
    fake_api.script = [{"response": {"result": True, "reason": f"ok for {FAKE_VIN}"}}]
    r = run_cli(_cli(key_file, token_file, "FAKE_PLACE_B", "FAKE_PLACE_A"))
    assert r.code == 0, r.err
    out = json.loads(r.out)
    assert out["waypoints"] == "refId:FAKE_PLACE_B,refId:FAKE_PLACE_A"
    assert out["attempts"] == 1
    assert FAKE_VIN not in r.both
    assert "[REDACTED-VIN]" in out["reason"]


def test_cli_result_false_reason_redacted(run_cli, key_file, token_file, fake_api):
    fake_api.script = [{"response": {"result": False, "reason": f"{FAKE_TOKEN} {FAKE_VIN}"}}]
    r = run_cli(_cli(key_file, token_file, "FAKE_PLACE_A"))
    assert r.code == 6
    assert FAKE_TOKEN not in r.both and FAKE_VIN not in r.both
    assert "[REDACTED]" in r.err


def test_cli_retry_messages_redacted_and_bounded(run_cli, key_file, token_file, fake_api):
    fake_api.script = [tfe.VehicleOffline()] * 10
    r = run_cli(_cli(key_file, token_file, "--retries", "2", "FAKE_PLACE_A"))
    assert r.code == 7
    assert len(fake_api.calls) == 3
    assert r.err.count("retrying") == 2


def test_library_logging_redacted(run_cli, key_file, token_file, fake_api, capsys):
    import logging

    async def logs():
        logging.getLogger("tesla_fleet_api").warning("url /vehicles/%s token %s", FAKE_VIN, FAKE_TOKEN)
        return OK

    fake_api.script = [logs]
    r = run_cli(_cli(key_file, token_file, "FAKE_PLACE_A"))
    assert r.code == 0
    captured = capsys.readouterr()
    assert FAKE_VIN not in captured.err and FAKE_TOKEN not in captured.err
