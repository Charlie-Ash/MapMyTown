# Map My Town: a simple map data tool

Choose a rectangle by latitude/longitude, pick map layers (roads, water, railways, parks & green, land use), and download them as a PNG. Each map is drawn in a transverse Mercator projection centred on the chosen area, so north is straight up and shapes and distances are almost exact.

Map data: © OpenStreetMap contributors, downloaded through the Overpass API.

**Status:** Stages 1 and 2 of 6 are finished (coordinates → several map layers → PNG). Later stages will add a drag-to-select map, SVG export and buildings, topography and borders, and hosting. The tool has a FastAPI backend and a plain HTML/CSS/JavaScript frontend.

## Setup (Windows, Python 3.13)

```powershell
git clone https://github.com/Charlie-Ash/MapMyTown.git
cd MapMyTown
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

Dark mode: the button at the top right switches the page between light and dark. The map itself stays light, because the preview shows exactly the file you download.

Projection: every map uses a **transverse Mercator projection centred on the selected box** (WGS84 datum, in metres). It is the same type of projection as UTM, but UTM has fixed zones, and away from the middle of a zone its maps are slightly tilted. Giving each map its own centre keeps north at the top and the box straight, with almost no distortion at these sizes. The coordinates you enter are normal WGS84 latitude and longitude (EPSG:4326), as in Google Maps.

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
| `static/theme.js` | Light and dark mode: follows the computer, or the choice made with the button |
| `server.py` | FastAPI: serves `static/` and the `/api/*` endpoints, caches layers and images |
| `mapdata/bbox.py` | `BBox`: validation, area, coordinate order, map projection, corner parsing |
| `mapdata/layers.py` | Layer registry: OSM tags, size limit, draw order, and the colour shown next to each checkbox |
| `mapdata/data.py` | Downloads each layer with OSMnx and cleans it (`kind` column) |
| `mapdata/sea.py` | Builds sea polygons from coastline lines |
| `mapdata/render.py` | Draws the chosen layers framed to the box (+ optional legend) and sets the map and legend colours; returns PNG/SVG bytes |

### API

| Endpoint | Used for | Returns |
|---|---|---|
| `GET /api/layers` | Building the layer checkboxes | `[{key, label, swatch, max_area_km2, default}]` |
| `POST /api/validate` | Live area, error line and greyed-out layers while typing | `{"area_km2": 2.13, "errors": [], "blocked": {}}` |
| `POST /api/parse-corners` | "Use these corners" | `{north, south, east, west}`, or 400 |
| `POST /api/render` | "Create map" (`layers`, `include_minor`, `legend`) | PNG bytes (header `X-Empty-Layers` lists layers with no data); 400 bad box/layers, 404 nothing found, 503 Overpass busy or unreachable |

Errors come back as `{"errors": ["..."]}`. The exception is 422, which FastAPI sends in its own format when a value is missing or not a number, or a layer is unknown.

Flow: `app.js` → `POST /api/render` → `BBox.validate()` + `layers.blocked_layers()` → `data.fetch_layer()` per layer → `render.render_map()` → PNG → preview and download in the browser.

Caching: `server.py` remembers downloaded layers (128) and rendered images (50) in memory, so ticking one more layer only downloads that layer. OSMnx keeps downloaded responses in `./cache`, so repeat requests don't query Overpass again.

Slow server: if Overpass is busy or its reply is incomplete, `data.py` waits 15 seconds and tries once more before giving up. A layer that fails is an error that names the layer, never an empty layer. The page shows a "still downloading" message after 15 seconds and stops waiting after 3 minutes. Layers that were already downloaded stay cached, so trying again is faster.
