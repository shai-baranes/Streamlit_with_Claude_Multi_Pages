"""Server-defined polygon examples, validation and date line placement."""

import math
from pathlib import Path

from matplotlib.path import Path as MapPath
import pytest

from framework.config import ALWAYS_LOAD_COLUMNS
from framework.data import load_dataset
from framework.trajectory import prepare_trajectory
from framework.trajectory_polygons import load_polygons
import trajectory_polygons


TRIANGLE = [(35, 32), (36, 32), (35, 33), (35, 32)]


def test_examples_cross_separate_parts_of_displayed_sample():
    source = Path(__file__).resolve().parents[1] / "synthetic_sales_data_real_header.csv"
    frame = load_dataset(source, source.name, ALWAYS_LOAD_COLUMNS).frame
    route = prepare_trajectory(frame, max_frames=120, map_only=True).frame
    polygons, warnings = load_polygons(route["M_POS_LONG"])
    assert not warnings
    assert len(polygons) == 2
    assert len({area["color"] for area in polygons}) == 2
    sections = []
    for area in polygons:
        assert not area["visible"]
        assert len(area["points"]) == 20
        assert area["points"][0] == area["points"][-1]
        inside = MapPath(area["points"]).contains_points(route[["M_POS_LONG", "M_POS_LAT"]])
        assert not inside[0] and not inside[-1]
        assert (inside[1:] != inside[:-1]).sum() == 2
        sections.append(inside)
    assert not (sections[0] & sections[1]).any()


@pytest.mark.parametrize("units", ["deg", "RAD", "radians", "", None, ["rad"]])
def test_only_rad_selects_radians(monkeypatch, units):
    points = [(0, 0), (1, 0), (1, 1), (0, 0)]
    monkeypatch.setattr(trajectory_polygons, "POLYGONS", [
        {"points": points},
        {"points": points, "geo_cord_units": units},
    ])
    polygons, warnings = load_polygons([0])
    assert not warnings
    assert polygons[0]["points"] == polygons[1]["points"] == points


def test_mixed_units_across_date_line(monkeypatch):
    points = [(179, 10), (-179, 10), (-179, 12), (179, 10)]
    radians = [(math.radians(lon), math.radians(lat)) for lon, lat in points]
    monkeypatch.setattr(trajectory_polygons, "POLYGONS", [
        {"points": points, "geo_cord_units": "deg"},
        {"points": radians, "geo_cord_units": "rad"},
    ])
    polygons, warnings = load_polygons([178, 182])
    assert not warnings
    for actual, expected in zip(polygons[1]["points"], polygons[0]["points"], strict=True):
        assert actual == pytest.approx(expected)
    assert radians[1][0] == math.radians(-179)


def test_per_route_visibility_names_and_date_line(monkeypatch):
    points = [(179, 10), (-179, 10), (-179, 12), (179, 10)]
    monkeypatch.setattr(trajectory_polygons, "POLYGONS", [
        {"points": points, "name": "  East  ", "visible_by_default": True},
        {"points": TRIANGLE},
    ])
    east, warnings = load_polygons([178, 182])
    assert not warnings
    assert [area["name"] for area in east] == ["East", "Polygon 2"]
    assert [area["visible"] for area in east] == [True, False]
    assert [p[0] for p in east[0]["points"]] == pytest.approx([179, 181, 181, 179])
    east[0]["visible"] = False
    west, warnings = load_polygons([-182, -178])
    assert not warnings and west[0]["visible"]
    assert [p[0] for p in west[0]["points"]] == pytest.approx([-181, -179, -179, -181])
    assert points[1] == (-179, 10)


@pytest.mark.parametrize("invalid", [
    None, {}, {"points": TRIANGLE[:-1]}, {"points": TRIANGLE + [(35, 34)]},
    {"points": [TRIANGLE[0], TRIANGLE[1], TRIANGLE[0], TRIANGLE[0]]},
    {"points": [(0, 0), (1, 1), (2, 2), (0, 0)]},
    {"points": TRIANGLE, "visible_by_default": "False"},
    {"points": TRIANGLE, "name": 4},
    {"geo_cord_units": "rad", "points": [(0, 0), (3.15, 0), (1, 1), (0, 0)]},
    {"geo_cord_units": "rad", "points": [(0, 0), (1, -1.58), (1, 1), (0, 0)]},
    *[{"points": [TRIANGLE[0], pair, *TRIANGLE[1:]]} for pair in (
        (False, 12), ("1", 2), (181, 32), (30, -91), (float("nan"), 32),
        (10, float("inf")), (0,), (1, 2, 3),
    )],
])
def test_invalid_entry_preserves_other_polygons(monkeypatch, invalid):
    monkeypatch.setattr(trajectory_polygons, "POLYGONS", [invalid, {"points": TRIANGLE}])
    polygons, warnings = load_polygons([35])
    assert len(warnings) == 1 and "Polygon 1" in warnings[0]
    assert [area["name"] for area in polygons] == ["Polygon 2"]


def test_missing_and_malformed_configuration(monkeypatch):
    monkeypatch.setattr(trajectory_polygons, "POLYGONS", [])
    assert load_polygons([30]) == ([], [])
    monkeypatch.setattr(trajectory_polygons, "POLYGONS", "bad")
    assert load_polygons([30])[1]
    monkeypatch.delattr(trajectory_polygons, "POLYGONS")
    assert load_polygons([30])[1]
