import asyncio
import json

import pytest

from conftest import FAKE_PLACES_KEY, FAKE_TOKEN, FAKE_VIN
from waypoint_route import places, sender
from waypoint_route.config import Settings
from waypoint_route.errors import ExitCode, WaypointRouteError
from waypoint_route.stops import parse_stops


class FakeResp:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def json(self, content_type=None):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.kwargs = []

    def post(self, url, json=None, headers=None, **kwargs):
        self.requests.append((url, json, headers))
        self.kwargs.append(kwargs)
        return FakeResp(*self.responses.pop(0))


def test_resolution_uses_text_search_field_mask_and_preserves_order():
    stops = parse_stops(["FAKE_PLACE_A", "addr:1 Fake Street", "FAKE_PLACE_C"], Settings())
    session = FakeSession([(200, {"places": [{"id": "FAKE_RESOLVED_B"}]})])
    ids = asyncio.run(places.resolve_stops(session, FAKE_PLACES_KEY, stops, Settings()))
    assert ids == ["FAKE_PLACE_A", "FAKE_RESOLVED_B", "FAKE_PLACE_C"]
    url, body, headers = session.requests[0]
    assert url == "https://places.googleapis.com/v1/places:searchText"
    assert headers["X-Goog-FieldMask"] == "places.id"
    assert headers["X-Goog-Api-Key"] == FAKE_PLACES_KEY
    assert body["textQuery"] == "1 Fake Street"


def test_without_key_rejected():
    stops = parse_stops(["addr:1 Fake Street"], Settings())
    with pytest.raises(WaypointRouteError) as e:
        asyncio.run(places.resolve_stops(FakeSession([]), None, stops, Settings()))
    assert e.value.exit_code == ExitCode.USAGE


@pytest.mark.parametrize(
    "resp",
    [(200, {"places": []}), (200, {}), (403, {"error": "x"}), (200, {"places": [{"id": "bad id!"}]})],
)
def test_resolution_failures_exit_9(resp):
    stops = parse_stops(["addr:1 Fake Street"], Settings())
    with pytest.raises(WaypointRouteError) as e:
        asyncio.run(places.resolve_stops(FakeSession([resp]), FAKE_PLACES_KEY, stops, Settings()))
    assert e.value.exit_code == ExitCode.ADDRESS_RESOLUTION
    assert FAKE_PLACES_KEY not in e.value.message


def test_post_disables_redirects():
    stops = parse_stops(["addr:1 Fake Street"], Settings())
    session = FakeSession([(200, {"places": [{"id": "FAKE_RESOLVED_A"}]})])
    asyncio.run(places.resolve_stops(session, FAKE_PLACES_KEY, stops, Settings()))
    assert session.kwargs == [{"allow_redirects": False}]
    assert session.requests[0][2]["X-Goog-FieldMask"] == "places.id"


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_response_fails_exit_9(status):
    stops = parse_stops(["addr:1 Fake Street"], Settings())
    session = FakeSession([(status, {})])
    with pytest.raises(WaypointRouteError) as e:
        asyncio.run(places.resolve_stops(session, FAKE_PLACES_KEY, stops, Settings()))
    assert e.value.exit_code == ExitCode.ADDRESS_RESOLUTION
    assert f"HTTP {status}" in e.value.message
    assert FAKE_PLACES_KEY not in e.value.message
    assert len(session.requests) == 1


def test_places_429_fails_immediately_exit_9():
    stops = parse_stops(["addr:1 Fake Street"], Settings())
    # A second response is queued so a retry would succeed if one happened.
    session = FakeSession([(429, {"error": "x"}), (200, {"places": [{"id": "FAKE_RESOLVED_A"}]})])
    with pytest.raises(WaypointRouteError) as e:
        asyncio.run(places.resolve_stops(session, FAKE_PLACES_KEY, stops, Settings()))
    assert e.value.exit_code == ExitCode.ADDRESS_RESOLUTION
    assert e.value.exit_code != ExitCode.RATE_LIMITED
    assert "Places API rate or quota limit" in e.value.message
    assert "stop 1" in e.value.message
    assert FAKE_PLACES_KEY not in e.value.message
    assert len(session.requests) == 1


def test_cli_resolves_before_sending(run_cli, key_file, token_file, places_key_file, monkeypatch):
    order = []

    async def fake_resolve(session, api_key, text, settings, position):
        order.append("resolve")
        assert api_key == FAKE_PLACES_KEY
        return f"FAKE_RESOLVED_{position}"

    async def fake_send_once(session, token, key, vin, waypoints, settings):
        order.append("send")
        assert token == FAKE_TOKEN
        return {"response": {"result": True, "reason": ""}}

    monkeypatch.setattr(places, "resolve_address", fake_resolve)
    monkeypatch.setattr(sender, "_send_once", fake_send_once)
    r = run_cli(
        [
            "--key-file", str(key_file), "--token-file", str(token_file), "--vin", FAKE_VIN,
            "--places-key-file", str(places_key_file),
            "FAKE_PLACE_A", "addr:2 Fake Road",
        ]
    )
    assert r.code == 0, r.err
    assert order == ["resolve", "send"]
    assert json.loads(r.out)["waypoints"] == "refId:FAKE_PLACE_A,refId:FAKE_RESOLVED_2"
    assert FAKE_PLACES_KEY not in r.both
