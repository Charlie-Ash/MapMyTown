"""Tests for mapdata/data.py.

The cleaner tests run offline on hand-made "raw download" GeoDataFrames
shaped like OSMnx output (one column per OSM tag). The network tests
download real data from Overpass; run them on purpose with
`pytest -m network` (skipped by default, see pyproject.toml).
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import geopandas as gpd
import numpy as np
import osmnx as ox
import pytest
from shapely.geometry import LineString, Point, box

from conftest import TAICHUNG
from mapdata import data as data_module
from mapdata.bbox import BBox
from mapdata.data import (DownloadError, clean_areas, clean_railways, clean_roads, clean_water,
                          configure_osmnx, download, empty_layer, fetch_layer, normalize_class)
from mapdata.layers import LAYERS

# A 1° box and a small raw-download builder for the offline cleaner tests.
BOX = BBox(north=1.0, south=0.0, east=1.0, west=0.0)


def raw(rows: list[dict]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326")


# --- normalize_class(): raw OSM values → "kind" names ---

@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("primary", "primary"),
        ("primary_link", "primary"),
        (["residential", "service"], "residential"),
        ("primary;secondary", "primary"),
        (" tertiary ", "tertiary"),
        (np.nan, ""),
        (None, ""),
    ],
)
def test_normalize_class(value, expected):
    assert normalize_class(value) == expected


# --- cleaners (offline) ---

def test_empty_download_gives_empty_layer_for_every_cleaner():
    e = empty_layer()
    assert clean_roads(e, BOX).empty and clean_water(e, BOX).empty
    assert clean_railways(e, BOX).empty and clean_areas(e, BOX, {"landuse": ["residential"]}).empty


def test_clean_roads_drops_points_and_minor_paths():
    data = raw([
        {"highway": "primary_link", "geometry": LineString([(0.1, 0.5), (0.9, 0.5)])},
        {"highway": "footway", "geometry": LineString([(0.5, 0.1), (0.5, 0.9)])},
        {"highway": "bus_stop", "geometry": Point(0.2, 0.2)},
    ])
    assert list(clean_roads(data, BOX)["kind"]) == ["primary"]
    assert sorted(clean_roads(data, BOX, include_minor=True)["kind"]) == ["footway", "primary"]


def test_clean_water_sorts_rivers_lakes_and_sea():
    data = raw([
        {"waterway": "river", "natural": np.nan, "geometry": LineString([(0.1, 0.2), (0.4, 0.3)])},
        {"waterway": "ditch", "natural": np.nan, "geometry": LineString([(0.1, 0.6), (0.4, 0.6)])},
        {"waterway": np.nan, "natural": "water", "geometry": box(0.1, 0.7, 0.3, 0.9)},
        # north-running coastline at x=0.5 → sea on the east half
        {"waterway": np.nan, "natural": "coastline", "geometry": LineString([(0.5, -1), (0.5, 2)])},
    ])
    out = clean_water(data, BOX)
    assert sorted(out["kind"]) == ["drain", "lake", "river", "sea"]
    sea = out[out["kind"] == "sea"]
    assert sea.geometry.area.sum() == pytest.approx(0.5)


def test_clean_railways_marks_tunnels():
    data = raw([
        {"railway": "rail", "tunnel": np.nan, "geometry": LineString([(0, 0.5), (1, 0.5)])},
        {"railway": "subway", "tunnel": "yes", "geometry": LineString([(0.5, 0), (0.5, 1)])},
    ])
    out = clean_railways(data, BOX).sort_values("kind")
    assert list(out["kind"]) == ["rail", "subway"]
    assert list(out["tunnel"]) == [False, True]


# Yard and spur tracks are "side" tracks, which render.py draws as thin
# lines. Passing tracks (sidings) at stations still count as main track.
def test_clean_railways_marks_side_tracks():
    services = [np.nan, "siding", "yard", "spur"]
    data = raw([
        {"railway": "rail", "service": service, "geometry": LineString([(0, y), (1, y)])}
        for service, y in zip(services, [0.2, 0.4, 0.6, 0.8])
    ])
    assert list(clean_railways(data, BOX).sort_index()["side"]) == [False, False, True, True]


def test_clean_areas_keeps_polygons_with_layer_values():
    data = raw([
        {"leisure": "park", "landuse": np.nan, "geometry": box(0.1, 0.1, 0.3, 0.3)},
        {"leisure": np.nan, "landuse": "forest", "geometry": box(0.5, 0.5, 1.5, 1.5)},  # clipped
        {"leisure": "park", "landuse": np.nan, "geometry": LineString([(0, 0), (1, 1)])},  # not an area
        {"leisure": np.nan, "landuse": "residential", "geometry": box(0.6, 0.1, 0.8, 0.3)},  # other layer
    ])
    out = clean_areas(data, BOX, LAYERS["green"].tags)
    assert sorted(out["kind"]) == ["forest", "park"]
    assert out.geometry.area.sum() == pytest.approx(0.04 + 0.25)


# --- busy or failing server (offline: a tiny fake Overpass on this computer) ---

# Answers for the fake server. ROAD is one small road in the Taichung box,
# TIMEOUT is the note Overpass adds when it gives up halfway (still sent
# with HTTP 200), and PAGE is a web page sent instead of map data.
ROAD = [
    {"type": "node", "id": 1, "lat": 24.135, "lon": 120.685},
    {"type": "node", "id": 2, "lat": 24.140, "lon": 120.690},
    {"type": "way", "id": 3, "nodes": [1, 2], "tags": {"highway": "primary"}},
]
TIMEOUT = {"remark": "runtime error: Query timed out"}
EMPTY = json.dumps({"elements": []}).encode()
GOOD = json.dumps({"elements": ROAD}).encode()
PAGE = b"<html>The server is probably too busy.</html>"

# Starts the fake server and points OSMnx at it, with an empty cache and no
# waiting between tries. Tests put the answers to give in `replies`, as
# (HTTP code, body) pairs (the last one repeats); `requests` counts the
# calls received.
@pytest.fixture
def fake_overpass(monkeypatch, tmp_path):
    class Handler(BaseHTTPRequestHandler):
        replies = [(200, EMPTY)]
        requests = 0

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            code, body = Handler.replies[min(Handler.requests, len(Handler.replies) - 1)]
            Handler.requests += 1
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the test output quiet
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    configure_osmnx()
    monkeypatch.setattr(ox.settings, "overpass_url", f"http://127.0.0.1:{server.server_port}/api")
    monkeypatch.setattr(ox.settings, "cache_folder", tmp_path)
    monkeypatch.setattr(data_module, "RETRY_WAIT_S", 0)
    yield Handler
    server.shutdown()
    server.server_close()


# Always busy: one retry, then an error (OSMnx alone would retry forever).
@pytest.mark.parametrize("code", [429, 502, 504])
def test_busy_server_gives_error_after_one_retry(fake_overpass, code):
    fake_overpass.replies = [(code, b"busy")]
    with pytest.raises(DownloadError):
        download(TAICHUNG, {"highway": True})
    assert fake_overpass.requests == 2


def test_busy_once_then_working_succeeds(fake_overpass):
    fake_overpass.replies = [(504, b"busy"), (200, GOOD)]
    assert len(download(TAICHUNG, {"highway": True})) == 1
    assert fake_overpass.requests == 2


# Failures that arrive with HTTP 200 must be errors too. Treating them as
# an empty area once drew maps with layers silently missing.
@pytest.mark.parametrize(
    "body",
    [
        json.dumps({"elements": [], **TIMEOUT}).encode(),    # gave up, no data
        json.dumps({"elements": ROAD, **TIMEOUT}).encode(),  # gave up, only some data
        json.dumps({"version": 0.6}).encode(),               # JSON, but no map data
        PAGE,
    ],
)
def test_failed_reply_with_code_200_is_an_error(fake_overpass, body):
    fake_overpass.replies = [(200, body)]
    with pytest.raises(DownloadError):
        download(TAICHUNG, {"highway": True})
    assert fake_overpass.requests == 2


def test_failed_reply_once_then_good_data_succeeds(fake_overpass):
    fake_overpass.replies = [(200, PAGE), (200, GOOD)]
    assert len(download(TAICHUNG, {"highway": True})) == 1


# A valid reply without features really is an empty area: no error, no retry.
def test_valid_empty_reply_is_an_empty_layer(fake_overpass):
    assert download(TAICHUNG, {"highway": True}).empty
    assert fake_overpass.requests == 1


# The error names the layer, so the page can say which download failed.
def test_download_error_names_the_layer(fake_overpass):
    fake_overpass.replies = [(200, PAGE)]
    with pytest.raises(DownloadError, match="^Water: "):
        fetch_layer("water", TAICHUNG)


# --- live downloads (opt-in) ---

# Downloads every layer for the Taichung demo box. Each must be usable by
# render.py: a "kind" column and nothing outside the box. Roads, water
# (the Lüchuan canal) and railways (the main line) must be non-empty.
@pytest.mark.network
@pytest.mark.parametrize("key", list(LAYERS))
def test_fetch_layer_taichung(key):
    configure_osmnx()
    gdf = fetch_layer(key, TAICHUNG)
    assert "kind" in gdf.columns
    assert gdf.geometry.within(TAICHUNG.as_polygon().buffer(1e-9)).all()
    if key in ("roads", "water", "railways"):
        assert not gdf.empty


# A coastal box at Taichung Port: the water layer must contain sea, and the
# sea must be on the west (Taiwan Strait) side.
@pytest.mark.network
def test_fetch_water_taichung_port_has_sea():
    configure_osmnx()
    port = BBox(north=24.300, south=24.270, east=120.540, west=120.500)
    sea = fetch_layer("water", port).query("kind == 'sea'")
    assert not sea.empty
    assert sea.geometry.unary_union.centroid.x < (port.east + port.west) / 2


# An open-sea box in the Taiwan Strait has no roads (an empty layer, not an
# error; server.py turns "every layer empty" into a 404).
@pytest.mark.network
def test_fetch_roads_ocean_is_empty():
    configure_osmnx()
    assert fetch_layer("roads", BBox(north=24.20, south=24.19, east=120.20, west=120.19)).empty
