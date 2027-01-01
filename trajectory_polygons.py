"""Areas for the 2D flight map. Edit this file on the server and restart Streamlit.

Use (longitude, latitude) and repeat the first pair to close the area.
Set geo_cord_units to "rad" for radians. All other values and omitted units use degrees.
The name and visible_by_default fields are optional. Reports embed all areas.
"""

POLYGONS = [
    {
        "name": "South zone",
        "visible_by_default": False,
        "geo_cord_units": "deg",
        "points": [
            (34.891, 32.361),
            (34.902, 32.392),
            (34.924, 32.407),
            (34.954, 32.414),
            (34.986, 32.428),
            (35.028, 32.436),
            (35.065, 32.424),
            (35.085, 32.408),
            (35.121, 32.398),
            (35.149, 32.374),
            (35.162, 32.342),
            (35.145, 32.314),
            (35.124, 32.301),
            (35.092, 32.292),
            (35.048, 32.268),
            (35.009, 32.262),
            (34.978, 32.276),
            (34.931, 32.289),
            (34.909, 32.319),
            (34.891, 32.361),
        ],
    },
    {
        "name": "North zone",
        "visible_by_default": False,
        "geo_cord_units": "deg",
        "points": [
            (35.366, 32.913),
            (35.377, 32.948),
            (35.397, 32.968),
            (35.432, 32.979),
            (35.462, 33.007),
            (35.498, 33.014),
            (35.536, 33.000),
            (35.558, 32.970),
            (35.595, 32.953),
            (35.624, 32.911),
            (35.612, 32.884),
            (35.579, 32.855),
            (35.551, 32.832),
            (35.508, 32.819),
            (35.473, 32.811),
            (35.442, 32.829),
            (35.421, 32.846),
            (35.391, 32.862),
            (35.370, 32.881),
            (35.366, 32.913),
        ],
    },
]
