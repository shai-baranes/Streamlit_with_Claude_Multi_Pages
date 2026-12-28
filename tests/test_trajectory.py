from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from framework.config import ALWAYS_LOAD_COLUMNS
from framework.data import load_dataset, load_projection
from framework.trajectory import (
    SECONDARY_TRAJECTORY_COLUMNS,
    advance_frame,
    dataset_trajectory,
    missing_trajectory_columns,
    prepare_trajectory,
    trajectory_separation_meters,
    trajectory_identity,
)
import framework.terrain as terrain_module


ROOT = Path(__file__).resolve().parents[1]


def test_prepared_routes_are_projection_private_and_separate():
    path = ROOT / "synthetic_sales_data_real_header.csv"
    first = load_dataset(path, path.name, ALWAYS_LOAD_COLUMNS)
    second = load_dataset(path, path.name, ALWAYS_LOAD_COLUMNS)
    route_2d = dataset_trajectory(first, first.frame, 120, map_only=True)
    route_3d = dataset_trajectory(first, first.frame, 300)
    assert dataset_trajectory(first, first.frame, 120, map_only=True) is route_2d
    assert dataset_trajectory(first, first.frame, 300) is route_3d
    assert len(route_2d.frame) <= 120 and len(route_3d.frame) <= 300
    assert route_2d is not route_3d
    other_route = dataset_trajectory(second, second.frame, 300)
    assert other_route is not route_3d
    pd.testing.assert_frame_equal(other_route.frame, route_3d.frame)


def test_sample_trajectory_profile():
    path = ROOT / "synthetic_sales_data_real_header.csv"
    source = load_dataset(path, path.name, ALWAYS_LOAD_COLUMNS).frame
    assert len(source) == 1_501
    assert list(source.columns) == ["% Time", *ALWAYS_LOAD_COLUMNS, "Seconds elapsed"]
    trajectory_columns = (
        "M_POS_LONG", "M_POS_LAT", "M_POS_ALT", *SECONDARY_TRAJECTORY_COLUMNS
    )
    assert set(trajectory_columns).issubset(ALWAYS_LOAD_COLUMNS)
    assert source[["Seconds", "Seconds elapsed", *trajectory_columns]].notna().all().all()
    assert source["Seconds"].tolist() == pytest.approx(
        [50.0, *(50.0 + index * 0.5 for index in range(1500))]
    )
    # The report begins with a zero-coordinate startup row at the first timestamp.
    assert (source.loc[0, list(trajectory_columns)] == 0).all()
    prepared = prepare_trajectory(source, max_frames=len(source))
    assert prepared.source_rows == 1501 and prepared.startup_rows == 1
    assert prepared.invalid_rows == 0 and not prepared.reduced
    frame = prepared.frame
    assert len(frame) == 1500
    assert frame["Seconds elapsed"].tolist() == pytest.approx(
        [*(index * 0.01 for index in range(1499)), 14.998]
    )
    assert frame["M_POS_LONG"].between(34.6, 35.9).all()
    assert frame["M_POS_LAT"].between(31.9, 33.5).all()
    assert frame["M_POS_ALT"].between(250, 12_500).all()
    # The synthetic profile climbs, cruises high, and finishes after a descent.
    assert frame.loc[400:1100, "M_POS_ALT"].median() > 10_000
    assert frame["M_POS_ALT"].iloc[-1] < frame.loc[750, "M_POS_ALT"]
    assert frame["smc_pos_lon"].between(34.6, 35.9).all()
    assert frame["smc_pos_lat"].between(31.9, 33.5).all()
    assert frame["smc_pos_alt"].between(250, 12_800).all()
    # The second aircraft stays adjacent while its smooth lateral spacing changes.
    north_km = (frame["smc_pos_lat"] - frame["M_POS_LAT"]) * 111.32
    east_km = (
        (frame["smc_pos_lon"] - frame["M_POS_LONG"])
        * 111.32
        * np.cos(np.radians(frame["M_POS_LAT"]))
    )
    separation_km = np.hypot(north_km, east_km)
    assert separation_km.between(1.0, 2.5).all()
    assert separation_km.max() - separation_km.min() > 0.8


def test_sample_power_states_follow_elapsed_thresholds():
    path = ROOT / "synthetic_sales_data_real_header.csv"
    frame = load_dataset(path, path.name, ALWAYS_LOAD_COLUMNS).frame
    thresholds = {"Power_1": 1.2, "Power_2": 1.4, "Power_3": 1.6, "Power_4": 1.8}
    assert set(thresholds).issubset(ALWAYS_LOAD_COLUMNS)
    for column, threshold in thresholds.items():
        # Each device transitions exactly once and remains powered thereafter.
        expected = np.where(frame["Seconds elapsed"] >= threshold, "ON", "OFF")
        assert frame[column].isin({"ON", "OFF"}).all()
        assert frame[column].tolist() == expected.tolist()


def test_preparation_coerces_sorts_filters_and_reduces():
    frame = pd.DataFrame(
        {
            "Seconds elapsed": [3, "1", 2, 4, 5],
            "M_POS_LONG": [35, "34.8", 181, 35.2, 35.3],
            "M_POS_LAT": [33, "32", 32.5, None, 33.2],
            "M_POS_ALT": [1000, "500", 800, 900, 1100],
        }
    )
    result = prepare_trajectory(frame, max_frames=2)
    assert result.source_rows == 5
    assert result.invalid_rows == 2
    assert result.reduced
    assert result.frame["Seconds elapsed"].tolist() == [1.0, 5.0]


def test_mmc_velocity_counts_turns_and_climbs_between_retained_frames():
    # Fly 40 m out and back with a 30 m climb then descent on each leg.
    frame = pd.DataFrame({
        "Seconds elapsed": [0, .5, 1], "M_POS_LONG": 35,
        "M_POS_LAT": [32, 32 + np.degrees(40 / 6_371_000), 32], "M_POS_ALT": [100, 130, 100],
    })
    result = prepare_trajectory(frame, max_frames=2).frame
    assert result[["projected_mps", "actual_mps"]].iloc[0].isna().all()
    assert result.projected_mps.iloc[-1] == pytest.approx(80)
    assert result.actual_mps.iloc[-1] == pytest.approx(100)


def test_mmc_velocity_uses_full_precision_and_prorates_the_window():
    frame = pd.DataFrame({
        "%  Time": ["50", "50.2004", "51.0004", "54.0004"],
        "Seconds elapsed": [0, .2, 1, 4],
        "M_POS_LONG": 35, "M_POS_LAT": 32, "M_POS_ALT": [100, 120.04, 120.04, 270.04],
    })
    route = prepare_trajectory(frame).frame
    assert route.projected_mps.iloc[1:].tolist() == [0, 0, 0]
    # First climb at 100 m/s, then only 0.2 s of climb in the last second.
    assert route.actual_mps.iloc[1:].tolist() == pytest.approx([100, 20, 50])
    assert route.acceleration_mps2.iloc[:2].isna().all()
    assert route.acceleration_mps2.iloc[2:].tolist() == pytest.approx([-100, 10])


def test_mmc_acceleration_waits_for_distinct_valid_speeds():
    frame = pd.DataFrame({
        "% Time": ["10", "11", "11", "bad", "12", "13"],
        "Seconds elapsed": [0, 1, 1, 1.5, 2, 3],
        "M_POS_LONG": 35, "M_POS_LAT": 32, "M_POS_ALT": [100, 110, 900, 800, 130, 150],
    })
    route = prepare_trajectory(frame).frame
    assert route.acceleration_mps2.iloc[:4].isna().all()
    assert route.acceleration_mps2.iloc[4:].tolist() == pytest.approx([10, 0])


def test_mmc_acceleration_uses_playback_intervals_and_full_track_speeds():
    source = pd.DataFrame({
        "Seconds elapsed": [0, .5, 1, 2, 3, 4, 5],
        "M_POS_LONG": 35, "M_POS_LAT": 32, "M_POS_ALT": [100, 105, 100, 110, 130, 135, 135],
    })
    route = prepare_trajectory(source, max_frames=4).frame
    assert route.actual_mps.iloc[1:].tolist() == pytest.approx([10, 20, 0])
    assert route.acceleration_mps2.iloc[:2].isna().all()
    assert route.acceleration_mps2.iloc[2:].tolist() == pytest.approx([5, -10])


def test_mmc_velocity_weights_irregular_samples_by_elapsed_time():
    # The last second contains half the first leg and the entire second leg.
    frame = pd.DataFrame({
        "Seconds elapsed": [0, .8, 1.4], "M_POS_LONG": 35,
        "M_POS_LAT": 32, "M_POS_ALT": [100, 180, 120],
    })
    route = prepare_trajectory(frame).frame
    assert route.actual_mps.iloc[-1] == pytest.approx(40 + 60)


def test_mmc_velocity_skips_invalid_and_repeated_times():
    frame = pd.DataFrame({
        "% Time": ["1", "1", "bad", "2", "3"],
        "Seconds elapsed": [0, 0, .5, 1, 2], "M_POS_LONG": 35, "M_POS_LAT": 32,
        "M_POS_ALT": [100, 500, 900, 110, 110],
    })
    route = prepare_trajectory(frame).frame
    assert route.actual_mps.iloc[:3].isna().all()
    assert route.actual_mps.iloc[3:].tolist() == pytest.approx([10, 0])
    assert route.acceleration_mps2.iloc[:4].isna().all()
    assert route.acceleration_mps2.iloc[4] == pytest.approx(-10)


def test_preparation_keeps_complete_secondary_route_on_shared_frames():
    frame = pd.DataFrame(
        {
            "Seconds elapsed": [1, 0], "M_POS_LONG": [35, 34], "M_POS_LAT": [33, 32],
            "M_POS_ALT": [1000, 500], "smc_pos_lon": [35.01, 34.01],
            "smc_pos_lat": [32.99, 31.99], "smc_pos_alt": [1100, 600],
        }
    )
    result = prepare_trajectory(frame)
    assert list(result.frame.columns) == [
        "Seconds elapsed", "M_POS_LONG", "M_POS_LAT", "M_POS_ALT", *SECONDARY_TRAJECTORY_COLUMNS,
        "projected_mps", "actual_mps", "acceleration_mps2",
    ]
    assert result.frame["Seconds elapsed"].tolist() == [0, 1]
    assert result.frame["smc_pos_alt"].tolist() == [600, 1100]
    separation = trajectory_separation_meters(result.frame)
    assert len(separation) == 2 and (separation > 0).all()


def test_elapsed_time_alone_controls_sort_validation_and_identity():
    frame = pd.DataFrame({
        "Seconds": [1, 2, 3, 4, 5],
        "Seconds elapsed": [0.021, np.inf, None, 0.010, 0.010],
        "M_POS_LONG": [35, 36, 37, 38, 39], "M_POS_LAT": 32, "M_POS_ALT": 100,
    })
    result = prepare_trajectory(frame)
    assert result.invalid_rows == 2
    assert result.frame["Seconds elapsed"].tolist() == [0.010, 0.010, 0.021]
    assert result.frame.M_POS_LONG.tolist() == [38, 39, 35]
    assert trajectory_identity(frame) == trajectory_identity(frame.drop(columns="Seconds"))
    assert trajectory_identity(frame) != trajectory_identity(frame.assign(**{"Seconds elapsed": 0}))


def test_map_uses_primary_coordinates_and_retains_elapsed_endpoints():
    frame = pd.DataFrame({
        "Seconds elapsed": [0, 0.1, 0.1, 0.2, 0.3, 0.4, np.inf],
        "M_POS_LONG": [0, 0, 34, 35, 36, 37, 38],
        "M_POS_LAT": [0, 32, 32, 91, 33, 0, 33],
        "M_POS_ALT": [None] * 7, "smc_pos_lon": 181, "smc_pos_lat": 91, "smc_pos_alt": 0,
    })
    route = prepare_trajectory(frame, max_frames=3, map_only=True)
    assert route.invalid_rows == 2 and route.startup_rows == 1 and route.reduced
    assert list(route.frame) == ["Seconds elapsed", "M_POS_LONG", "M_POS_LAT"]
    assert route.frame["Seconds elapsed"].tolist() == [0.1, 0.1, 0.4]
    assert route.frame.M_POS_LONG.tolist() == [0, 34, 37]


def test_trim_only_initial_zeros_after_stable_sort_before_reduction():
    frame = pd.DataFrame({
        "Seconds elapsed": [53, 49, 48, 50, 50, 51, 52, 54],
        "M_POS_LONG": [34, 0, 181, 34, 35, 0, 34, 36],
        "M_POS_LAT": [32, 32, 32, "0", 33, 32, 0, 34],
        "M_POS_ALT": [100, 100, 100, 100, 200, 100, 50, 0],
    })
    result = prepare_trajectory(frame)
    assert result.invalid_rows == 1 and result.startup_rows == 2
    assert result.frame["Seconds elapsed"].tolist() == [50, 51, 52, 53, 54]
    assert result.frame.M_POS_LONG.tolist() == [35, 0, 34, 34, 36]
    assert result.frame.M_POS_LAT.tolist() == [33, 32, 0, 32, 34]
    reduced = prepare_trajectory(frame, max_frames=3)
    assert reduced.reduced and reduced.frame["Seconds elapsed"].tolist() == [50, 52, 54]
    assert reduced.frame.M_POS_ALT.tolist() == [200, 50, 0]


@pytest.mark.parametrize("column", ["M_POS_LONG", "M_POS_LAT", "M_POS_ALT", *SECONDARY_TRAJECTORY_COLUMNS])
def test_both_aircraft_start_on_the_first_shared_nonzero_sample(column):
    frame = pd.DataFrame({
        "Seconds elapsed": [0, 1, 2, 3], "M_POS_LONG": 34, "M_POS_LAT": 32, "M_POS_ALT": 100,
        "smc_pos_lon": 35, "smc_pos_lat": 33, "smc_pos_alt": 120,
    })
    assert prepare_trajectory(frame).frame["Seconds elapsed"].iloc[0] == 0
    frame.loc[[0, 1, 3], column] = 0
    result = prepare_trajectory(frame)
    assert result.startup_rows == 2 and result.invalid_rows == 0
    assert result.frame["Seconds elapsed"].tolist() == [2, 3]
    assert result.frame[column].iloc[-1] == 0
    assert len(frame) == 4
    frame.loc[2, column] = 0
    empty = prepare_trajectory(frame)
    assert empty.frame.empty and empty.startup_rows == 4


def test_preparation_requires_fields_and_frame_capacity():
    with pytest.raises(ValueError, match="M_POS_LONG"):
        prepare_trajectory(pd.DataFrame({"Seconds elapsed": [0]}))
    with pytest.raises(ValueError, match="at least 2"):
        prepare_trajectory(pd.DataFrame(columns=[*ALWAYS_LOAD_COLUMNS, "Seconds elapsed"]), 1)
    assert missing_trajectory_columns(pd.DataFrame({"Seconds elapsed": []})) == [
        "M_POS_LONG",
        "M_POS_LAT",
        "M_POS_ALT",
    ]


def test_identity_and_playback_boundaries():
    frame = pd.DataFrame(
        {"Seconds elapsed": [0, 1], "M_POS_LONG": [34, 35], "M_POS_LAT": [32, 33], "M_POS_ALT": [0, 1]}
    )
    assert trajectory_identity(frame, "version-a") == "version-a"
    assert trajectory_identity(frame) != trajectory_identity(frame.assign(M_POS_ALT=[0, 2]))
    assert advance_frame(0, 2) == (1, True)
    assert advance_frame(1, 2) == (1, True)
    assert advance_frame(-4, 2) == (1, True)
    assert advance_frame(4, 0) == (0, True)


def test_sample_projection_keeps_trajectory_fields():
    frame = load_projection(ROOT / "synthetic_sales_data_real_header.csv", ALWAYS_LOAD_COLUMNS)
    assert list(frame.columns) == ALWAYS_LOAD_COLUMNS


def test_warning_sleeve_uses_mesh_geometry():
    chart = (ROOT / "framework" / "trajectory_chart.py").read_text(encoding="utf-8")
    assert 'type: "mesh3d"' in chart
    assert "Two triangles per segment" in chart
    assert '<select id="trajectory-fps">' in chart
    assert 'current["Seconds elapsed"].toFixed(3)' in chart
    assert 'current.Seconds' not in chart
    assert 'id="trajectory-route-1"' in chart and 'id="trajectory-route-2"' in chart
    assert 'id="trajectory-ocean"' in chart
    assert 'id="trajectory-play"' in chart and 'id="trajectory-pause"' in chart
    assert 'value="10">10 fps</option>' in chart
    assert "data.ocean && oceanToggle.checked" in chart
    assert "player.state.showOcean" in chart
    assert 'data-attr="dragmode"' in chart
    assert ".modebar-btn.active" in chart
    assert '"scene.dragmode": false' in chart
    assert "scheduleStateSave" in chart
    assert 'name: "Ocean"' in chart
    assert 'color: "#87CEEB", opacity: 0.55' in chart


def test_ocean_uses_only_primary_endpoints_in_either_direction(monkeypatch):
    monkeypatch.setattr(terrain_module, "ENABLE_OCEAN", True)
    route = pd.DataFrame({
        "M_POS_LONG": [35, 38, 34], "M_POS_LAT": [32, 29, 33],
        "smc_pos_lon": [37, 39, 38], "smc_pos_lat": [34, 35, 36],
    })
    ocean = terrain_module.ocean_surface(route)
    assert ocean == terrain_module.ocean_surface(route.iloc[::-1])
    assert ocean == {
        "M_POS_LONG": [34, 35, 35, 34],
        "M_POS_LAT": [32, 32, 33, 33],
        "altitude_km": [0, 0, 0, 0],
    }


@pytest.mark.parametrize(("M_POS_LONG", "M_POS_LAT"), [(34, 32), (180, -90), (-180, 90)])
def test_ocean_has_nonzero_width_for_coincident_endpoints(M_POS_LONG, M_POS_LAT):
    route = pd.DataFrame({"M_POS_LONG": [M_POS_LONG] * 2, "M_POS_LAT": [M_POS_LAT] * 2})
    ocean = terrain_module.ocean_surface(route)
    for axis, limit in (("M_POS_LONG", 180), ("M_POS_LAT", 90)):
        low, high = min(ocean[axis]), max(ocean[axis])
        assert -limit <= low < high <= limit
        assert high - low <= 0.000201


@pytest.mark.parametrize("longitudes", [[179, -179], [-179, 179]])
def test_world_map_fits_date_line_and_preserves_polar_positions(longitudes):
    from framework.trajectory_map import longitude_scale, offline_map_layout, unwrap_longitudes

    latitudes = np.array([89.0, 90.0])
    scale = longitude_scale(latitudes)
    projected = unwrap_longitudes(longitudes) * scale
    assert abs(projected[1] - projected[0]) == pytest.approx(2 * scale)
    layout = offline_map_layout(projected, latitudes, scale, zoom=9)
    west, east = layout["xaxis"]["range"]
    south, north = layout["yaxis"]["range"]
    assert west < min(projected) < max(projected) < east
    assert east - west < 1
    assert south < 89 and north > 90
    assert layout["images"][0]["source"].startswith("data:image/svg+xml;base64,")
    assert layout["images"][0]["y"] == 90
