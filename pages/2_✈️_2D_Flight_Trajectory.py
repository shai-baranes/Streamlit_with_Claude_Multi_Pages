"""Animate the primary route on the active CSV's elapsed timeline."""

import math

import plotly.graph_objects as go

from framework.config import ELAPSED_COLUMN, MAX_POINTS
from framework.state import current_html_export, ui
from framework.trajectory import missing_trajectory_columns, dataset_trajectory
from framework.trajectory_map import MAP_CREDIT, longitude_scale, offline_map_layout, unwrap_longitudes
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

# Each Plotly frame carries the traveled line. Bound its cumulative payload.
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

st.caption("Gray = full route, Blue = achieved route, Dark blue = current position")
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
    zoom = st.slider("Zoom", min_value=6, max_value=15, value=9, help="Level 9 fits the route.")
with c2:
    marker_size = st.slider("Current marker size", min_value=8, max_value=24, value=16)
with c3:
    frame_duration = st.slider("Frame duration (ms)", min_value=100, max_value=1200, value=350, step=50)

online = st.toggle("Use online map (OpenStreetMap)", value=False,
                   help="Requires internet access. Exported HTML always uses the offline map.")

# The fixed geography is separate from the moving traces in both map modes.
unwrapped = unwrap_longitudes(lon)
if online:
    # MapLibre uses 512-pixel tiles and a Mercator projection.
    def mercator_y(latitude):
        return math.asinh(math.tan(math.radians(max(-85.0511, min(85.0511, latitude)))))

    south, north = mercator_y(lat.min()), mercator_y(lat.max())
    center_lat = math.degrees(math.atan(math.sinh((south + north) / 2)))
    center_lon = ((unwrapped.min() + unwrapped.max()) / 2 + 180) % 360 - 180
    span = max(math.degrees(north - south), unwrapped.max() - unwrapped.min(), 0.02)
    fit_zoom = math.log2(360 * 340 / (512 * span))
    map_zoom = max(0, min(18, fit_zoom + (zoom - 9) / 2))
    map_layout = dict(map=dict(style="open-street-map", zoom=map_zoom,
                               center=dict(lat=center_lat, lon=center_lon)),
                      plot_bgcolor="#f5f7fa")
    trace_name = "scattermap"
    coordinates = dict(lat=lat, lon=lon)
    hover = "Seconds elapsed: %{text}<br>Lat=%{lat:.5f}<br>Lon=%{lon:.5f}<extra></extra>"
    hover_data = {}
else:
    # The local longitude scale gives a familiar aspect at the route latitude and
    # keeps polar positions visible. Use the original coordinates for hover text.
    scale = longitude_scale(lat)
    # Seven decimal places keep centimeter-scale geometry and avoid bloating the
    # cumulative frame payload. Raw coordinates remain available in hover text.
    coordinates = dict(x=(unwrapped * scale).round(7).tolist(), y=lat.round(7).tolist())
    map_layout = offline_map_layout(coordinates["x"], lat, scale, zoom)
    trace_name = "scatter"
    hover = "%{hovertext}<extra></extra>"
    hover_data = dict(hovertext=[
        f"Seconds elapsed: {label}<br>Lat={latitude:.5f}<br>Lon={longitude:.5f}"
        for label, latitude, longitude in zip(times, lat, lon)
    ])

def segment(start, stop):
    return {field: values[start:stop] for field, values in coordinates.items()}

def details(start, stop):
    return {field: values[start:stop] for field, values in hover_data.items()}

traces = [
    dict(type=trace_name,
        **coordinates, mode="lines", name="Full trajectory",
        line=dict(color="rgba(140,140,140,0.85)", width=4), hoverinfo="skip",
    ),
    dict(type=trace_name,
        **segment(0, 1), mode="lines", name="Achieved trajectory",
        line=dict(color="#1976D2", width=5), hoverinfo="skip",
    ),
    dict(type=trace_name,
        **segment(0, 1), **details(0, 1), mode="markers+text", name="Current position",
        marker=dict(size=marker_size, color="#0D47A1"),
        text=times[:1], textposition="top right", hovertemplate=hover,
    ),
]

frames = [
    dict(
        name=str(i), traces=[1, 2],
        data=[
            dict(type=trace_name, **segment(0, i + 1)),
            dict(type=trace_name, **segment(i, i + 1), **details(i, i + 1), text=[label]),
        ],
    )
    for i, label in enumerate(times)
]
layout = dict(
    height=650,
    margin=dict(l=10, r=10, t=60, b=10),
    paper_bgcolor="#f5f7fa",
    title="Position over time",
    **map_layout,
    updatemenus=[
        dict(
            type="buttons",
            direction="left",
            x=0.0,
            xanchor="left",
            y=1.02,
            yanchor="bottom",
            showactive=False,
            buttons=[
                dict(
                    label="▶ Play",
                    method="animate",
                    args=[
                        None,
                        dict(
                            frame=dict(duration=frame_duration, redraw=online),
                            transition=dict(duration=0),
                            fromcurrent=True,
                        ),
                    ],
                ),
                dict(
                    label="⏸ Pause",
                    method="animate",
                    args=[
                        [None],
                        dict(
                            frame=dict(duration=0, redraw=False),
                            transition=dict(duration=0),
                            mode="immediate",
                        ),
                    ],
                ),
            ],
        )
    ],
    sliders=[
        dict(
            active=0,
            x=0.12,
            y=0.02,
            len=0.82,
            currentvalue=dict(prefix="Seconds elapsed: "),
            pad=dict(t=30),
            steps=[
                dict(
                    label=times[i],
                    method="animate",
                    args=[
                        [str(i)],
                        dict(
                            frame=dict(duration=0, redraw=online),
                            transition=dict(duration=0),
                            mode="immediate",
                        ),
                    ],
                )
                for i in range(len(geo_df))
            ],
        )
    ],
    legend=dict(
        orientation="h",
        yanchor="bottom",
        y=0.98,
        xanchor="right",
        x=1.0,
    ),
)

fig = go.Figure(data=traces, frames=frames, layout=layout)
st.plotly_chart(fig, theme=None, config={"scrollZoom": True})
if not online:
    st.caption(MAP_CREDIT)
st.end_export_exclusion()

report = current_html_export()
if report is not None:
    from framework.trajectory_export import export_trajectory

    export_trajectory(report, geo_df, zoom=zoom, marker_size=marker_size,
                      frame_duration=frame_duration)
st.finish_html_export()
