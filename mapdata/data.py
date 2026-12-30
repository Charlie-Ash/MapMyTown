"""Downloads map layers from OpenStreetMap and cleans them for drawing.

Uses OSMnx, which queries the Overpass API. Each layer's OSM tags come
from layers.py. fetch_layer() returns a GeoDataFrame in lat/lon with a
"kind" column (e.g. "primary", "river", "park"), which render.py uses to
pick colours and line widths.
"""

import time

import geopandas as gpd
import osmnx as ox
import pandas as pd
import requests
# OSMnx 2.x keeps its error classes in a private module (checked on 2.2.0).
# If an OSMnx upgrade breaks this import, look for the new location here.
from osmnx._errors import InsufficientResponseError, ResponseStatusCodeError

from .bbox import BBox
from .layers import LAYERS
from .sea import sea_polygons


# Identifies this tool to the Overpass server, as its usage policy asks.
USER_AGENT = "map-data-tool (student project)"

# Road classes hidden unless the user ticks "Include footpaths and service
# roads" on the page (sent by server.py as include_minor).
# Keys are normalize_class() output.
MINOR_CLASSES = {
    "footway", "path", "pedestrian", "steps", "cycleway", "bridleway",
    "corridor", "service", "track", "construction", "proposed",
}

# Geometry type groups used by the cleaners to keep only lines or areas.
LINE_TYPES = ["LineString", "MultiLineString"]
AREA_TYPES = ["Polygon", "MultiPolygon"]


# Errors raised in place of OSMnx/network errors.
# server.py catches them and returns the message as an HTTP error:
#   NoDataError   - (404) none of the chosen layers has anything in the box
#                   (raised by server.py once every layer comes back empty)
#   DownloadError - (503) Overpass is busy, unreachable or sent a failed reply
class NoDataError(Exception):
    pass


class DownloadError(Exception):
    pass


# Busy-server handling. On these HTTP codes OSMnx would wait 55 s and retry
# forever, so the page would never get an answer. Instead check_reply()
# raises BadReply, and download() retries once after RETRY_WAIT_S seconds.
BUSY_CODES = {429, 502, 504}
RETRY_WAIT_S = 15


# Raised by check_reply(), handled in download(). It is a kind of
# RequestException, so if the retry fails too, download() turns it into a
# DownloadError like any other network failure.
class BadReply(requests.RequestException):
    pass


# Checks every reply before OSMnx sees it. Registered as a `requests`
# response hook in configure_osmnx(); requests passes extra arguments that
# we don't need.
# Overpass can also fail with HTTP 200: it sends a web page instead of data,
# or adds a "remark" (e.g. "Query timed out") to empty or incomplete data.
# OSMnx would treat both as a normal answer, so the layer would look empty.
# Only POST replies are checked for this, because those are the map data.
def check_reply(response: requests.Response, *args, **kwargs) -> None:
    if response.status_code in BUSY_CODES:
        raise BadReply(f"Overpass is busy (HTTP {response.status_code}).")
    if response.request.method != "POST" or not response.ok:
        return
    try:
        reply = response.json()
    except ValueError as e:
        raise BadReply("Overpass sent something other than map data.") from e
    if not isinstance(reply, dict) or "elements" not in reply or "remark" in reply:
        raise BadReply("Overpass sent no data or incomplete data.")


# One-time OSMnx setup, called once when server.py starts.
# Turns on the disk cache (./cache) so repeat boxes don't hit Overpass
# again, sets the user agent, and caps how long one request may take
# (the timeout is part of OSMnx's cache key: changing it makes the saved
# downloads unusable). overpass_rate_limit is off because its status check
# adds a 60 s wait when the server is unreachable; server.py already
# downloads layers one at a time, and check_reply() handles refusals.
def configure_osmnx() -> None:
    ox.settings.use_cache = True
    ox.settings.http_user_agent = USER_AGENT
    ox.settings.requests_timeout = 60
    ox.settings.overpass_rate_limit = False
    ox.settings.requests_kwargs = {"hooks": {"response": check_reply}}


# Turns a raw OSM tag value into one simple class name, used for the
# "kind" column. Examples: "primary_link" → "primary";
# ["residential", "service"] → "residential"; "primary;secondary" →
# "primary". Missing values (NaN/None) become "".
def normalize_class(value) -> str:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).split(";")[0].strip().removesuffix("_link")


# An empty layer in the standard shape (lat/lon, "kind" column).
# Returned when a layer has nothing in the box, which is normal
# (e.g. no railways); server.py reports those layers as empty.
def empty_layer() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame({"kind": pd.Series(dtype=str)}, geometry=[], crs="EPSG:4326")


# Returns one tag column as normalized strings, or all "" if the download
# has no such column (OSMnx only includes tags that occur in the data).
# Shared helper for the cleaners.
def tag(gdf: gpd.GeoDataFrame, name: str) -> pd.Series:
    if name not in gdf.columns:
        return pd.Series("", index=gdf.index)
    return gdf[name].map(normalize_class)


# Cuts a layer at the box edge and drops anything left empty.
# keep_geom_type stops clipping from turning areas into stray lines or
# points; each cleaner calls it on lines and areas separately.
def clip(gdf: gpd.GeoDataFrame, bbox: BBox) -> gpd.GeoDataFrame:
    if gdf.empty:
        return gdf
    out = gdf.clip(bbox.as_polygon(), keep_geom_type=True)
    return out[~out.is_empty]


# Downloads every OSM feature matching `tags` inside the box.
# Used by fetch_layer() for every layer. An area with no matching data
# returns an empty layer; network/server failures raise DownloadError.
# A busy server or a failed reply gets one more try after a short wait.
def download(bbox: BBox, tags: dict) -> gpd.GeoDataFrame:
    # Convert OSMnx/network failures into our own error, so server.py
    # doesn't need to know about OSMnx internals.
    try:
        try:
            return ox.features_from_bbox(bbox.as_osmnx(), tags=tags)
        except BadReply:
            time.sleep(RETRY_WAIT_S)
            return ox.features_from_bbox(bbox.as_osmnx(), tags=tags)
    except InsufficientResponseError:
        # Really no matching data: check_reply() has already refused failed replies.
        return empty_layer()
    except (requests.RequestException, ResponseStatusCodeError) as e:
        raise DownloadError(
            "The OpenStreetMap server is busy or unreachable. Try again in a minute."
        ) from e


# ---------------------------------------------------------------------------
# Cleaners: one per layer. Each takes the raw download and returns lines or
# areas with a "kind" column, clipped to the box. They are pure functions
# (no network), so tests/test_data.py checks them with hand-made data.
# ---------------------------------------------------------------------------

# Roads: lines only, kind = road class; minor paths dropped unless asked for.
def clean_roads(gdf: gpd.GeoDataFrame, bbox: BBox, include_minor: bool = False) -> gpd.GeoDataFrame:
    if gdf.empty:
        return empty_layer()
    lines = gdf[gdf.geom_type.isin(LINE_TYPES)]
    out = gpd.GeoDataFrame({"kind": tag(lines, "highway")}, geometry=lines.geometry, crs=gdf.crs)
    if not include_minor:
        out = out[~out["kind"].isin(MINOR_CLASSES)]
    return clip(out, bbox)


# Water: river/stream/canal/drain lines, lake and pond areas, plus the sea,
# which is built from coastline lines by sea.py. kind is one of
# river, stream, canal, drain, lake, sea.
def clean_water(gdf: gpd.GeoDataFrame, bbox: BBox) -> gpd.GeoDataFrame:
    if gdf.empty:
        return empty_layer()
    waterway, natural = tag(gdf, "waterway"), tag(gdf, "natural")
    is_line = gdf.geom_type.isin(LINE_TYPES)

    # Flowing water: lines with a waterway tag ("ditch" drawn like "drain").
    rivers = gdf[is_line & (waterway != "")]
    rivers = gpd.GeoDataFrame(
        {"kind": waterway[rivers.index].replace({"ditch": "drain"})},
        geometry=rivers.geometry, crs=gdf.crs,
    )

    # Still water: natural=water areas (lakes, ponds, reservoirs, wide rivers).
    lakes = gdf[gdf.geom_type.isin(AREA_TYPES) & (natural == "water")]
    lakes = gpd.GeoDataFrame({"kind": "lake"}, index=lakes.index, geometry=lakes.geometry, crs=gdf.crs)

    # Sea: from coastline lines (already inside the box, so not clipped).
    sea = gpd.GeoDataFrame(
        geometry=sea_polygons(gdf[is_line & (natural == "coastline")], bbox), crs=gdf.crs
    )
    sea["kind"] = "sea"

    parts = [part for part in (clip(lakes, bbox), clip(rivers, bbox), sea) if not part.empty]
    if not parts:
        return empty_layer()
    return gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=gdf.crs)


# Railways: lines only, kind = railway type (rail, subway, tram, ...).
# Two True/False columns let render.py draw some tracks differently:
# "tunnel" for underground track, and "side" for yard and spur tracks (OSM's
# "service" tag), which would otherwise turn a rail yard into a dark block.
def clean_railways(gdf: gpd.GeoDataFrame, bbox: BBox) -> gpd.GeoDataFrame:
    if gdf.empty:
        return empty_layer()
    lines = gdf[gdf.geom_type.isin(LINE_TYPES)]
    out = gpd.GeoDataFrame(
        {"kind": tag(lines, "railway"),
         "tunnel": tag(lines, "tunnel").isin(["yes", "building_passage"]),
         "side": tag(lines, "service").isin(["yard", "spur"])},
        geometry=lines.geometry, crs=gdf.crs,
    )
    return clip(out, bbox)


# Area layers (Parks & Green, Land use): polygons only. kind = whichever of
# the layer's tag values the feature has, e.g. "park", "forest" or
# "residential". `tags` is the layer's tag dict from layers.py.
def clean_areas(gdf: gpd.GeoDataFrame, bbox: BBox, tags: dict) -> gpd.GeoDataFrame:
    if gdf.empty:
        return empty_layer()
    areas = gdf[gdf.geom_type.isin(AREA_TYPES)]
    kind = pd.Series("", index=areas.index)
    for key, values in tags.items():
        value = tag(areas, key)
        kind = kind.where(kind != "", value.where(value.isin(values), ""))
    out = gpd.GeoDataFrame({"kind": kind}, geometry=areas.geometry, crs=gdf.crs)
    return clip(out[out["kind"] != ""], bbox)


# Downloads one layer for the box and cleans it: the main entry point.
# Called by server.py (fetch_layer_cached); the result goes to
# render.render_map(). `include_minor` only matters for roads.
# May return an empty layer; raises DownloadError if Overpass fails, with
# the layer's name in front so the page can say which download failed.
def fetch_layer(key: str, bbox: BBox, include_minor: bool = False) -> gpd.GeoDataFrame:
    layer = LAYERS[key]
    try:
        raw = download(bbox, layer.tags)
    except DownloadError as e:
        raise DownloadError(f"{layer.label}: {e}") from e
    if key == "roads":
        return clean_roads(raw, bbox, include_minor)
    if key == "water":
        return clean_water(raw, bbox)
    if key == "railways":
        return clean_railways(raw, bbox)
    return clean_areas(raw, bbox, layer.tags)
