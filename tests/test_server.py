"""Tests for server.py: the API endpoints and the static frontend files.

No network: fetch_layer is replaced with fake layers (from conftest.py),
or with a function that raises, so we test what the server does with each
outcome, not Overpass itself.
"""

import typing

import pytest
from fastapi.testclient import TestClient

import server
from conftest import PNG_SIGNATURE, TAICHUNG, fake_layers
from mapdata.data import DownloadError, empty_layer
from mapdata.layers import LAYERS

# TestClient sends requests straight to the app without starting uvicorn.
client = TestClient(server.app)

# The Taichung box as the JSON the browser sends, and a ~50 km² box that is
# too big for the 25 km² layers (roads, green, land use).
BOX = {"north": TAICHUNG.north, "south": TAICHUNG.south,
       "east": TAICHUNG.east, "west": TAICHUNG.west}
BIG = {"north": 24.20, "south": 24.14, "east": 120.72, "west": 120.65}


# Runs before every test: empties both caches so tests don't affect each
# other, and replaces server.fetch_layer with a fake that returns
# fake_layers() and records each (layer key) it was asked for.
@pytest.fixture(autouse=True)
def fake_download(monkeypatch):
    server.fetch_layer_cached.cache_clear()
    server.render_cached.cache_clear()
    calls = []

    def fake_fetch(key, bbox, include_minor=False):
        calls.append(key)
        return fake_layers(bbox)[key]

    monkeypatch.setattr(server, "fetch_layer", fake_fetch)
    return calls


# Swaps in a fake download where the given layers come back empty.
def with_empty(monkeypatch, *empty_keys):
    def fake_fetch(key, bbox, include_minor=False):
        return empty_layer() if key in empty_keys else fake_layers(bbox)[key]
    monkeypatch.setattr(server, "fetch_layer", fake_fetch)


# --- static frontend files ---

def test_index_page_is_served():
    r = client.get("/")
    assert r.status_code == 200
    assert 'id="box-form"' in r.text and 'id="layers"' in r.text


@pytest.mark.parametrize("path", ["/app.js", "/theme.js", "/style.css"])
def test_frontend_assets_are_served(path):
    assert client.get(path).status_code == 200


# theme.js must load in <head>, before the page is drawn; otherwise dark mode
# would start with a white flash.
def test_page_has_theme_button_and_early_script():
    page = client.get("/").text
    assert 'id="theme-toggle"' in page
    assert 'src="/theme.js"' in page.split("</head>")[0]


# --- /api/layers ---

def test_layers_list_matches_registry_and_type():
    body = client.get("/api/layers").json()
    assert [layer["key"] for layer in body] == list(LAYERS)
    assert [layer["key"] for layer in body if layer["default"]] == ["roads"]
    assert set(typing.get_args(server.LayerKey)) == set(LAYERS)


# --- /api/validate ---

def test_validate_good_box():
    body = client.post("/api/validate", json=BOX).json()
    assert body["errors"] == [] and body["blocked"] == {}
    assert body["area_km2"] == pytest.approx(2.1, rel=0.1)


def test_validate_big_box_blocks_dense_layers():
    body = client.post("/api/validate", json=BIG).json()
    assert body["errors"] == []
    assert set(body["blocked"]) == {"roads", "green", "landuse"}


def test_validate_inverted_box_lists_error():
    bad = {**BOX, "north": TAICHUNG.south, "south": TAICHUNG.north}
    body = client.post("/api/validate", json=bad).json()
    assert any("North" in e for e in body["errors"])


def test_validate_missing_field_is_422():
    assert client.post("/api/validate", json={"north": 24.1}).status_code == 422


# --- /api/parse-corners ---

def test_parse_corners_ok():
    r = client.post("/api/parse-corners", json={"text": "24.1305, 120.6940\n24.1440, 120.6800"})
    assert r.status_code == 200
    assert r.json() == BOX


def test_parse_corners_bad_text():
    r = client.post("/api/parse-corners", json={"text": "24.1, 120.6"})
    assert r.status_code == 400
    assert r.json()["errors"]


# --- /api/render: success ---

def test_render_all_layers_returns_png_with_filename():
    r = client.post("/api/render", json={**BOX, "layers": list(LAYERS), "legend": True})
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content.startswith(PNG_SIGNATURE)
    assert 'filename="map_24.1305_120.6800.png"' in r.headers["content-disposition"]
    assert "x-empty-layers" not in r.headers


def test_render_defaults_to_roads(fake_download):
    assert client.post("/api/render", json=BOX).status_code == 200
    assert fake_download == ["roads"]


def test_big_box_still_allows_sparse_layers():
    assert client.post("/api/render", json={**BIG, "layers": ["water", "railways"]}).status_code == 200


# --- /api/render: refused requests ---

def test_render_no_layers_is_400():
    r = client.post("/api/render", json={**BOX, "layers": []})
    assert r.status_code == 400 and "at least one layer" in r.json()["errors"][0]


def test_render_unknown_layer_is_422():
    assert client.post("/api/render", json={**BOX, "layers": ["buildings"]}).status_code == 422


def test_render_blocked_layer_is_400_without_download(fake_download):
    r = client.post("/api/render", json={**BIG, "layers": ["roads", "water"]})
    assert r.status_code == 400
    assert r.json()["errors"][0].startswith("Roads:")
    assert fake_download == []


def test_render_too_large_box_is_400():
    big = {"north": 24.3, "south": 24.1, "east": 120.8, "west": 120.6}
    r = client.post("/api/render", json=big)
    assert r.status_code == 400 and "limit" in r.json()["errors"][0]


# A box at the pole once passed the checks and then crashed the drawing.
def test_render_at_the_pole_is_400():
    pole = {"north": 90, "south": 89.9, "east": 20, "west": 10}
    r = client.post("/api/render", json=pole)
    assert r.status_code == 400 and "latitude" in r.json()["errors"][0]


# --- /api/render: empty layers and download failures ---

def test_some_empty_layers_are_reported_in_header(monkeypatch):
    with_empty(monkeypatch, "railways")
    r = client.post("/api/render", json={**BOX, "layers": ["roads", "railways"]})
    assert r.status_code == 200
    assert r.headers["x-empty-layers"] == "railways"


def test_all_layers_empty_is_404(monkeypatch):
    with_empty(monkeypatch, "roads", "railways")
    r = client.post("/api/render", json={**BOX, "layers": ["roads", "railways"]})
    assert r.status_code == 404 and r.json()["errors"]


def test_download_error_is_503(monkeypatch):
    def failing_fetch(key, bbox, include_minor=False):
        raise DownloadError("The OpenStreetMap server is busy.")
    monkeypatch.setattr(server, "fetch_layer", failing_fetch)
    r = client.post("/api/render", json=BOX)
    assert r.status_code == 503
    assert r.json() == {"errors": ["The OpenStreetMap server is busy."]}


# --- caching ---

# A failed layer is not remembered: the next try downloads it again (no
# restart needed) and reuses the layer that did work.
def test_failed_layer_can_be_retried(monkeypatch):
    calls = []

    def fails_once(key, bbox, include_minor=False):
        calls.append(key)
        if key == "water" and calls.count("water") == 1:
            raise DownloadError("Water: The OpenStreetMap server is busy.")
        return fake_layers(bbox)[key]

    monkeypatch.setattr(server, "fetch_layer", fails_once)
    request = {**BOX, "layers": ["roads", "water"]}
    first = client.post("/api/render", json=request)
    assert first.status_code == 503 and first.json()["errors"][0].startswith("Water:")
    second = client.post("/api/render", json=request)
    assert second.status_code == 200 and "x-empty-layers" not in second.headers
    assert calls == ["roads", "water", "water"]


def test_same_request_twice_downloads_once(fake_download):
    client.post("/api/render", json=BOX)
    client.post("/api/render", json=BOX)
    assert fake_download == ["roads"]


def test_adding_a_layer_downloads_only_the_new_one(fake_download):
    client.post("/api/render", json={**BOX, "layers": ["roads"]})
    client.post("/api/render", json={**BOX, "layers": ["roads", "water"], "legend": True})
    assert fake_download == ["roads", "water"]
