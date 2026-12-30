"""Shared test helpers, imported by the test files.

pytest loads conftest.py automatically; the tests import the names below
with `from conftest import ...`.
"""

import geopandas as gpd
from shapely.geometry import LineString, box

from mapdata.bbox import BBox

# The demo box around Taichung Station (the same values as the defaults in
# static/index.html). Used by every test file.
TAICHUNG = BBox(north=24.1440, south=24.1305, east=120.6940, west=120.6800)

# The first 8 bytes of every PNG file; tests use them to check the output
# really is a PNG.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


# Builds a tiny fake road layer inside a box, in the same shape
# data.fetch_layer("roads", ...) returns: one primary road across it and
# one road of `second_class` down it. Used by test_render.py and
# fake_layers() below.
def fake_roads(bbox: BBox, second_class: str = "residential") -> gpd.GeoDataFrame:
    mid_lat = (bbox.north + bbox.south) / 2
    mid_lon = (bbox.east + bbox.west) / 2
    return gpd.GeoDataFrame(
        {"kind": ["primary", second_class]},
        geometry=[
            LineString([(bbox.west, mid_lat), (bbox.east, mid_lat)]),
            LineString([(mid_lon, bbox.south), (mid_lon, bbox.north)]),
        ],
        crs="EPSG:4326",
    )


# Builds one small fake GeoDataFrame per layer, all inside the box and in
# the shapes data.fetch_layer() returns (lat/lon, "kind" column; railways
# also have "tunnel" and "side"). Used by test_render.py and, in place of real
# downloads, by test_server.py.
def fake_layers(bbox: BBox) -> dict[str, gpd.GeoDataFrame]:
    w, s, e, n = bbox.as_osmnx()
    dx, dy = (e - w) / 10, (n - s) / 10

    def frame(kinds, geoms, **extra):
        return gpd.GeoDataFrame({"kind": kinds, **extra}, geometry=geoms, crs="EPSG:4326")

    return {
        "roads": fake_roads(bbox),
        "water": frame(
            ["river", "lake"],
            [LineString([(w, s + 2 * dy), (e, s + 3 * dy)]),
             box(w + dx, n - 3 * dy, w + 3 * dx, n - dy)],
        ),
        "railways": frame(
            ["rail", "subway", "rail"],
            [LineString([(w, s + 7 * dy), (e, s + 6 * dy)]),
             LineString([(w + 7 * dx, s), (w + 7 * dx, n)]),
             LineString([(w, s + 8 * dy), (e, s + 7 * dy)])],
            tunnel=[False, True, False],
            side=[False, False, True],
        ),
        "green": frame(["park"], [box(e - 4 * dx, s + dy, e - dx, s + 4 * dy)]),
        "landuse": frame(["residential"], [box(w, s, w + 5 * dx, s + 5 * dy)]),
    }
