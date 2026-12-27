"""The layer registry: every map layer the tool can draw, in one place.

server.py reads it to list layers for the page (/api/layers) and to check
size limits; data.py reads the OSM tags to download each layer;
render.py reads the draw order (z) and the labels for the legend. The map
and legend colours are set in render.py; swatch only colours the page.
Adding a layer later (e.g. buildings in Stage 4) means adding one entry
here, one cleaner in data.py and one drawing function in render.py.
"""

from dataclasses import dataclass

from .bbox import BBox


# Describes one layer. frozen=True makes entries read-only.
#   key          - id used in the API, in JS and in the dicts below
#   label        - name shown on the page and in the image legend
#   tags         - OSM tags passed to ox.features_from_bbox (any match counts)
#   max_area_km2 - boxes bigger than this disable the layer (dense data = lower)
#   z            - draw order: lower numbers are drawn underneath
#   swatch       - colour shown next to the checkbox on the page
@dataclass(frozen=True)
class Layer:
    key: str
    label: str
    tags: dict
    max_area_km2: float
    z: int
    swatch: str


# All layers, in the order they are listed on the page.
# Draw order (z, bottom → top): land use → parks & green → water → roads →
# railways (rail on top of roads so level crossings stay visible).
LAYERS: dict[str, Layer] = {
    "roads": Layer(
        key="roads", label="Roads",
        tags={"highway": True},
        max_area_km2=25, z=40, swatch="#333333",
    ),
    "water": Layer(
        key="water", label="Water",
        tags={
            "waterway": ["river", "stream", "canal", "drain", "ditch"],
            "natural": ["water", "coastline"],
        },
        max_area_km2=100, z=20, swatch="#7fb3d5",
    ),
    "railways": Layer(
        key="railways", label="Railways",
        tags={"railway": ["rail", "light_rail", "subway", "tram", "narrow_gauge", "monorail"]},
        max_area_km2=100, z=50, swatch="#555555",
    ),
    "green": Layer(
        key="green", label="Parks & Green",
        tags={
            "leisure": ["park", "garden", "nature_reserve", "pitch"],
            "landuse": ["grass", "forest", "meadow", "recreation_ground",
                        "village_green", "farmland", "orchard"],
            "natural": ["wood", "scrub", "grassland"],
        },
        max_area_km2=25, z=10, swatch="#b9d9a5",
    ),
    "landuse": Layer(
        key="landuse", label="Land use",
        tags={"landuse": ["residential", "commercial", "retail", "industrial", "education",
                          "religious", "cemetery", "military", "construction", "railway"]},
        max_area_km2=25, z=0, swatch="#e4d9c8",
    ),
}

# Layers ticked when the page first opens (sent to app.js by /api/layers).
DEFAULT_LAYERS = ["roads"]


# Returns the chosen layers that the box is too big for, each with a
# message for the page, e.g. {"roads": "Box must be ≤ 25 km² (now 48.2 km²)."}.
# Used by server.py: /api/validate (to grey out checkboxes) and /api/render
# (to refuse them). An empty dict means every chosen layer is allowed.
def blocked_layers(bbox: BBox, keys) -> dict[str, str]:
    area = bbox.area_km2()
    return {
        key: f"Box must be ≤ {LAYERS[key].max_area_km2:g} km² (now {area:.1f} km²)."
        for key in keys
        if area > LAYERS[key].max_area_km2
    }
