"""Map data tool: the FastAPI web server (Stage 2, map layers → PNG).

Run with:  uvicorn server:app --reload    then open http://127.0.0.1:8000
API docs and a test page are at http://127.0.0.1:8000/docs

Two jobs:
  1. Serve the frontend files in static/ (index.html, style.css, app.js).
  2. Answer the frontend's /api/* requests by calling the mapdata package:
     bbox.py (checks the box) + layers.py (which layers, size limits)
     → data.py (downloads each layer) → render.py (draws the PNG).
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from mapdata.bbox import BBox, parse_corners
from mapdata.data import DownloadError, NoDataError, configure_osmnx, fetch_layer
from mapdata.layers import DEFAULT_LAYERS, LAYERS, blocked_layers
from mapdata.render import render_map


# Setup: where the frontend files live (works no matter which folder the
# server is started from), one-time OSMnx settings (cache and user agent,
# from data.py), and the FastAPI app that the routes below attach to.
STATIC_DIR = Path(__file__).parent / "static"
configure_osmnx()
app = FastAPI(title="Map data tool", description="OpenStreetMap layers as PNG images.")

# The allowed layer keys as a type, so FastAPI rejects unknown layers
# (e.g. "buildings") with a 422 before our code runs. Must list the same
# keys as layers.LAYERS (tests/test_server.py checks this).
LayerKey = Literal["roads", "water", "railways", "green", "landuse"]


# ---------------------------------------------------------------------------
# Request shapes. FastAPI/Pydantic checks incoming JSON against these before
# our code runs (missing or wrong-type fields → automatic 422 response).
# The same field names are sent by static/app.js.
# ---------------------------------------------------------------------------

# A box as the browser sends it. to_bbox() turns it into mapdata's BBox,
# rounded to 5 decimals so tiny float differences still hit the cache.
class BoxIn(BaseModel):
    north: float
    south: float
    east: float
    west: float

    def to_bbox(self) -> BBox:
        return BBox(self.north, self.south, self.east, self.west).rounded()


# A render request: the box, the ticked layers, the footpath option (roads
# only) and the "Add legend" checkbox from the page.
class RenderIn(BoxIn):
    layers: list[LayerKey] = list(DEFAULT_LAYERS)
    include_minor: bool = False
    legend: bool = False


# The text from the "paste two corners" box on the page.
class CornersIn(BaseModel):
    text: str


# Builds every error response in one shape: {"errors": ["...", ...]}.
# static/app.js reads this "errors" list to show messages, so all
# endpoints must use this helper for errors.
def error(status: int, *messages: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"errors": list(messages)})


# ---------------------------------------------------------------------------
# Caches. Two levels, both kept in memory while the server runs:
#  - fetch_layer_cached: one downloaded layer per box, so ticking one more
#    layer only downloads that layer (and OSMnx's disk cache sits below it).
#  - render_cached: the finished image for an exact request.
# Both take plain values (floats, strings, tuples) so they can be cache keys.
# If a function raises, nothing is cached, so failures can be retried.
# ---------------------------------------------------------------------------

@lru_cache(maxsize=128)
def fetch_layer_cached(key: str, west: float, south: float, east: float, north: float,
                       include_minor: bool):
    box = BBox(north=north, south=south, east=east, west=west)
    return fetch_layer(key, box, include_minor)


# Downloads the chosen layers one after another (Overpass asks clients not
# to send parallel requests), then draws them. Returns the PNG bytes and
# the keys of layers that had no data. Raises NoDataError if all were empty.
@lru_cache(maxsize=50)
def render_cached(west: float, south: float, east: float, north: float,
                  layers: tuple[str, ...], include_minor: bool, legend: bool):
    box = BBox(north=north, south=south, east=east, west=west)
    data = {
        # include_minor only affects roads; other layers always use False
        # so they share one cache entry.
        key: fetch_layer_cached(key, west, south, east, north,
                                include_minor if key == "roads" else False)
        for key in layers
    }
    empty = tuple(key for key, gdf in data.items() if gdf.empty)
    if len(empty) == len(data):
        raise NoDataError("Nothing found in this area for the chosen layers.")
    return render_map(data, box, legend=legend), empty


# ---------------------------------------------------------------------------
# API endpoints, called by static/app.js. They are plain `def` (not async),
# so FastAPI runs them in a worker thread and a slow download doesn't stop
# the server from answering other requests.
# ---------------------------------------------------------------------------

# Page setup: the layer list for building the checkboxes (label, swatch
# colour, size limit, ticked by default or not), in display order.
@app.get("/api/layers")
def layers() -> list[dict]:
    return [
        {"key": layer.key, "label": layer.label, "swatch": layer.swatch,
         "max_area_km2": layer.max_area_km2, "default": layer.key in DEFAULT_LAYERS}
        for layer in LAYERS.values()
    ]


# Live check while the user types: the box's area, any validation errors
# (BBox.validate), and which layers the box is too big for (layers.py), so
# the page can grey those checkboxes out. Always 200.
@app.post("/api/validate")
def validate(req: BoxIn) -> dict:
    box = req.to_bbox()
    errors = box.validate()
    blocked = {} if errors else blocked_layers(box, LAYERS)
    return {"area_km2": round(box.area_km2(), 3), "errors": errors, "blocked": blocked}


# "Use these corners" button: turns pasted text into the four edge values
# (bbox.parse_corners), which app.js then puts into the inputs.
@app.post("/api/parse-corners")
def corners(req: CornersIn):
    try:
        box = parse_corners(req.text)
    except ValueError as e:
        return error(400, str(e))
    return {"north": box.north, "south": box.south, "east": box.east, "west": box.west}


# "Create map" button: checks the box and the layer choice, then returns
# the PNG. The filename travels in the Content-Disposition header, and
# layers that had no data in X-Empty-Layers (app.js shows a note for them).
# Errors: 400 bad box or layer choice, 404 nothing found, 503 server busy.
@app.post("/api/render")
def render(req: RenderIn):
    box = req.to_bbox()
    if errors := box.validate():
        return error(400, *errors)
    chosen = tuple(sorted(set(req.layers), key=list(LAYERS).index))
    if not chosen:
        return error(400, "Choose at least one layer.")
    if blocked := blocked_layers(box, chosen):
        return error(400, *(f"{LAYERS[k].label}: {msg}" for k, msg in blocked.items()))

    # Download + draw; turn data.py's error types into HTTP errors the page
    # can show as messages.
    try:
        png, empty = render_cached(*box.as_osmnx(), chosen, req.include_minor, req.legend)
    except NoDataError as e:
        return error(404, str(e))
    except DownloadError as e:
        return error(503, str(e))

    name = f"map_{box.south:.4f}_{box.west:.4f}.png"
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if empty:
        headers["X-Empty-Layers"] = ",".join(empty)
    return Response(content=png, media_type="image/png", headers=headers)


# Frontend files. Mounted LAST: "/" matches every path, so the /api routes
# above must be registered first. html=True serves index.html at "/".
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
