"""The selection box (BBox): the one place that knows about coordinate order.

Every other module asks a BBox for coordinates in the shape it needs
(OSMnx tuple, Shapely polygon) instead of building tuples by hand, so the
(west, south, east, north) order is written exactly once.
"""

from dataclasses import dataclass
import re

from pyproj import CRS, Geod
from shapely.geometry import Polygon, box


# Overall size limits for any selection, in square kilometres.
# validate() checks them before any download happens; server.py sends the
# messages to the page. Each layer also has its own (often lower) limit in
# layers.py (e.g. roads 25 km²); MAX is the cap for the sparsest layers.
MAX_AREA_KM2 = 100.0
MIN_AREA_KM2 = 0.01  # about 100 m x 100 m; catches near-zero boxes

# Boxes must stay between 85° south and north. At a pole a box has no width
# along one edge, so no image can be made. Web maps stop at about 85° too.
MAX_LATITUDE = 85

# Shared helpers used below: a WGS84 ellipsoid for true-area maths,
# and a regex that finds coordinates in pasted text (used by parse_corners):
# a number, then an optional ° sign and an optional N/S/E/W letter.
_GEOD = Geod(ellps="WGS84")
_COORD = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*°?\s*([NSEW])?", re.IGNORECASE)


# A rectangle in latitude/longitude (WGS84, the system users type in).
# Created by server.py (BoxIn.to_bbox) from the page's four inputs, or by
# parse_corners; then passed to data.fetch_layer() and render.render_map().
# frozen=True makes it read-only and hashable.
@dataclass(frozen=True)
class BBox:
    north: float
    south: float
    east: float
    west: float

    # Returns the box in the order OSMnx wants: (left, bottom, right, top).
    # Used by data.download() for ox.features_from_bbox(), and by server.py
    # to pass plain floats into its cached render_cached().
    def as_osmnx(self) -> tuple[float, float, float, float]:
        return (self.west, self.south, self.east, self.north)

    # Returns the box as a Shapely polygon in lat/lon.
    # data.py clips every layer with it; area_km2() measures it.
    def as_polygon(self) -> Polygon:
        return box(self.west, self.south, self.east, self.north)

    # Returns a map projection in metres centred on this box, so the box is
    # upright (not rotated) in the image. A standard UTM zone is only upright
    # along its middle line, which left empty strips along the map edges.
    # Used by render.py for the image frame and for every layer.
    def map_crs(self) -> CRS:
        lat, lon = (self.north + self.south) / 2, (self.east + self.west) / 2
        return CRS.from_proj4(f"+proj=tmerc +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs")

    # True ground area in km², measured on the WGS84 ellipsoid (degrees
    # are not equal-sized, so we don't multiply degree spans).
    # Used by validate(), and sent to the page by server.py's /api/validate.
    def area_km2(self) -> float:
        area_m2, _ = _GEOD.geometry_area_perimeter(self.as_polygon())
        return abs(area_m2) / 1e6

    # Copy with coordinates rounded (5 decimals ≈ 1 m).
    # server.py rounds before caching, so tiny float differences from the
    # page's inputs don't cause a new download.
    def rounded(self, ndigits: int = 5) -> "BBox":
        return BBox(*(round(v, ndigits) for v in (self.north, self.south, self.east, self.west)))

    # Checks that the box makes sense and returns a list of readable error
    # messages (an empty list means valid). Called by server.py
    # (/api/validate and before downloading in /api/render); range and order checks run first, then area checks.
    def validate(self) -> list[str]:
        errors: list[str] = []
        for name, v in (("North", self.north), ("South", self.south)):
            if not -MAX_LATITUDE <= v <= MAX_LATITUDE:
                errors.append(f"{name} latitude must be between -{MAX_LATITUDE} and {MAX_LATITUDE}.")
        for name, v in (("East", self.east), ("West", self.west)):
            if not -180 <= v <= 180:
                errors.append(f"{name} longitude must be between -180 and 180.")
        if self.north <= self.south:
            errors.append("North must be greater than South.")
        if self.east <= self.west:
            errors.append(
                "East must be greater than West "
                "(boxes crossing the 180° line aren't supported)."
            )

        # Area is only meaningful once the box itself is valid.
        if not errors:
            area = self.area_km2()
            if area > MAX_AREA_KM2:
                errors.append(
                    f"Area is {area:.1f} km²; the limit is {MAX_AREA_KM2:.0f} km². "
                    "Choose a smaller box."
                )
            elif area < MIN_AREA_KM2:
                errors.append("The box is too small; make it at least about 100 m across.")
        return errors


# Turns two pasted "lat, lon" corners (any order, e.g. copied from Google
# Maps) into a BBox. Used by server.py's /api/parse-corners (the page's
# "paste two corners" box). Letters after the numbers are optional; S and W
# make a value negative. Text we can't read for certain (letters before the
# numbers, longitude first, degrees-minutes-seconds) is refused, because a
# wrong guess would silently show a different part of the world.
# Raises ValueError with a readable message, which server.py sends back as
# a 400 error.
def parse_corners(text: str) -> BBox:
    found = _COORD.findall(text)
    letters = "".join(letter.upper() or "-" for _, letter in found)
    leftover = _COORD.sub("", text)

    # Exactly four numbers, with either no letters at all or N/S then E/W
    # for both corners, and no other words or letters in the text.
    if not re.fullmatch("-{4}|([NS][EW]){2}", letters) or re.search("[A-Za-z]", leftover):
        raise ValueError(
            "Enter two corners in decimal degrees, latitude first, "
            "e.g. 24.1440, 120.6800 or 40.76 N, 73.99 W."
        )
    lat1, lon1, lat2, lon2 = (
        -abs(float(number)) if letter.upper() in ("S", "W") else float(number)
        for number, letter in found
    )
    return BBox(
        north=max(lat1, lat2),
        south=min(lat1, lat2),
        east=max(lon1, lon2),
        west=min(lon1, lon2),
    )
