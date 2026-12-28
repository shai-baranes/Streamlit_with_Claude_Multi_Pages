"""Pure preparation and playback helpers for dataset-backed trajectories."""

from dataclasses import dataclass
import hashlib

import numpy as np
import pandas as pd

from framework.config import ELAPSED_COLUMN
from framework.data import numeric_elapsed_seconds, prepared_result
from utils import REPORT_TIME_COLUMN


MAP_COLUMNS = (ELAPSED_COLUMN, "M_POS_LONG", "M_POS_LAT")
TRAJECTORY_COLUMNS = (*MAP_COLUMNS, "M_POS_ALT")
SECONDARY_TRAJECTORY_COLUMNS = ("smc_pos_lon", "smc_pos_lat", "smc_pos_alt")
MOTION_COLUMNS = ("projected_mps", "actual_mps", "acceleration_mps2")
EARTH_RADIUS_METERS = 6_371_000


@dataclass(frozen=True)
class PreparedTrajectory:
    """Validated trajectory samples and preparation details for the UI."""

    frame: pd.DataFrame
    source_rows: int
    invalid_rows: int
    reduced: bool
    startup_rows: int = 0


def missing_trajectory_columns(frame: pd.DataFrame, *, map_only: bool = False) -> list[str]:
    """Return required trajectory fields that are absent from a dataset."""

    required = MAP_COLUMNS if map_only else TRAJECTORY_COLUMNS
    return [column for column in required if column not in frame.columns]


def _report_clock(frame):
    return next((name for name in frame if REPORT_TIME_COLUMN.fullmatch(str(name))), None)


def _mmc_velocities(route, times, positions):
    """Measure ground and 3D speeds in m/s over the trailing second of the original track."""
    speeds = np.full((len(positions), 2), np.nan)
    if len(times) < 2:
        return speeds
    # Keep the first position at a given time. A repeated or backward clock
    # cannot supply a new segment, but its frame still belongs to the player.
    seconds = times
    samples = None
    ends = positions
    if not np.isfinite(times).all() or (times[1:] <= times[:-1]).any():
        clock = np.maximum.accumulate(np.where(np.isfinite(times), times, -np.inf))
        samples = np.flatnonzero(clock > np.r_[-np.inf, clock[:-1]])
        seconds = clock[samples]
        ends = np.searchsorted(samples, positions, side="right") - 1
    longitude = route["M_POS_LONG"].to_numpy(dtype=float)
    latitude = route["M_POS_LAT"].to_numpy(dtype=float)
    altitude = route["M_POS_ALT"].to_numpy(dtype=float)
    # Only visit windows needed by the retained frames. A long gap contributes
    # the fraction of its distance that falls within the last recorded second.
    for i, end in enumerate(ends):
        if end < 1 or times[positions[i]] != seconds[end]:
            continue
        start_time = max(seconds[0], seconds[end] - 1.0)
        start = np.searchsorted(seconds, start_time, side="right") - 1
        window = slice(start, end + 1) if samples is None else samples[start:end + 1]
        lat = np.radians(latitude[window])
        lon = np.radians(longitude[window])
        # Great-circle arcs also cover segments crossing the international date line.
        hav = (np.sin(np.diff(lat) / 2)**2
               + np.cos(lat[:-1]) * np.cos(lat[1:]) * np.sin(np.diff(lon) / 2)**2)
        horizontal = 2 * EARTH_RADIUS_METERS * np.arcsin(np.minimum(1, np.sqrt(hav)))
        spatial = np.hypot(horizontal, np.diff(altitude[window]))
        fraction = (seconds[start + 1] - start_time) / (seconds[start + 1] - seconds[start])
        horizontal[0] *= fraction
        spatial[0] *= fraction
        speeds[i] = np.array([horizontal.sum(), spatial.sum()]) / (seconds[end] - start_time)
    return speeds


def _mmc_acceleration(speed, times):
    """Signed change in displayed 3D speed per second of recorded flight."""
    acceleration = np.full(len(speed), np.nan)
    # Compare valid playback frames, even when a bad clock reading interrupts them.
    valid = np.flatnonzero(np.isfinite(speed))
    elapsed = np.diff(times[valid])
    advancing = elapsed > 0
    acceleration[valid[1:][advancing]] = np.diff(speed[valid])[advancing] / elapsed[advancing]
    return acceleration


def prepare_trajectory(
    frame: pd.DataFrame, max_frames: int = 300, *, map_only: bool = False
) -> PreparedTrajectory:
    """Validate, time-sort, trim startup samples, and reduce trajectory records."""

    missing = missing_trajectory_columns(frame, map_only=map_only)
    if missing:
        raise ValueError("Missing trajectory fields: " + ", ".join(missing))
    if max_frames < 2:
        raise ValueError("max_frames must be at least 2.")

    source_rows = len(frame)
    # Both routes share the file's elapsed time, even after startup trimming.
    selected = MAP_COLUMNS if map_only else TRAJECTORY_COLUMNS
    secondary = not map_only and all(column in frame.columns for column in SECONDARY_TRAJECTORY_COLUMNS)
    if secondary:
        selected += SECONDARY_TRAJECTORY_COLUMNS
    report_clock = None if map_only else _report_clock(frame)
    prepared = frame.loc[:, selected].copy()
    for column in selected:
        prepared[column] = pd.to_numeric(prepared[column], errors="coerce")

    valid = prepared.notna().all(axis=1)
    valid &= np.isfinite(prepared[ELAPSED_COLUMN])
    valid &= prepared["M_POS_LONG"].between(-180, 180)
    valid &= prepared["M_POS_LAT"].between(-90, 90)
    if secondary:
        valid &= prepared["smc_pos_lon"].between(-180, 180)
        valid &= prepared["smc_pos_lat"].between(-90, 90)
    if report_clock:
        # Carry the unrounded clock through the same filtering and stable sort as the marker.
        prepared[report_clock] = numeric_elapsed_seconds(frame[report_clock])
    if not valid.all():
        prepared = prepared.loc[valid]
    # Mergesort preserves source order for records with the same elapsed time.
    if not prepared[ELAPSED_COLUMN].is_monotonic_increasing:
        prepared = prepared.sort_values(ELAPSED_COLUMN, kind="mergesort")
    invalid_rows = source_rows - len(prepared)

    # A single zero on a map can be the equator or prime meridian. For 3D,
    # both aircraft still need all coordinates initialized before playback.
    startup_rows = 0
    coordinates = selected[1:]
    uninitialized = all if map_only else any
    if len(prepared) and uninitialized(prepared[column].iat[0] == 0 for column in coordinates):
        if map_only:
            ready = (prepared["M_POS_LONG"].to_numpy() != 0) | (prepared["M_POS_LAT"].to_numpy() != 0)
        else:
            ready = np.ones(len(prepared), dtype=bool)
            for column in coordinates:
                ready &= prepared[column].to_numpy() != 0
        startup_rows = int(ready.argmax()) if ready.any() else len(prepared)
        prepared = prepared.iloc[startup_rows:]

    reduced = len(prepared) > max_frames
    positions = (np.linspace(0, len(prepared) - 1, max_frames, dtype=int)
                 if reduced else np.arange(len(prepared)))
    playback = prepared.iloc[positions].reset_index(drop=True)
    if not map_only:
        times = prepared[report_clock or ELAPSED_COLUMN].to_numpy(dtype=float)
        if report_clock:
            playback.pop(report_clock)
        speeds = _mmc_velocities(prepared, times, positions)
        playback[list(MOTION_COLUMNS)] = np.column_stack((
            speeds, _mmc_acceleration(speeds[:, 1], times[positions])
        ))

    return PreparedTrajectory(
        playback, source_rows, invalid_rows, reduced, startup_rows
    )


def dataset_trajectory(dataset, frame, max_frames, *, map_only=False):
    # Pages retain only their respective reduced route, never the full sorted frame.
    return prepared_result(
        dataset, frame, ("trajectory", map_only, max_frames),
        lambda: prepare_trajectory(frame, max_frames, map_only=map_only),
    )


def trajectory_identity(frame: pd.DataFrame, dataset_version: str | None = None) -> str:
    """Return a stable identity used to reset playback after dataset replacement."""

    if dataset_version:
        return str(dataset_version)
    missing = missing_trajectory_columns(frame)
    if missing:
        return "missing:" + ",".join(missing)
    secondary = all(column in frame.columns for column in SECONDARY_TRAJECTORY_COLUMNS)
    selected = TRAJECTORY_COLUMNS + (SECONDARY_TRAJECTORY_COLUMNS if secondary else ())
    if clock := _report_clock(frame):
        selected += (clock,)
    hashed = pd.util.hash_pandas_object(frame.loc[:, selected], index=True).values.tobytes()
    return hashlib.sha256(hashed).hexdigest()


def trajectory_separation_meters(frame: pd.DataFrame) -> pd.Series:
    """Return 3D point-to-point separation for a complete secondary route."""

    missing = [column for column in SECONDARY_TRAJECTORY_COLUMNS if column not in frame]
    if missing:
        raise ValueError("Missing secondary trajectory fields: " + ", ".join(missing))
    lat_midpoint = np.radians((frame["M_POS_LAT"] + frame["smc_pos_lat"]) / 2)
    north_m = (frame["smc_pos_lat"] - frame["M_POS_LAT"]) * 111_320
    east_m = (
        (frame["smc_pos_lon"] - frame["M_POS_LONG"])
        * 111_320
        * np.cos(lat_midpoint)
    )
    vertical_m = frame["smc_pos_alt"] - frame["M_POS_ALT"]
    return pd.Series(
        np.sqrt(east_m**2 + north_m**2 + vertical_m**2), index=frame.index
    )


def advance_frame(index: int, frame_count: int) -> tuple[int, bool]:
    """Advance one frame and report whether playback reached the endpoint."""

    if frame_count <= 0:
        return 0, True
    next_index = min(max(index, 0) + 1, frame_count - 1)
    return next_index, next_index == frame_count - 1
