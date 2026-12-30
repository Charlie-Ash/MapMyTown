"""Tests for mapdata/render.py, using hand-made layers (no network).

They check the promises server.py relies on: real PNG bytes, an image framed
to the box's shape, the expected size, every layer drawable, the optional
legend, and working SVG output (Stage 4).
"""

import io
import struct

import geopandas as gpd
import matplotlib.image
import numpy as np
import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import to_rgb
from matplotlib.figure import Figure
from pyproj import Geod

from conftest import PNG_SIGNATURE, TAICHUNG, fake_layers, fake_roads
from mapdata.bbox import BBox
from mapdata.data import empty_layer
from mapdata.layers import LAYERS
from mapdata.render import (BACKGROUND, DRAWERS, GREEN_GROUPS, LANDUSE_GROUPS, LONG_SIDE_IN,
                            LegendHeading, add_legend, legend_handles, line_scale, render_map)


# Reads width and height from a PNG's header (the IHDR chunk), so we don't
# need an imaging library to check image size.
def png_size(png: bytes) -> tuple[int, int]:
    return struct.unpack(">II", png[16:24])


# Width/height ratio of the box from true ground distances (WGS84), so it
# doesn't repeat the way render.py works it out.
def ground_ratio(bbox: BBox) -> float:
    geod, mid_lat = Geod(ellps="WGS84"), (bbox.north + bbox.south) / 2
    width = geod.inv(bbox.west, mid_lat, bbox.east, mid_lat)[2]
    return width / geod.inv(bbox.west, bbox.south, bbox.west, bbox.north)[2]


# --- framing and size (roads only, as in Stage 1) ---

def test_returns_png_bytes():
    assert render_map({"roads": fake_roads(TAICHUNG)}, TAICHUNG).startswith(PNG_SIGNATURE)


def test_image_shape_matches_box_and_long_side_is_2000px():
    w, h = png_size(render_map({"roads": fake_roads(TAICHUNG)}, TAICHUNG, dpi=200))
    assert max(w, h) == LONG_SIDE_IN * 200
    assert w / h == pytest.approx(ground_ratio(TAICHUNG), rel=0.002)


# A box filled with one colour must fill the whole image. Maps used to be
# slightly rotated, which left thin empty strips along the edges.
@pytest.mark.parametrize(
    "bbox",
    [
        TAICHUNG,
        BBox(north=36.15, south=36.10, east=-5.32, west=-5.37),      # Gibraltar
        BBox(north=-33.85, south=-33.86, east=151.215, west=151.2),  # Sydney
        BBox(north=59.955, south=59.87, east=10.90, west=10.72),     # Oslo, almost 100 km²
    ],
)
def test_map_reaches_every_edge_of_the_image(bbox):
    filled = gpd.GeoDataFrame({"kind": ["industrial"]}, geometry=[bbox.as_polygon()], crs="EPSG:4326")
    image = matplotlib.image.imread(io.BytesIO(render_map({"landuse": filled}, bbox)))[..., :3]
    empty = np.abs(image - to_rgb(BACKGROUND)).max(axis=-1) < 0.01
    for edge in (empty[0], empty[-1], empty[:, 0], empty[:, -1]):
        assert not edge.any()


def test_tall_box_gives_tall_image():
    tall = BBox(north=24.160, south=24.130, east=120.690, west=120.680)
    w, h = png_size(render_map({"roads": fake_roads(tall)}, tall))
    assert h > w


def test_unknown_road_class_uses_default_style():
    png = render_map({"roads": fake_roads(TAICHUNG, second_class="bus_guideway")}, TAICHUNG)
    assert png.startswith(PNG_SIGNATURE)


# --- line widths ---

# Lines keep their full width up to 2 km, then get thinner step by step.
def test_line_scale_shrinks_on_larger_maps():
    assert line_scale(300) == line_scale(1500) == line_scale(2000) == 1
    assert line_scale(8000) == pytest.approx(0.5)
    scales = [line_scale(km * 1000) for km in range(2, 12)]
    assert scales == sorted(scales, reverse=True)


# The same two roads cover less of the image on a map of about 6 km than on
# one of about 1.5 km.
def test_roads_are_thinner_on_a_larger_map():
    def dark_share(bbox):
        image = matplotlib.image.imread(io.BytesIO(render_map({"roads": fake_roads(bbox)}, bbox)))
        return (image[..., :3].max(axis=-1) < 0.5).mean()

    large = BBox(north=24.170, south=24.116, east=120.715, west=120.659)
    assert dark_share(large) < 0.7 * dark_share(TAICHUNG)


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


# --- legend groups and headings ---

# An area layer with the given kinds, all the size of the Taichung box.
def areas(*kinds: str) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame({"kind": list(kinds)}, geometry=[TAICHUNG.as_polygon()] * len(kinds), crs="EPSG:4326")


# The legend lines for one layer as text; headings are marked with "#".
def legend_lines(key: str, gdf: gpd.GeoDataFrame) -> list[str]:
    return [f"# {h.text}" if isinstance(h, LegendHeading) else h.get_label() for h in legend_handles(key, gdf)]


# Every kind we download for an area layer belongs to exactly one legend
# group, so no colour on the map can be missing from the legend.
@pytest.mark.parametrize(("key", "groups"), [("green", GREEN_GROUPS), ("landuse", LANDUSE_GROUPS)])
def test_every_area_kind_is_in_one_group(key, groups):
    grouped = [kind for _, kinds, _ in groups for kind in kinds]
    assert sorted(grouped) == sorted(kind for kinds in LAYERS[key].tags.values() for kind in kinds)


# The legend has the layer's name as a heading, then only the groups on the
# map, each once (retail and commercial share an entry, for example).
def test_landuse_legend_has_heading_and_groups_present():
    gdf = areas("retail", "commercial", "residential", "construction", "railway")
    assert legend_lines("landuse", gdf) == ["# Land use", "Residential", "Commercial & retail", "Other land use"]


def test_green_legend_has_heading_and_groups_present():
    gdf = areas("wood", "park", "pitch", "grass", "scrub")
    assert legend_lines("green", gdf) == ["# Parks & Green", "Parks & grass", "Sports fields", "Forest & nature"]


# Line layers have one entry and no heading.
def test_line_layers_have_no_heading():
    layers = fake_layers(TAICHUNG)
    assert legend_lines("roads", layers["roads"]) == ["Roads"]
    assert legend_lines("railways", layers["railways"]) == ["Railways"]


# The longest legend must fit inside the image, even on a very flat map.
@pytest.mark.parametrize("height_in", [10, 3, 1.2])
def test_full_legend_fits_in_the_image(height_in):
    layers = fake_layers(TAICHUNG)
    layers["green"] = areas(*(kinds[0] for _, kinds, _ in GREEN_GROUPS))
    layers["landuse"] = areas(*(kinds[0] for _, kinds, _ in LANDUSE_GROUPS))
    fig = Figure(figsize=(10, height_in), dpi=200)
    canvas = FigureCanvasAgg(fig)
    legend = add_legend(fig.add_axes((0, 0, 1, 1)), layers)
    canvas.draw()
    frame = legend.get_window_extent(canvas.get_renderer())
    assert len(legend.get_texts()) == 14
    assert frame.y0 >= 0 and frame.y1 <= fig.bbox.height


# --- SVG output (used from Stage 4) ---

def test_svg_output_contains_svg_and_credit():
    svg = render_map(fake_layers(TAICHUNG), TAICHUNG, fmt="svg")
    assert b"<svg" in svg
    # Matplotlib writes text as glyph paths by default; the credit text
    # still appears in an SVG comment.
    assert b"OpenStreetMap" in svg
