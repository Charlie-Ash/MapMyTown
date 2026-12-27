"""Tests for mapdata/render.py, using hand-made layers (no network).

They check the promises server.py relies on: real PNG bytes, an image framed
to the box's shape, the expected size, every layer drawable, the optional
legend, and working SVG output (Stage 4).
"""

import struct

import geopandas as gpd
import pytest

from conftest import PNG_SIGNATURE, TAICHUNG, fake_layers, fake_roads
from mapdata.bbox import BBox
from mapdata.data import empty_layer
from mapdata.layers import LAYERS
from mapdata.render import DRAWERS, LANDUSE_GROUPS, LONG_SIDE_IN, legend_handles, render_map


# Reads width and height from a PNG's header (the IHDR chunk), so we don't
# need an imaging library to check image size.
def png_size(png: bytes) -> tuple[int, int]:
    return struct.unpack(">II", png[16:24])


# Width/height ratio of the box in metres, the same way render.py works it out.
def projected_ratio(bbox: BBox) -> float:
    frame = gpd.GeoSeries([bbox.as_polygon()], crs="EPSG:4326")
    xmin, ymin, xmax, ymax = frame.to_crs(frame.estimate_utm_crs()).total_bounds
    return (xmax - xmin) / (ymax - ymin)


# --- framing and size (roads only, as in Stage 1) ---

def test_returns_png_bytes():
    assert render_map({"roads": fake_roads(TAICHUNG)}, TAICHUNG).startswith(PNG_SIGNATURE)


def test_image_shape_matches_box_and_long_side_is_2000px():
    w, h = png_size(render_map({"roads": fake_roads(TAICHUNG)}, TAICHUNG, dpi=200))
    assert max(w, h) == LONG_SIDE_IN * 200
    assert w / h == pytest.approx(projected_ratio(TAICHUNG), rel=0.02)


def test_tall_box_gives_tall_image():
    tall = BBox(north=24.160, south=24.130, east=120.690, west=120.680)
    w, h = png_size(render_map({"roads": fake_roads(tall)}, tall))
    assert h > w


def test_unknown_road_class_uses_default_style():
    png = render_map({"roads": fake_roads(TAICHUNG, second_class="bus_guideway")}, TAICHUNG)
    assert png.startswith(PNG_SIGNATURE)


# --- several layers ---

def test_every_registered_layer_has_a_drawer():
    assert set(DRAWERS) == set(LAYERS)


def test_all_layers_render_together():
    assert render_map(fake_layers(TAICHUNG), TAICHUNG).startswith(PNG_SIGNATURE)


# Each layer must also draw on its own (catches style code that only works
# when other layers are present).
@pytest.mark.parametrize("key", list(LAYERS))
def test_each_layer_renders_alone(key):
    png = render_map({key: fake_layers(TAICHUNG)[key]}, TAICHUNG)
    assert png.startswith(PNG_SIGNATURE)


def test_empty_layer_is_skipped():
    png = render_map({"roads": fake_roads(TAICHUNG), "railways": empty_layer()}, TAICHUNG)
    assert png.startswith(PNG_SIGNATURE)


def test_legend_changes_the_image():
    layers = fake_layers(TAICHUNG)
    assert render_map(layers, TAICHUNG, legend=True) != render_map(layers, TAICHUNG)


# Every land use kind we download belongs to exactly one legend group, so
# no colour on the map can be missing from the legend.
def test_every_landuse_kind_is_in_one_group():
    grouped = [kind for _, kinds, _ in LANDUSE_GROUPS for kind in kinds]
    assert sorted(grouped) == sorted(LAYERS["landuse"].tags["landuse"])


# The legend lists only the groups on the map, each once: retail and
# commercial share an entry, and so do construction and railway land.
def test_landuse_legend_lists_only_groups_present():
    kinds = ["retail", "commercial", "residential", "construction", "railway"]
    gdf = gpd.GeoDataFrame({"kind": kinds}, geometry=[TAICHUNG.as_polygon()] * 5, crs="EPSG:4326")
    labels = [handle.get_label() for handle in legend_handles("landuse", gdf)]
    assert labels == ["Residential", "Commercial & retail", "Other land use"]


# --- SVG output (used from Stage 4) ---

def test_svg_output_contains_svg_and_credit():
    svg = render_map(fake_layers(TAICHUNG), TAICHUNG, fmt="svg")
    assert b"<svg" in svg
    # Matplotlib writes text as glyph paths by default; the credit text
    # still appears in an SVG comment.
    assert b"OpenStreetMap" in svg
