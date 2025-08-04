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


class RateLimiter:
    """Thread-safe slot-based rate limiter enforcing Nominatim's 1 req/s policy."""

    def __init__(
        self,
        min_interval_s: float = 1.0,
        max_wait_s: float = 1.1,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.min_interval_s = min_interval_s
        self.max_wait_s = max_wait_s
        self.clock = clock
        self.sleeper = sleeper
        self._lock = threading.Lock()
        self._next_allowed = float("-inf")

    def acquire(self) -> None:
        with self._lock:
            now = self.clock()
            slot = max(now, self._next_allowed)
            wait = slot - now
            if wait > self.max_wait_s:
                raise OsmRateLimitError("Geocoding rate limit busy; please retry shortly.")
            self._next_allowed = slot + self.min_interval_s

        if wait > 0:
            self.sleeper(wait)


class OsmClient:
    """Thread-safe client for Nominatim geocoding and Overpass POIs."""

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        max_wait_s: float = 1.1,
    ) -> None:
        self._cache = TTLCache(max_entries=128, clock=clock)
        self._nominatim_limiter = RateLimiter(
            min_interval_s=1.0,
            max_wait_s=max_wait_s,
            clock=clock,
            sleeper=sleeper,
        )
        self._http = httpx.Client(
            timeout=httpx.Timeout(connect=3.0, read=12.0, write=5.0, pool=5.0),
            follow_redirects=False,
            transport=transport,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        read_timeout: float = 7.0,
    ) -> Any:
        try:
            resp = self._http.request(
                method,
                url,
                params=params,
                data=data,
                timeout=httpx.Timeout(connect=3.0, read=read_timeout, write=5.0, pool=5.0),
            )
        except httpx.TimeoutException as exc:
            raise OsmTimeoutError("OpenStreetMap upstream request timed out.") from exc
        except httpx.HTTPError as exc:
            raise OsmBadGatewayError("Could not reach OpenStreetMap upstream service.") from exc

        if resp.status_code == 429:
            raise OsmRateLimitError("OpenStreetMap rate limit exceeded.")
        if 300 <= resp.status_code < 400:
            raise OsmBadGatewayError("Unexpected redirect from OpenStreetMap upstream.")
        if resp.status_code != 200:
            raise OsmBadGatewayError(f"OpenStreetMap service returned status {resp.status_code}.")

        try:
            return resp.json()
        except ValueError as exc:
            raise OsmBadGatewayError("OpenStreetMap service returned non-JSON output.") from exc

    def search_places(self, query: str, limit: int = 5) -> dict[str, Any]:
        cleaned = query.strip()
        cache_key = ("nominatim_search", cleaned.lower(), limit)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return {"results": cached, "count": len(cached), "cached": True}

        self._nominatim_limiter.acquire()
        raw = self._request_json(
            "GET",
            NOMINATIM_SEARCH_URL,
            params={"q": cleaned, "format": "jsonv2", "limit": limit, "addressdetails": 1},
            read_timeout=7.0,
        )
        if not isinstance(raw, list):
            raise OsmBadGatewayError("Unexpected Nominatim search payload.")

        results = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                lat = round(float(item["lat"]), 5)
                lon = round(float(item["lon"]), 5)
            except (KeyError, TypeError, ValueError):
                continue
            results.append(
                {
                    "name": str(item.get("name") or item.get("display_name", "").split(",")[0]),
                    "display_name": str(item.get("display_name") or ""),
                    "type": str(item.get("type") or "place"),
                    "lat": lat,
                    "lon": lon,
                }
            )
        self._cache.set(cache_key, results, ttl_seconds=3600.0)
        return {"results": results, "count": len(results), "cached": False}

    def reverse_geocode(self, lat: float, lon: float) -> dict[str, Any]:
        rounded_lat = round(float(lat), 4)
        rounded_lon = round(float(lon), 4)
        cache_key = ("nominatim_reverse", rounded_lat, rounded_lon)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return {**cached, "cached": True}

        self._nominatim_limiter.acquire()
        raw = self._request_json(
            "GET",
            NOMINATIM_REVERSE_URL,
            params={"lat": rounded_lat, "lon": rounded_lon, "format": "jsonv2"},
            read_timeout=7.0,
        )
        if not isinstance(raw, dict):
            raise OsmBadGatewayError("Unexpected Nominatim reverse payload.")
        if raw.get("error"):
            raise OsmNotFoundError("No OpenStreetMap address found at those coordinates.")

        display_name = str(raw.get("display_name") or "")
        short_name = str(raw.get("name") or display_name.split(",")[0] or "Selected point")
        result = {
            "lat": rounded_lat,
            "lon": rounded_lon,
            "name": short_name,
            "display_name": display_name,
        }
        self._cache.set(cache_key, result, ttl_seconds=3600.0)
        return {**result, "cached": False}

    def find_pois(
        self, lat: float, lon: float, radius_m: int = 800, category: str = "all", limit: int = 25
    ) -> dict[str, Any]:
        rounded_lat = round(float(lat), 3)
        rounded_lon = round(float(lon), 3)
        cache_key = ("overpass", rounded_lat, rounded_lon, radius_m, category, limit)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return {"pois": cached, "count": len(cached), "cached": True}

        clauses = POI_CATEGORY_FILTERS[category]
        union_body = "".join(
            f"{clause}(around:{radius_m},{rounded_lat},{rounded_lon});" for clause in clauses
        )
        overpass_ql = f"[out:json][timeout:10];({union_body});out center {limit};"

        raw = self._request_json(
            "POST",
            OVERPASS_URL,
            data={"data": overpass_ql},
            read_timeout=12.0,
        )
        if not isinstance(raw, dict):
            raise OsmBadGatewayError("Unexpected Overpass payload.")

        remark = str(raw.get("remark") or "")
        if "timed out" in remark.lower() or "timeout" in remark.lower():
            raise OsmTimeoutError("Overpass query timed out.")

        elements = raw.get("elements")
        if not isinstance(elements, list):
            raise OsmBadGatewayError("Overpass response missing elements list.")

        pois = []
        for elem in elements:
            if not isinstance(elem, dict):
                continue
            tags = elem.get("tags") or {}
            if not isinstance(tags, dict):
                continue
            name = str(tags.get("name") or "").strip()
            if not name:
                continue

            center = elem.get("center") if isinstance(elem.get("center"), dict) else {}
            raw_lat = elem.get("lat") if elem.get("lat") is not None else center.get("lat")
            raw_lon = elem.get("lon") if elem.get("lon") is not None else center.get("lon")
            if raw_lat is None or raw_lon is None:
                continue

            kind = (
                tags.get("amenity")
                or tags.get("leisure")
                or tags.get("tourism")
                or tags.get("railway")
                or tags.get("highway")
                or "poi"
            )
            pois.append(
                {
                    "osm_id": f"{elem.get('type', 'node')}/{elem.get('id', 0)}",
                    "name": name,
                    "kind": str(kind),
                    "lat": round(float(raw_lat), 5),
                    "lon": round(float(raw_lon), 5),
                    "website": str(tags.get("website") or ""),
                }
            )
            if len(pois) >= limit:
                break

        self._cache.set(cache_key, pois, ttl_seconds=600.0)
        return {"pois": pois, "count": len(pois), "cached": False}
