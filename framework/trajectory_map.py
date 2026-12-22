"""Bundled public map geometry and coordinate helpers for the 2D player."""

import base64
from functools import lru_cache
import json
import math
from pathlib import Path

import numpy as np

MAP_PATH = Path(__file__).with_name("trajectory_coastline.json")
MAP_CREDIT = "Natural Earth · 1:110 million · approximate coastlines and borders"


def unwrap_longitudes(longitudes):
    """Keep consecutive points near each other across the international date line."""
    return np.rad2deg(np.unwrap(np.deg2rad(longitudes)))


def longitude_scale(latitudes):
    """Use a local longitude scale, retaining finite coordinates at both poles."""
    midpoint = (float(min(latitudes)) + float(max(latitudes))) / 2
    return max(0.1, math.cos(math.radians(midpoint)))


@lru_cache(maxsize=8)
def _world_image(copies):
    # Cache only public geometry. One SVG definition is reused for all visible world copies.
    data = json.loads(MAP_PATH.read_text(encoding="utf-8"))

    def paths(features, close=False):
        return " ".join(
            "M" + "L".join(f"{lon:g},{-lat:g}" for lon, lat in feature) + ("Z" if close else "")
            for feature in features
        )

    land = paths(data["rings"], close=True)
    borders = paths(data["borders"])
    worlds = "".join(f'<use href="#world" x="{360 * i}"/>' for i in range(copies))
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'viewBox="-180 -90 {360 * copies} 180" preserveAspectRatio="none">'
        '<defs><g id="world"><rect x="-180" y="-90" width="360" height="180" fill="#dceef5"/>'
        f'<path d="{land}" fill="#e7e9d9" fill-rule="evenodd"/>'
        f'<path d="{borders}" fill="none" stroke="#000000" stroke-width="0.03" '
        'vector-effect="non-scaling-stroke"/></g></defs>'
        f'{worlds}</svg>'
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def offline_map_layout(longitudes, latitudes, scale, zoom):
    """Fit the route to equal-scale axes and attach one static, local map image."""
    west, east = float(min(longitudes)), float(max(longitudes))
    south, north = float(min(latitudes)), float(max(latitudes))
    # Retain one neighboring world on either side for panning across the date line.
    first = math.floor((west / scale + 180) / 360) - 1
    last = math.floor((east / scale + 180) / 360) + 1
    copies = last - first + 1
    center_x, center_y = (west + east) / 2, (south + north) / 2
    zoom_factor = 2 ** ((zoom - 9) / 2)
    half_width = max(1.6 * (east - west), 0.2) / (2 * zoom_factor)
    half_height = max(1.35 * (north - south), 0.2) / (2 * zoom_factor)
    return dict(
        xaxis=dict(range=[center_x - half_width, center_x + half_width],
                   visible=False, constrain="range"),
        yaxis=dict(range=[center_y - half_height, center_y + half_height],
                   visible=False, scaleanchor="x", scaleratio=1, constrain="range"),
        images=[dict(
            source=_world_image(copies), xref="x", yref="y",
            x=(-180 + first * 360) * scale, y=90,
            sizex=360 * copies * scale, sizey=180, sizing="stretch",
            xanchor="left", yanchor="top", layer="below",
        )],
        plot_bgcolor="#eef2f4", dragmode="pan",
    )
