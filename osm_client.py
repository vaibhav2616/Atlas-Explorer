"""OpenStreetMap Nominatim & Overpass HTTP client with caching and rate limiting."""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "osm-atlas-explorer/1.0 (Beginner Foundation educational app)"

# Strict read-only allowlist preventing Overpass QL injection
POI_CATEGORY_FILTERS: dict[str, list[str]] = {
    "cafe": ['nwr["amenity"="cafe"]'],
    "park": ['nwr["leisure"="park"]'],
    "museum": ['nwr["tourism"="museum"]'],
    "transit": ['nwr["railway"~"^(station|subway_entrance)$"]', 'nwr["highway"="bus_stop"]'],
}
POI_CATEGORY_FILTERS["all"] = [
    clause for key in ("cafe", "park", "museum", "transit") for clause in POI_CATEGORY_FILTERS[key]
]


class OsmTimeoutError(Exception):
    """Raised when Nominatim or Overpass times out."""


class OsmRateLimitError(Exception):
    """Raised when local or upstream rate limit prevents a request."""


class OsmNotFoundError(Exception):
    """Raised when reverse geocoding finds no matching location."""


class OsmBadGatewayError(Exception):
    """Raised on upstream connectivity errors, redirects, or malformed responses."""


class TTLCache:
    """Thread-safe bounded in-memory TTL cache."""

    def __init__(
        self, max_entries: int = 128, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.max_entries = max_entries
        self.clock = clock
        self._lock = threading.Lock()
        self._entries: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> Any | None:
        now = self.clock()
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return None
            expires_at, val = item
            if now >= expires_at:
                del self._entries[key]
                return None
            return copy.deepcopy(val)

    def set(self, key: Any, value: Any, ttl_seconds: float) -> None:
        now = self.clock()
        with self._lock:
            expired = [k for k, (exp, _) in self._entries.items() if now >= exp]
            for k in expired:
                del self._entries[k]
            if key not in self._entries and len(self._entries) >= self.max_entries:
                oldest = next(iter(self._entries))
                del self._entries[oldest]
            self._entries[key] = (now + ttl_seconds, copy.deepcopy(value))


