"""Interactive 3D playback for the active session's trajectory fields."""

from framework.config import ELAPSED_COLUMN
from framework.state import ui
from framework.terrain import ocean_surface
from framework.trajectory import (
    SECONDARY_TRAJECTORY_COLUMNS,
    missing_trajectory_columns,
    dataset_trajectory,
    trajectory_identity,
)
from framework.trajectory_annotations import trajectory_annotations
from framework.trajectory_chart import (
    flight_export_view,
    render_trajectory_player,
    reset_trajectory_player,
)
from utils import require_data, render_csv_metadata


st = ui(__file__)
MAX_ANIMATION_FRAMES = 300

st.set_page_config(page_title="3D flight simulation", layout="wide")
render_csv_metadata()
df_full = require_data()
missing = missing_trajectory_columns(df_full)
if missing:
    st.title("3D flight simulation")
    st.warning(
        "This simulation requires these loaded fields: " + ", ".join(missing) + "."
    )
    if ELAPSED_COLUMN in missing:
        st.info(
            "On Load CSV, apply a file with numeric % Time as its first column to generate "
            "Seconds elapsed, or select an existing Seconds elapsed field. Include the route coordinates."
        )
    else:
        st.info("Return to Load CSV and include the missing route coordinates.")
    st.stop()

prepared = dataset_trajectory(st.session_state.get("dataset"), df_full, MAX_ANIMATION_FRAMES)
trajectory = prepared.frame
export_view = None
identity = None
if len(trajectory) >= 2:
    dataset = st.session_state.get("dataset")
    identity = trajectory_identity(df_full, getattr(dataset, "version", None))
    if st.session_state.get("trajectory_identity") != identity:
        # Dataset replacement resets only this browser session's player and camera.
        st.session_state["trajectory_identity"] = identity
        reset_trajectory_player()
    else:
        export_view = flight_export_view(identity)
st = st.exportable_page(title="3D flight simulation", requested=export_view is not None)
st.title("3D flight simulation")
secondary_present = [
    column for column in SECONDARY_TRAJECTORY_COLUMNS if column in df_full.columns
]
if secondary_present and len(secondary_present) != len(SECONDARY_TRAJECTORY_COLUMNS):
    # Partial optional coordinates cannot describe a second 3D aircraft safely.
    st.info(
        "The secondary route needs all three optional fields: "
        + ", ".join(SECONDARY_TRAJECTORY_COLUMNS)
        + ". Showing the primary route only."
    )
if prepared.invalid_rows:
    st.warning(
        f"Ignored {prepared.invalid_rows:,} rows with invalid elapsed time or coordinates."
    )
if prepared.startup_rows:
    unit = "row" if prepared.startup_rows == 1 else "rows"
    st.caption(
        f"Skipped {prepared.startup_rows:,} initial {unit} with zero M_POS_LONG, M_POS_LAT, or altitude."
    )
if len(trajectory) < 2:
    message = "At least two valid trajectory records are required for simulation."
    if prepared.startup_rows:
        message += " Playback starts when every aircraft has nonzero M_POS_LONG, M_POS_LAT, and altitude."
    st.info(message)
    st.stop(batch_skip=message)
if prepared.reduced:
    st.caption(
        f"Playback uses {len(trajectory):,} evenly distributed frames from "
        f"{prepared.source_rows - prepared.invalid_rows - prepared.startup_rows:,} usable rows."
    )

# Playback and Plotly interaction share one browser component, so frame updates cannot
# remount the chart or replace a camera chosen with any of Plotly's manipulation modes.
events, skipped = trajectory_annotations(dataset, trajectory)
render_trajectory_player(
    trajectory,
    events=events,
    skipped=skipped,
    ocean=ocean_surface(trajectory),
    dataset_identity=identity,
    export_view=export_view,
)
st.finish_html_export()
