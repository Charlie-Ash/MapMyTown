# Map My Town: the simple map data tool (currently in works)

Choose a rectangle by latitude/longitude, pick map layers (roads, water, railways, parks & green, land use), and download them as a PNG.
Map data: © OpenStreetMap contributors, downloaded through the Overpass API.

This is **Stage 2** of 6 (coordinates → several map layers → PNG). It is a FastAPI backend with a plain HTML/CSS/JavaScript frontend. Later stages add a drag-to-select map, SVG export and buildings, borders and topography.

## Setup (Windows, Python 3.13)

```powershell
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run

```powershell
uvicorn server:app --reload
```

Open <http://127.0.0.1:8000>. The page starts with a demo box around Taichung Station and only **Roads** ticked. Tick more layers (and optionally **Add a legend**), click **Create map**, check the preview, then click **Download PNG**. You can also open "…or paste two corners" and paste two `lat, lon` lines, for example copied from Google Maps. Use decimal degrees, with a minus sign or a letter for south and west (`40.76, -73.99` or `40.76 N, 73.99 W`).

The API documentation, where you can try each endpoint, is at <http://127.0.0.1:8000/docs>.

Limits: any box must be 0.01–100 km². Roads, Parks & Green and Land use allow up to 25 km²; Water and Railways up to 100 km². Layers the box is too big for are greyed out. Boxes that cross the 180° line or go beyond 85° north or south aren't supported.

Map look: lines get thinner on maps larger than 2 km, so big areas stay readable. In the legend, Parks & Green and Land use are headings with one entry per colour on the map.

Sea: OSM stores only coastlines, so the sea is built from them (land is on the left of a coastline, sea on the right). A box with no coastline in it shows no sea, even if it is entirely at sea.

## Tests

```powershell
pytest              # offline tests (bbox, layers, sea, data cleaners, render, server API)
pytest -m network   # also downloads real data from Overpass (slow)
```

## How the code fits together

| File | Job |
|---|---|
| `static/index.html` | Page structure: inputs, buttons, message area, preview |
| `static/style.css` | Page look and layout |
| `static/app.js` | Page behaviour: calls the API, shows the results |
| `server.py` | FastAPI: serves `static/` and the `/api/*` endpoints, caches layers and images |
| `mapdata/bbox.py` | `BBox`: validation, area, coordinate order, corner parsing |
| `mapdata/layers.py` | Layer registry: OSM tags, size limit, draw order, colour per layer |
| `mapdata/data.py` | Downloads each layer with OSMnx and cleans it (`kind` column) |
| `mapdata/sea.py` | Builds sea polygons from coastline lines |
| `mapdata/render.py` | Draws the chosen layers framed to the box (+ optional legend), returns PNG/SVG bytes |

### API

| Endpoint | Used for | Returns |
|---|---|---|
| `GET /api/layers` | Building the layer checkboxes | `[{key, label, swatch, max_area_km2, default}]` |
| `POST /api/validate` | Live area, error line and greyed-out layers while typing | `{"area_km2": 2.13, "errors": [], "blocked": {}}` |
| `POST /api/parse-corners` | "Use these corners" | `{north, south, east, west}`, or 400 |
| `POST /api/render` | "Create map" (`layers`, `include_minor`, `legend`) | PNG bytes (header `X-Empty-Layers` lists layers with no data); 400 bad box/layers, 404 nothing found, 503 Overpass busy or unreachable |

Errors always come back as `{"errors": ["..."]}`.

Flow: `app.js` → `POST /api/render` → `BBox.validate()` + `layers.blocked_layers()` → `data.fetch_layer()` per layer → `render.render_map()` → PNG → preview and download in the browser.

Caching: `server.py` remembers downloaded layers (128) and rendered images (50) in memory, so ticking one more layer only downloads that layer. OSMnx keeps downloaded responses in `./cache`, so repeat requests don't query Overpass again.

Slow server: if Overpass is busy or its reply is incomplete, `data.py` waits 15 seconds and tries once more before giving up. A layer that fails is an error that names the layer, never an empty layer. The page says so after 15 seconds and stops waiting after 3 minutes. Layers that were already downloaded stay cached, so trying again is faster.
