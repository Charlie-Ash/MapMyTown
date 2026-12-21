"""Tests for mapdata/sea.py with hand-made coastlines (no network).

OSM rule under test: land on the LEFT of a coastline's direction, sea on
the RIGHT.
"""

import geopandas as gpd
import pytest
from shapely.geometry import LineString

from mapdata.bbox import BBox
from mapdata.sea import sea_polygons

# A simple 1° x 1° test box near the equator.
BOX = BBox(north=1.0, south=0.0, east=1.0, west=0.0)


# Wraps lines in a GeoDataFrame, the shape data.py passes in.
def coast(*lines) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(geometry=list(lines), crs="EPSG:4326")


# Total area of the returned sea faces, in square degrees (fine for tests).
def sea_area(polys) -> float:
    return sum(p.area for p in polys)


# A coastline running north through the middle: right-hand side = east.
def test_north_running_coast_puts_sea_east():
    polys = sea_polygons(coast(LineString([(0.5, -1), (0.5, 2)])), BOX)
    assert sea_area(polys) == pytest.approx(0.5)
    assert all(p.centroid.x > 0.5 for p in polys)


# Same line drawn the other way: the sea flips to the west.
def test_reversed_coast_puts_sea_west():
    polys = sea_polygons(coast(LineString([(0.5, 2), (0.5, -1)])), BOX)
    assert sea_area(polys) == pytest.approx(0.5)
    assert all(p.centroid.x < 0.5 for p in polys)


def test_no_coastline_means_no_sea():
    assert sea_polygons(coast(), BOX) == []


def test_coastline_outside_box_means_no_sea():
    assert sea_polygons(coast(LineString([(5, 5), (6, 6)])), BOX) == []


# A diagonal coastline cutting off the bottom-right corner, running from
# the bottom edge up to the right edge. Its right-hand side is the small
# corner triangle, which must be the sea (area 0.125).
def test_corner_coast_only_right_side_is_sea():
    polys = sea_polygons(coast(LineString([(0.4, -0.1), (1.1, 0.6)])), BOX)
    assert sea_area(polys) == pytest.approx(0.125, rel=0.01)


# Coastline delivered in two pieces (as OSM often does) is merged first.
def test_coastline_in_pieces_is_merged():
    polys = sea_polygons(
        coast(LineString([(0.5, -1), (0.5, 0.5)]), LineString([(0.5, 0.5), (0.5, 2)])),
        BOX,
    )
    assert sea_area(polys) == pytest.approx(0.5)
