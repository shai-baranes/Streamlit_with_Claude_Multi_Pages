"""Animate the primary route on the active CSV's elapsed timeline."""

from framework.config import ELAPSED_COLUMN, MAX_POINTS
from framework.state import current_html_export, ui
from framework.trajectory import missing_trajectory_columns, dataset_trajectory
from framework.trajectory_map import MAP_CREDIT, unwrap_longitudes
from framework.trajectory_polygons import load_polygons
from framework.trajectory_player import render_map
from utils import render_csv_metadata, require_data

st = ui(__file__)
st.set_page_config(page_title="Trajectory Animation", layout="wide")
render_csv_metadata()
df_full = require_data()
missing = missing_trajectory_columns(df_full, map_only=True)
if missing:
    st.title("Animated trajectory")
    st.warning("Missing route fields: " + ", ".join(missing) + ".")
    st.info(
        "On Load CSV, include M_POS_LAT and M_POS_LONG. A numeric % Time first column "
        "generates Seconds elapsed, or you can load a CSV containing Seconds elapsed."
    )
    st.stop()

# Playback and crossing detection use the same bounded route.
prepared = dataset_trajectory(st.session_state.get("dataset"), df_full,
                              max_frames=min(120, MAX_POINTS), map_only=True)
geo_df = prepared.frame
if not geo_df.empty:
    st = st.exportable_page(title="Animated trajectory")
st.title("Animated trajectory")
if prepared.invalid_rows:
    st.warning(f"Skipped {prepared.invalid_rows:,} rows with invalid elapsed time or coordinates.")
if prepared.startup_rows:
    unit = "position" if prepared.startup_rows == 1 else "positions"
    st.caption(f"Skipped {prepared.startup_rows:,} initial {unit} at (0, 0).")
if geo_df.empty:
    st.info("No usable route positions in this interval. Check the time and coordinates on Load CSV.")
    st.stop()

st.caption("Gray = full route · Blue = traveled route · Dark blue = current position")
if prepared.reduced:
    usable = prepared.source_rows - prepared.invalid_rows - prepared.startup_rows
    st.caption(f"Showing {len(geo_df):,} of {usable:,} valid positions, including both endpoints.")

lat = geo_df["M_POS_LAT"].to_numpy()
lon = geo_df["M_POS_LONG"].to_numpy()
times = [f"{seconds:.3f} s" for seconds in geo_df[ELAPSED_COLUMN]]
st.caption(
    f"Route · {len(geo_df)} steps · Seconds elapsed {times[0]} – {times[-1]} · "
    f"lat {lat.min():.3f}–{lat.max():.3f} · lon {lon.min():.3f}–{lon.max():.3f}"
)

# Capture this section with the offline player instead of static settings and a tile map.
st.begin_export_exclusion()

# ── UI controls ───────────────────────────────────────────────────────────────
c1, c2, c3 = st.columns([1, 1, 1])
with c1:
    zoom = st.slider("Zoom", min_value=6, max_value=15, value=9, help="Level 9 fits the route and visible areas.")
with c2:
    marker_size = st.slider("Current marker size", min_value=8, max_value=24, value=16)
with c3:
    frame_duration = st.slider("Frame duration (ms)", min_value=100, max_value=1200, value=350, step=50)

online = st.toggle("Use online map (OpenStreetMap)", value=False,
                   help="Requires internet access. Exported HTML always uses the offline map.")

unwrapped = unwrap_longitudes(lon)
polygons, warnings = load_polygons(unwrapped)
for warning in warnings:
    st.warning(warning)
render_map(st, geo_df, unwrapped, polygons, online=online, zoom=zoom,
           marker_size=marker_size, frame_duration=frame_duration)
if not online:
    st.caption(MAP_CREDIT)
st.end_export_exclusion()

report = current_html_export()
if report is not None:
    from framework.trajectory_export import export_trajectory

    export_trajectory(report, geo_df, zoom=zoom, marker_size=marker_size,
                      frame_duration=frame_duration, polygons=polygons)
st.finish_html_export()
