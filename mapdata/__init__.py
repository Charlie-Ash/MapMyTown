# Map data tool: core package (no web code inside).
#   bbox.py   - the selection box: validation, area, coordinate order
#   data.py   - downloads roads from OpenStreetMap (via OSMnx / Overpass)
#   render.py - draws roads for a box and returns PNG/SVG bytes
# server.py (the FastAPI server) imports these modules; tests/ checks them.
