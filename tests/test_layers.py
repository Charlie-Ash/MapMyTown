"""Tests for mapdata/layers.py: the registry's rules and the size check."""

from conftest import TAICHUNG
from mapdata.bbox import BBox
from mapdata.layers import DEFAULT_LAYERS, LAYERS, blocked_layers

# A ~50 km² box near Taichung: too big for 25 km² layers, fine for 100 km².
BIG = BBox(north=24.20, south=24.14, east=120.72, west=120.65)


# --- the registry itself ---

def test_every_layer_is_complete():
    for key, layer in LAYERS.items():
        assert layer.key == key
        assert layer.tags and layer.max_area_km2 > 0
        assert layer.swatch.startswith("#")


def test_draw_order_is_unique_and_sensible():
    z = {k: layer.z for k, layer in LAYERS.items()}
    assert len(set(z.values())) == len(z)
    assert z["landuse"] < z["green"] < z["water"] < z["roads"] < z["railways"]


def test_defaults_are_known_layers():
    assert DEFAULT_LAYERS == ["roads"]


# --- blocked_layers(): which layers a box is too big for ---

def test_nothing_blocked_for_taichung():
    assert blocked_layers(TAICHUNG, LAYERS) == {}


def test_big_box_blocks_dense_layers_only():
    assert 40 < BIG.area_km2() < 60
    blocked = blocked_layers(BIG, LAYERS)
    assert set(blocked) == {"roads", "green", "landuse"}
    assert "25 km²" in blocked["roads"]


def test_only_requested_layers_are_checked():
    assert blocked_layers(BIG, ["water", "railways"]) == {}
