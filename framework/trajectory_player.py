"""Browser playback for the live 2D map, including session-local polygon selection."""
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

import streamlit as st
from streamlit import runtime

from framework.config import ELAPSED_COLUMN
from framework.trajectory_map import longitude_scale, offline_map_layout

KEY = "trajectory_2d_component"
_ASSETS = Path(__file__).parent


def _asset(filename):
    return (_ASSETS / filename).read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _plotly_bundle():
    # Only the public, installed library can be shared across browser sessions.
    return files("plotly").joinpath("package_data", "plotly.min.js").read_bytes()


def _plotly_url():
    # Serve Plotly from this Streamlit server. Embedding the full bundle in every
    # widget update would replicate several megabytes on every slider change.
    return runtime.get_instance().media_file_mgr.add(
        _plotly_bundle(), "text/javascript", "trajectory_map_player.plotly"
    )


_PLAYER = st.components.v2.component(
    "trajectory_map_player",
    # Plotly uses document-level styles and pointer handlers for pan and zoom.
    isolate_styles=False,
    html="""
    <div class="flight-map">
      <div class="trajectory-polygons" role="group" aria-label="Polygons"></div>
      <div class="flight-playback">
        <button type="button" data-action="play">▶ Play</button>
        <button type="button" data-action="pause" disabled>⏸ Pause</button>
        <label>Seconds elapsed <output></output>
          <input type="range" aria-label="Seconds elapsed" min="0" value="0" step="1">
        </label>
      </div>
      <div class="flight-plot" aria-label="Position over time"></div>
      <output class="flight-position"></output>
    </div>
    """,
    css=_asset("trajectory_polygon_controls.css") + """
    .flight-map .flight-playback {display:flex;align-items:center;flex-wrap:wrap;gap:.5rem}
    .flight-map .flight-playback label {flex:1;min-width:12rem;font-size:.875rem}
    .flight-map .flight-playback input {display:block;width:100%;margin:.3rem 0}
    .flight-map button[data-action] {font:inherit;padding:.3rem .7rem;border-radius:.4rem;
      background:var(--st-background-color);color:inherit;border:1px solid var(--st-border-color);
      cursor:pointer}
    .flight-map button[data-action]:disabled {opacity:.55;cursor:default}
    .flight-map .flight-plot {height:560px;width:100%;min-width:0}
    .flight-map output {font-variant-numeric:tabular-nums;font-size:.875rem}
    """,
    js="\n".join(_asset(name) for name in (
        "trajectory_polygons.js", "trajectory_polygon_controls.js", "trajectory_player.js",
    )) + "\nexport default renderTrajectoryMap",
)


def render_map(ui, samples, longitudes, polygons, *, online, zoom, marker_size, frame_duration):
    """Keep the route bounded and send only selection changes back to Streamlit."""
    # The headless export worker uses the file defaults and builds only the offline player.
    if ui.is_batch_export():
        return

    state = ui.session_state
    dataset = state.get("dataset")
    version = getattr(dataset, "version", None) or str(id(state["df_full"]))
    saved = state.get("polygon_selection", {})
    if saved.get("version") == version:
        for polygon, visible in zip(polygons, saved["visible"], strict=False):
            polygon["visible"] = visible

    def save_visibility():
        selection = st.session_state[KEY].get("selection")
        if not isinstance(selection, dict) or selection.get("version") != version:
            return
        visible = selection.get("visible")
        if (isinstance(visible, list) and len(visible) == len(polygons)
                and all(isinstance(value, bool) for value in visible)):
            state["polygon_selection"] = {"version": version, "visible": visible}
            ui.set_widget_value("Zoom", 9)

    scale = longitude_scale(samples["M_POS_LAT"])
    # Playback uses the reduced route and updates the moving traces in the browser.
    data = {
        "version": version,
        "plotlyUrl": _plotly_url(),
        "route": list(samples[[ELAPSED_COLUMN, "M_POS_LAT", "M_POS_LONG"]].itertuples(index=False, name=None)),
        "longitudes": longitudes.tolist(),
        "polygons": polygons,
        "online": online,
        "scale": scale,
        "zoom": zoom,
        "markerSize": marker_size,
        "frameDuration": frame_duration,
    }
    if not online:
        data["layout"] = offline_map_layout(longitudes * scale, samples["M_POS_LAT"], scale, zoom)
    _PLAYER(data=data, key=KEY, width="stretch", height="content",
            on_selection_change=save_visibility)
