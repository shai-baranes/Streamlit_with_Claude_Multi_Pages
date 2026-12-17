"""Pure preparation and playback helpers for dataset-backed trajectories."""

from dataclasses import dataclass
import hashlib

import numpy as np
import pandas as pd

from framework.config import ELAPSED_COLUMN


MAP_COLUMNS = (ELAPSED_COLUMN, "longitude", "latitude")
TRAJECTORY_COLUMNS = (*MAP_COLUMNS, "Altitude")
SECONDARY_TRAJECTORY_COLUMNS = ("longitude_2", "latitude_2", "altitude_2")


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
    prepared = frame.loc[:, selected].copy()
    for column in selected:
        prepared[column] = pd.to_numeric(prepared[column], errors="coerce")

    valid = prepared.notna().all(axis=1)
    valid &= np.isfinite(prepared[ELAPSED_COLUMN])
    valid &= prepared["longitude"].between(-180, 180)
    valid &= prepared["latitude"].between(-90, 90)
    if secondary:
        valid &= prepared["longitude_2"].between(-180, 180)
        valid &= prepared["latitude_2"].between(-90, 90)
    prepared = prepared.loc[valid]
    # Mergesort preserves source order for records with the same elapsed time.
    prepared = prepared.sort_values(ELAPSED_COLUMN, kind="mergesort")
    invalid_rows = source_rows - len(prepared)

    # A single zero on a map can be the equator or prime meridian. For 3D,
    # both aircraft still need all coordinates initialized before playback.
    startup_rows = 0
    coordinates = selected[1:]
    uninitialized = all if map_only else any
    if len(prepared) and uninitialized(prepared[column].iat[0] == 0 for column in coordinates):
        if map_only:
            ready = (prepared["longitude"].to_numpy() != 0) | (prepared["latitude"].to_numpy() != 0)
        else:
            ready = np.ones(len(prepared), dtype=bool)
            for column in coordinates:
                ready &= prepared[column].to_numpy() != 0
        startup_rows = int(ready.argmax()) if ready.any() else len(prepared)
        prepared = prepared.iloc[startup_rows:]

    reduced = len(prepared) > max_frames
    if reduced:
        # Linspace retains both route endpoints while distributing frames uniformly.
        positions = np.linspace(0, len(prepared) - 1, max_frames, dtype=int)
        prepared = prepared.iloc[positions]

    return PreparedTrajectory(
        prepared.reset_index(drop=True), source_rows, invalid_rows, reduced, startup_rows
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
    hashed = pd.util.hash_pandas_object(frame.loc[:, selected], index=True).values.tobytes()
    return hashlib.sha256(hashed).hexdigest()


def trajectory_separation_meters(frame: pd.DataFrame) -> pd.Series:
    """Return 3D point-to-point separation for a complete secondary route."""

    missing = [column for column in SECONDARY_TRAJECTORY_COLUMNS if column not in frame]
    if missing:
        raise ValueError("Missing secondary trajectory fields: " + ", ".join(missing))
    latitude_midpoint = np.radians((frame["latitude"] + frame["latitude_2"]) / 2)
    north_m = (frame["latitude_2"] - frame["latitude"]) * 111_320
    east_m = (
        (frame["longitude_2"] - frame["longitude"])
        * 111_320
        * np.cos(latitude_midpoint)
    )
    vertical_m = frame["altitude_2"] - frame["Altitude"]
    return pd.Series(
        np.sqrt(east_m**2 + north_m**2 + vertical_m**2), index=frame.index
    )


def advance_frame(index: int, frame_count: int) -> tuple[int, bool]:
    """Advance one frame and report whether playback reached the endpoint."""

    if frame_count <= 0:
        return 0, True
    next_index = min(max(index, 0) + 1, frame_count - 1)
    return next_index, next_index == frame_count - 1
