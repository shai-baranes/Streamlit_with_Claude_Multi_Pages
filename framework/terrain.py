"""Sea-level reference surface for the 3D trajectory player."""

import pandas as pd


ENABLE_OCEAN = True


def _extent(start: float, end: float, limit: float) -> tuple[float, float]:
    if start == end:
        # Give a zero-width axis a narrow strip inside the geographic limits.
        return max(-limit, start - 0.0001), min(limit, start + 0.0001)
    return min(start, end), max(start, end)


def ocean_surface(route: pd.DataFrame) -> dict | None:
    """Return four sea-level vertices bounded by the primary route's endpoints."""

    if not ENABLE_OCEAN or len(route) < 2:
        return None

    first, last = route.iloc[0], route.iloc[-1]
    west, east = _extent(float(first["M_POS_LONG"]), float(last["M_POS_LONG"]), 180)
    south, north = _extent(float(first["M_POS_LAT"]), float(last["M_POS_LAT"]), 90)
    return {
        "M_POS_LONG": [west, east, east, west],
        "M_POS_LAT": [south, south, north, north],
        "altitude_km": [0.0, 0.0, 0.0, 0.0],
    }
