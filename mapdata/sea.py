"""Builds sea polygons from OpenStreetMap coastline lines.

OSM doesn't store the sea as an area, only the coastline as lines. The OSM
rule is: walking along a coastline way, LAND IS ON THE LEFT and SEA IS ON
THE RIGHT. This module cuts the box along the coastline and keeps the
pieces on the right-hand side. Called by data.clean_water(); render.py
fills the result in the water colour.

Known limit: a box with no coastline in it gets no sea, even if it is
entirely out at sea (we can't tell that apart from inland).
"""

import geopandas as gpd
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize

from .bbox import BBox


# Returns the sea parts of the box as a list of polygons (lat/lon).
# `coastlines` holds natural=coastline lines from the water download.
# Steps: merge the coastline pieces → cut the box into faces along them →
# keep each face that lies on the right-hand (sea) side of the coastline.
def sea_polygons(coastlines: gpd.GeoDataFrame, bbox: BBox) -> list[Polygon]:
    box = bbox.as_polygon()
    lines = [g for g in coastlines.geometry if g is not None and not g.is_empty
             and g.geom_type in ("LineString", "MultiLineString")]
    if not lines:
        return []

    # Join touching pieces into longer lines, so each piece's direction is
    # judged along a continuous coastline (unclipped, so direction is kept).
    merged = shapely.line_merge(shapely.union_all(lines))
    coast_parts = _as_lines(merged)
    inside = shapely.intersection(merged, box)
    if inside.is_empty:
        return []

    # Cut the box into faces: polygonize every closed area formed by the
    # box outline plus the coastline inside it.
    faces = list(polygonize(shapely.union_all([box.boundary, inside])))
    return [face for face in faces if _is_sea(face, coast_parts)]


# Splits a (Multi)LineString result into a plain list of LineStrings.
# Helper for sea_polygons().
def _as_lines(geom) -> list[LineString]:
    if geom.geom_type == "LineString":
        return [geom]
    return [g for g in getattr(geom, "geoms", []) if g.geom_type == "LineString"]


# Decides whether one face is sea: takes a point inside the face, finds
# the nearest coastline, looks at the coastline's direction right there,
# and checks which side the point is on (2-D cross product).
# Negative cross product → point is to the right → sea.
def _is_sea(face: Polygon, coast_parts: list[LineString]) -> bool:
    point = face.representative_point()
    line = min(coast_parts, key=lambda ln: ln.distance(point))
    d = line.project(point)
    step = min(1e-6, line.length / 2)
    a = line.interpolate(max(d - step, 0))
    b = line.interpolate(min(d + step, line.length))
    cross = (b.x - a.x) * (point.y - a.y) - (b.y - a.y) * (point.x - a.x)
    return cross < 0
