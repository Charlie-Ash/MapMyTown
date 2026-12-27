# Map data tool: core package (no web code inside).
#   bbox.py   - the selection box: validation, area, coordinate order
#   layers.py - the layer registry: OSM tags, size limit, draw order per layer
#   data.py   - downloads each layer from OpenStreetMap (via OSMnx / Overpass)
#               and cleans it for drawing
#   sea.py    - builds sea areas from coastline lines (used by data.py)
#   render.py - draws the chosen layers for a box and returns PNG/SVG bytes
# server.py (the FastAPI server) imports these modules; tests/ checks them.
