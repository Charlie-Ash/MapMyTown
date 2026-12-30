"""Tests for mapdata/bbox.py: validation, area, coordinate order, corner parsing.

Pure maths, no network. These guard the rules server.py relies on before
it starts any download.
"""

import pytest
from pyproj import Transformer

from conftest import TAICHUNG
from mapdata.bbox import BBox, parse_corners


# --- validate(): a good box passes, each kind of bad box gives a message ---

def test_taichung_box_is_valid():
    assert TAICHUNG.validate() == []


def test_north_must_be_above_south():
    errors = BBox(north=24.13, south=24.14, east=120.69, west=120.68).validate()
    assert any("North" in e for e in errors)


def test_east_must_be_right_of_west_mentions_antimeridian():
    errors = BBox(north=24.14, south=24.13, east=120.68, west=120.69).validate()
    assert any("180°" in e for e in errors)


def test_out_of_range_coordinates():
    errors = BBox(north=95, south=24.13, east=200, west=120.68).validate()
    assert any("latitude" in e for e in errors)
    assert any("longitude" in e for e in errors)


# The image can't be made at a pole, and web maps stop at about 85° too.
@pytest.mark.parametrize("north", [86, 90])
def test_boxes_near_the_poles_are_rejected(north):
    errors = BBox(north=north, south=north - 0.05, east=10.2, west=10.0).validate()
    assert any("between -85 and 85" in e for e in errors)
    assert BBox(north=-north + 0.05, south=-north, east=10.2, west=10.0).validate()


def test_box_just_below_the_limit_is_valid():
    assert BBox(north=84.9, south=84.88, east=10.2, west=10.0).validate() == []


def test_too_large_box_is_rejected():
    errors = BBox(north=24.5, south=24.0, east=121.0, west=120.5).validate()
    assert len(errors) == 1 and "limit" in errors[0]


def test_too_small_box_is_rejected():
    errors = BBox(north=24.1301, south=24.1300, east=120.6801, west=120.6800).validate()
    assert len(errors) == 1 and "too small" in errors[0]


# --- area and coordinate order ---

def test_area_of_small_equator_box():
    # 0.01° x 0.01° at the equator ≈ 1.106 km x 1.113 km ≈ 1.23 km²
    box = BBox(north=0.01, south=0.0, east=0.01, west=0.0)
    assert box.area_km2() == pytest.approx(1.23, rel=0.02)


def test_taichung_area_is_about_two_km2():
    assert TAICHUNG.area_km2() == pytest.approx(2.1, rel=0.1)


def test_as_osmnx_order_is_west_south_east_north():
    assert TAICHUNG.as_osmnx() == (120.6800, 24.1305, 120.6940, 24.1440)


def test_rounded():
    b = BBox(north=24.1440004, south=24.13049999, east=120.694, west=120.68)
    assert b.rounded() == BBox(north=24.144, south=24.1305, east=120.694, west=120.68)


# --- map_crs(): the projection that keeps the box upright ---

# The box's centre is the origin, and its west and east edges are equally
# far from it, so the box isn't rotated.
def test_map_crs_is_centred_on_the_box():
    to_map = Transformer.from_crs("EPSG:4326", TAICHUNG.map_crs(), always_xy=True)
    lat = (TAICHUNG.north + TAICHUNG.south) / 2
    assert to_map.transform((TAICHUNG.east + TAICHUNG.west) / 2, lat) == pytest.approx((0, 0), abs=1e-3)
    west, east = to_map.transform(TAICHUNG.west, lat), to_map.transform(TAICHUNG.east, lat)
    assert west[0] == pytest.approx(-east[0]) and west[1] == pytest.approx(east[1])


# --- parse_corners(): pasted text → BBox ---

@pytest.mark.parametrize(
    "text",
    [
        "24.1440, 120.6800\n24.1305, 120.6940",
        "24.1305, 120.6940\n24.1440, 120.6800",          # other corner order
        "  24.1440 ,120.6800 ;  24.1305,120.6940  ",      # odd spacing
        "24.1440°, 120.6800°\n24.1305°, 120.6940°",       # degree signs
    ],
)
def test_parse_corners_any_order_and_format(text):
    assert parse_corners(text) == TAICHUNG


def test_parse_corners_needs_two_corners():
    with pytest.raises(ValueError):
        parse_corners("24.1, 120.6")


# S and W mean negative. Ignoring the letters once put New York in Central
# Asia without any error message.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("40.7600° N, 73.9900° W\n40.7500° N, 73.9750° W",      # New York
         BBox(north=40.76, south=40.75, east=-73.975, west=-73.99)),
        ("40.76, -73.99\n40.75, -73.975",                       # same, with minus signs
         BBox(north=40.76, south=40.75, east=-73.975, west=-73.99)),
        ("33.85 s, 151.2 e\n33.86 s, 151.215 e",                # Sydney, lower case
         BBox(north=-33.85, south=-33.86, east=151.215, west=151.2)),
        ("-33.85 S, 151.2 E\n-33.86 S, 151.215 E",              # minus sign and S
         BBox(north=-33.85, south=-33.86, east=151.215, west=151.2)),
    ],
)
def test_parse_corners_reads_compass_letters(text, expected):
    assert parse_corners(text) == expected


# Text that could be read in more than one way is refused, never guessed.
@pytest.mark.parametrize(
    "text",
    [
        "N 40.76 W 73.99\nN 40.75 W 73.975",                    # letters first
        "S33.85, E151.2\nS33.86, E151.215",
        "73.99 W, 40.76 N\n73.975 W, 40.75 N",                  # longitude first
        "40.76 N, 73.99\n40.75, 73.975 W",                      # only some letters
        "24°08'38.4\"N 120°40'48.0\"E\n24°07'49.8\"N 120°41'38.4\"E",  # deg-min-sec
    ],
)
def test_parse_corners_refuses_unclear_text(text):
    with pytest.raises(ValueError, match="decimal degrees"):
        parse_corners(text)
