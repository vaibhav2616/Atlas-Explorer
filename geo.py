"""Pure-Python geospatial helpers for AtlasPin OSM Explorer."""

from __future__ import annotations

import math
from typing import Any

EARTH_RADIUS_M = 6_371_000.0


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in meters between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return EARTH_RADIUS_M * c


def build_pins_geojson(pins: list[dict[str, Any]]) -> dict[str, Any]:
    """Serialize saved pins as an RFC 7946 GeoJSON FeatureCollection ([lon, lat])."""
    features = []
    for pin in pins:
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "id": pin["id"],
                    "name": pin["name"],
                    "category": pin["category"],
                    "address": pin.get("address", ""),
                    "note": pin.get("note", ""),
                    "source": pin.get("source", "map_click"),
                    "created_at": pin.get("created_at", ""),
                },
                "geometry": {
                    "type": "Point",
                    # RFC 7946 requires [longitude, latitude] ordering
                    "coordinates": [float(pin["lon"]), float(pin["lat"])],
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}
