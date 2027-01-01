"""Validate server-defined areas and align them with the displayed 2D route."""

from itertools import pairwise
import math
from numbers import Real

from framework.trajectory_map import unwrap_longitudes


# Reserve blue for the route, green for entry and red for exit. Hiding an area keeps the
# remaining colors stable because the original definition index selects them.
_COLORS = ("#006D82", "#B45309", "#7545B8", "#007F9E", "#A12D83", "#70553A")


def _ring(points, route_center, *, radians):
    if not isinstance(points, (list, tuple)) or len(points) < 4:
        raise ValueError("Include three vertices and repeat the first pair at the end.")
    for point in points:
        if not isinstance(point, tuple) or len(point) != 2:
            raise ValueError("Each point must be a (longitude, latitude) tuple.")
        lon, lat = point
        if any(isinstance(value, bool) or not isinstance(value, Real) for value in point):
            raise ValueError("Use numeric coordinates.")
        if radians:
            if not (-math.pi <= lon <= math.pi and -math.pi / 2 <= lat <= math.pi / 2):
                raise ValueError("Use longitudes from −π to π and latitudes from −π/2 to π/2.")
        elif not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ValueError("Use longitudes from −180 to 180 and latitudes from −90 to 90.")
    if points[0] != points[-1]:
        raise ValueError("Repeat the first coordinate pair at the end.")

    # Route alignment and both map renderers use degrees.
    if radians:
        points = [(math.degrees(lon), math.degrees(lat)) for lon, lat in points]

    # Unwrap before measuring the area so a date line crossing stays local.
    longitudes = unwrap_longitudes([lon for lon, _ in points])
    if not math.isclose(longitudes[0], longitudes[-1], abs_tol=1e-10):
        raise ValueError("A polygon cannot wrap around the entire world.")
    center = (longitudes.min() + longitudes.max()) / 2
    shift = 360 * round((route_center - center) / 360)
    ring = [(float(x + shift), float(y)) for x, (_, y) in zip(longitudes, points)]
    ring[-1] = ring[0]
    # Use a local origin to retain precision for small areas far from (0, 0).
    x0, y0 = ring[0]
    area = math.fsum(
        (x - x0) * (v - y0) - (y - y0) * (u - x0)
        for (x, y), (u, v) in pairwise(ring)
    )
    if not area:
        raise ValueError("Choose at least three distinct vertices enclosing an area.")
    return ring


def load_polygons(unwrapped_longitudes):
    """Build fresh player data without changing the original Python definitions."""
    try:
        from trajectory_polygons import POLYGONS
    except Exception as error:
        return [], [f"Could not load trajectory_polygons.py ({type(error).__name__})."]
    if not isinstance(POLYGONS, (list, tuple)):
        return [], ["Define POLYGONS as a list in trajectory_polygons.py."]

    route_center = (min(unwrapped_longitudes) + max(unwrapped_longitudes)) / 2
    polygons, warnings = [], []
    for index, entry in enumerate(POLYGONS):
        label = f"Polygon {index + 1}"
        try:
            if not isinstance(entry, dict):
                raise ValueError("Use a dictionary with a points list.")
            name = entry.get("name")
            if name is not None and not isinstance(name, str):
                raise ValueError("Use text for the optional name.")
            visible = entry.get("visible_by_default", False)
            if not isinstance(visible, bool):
                raise ValueError("Set visible_by_default to True or False.")
            units = entry.get("geo_cord_units")
            radians = isinstance(units, str) and units == "rad"
            polygons.append({
                "name": (name or "").strip() or label,
                "color": _COLORS[index % len(_COLORS)],
                "points": _ring(entry.get("points"), route_center, radians=radians),
                "visible": visible,
            })
        except ValueError as error:
            warnings.append(f"{label} in trajectory_polygons.py · {error}")
    return polygons, warnings
