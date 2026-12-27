from dataclasses import replace

import pytest

from waypoint_route.config import Settings
from waypoint_route.errors import ExitCode, WaypointRouteError
from waypoint_route.stops import (
    encode_preview,
    encode_waypoints,
    parse_stops,
    stops_from_lines,
)

S = Settings()


def test_order_preserved_and_encoded():
    raw = ["FAKE_PLACE_C", "refId:FAKE_PLACE_A", "FAKE_PLACE_B"]
    stops = parse_stops(raw, S)
    ids = [s.place_id for s in stops]
    assert ids == ["FAKE_PLACE_C", "FAKE_PLACE_A", "FAKE_PLACE_B"]
    assert encode_waypoints(ids) == "refId:FAKE_PLACE_C,refId:FAKE_PLACE_A,refId:FAKE_PLACE_B"


def test_single_stop_is_destination():
    assert encode_waypoints([s.place_id for s in parse_stops(["FAKE_DEST_1"], S)]) == "refId:FAKE_DEST_1"


@pytest.mark.parametrize(
    "bad",
    ["FAKE PLACE", "FAKE,PLACE", "FAKE:PLACE", "refId:", "abc", "x" * 513, "FAKE/PLACE", "FÄKE_PLACE", ""],
)
def test_invalid_place_ids_rejected(bad):
    with pytest.raises(WaypointRouteError) as e:
        parse_stops([bad], S)
    assert e.value.exit_code == ExitCode.USAGE


def test_place_id_charset_allows_dash_underscore_digits():
    assert parse_stops(["Fake-Place_09"], S)[0].place_id == "Fake-Place_09"


def test_length_bounds_are_configurable():
    s = replace(S, place_id_max_len=12)
    parse_stops(["FAKE_PLACE_A"], s)
    with pytest.raises(WaypointRouteError):
        parse_stops(["FAKE_PLACE_AB"], s)


def test_max_stops_enforced():
    s = replace(S, max_stops=2)
    with pytest.raises(WaypointRouteError) as e:
        parse_stops(["FAKE_PLACE_A", "FAKE_PLACE_B", "FAKE_PLACE_C"], s)
    assert e.value.exit_code == ExitCode.USAGE


def test_no_stops_rejected():
    with pytest.raises(WaypointRouteError):
        parse_stops([], S)


def test_addr_stop_parsed_and_previewed():
    stops = parse_stops(["FAKE_PLACE_A", "addr:Fake Street 1, Nowhere"], S)
    assert stops[1].needs_resolution
    assert encode_preview(stops) == "refId:FAKE_PLACE_A,refId:<unresolved:2>"


def test_stops_from_lines_ignores_blank_and_comments():
    assert stops_from_lines("FAKE_PLACE_A\n\n# note\n  FAKE_PLACE_B  \n") == ["FAKE_PLACE_A", "FAKE_PLACE_B"]
