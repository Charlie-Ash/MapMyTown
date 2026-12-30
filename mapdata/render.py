"""Draws the chosen map layers for a box and returns the image as bytes.

Input: a dict of layers from data.fetch_layer() (each a GeoDataFrame with a
"kind" column), keyed by layer key ("roads", "water", ...), plus the BBox
the user chose. Output: PNG (or SVG) bytes that server.py sends to the
browser for preview and download. Nothing is written to disk.
"""

import io

import geopandas as gpd
import numpy as np
# We build Figure objects directly instead of using matplotlib.pyplot.
# pyplot keeps one global "current figure", which is unsafe when the
# FastAPI server draws two maps at the same time; a Figure of our own is not
# shared, needs no GUI backend, and needs no plt.close() afterwards.
from matplotlib.figure import Figure
from matplotlib.legend_handler import HandlerBase
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.text import Text
from pyproj import CRS, Transformer

from .bbox import BBox
from .layers import LAYERS


# Page look: the credit line OSM's licence requires, the background colour,
# and the image size (long side in inches; x dpi → pixels, so 10 in at
# 200 dpi = 2000 px).
ATTRIBUTION = "© OpenStreetMap contributors"
BACKGROUND = "#f7f5f0"
LONG_SIDE_IN = 10

# Maps up to this many metres along the long side use the full line widths
# below; larger maps use thinner lines (see line_scale).
FULL_WIDTH_UP_TO_M = 2000

# ---------------------------------------------------------------------------
# Styles per layer. Keys match the "kind" values made by data.py's cleaners.
# Kinds not listed fall back to the matching *_DEFAULT.
# ---------------------------------------------------------------------------

# Roads: (line width in points, colour, order within the roads layer).
# Higher order draws on top, so main roads sit over side streets.
ROAD_STYLES: dict[str, tuple[float, str, int]] = {
    "motorway":      (2.6, "#1a1a1a", 6),
    "trunk":         (2.2, "#1a1a1a", 6),
    "primary":       (1.8, "#262626", 5),
    "secondary":     (1.4, "#333333", 4),
    "tertiary":      (1.1, "#404040", 3),
    "residential":   (0.7, "#555555", 2),
    "unclassified":  (0.7, "#555555", 2),
    "living_street": (0.6, "#666666", 2),
    "service":       (0.4, "#888888", 1),
}
DEFAULT_STYLE: tuple[float, str, int] = (0.3, "#9a9a9a", 0)

# Water: one fill colour for sea and lakes, one line colour for flowing
# water, with line width by waterway type (rivers widest).
WATER_FILL = "#a9cce3"
WATER_LINE = "#5b9bd5"
WATER_WIDTHS = {"river": 2.0, "canal": 1.4, "stream": 0.8, "drain": 0.6}
WATER_DEFAULT_WIDTH = 0.6

# Railways: classic map look, a dark line with white dashes on top.
# Tunnels and subways are drawn as a single light dashed line, and side
# tracks (yards and spurs) as a single thin line.
RAIL_DARK = "#444444"
RAIL_TUNNEL = "#8a8a8a"
RAIL_WIDTH = 2.2
RAIL_TUNNEL_WIDTH = 1.2
RAIL_SIDE_WIDTH = 0.8

# Parks & Green and Land use: groups of kinds that share a colour, as
# (legend label, kinds in the group, fill colour). The map (draw_green,
# draw_landuse) and the legend (legend_handles) both use these tables, so
# their colours always match.
GREEN_GROUPS: list[tuple[str, tuple[str, ...], str]] = [
    ("Parks & grass", ("park", "garden", "village_green", "recreation_ground",
                       "grass", "meadow", "grassland"), "#cfe3c0"),
    ("Sports fields", ("pitch",), "#a3d9b9"),
    ("Forest & nature", ("forest", "wood", "scrub", "nature_reserve"), "#a8cb92"),
    ("Farmland & orchards", ("farmland", "orchard"), "#e4eab8"),
]
GREEN_FILLS = {kind: colour for _, kinds, colour in GREEN_GROUPS for kind in kinds}
GREEN_DEFAULT = "#cfe3c0"

# Less common land uses share one grey, because ten pale colours would be
# too similar to tell apart.
LANDUSE_GROUPS: list[tuple[str, tuple[str, ...], str]] = [
    ("Residential", ("residential",), "#e8e1d5"),
    ("Commercial & retail", ("commercial", "retail"), "#f1d9d0"),
    ("Industrial", ("industrial",), "#e2dbe8"),
    ("Education", ("education",), "#f3ecc9"),
    ("Other land use", ("religious", "cemetery", "military", "construction", "railway"), "#d3d3d6"),
]
LANDUSE_FILLS = {kind: colour for _, kinds, colour in LANDUSE_GROUPS for kind in kinds}
LANDUSE_DEFAULT = "#d3d3d6"

# The layers whose legend entries come from a group table, under a heading.
GROUPS = {"green": GREEN_GROUPS, "landuse": LANDUSE_GROUPS}


# How much to thin the lines for a map of this size (long side in metres):
# 1 up to 2 km, 0.63 at 5 km, 0.45 at 10 km. The square root makes lines
# thinner more slowly than the map grows, so small streets stay readable.
# Used by render_map(), which passes the result to every drawing function.
def line_scale(long_side_m: float) -> float:
    return min(1.0, (FULL_WIDTH_UP_TO_M / long_side_m) ** 0.5)


# ---------------------------------------------------------------------------
# Drawing functions, one per layer, all called by render_map() through the
# DRAWERS dict. Each gets the axes, the layer already projected to metres,
# the layer's base z-order from layers.py (it may add small offsets so
# that, e.g., main roads draw over side streets), and the line_scale()
# factor to multiply line widths by (area layers have no lines).
# ---------------------------------------------------------------------------

# Roads: each road class with its own width and colour from ROAD_STYLES.
def draw_roads(ax, gdf: gpd.GeoDataFrame, z: float, scale: float) -> None:
    for kind, group in gdf.groupby("kind"):
        width, colour, order = ROAD_STYLES.get(kind, DEFAULT_STYLE)
        group.plot(ax=ax, linewidth=width * scale, color=colour, zorder=z + order * 0.1)


# Water: sea and lakes as filled areas first, then rivers and other lines
# on top, with widths from WATER_WIDTHS.
def draw_water(ax, gdf: gpd.GeoDataFrame, z: float, scale: float) -> None:
    areas = gdf[gdf["kind"].isin(["sea", "lake"])]
    if not areas.empty:
        areas.plot(ax=ax, color=WATER_FILL, linewidth=0, zorder=z)
    lines = gdf[~gdf["kind"].isin(["sea", "lake"])]
    for kind, group in lines.groupby("kind"):
        group.plot(ax=ax, color=WATER_LINE, zorder=z + 0.1,
                   linewidth=WATER_WIDTHS.get(kind, WATER_DEFAULT_WIDTH) * scale)


# Railways, from bottom to top: tunnels and subways as one light dashed
# line, side tracks as one thin line, and main track as a dark line with
# white dashes on top (two passes). "tunnel" and "side" come from
# data.clean_railways().
def draw_railways(ax, gdf: gpd.GeoDataFrame, z: float, scale: float) -> None:
    underground = gdf["tunnel"].astype(bool) | (gdf["kind"] == "subway")
    side = gdf["side"].astype(bool) & ~underground
    tunnels, sides, main = gdf[underground], gdf[side], gdf[~underground & ~side]
    if not tunnels.empty:
        tunnels.plot(ax=ax, color=RAIL_TUNNEL, linewidth=RAIL_TUNNEL_WIDTH * scale,
                     linestyle=(0, (3, 2)), zorder=z)
    if not sides.empty:
        sides.plot(ax=ax, color=RAIL_DARK, linewidth=RAIL_SIDE_WIDTH * scale, zorder=z + 0.05)
    if not main.empty:
        main.plot(ax=ax, color=RAIL_DARK, linewidth=RAIL_WIDTH * scale, zorder=z + 0.1)
        main.plot(ax=ax, color="white", linewidth=RAIL_WIDTH * 0.45 * scale,
                  linestyle=(0, (4, 4)), zorder=z + 0.2)


# Fills area polygons by kind using a colour table. Shared by the
# Parks & Green and Land use drawers below.
def _draw_areas(ax, gdf: gpd.GeoDataFrame, z: float, fills: dict, default: str) -> None:
    for kind, group in gdf.groupby("kind"):
        group.plot(ax=ax, color=fills.get(kind, default), linewidth=0, zorder=z)


def draw_green(ax, gdf: gpd.GeoDataFrame, z: float, scale: float) -> None:
    _draw_areas(ax, gdf, z, GREEN_FILLS, GREEN_DEFAULT)


def draw_landuse(ax, gdf: gpd.GeoDataFrame, z: float, scale: float) -> None:
    _draw_areas(ax, gdf, z, LANDUSE_FILLS, LANDUSE_DEFAULT)


# Which drawing function each layer key uses. A new layer (e.g. buildings
# in Stage 4) needs an entry here and in layers.LAYERS.
DRAWERS = {
    "roads": draw_roads,
    "water": draw_water,
    "railways": draw_railways,
    "green": draw_green,
    "landuse": draw_landuse,
}


# A legend line that is only a name, such as "Land use" above its groups.
# Made by legend_handles() and drawn by HeadingHandler. Its label is blank,
# because Matplotlib would put a label to the right of the colour boxes.
class LegendHeading:
    def __init__(self, text: str):
        self.text = text

    def get_label(self) -> str:
        return " "


# Tells Matplotlib how to draw a LegendHeading: bold text that starts where
# the colour boxes start. Passed to ax.legend() by add_legend().
class HeadingHandler(HandlerBase):
    def create_artists(self, legend, heading, xdescent, ydescent, width, height, fontsize, trans):
        return [Text(-xdescent, -ydescent, heading.text, fontsize=fontsize, fontweight="bold", transform=trans)]


# Builds the legend lines for one drawn layer. Parks & Green and Land use
# get a heading (the layer's name) and one colour box per group found on the
# map. Every other layer has one entry: a line, or a filled box for water
# with sea or lakes. Used by add_legend().
def legend_handles(key: str, gdf: gpd.GeoDataFrame) -> list:
    label = LAYERS[key].label
    if key in GROUPS:
        return [LegendHeading(label)] + [
            Patch(facecolor=colour, edgecolor="#b8b2a6", linewidth=0.5, label=group)
            for group, kinds, colour in GROUPS[key]
            if gdf["kind"].isin(kinds).any()
        ]
    if key == "water":
        if gdf["kind"].isin(["sea", "lake"]).any():
            return [Patch(facecolor=WATER_FILL, edgecolor=WATER_LINE, label=label)]
        return [Line2D([], [], color=WATER_LINE, linewidth=2, label=label)]
    if key == "railways":
        return [Line2D([], [], color=RAIL_DARK, linewidth=RAIL_WIDTH, label=label)]
    return [Line2D([], [], color=ROAD_STYLES["primary"][1], linewidth=1.8, label=label)]


# Adds the legend to the top-left corner and returns it. `drawn` holds the
# layers on the map; they are listed in page order (as in LAYERS). The text
# gets smaller on very flat maps, so the legend always fits in the image:
# one line takes about 1.55 x the font size, plus some space around them.
# Used by render_map() when legend=True.
def add_legend(ax, drawn: dict[str, gpd.GeoDataFrame]):
    handles = [h for k in LAYERS if k in drawn for h in legend_handles(k, drawn[k])]
    height_pt = ax.figure.get_figheight() * 72
    fontsize = min(8, 0.95 * height_pt / (1.55 * len(handles) + 1.5))
    legend = ax.legend(handles=handles, loc="upper left", fontsize=fontsize,
                       handler_map={LegendHeading: HeadingHandler()},
                       frameon=True, framealpha=0.85, facecolor="white", edgecolor="none")
    legend.set_zorder(100)
    return legend


# Works out the image frame in metres: (xmin, ymin, xmax, ymax). It is the
# largest upright rectangle that fits inside the projected box, so the data
# (which is cut at the box) always reaches every edge of the image. The box's
# edges curve very slightly when projected, so points along each edge are
# checked, not just the corners. Trims a few pixels at most, usually under one.
# Used by render_map() with the projection from BBox.map_crs().
def map_frame(bbox: BBox, crs: CRS) -> tuple[float, float, float, float]:
    to_map = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform
    lons, lats = np.linspace(bbox.west, bbox.east, 21), np.linspace(bbox.south, bbox.north, 21)
    west_x, _ = to_map(np.full_like(lats, bbox.west), lats)
    east_x, _ = to_map(np.full_like(lats, bbox.east), lats)
    _, south_y = to_map(lons, np.full_like(lons, bbox.south))
    _, north_y = to_map(lons, np.full_like(lons, bbox.north))
    return west_x.max(), south_y.max(), east_x.min(), north_y.min()


# Main entry point, called by server.py (render_cached) and tests/test_render.py.
# 1. Projects the *selection box* to metres (BBox.map_crs) and uses it as
#    the frame (map_frame), so the image shows the chosen area, upright and at
#    the right aspect ratio, even where there is no data near an edge.
# 2. Draws each non-empty layer with its DRAWERS function, bottom to top in
#    the z-order from layers.py, with thinner lines on larger maps.
# 3. Optionally adds a legend (top-left), adds the OSM credit
#    (bottom-right), and returns the image bytes (fmt "png" or "svg").
def render_map(
    layers: dict[str, gpd.GeoDataFrame], bbox: BBox,
    legend: bool = False, fmt: str = "png", dpi: int = 200,
) -> bytes:
    # Frame: the box in metres. The projection comes from the box, not the
    # data, so this works even when a layer is nearly empty.
    crs = bbox.map_crs()
    xmin, ymin, xmax, ymax = map_frame(bbox, crs)
    width_m, height_m = xmax - xmin, ymax - ymin
    scale = LONG_SIDE_IN / max(width_m, height_m)

    # Figure: sized to the box's shape; the axes fill the whole canvas
    # (no margins), so pixel size = figsize x dpi exactly.
    fig = Figure(figsize=(width_m * scale, height_m * scale), facecolor=BACKGROUND)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_facecolor(BACKGROUND)

    # Layers: skip empty ones, draw the rest bottom → top by z-order.
    drawn = {k: g for k, g in layers.items() if g is not None and not g.empty}
    widths = line_scale(max(width_m, height_m))
    for key in sorted(drawn, key=lambda k: LAYERS[k].z):
        DRAWERS[key](ax, drawn[key].to_crs(crs), LAYERS[key].z, widths)

    # Lock the view to the box (not the data) and hide the axis ticks.
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(ymin, ymax)
    ax.set_aspect("equal")
    ax.set_axis_off()

    # Legend: only for layers actually drawn.
    if legend and drawn:
        add_legend(ax, drawn)

    # Credit in the bottom-right, on a light box so it stays readable over the map.
    ax.text(
        0.99, 0.01, ATTRIBUTION,
        transform=ax.transAxes, ha="right", va="bottom", fontsize=7, zorder=100,
        bbox=dict(facecolor="white", alpha=0.75, edgecolor="none", pad=2),
    )

    # Save into memory and return the bytes. The Figure is a plain local
    # object, so it is freed automatically when this function returns.
    buf = io.BytesIO()
    fig.savefig(buf, format=fmt, dpi=dpi, facecolor=BACKGROUND)
    return buf.getvalue()
