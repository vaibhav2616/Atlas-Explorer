"""FastAPI + SQLite + OpenStreetMap backend for AtlasPin OSM Explorer."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from geo import build_pins_geojson, haversine_distance
from osm_client import (
    OsmBadGatewayError,
    OsmClient,
    OsmNotFoundError,
    OsmRateLimitError,
    OsmTimeoutError,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DEFAULT_DB_PATH = BASE_DIR / "data" / "atlas.db"

PinCategory = Literal["Food", "Nature", "Study", "Travel", "Transit"]
PinSource = Literal["seed", "search", "map_click"]
PoiCategory = Literal["all", "cafe", "park", "museum", "transit"]

SEED_PINS: list[tuple[str, str, float, float, str, str, str]] = [
    (
        "Cubbon Park",
        "Nature",
        12.9763,
        77.5929,
        "Kasturba Rd, Bengaluru, Karnataka",
        "Shaded morning walk & public park",
        "seed",
    ),
    (
        "MG Road Metro",
        "Transit",
        12.9756,
        77.6066,
        "Mahatma Gandhi Rd, Bengaluru, Karnataka",
        "Purple Line interchange stop",
        "seed",
    ),
    (
        "Lalbagh Botanical Garden",
        "Nature",
        12.9507,
        77.5848,
        "Mavalli, Bengaluru, Karnataka",
        "Historic glasshouse & lake",
        "seed",
    ),
]


class PinCreate(BaseModel):
    """Validated payload for creating a map pin."""

    name: str = Field(..., max_length=100)
    category: PinCategory = "Travel"
    lat: float = Field(..., ge=-90.0, le=90.0, allow_inf_nan=False)
    lon: float = Field(..., ge=-180.0, le=180.0, allow_inf_nan=False)
    address: str = Field(default="", max_length=250)
    note: str = Field(default="", max_length=300)
    source: PinSource = "map_click"

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Pin name cannot be empty.")
        return cleaned

    @field_validator("address", "note")
    @classmethod
    def clean_optional(cls, value: str) -> str:
        return value.strip()


class PinUpdate(BaseModel):
    """Validated payload for partially updating a saved map pin."""

    name: str | None = Field(default=None, max_length=100)
    category: PinCategory | None = None
    note: str | None = Field(default=None, max_length=300)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Pin name cannot be empty.")
        return cleaned

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class AtlasDB:
    """SQLite repository for saved OpenStreetMap pins."""

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pins (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        category TEXT NOT NULL CHECK (category IN ('Food', 'Nature', 'Study', 'Travel', 'Transit')),
                        lat REAL NOT NULL CHECK (lat >= -90 AND lat <= 90),
                        lon REAL NOT NULL CHECK (lon >= -180 AND lon <= 180),
                        address TEXT NOT NULL DEFAULT '',
                        note TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT 'map_click' CHECK (source IN ('seed', 'search', 'map_click')),
                        created_at TEXT NOT NULL
                    )
                    """
                )
                count = conn.execute("SELECT COUNT(*) FROM pins").fetchone()[0]
                if count == 0:
                    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    conn.executemany(
                        """
                        INSERT INTO pins (name, category, lat, lon, address, note, source, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (n, c, lat, lon, addr, note, src, now)
                            for (n, c, lat, lon, addr, note, src) in SEED_PINS
                        ],
                    )
                conn.commit()
            finally:
                conn.close()

    def list_pins(self, category: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                if category and category != "All":
                    rows = conn.execute(
                        "SELECT * FROM pins WHERE category = ? ORDER BY id DESC",
                        (category,),
                    ).fetchall()
                else:
                    rows = conn.execute("SELECT * FROM pins ORDER BY id DESC").fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def get_pin(self, pin_id: int) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM pins WHERE id = ?", (pin_id,)).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def create_pin(self, payload: PinCreate) -> dict[str, Any]:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lat = round(float(payload.lat), 5)
        lon = round(float(payload.lon), 5)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO pins (name, category, lat, lon, address, note, source, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        payload.name,
                        payload.category,
                        lat,
                        lon,
                        payload.address,
                        payload.note,
                        payload.source,
                        now,
                    ),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM pins WHERE id = ?", (cur.lastrowid,)).fetchone()
                return dict(row)
            finally:
                conn.close()

    def update_pin(self, pin_id: int, payload: PinUpdate) -> dict[str, Any] | None:
        changes = payload.model_dump(exclude_unset=True)
        allowed = ("name", "category", "note")
        updates = {col: changes[col] for col in allowed if col in changes and changes[col] is not None}
        with self._lock:
            conn = self._connect()
            try:
                if not updates:
                    row = conn.execute("SELECT * FROM pins WHERE id = ?", (pin_id,)).fetchone()
                    return dict(row) if row else None
                set_clause = ", ".join(f"{col} = ?" for col in updates)
                params = [*updates.values(), pin_id]
                cur = conn.execute(f"UPDATE pins SET {set_clause} WHERE id = ?", params)
                conn.commit()
                if cur.rowcount == 0:
                    return None
                row = conn.execute("SELECT * FROM pins WHERE id = ?", (pin_id,)).fetchone()
                return dict(row)
            finally:
                conn.close()

    def delete_pin(self, pin_id: int) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM pins WHERE id = ?", (pin_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()


def _map_osm_error(err: Exception) -> HTTPException:
    if isinstance(err, OsmTimeoutError):
        return HTTPException(status_code=504, detail=str(err))
    if isinstance(err, OsmRateLimitError):
        return HTTPException(status_code=429, detail=str(err))
    if isinstance(err, OsmNotFoundError):
        return HTTPException(status_code=404, detail=str(err))
    return HTTPException(status_code=502, detail=str(err))


def create_app(
    db: AtlasDB | None = None,
    osm_client: OsmClient | None = None,
) -> FastAPI:
    active_db = db or AtlasDB()
    owns_client = osm_client is None
    active_client = osm_client or OsmClient()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            if owns_client:
                active_client.close()

    app = FastAPI(
        title="AtlasPin OSM Explorer API",
        description="Beginner Foundation Level 7: OpenStreetMap Nominatim, Overpass POIs, Haversine & GeoJSON.",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        cleaned_errors = []
        for err in exc.errors():
            item = dict(err)
            val = item.get("input")
            if isinstance(val, float) and (val != val or val in (float("inf"), float("-inf"))):
                item["input"] = str(val)
            cleaned_errors.append(item)
        return JSONResponse(status_code=422, content={"detail": cleaned_errors})

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_home() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/geocode/search")
    def geocode_search(
        q: str = Query(..., min_length=1, max_length=120),
        limit: int = Query(default=5, ge=1, le=10),
    ) -> dict[str, Any]:
        cleaned = q.strip()
        if not cleaned:
            raise HTTPException(status_code=422, detail="Search query cannot be empty.")
        try:
            return active_client.search_places(cleaned, limit=limit)
        except (OsmTimeoutError, OsmRateLimitError, OsmBadGatewayError) as err:
            raise _map_osm_error(err) from err

    @app.get("/api/geocode/reverse")
    def geocode_reverse(
        lat: float = Query(..., ge=-90.0, le=90.0, allow_inf_nan=False),
        lon: float = Query(..., ge=-180.0, le=180.0, allow_inf_nan=False),
    ) -> dict[str, Any]:
        try:
            return active_client.reverse_geocode(lat=lat, lon=lon)
        except (OsmTimeoutError, OsmRateLimitError, OsmNotFoundError, OsmBadGatewayError) as err:
            raise _map_osm_error(err) from err

    @app.get("/api/pois")
    def nearby_pois(
        lat: float = Query(..., ge=-90.0, le=90.0, allow_inf_nan=False),
        lon: float = Query(..., ge=-180.0, le=180.0, allow_inf_nan=False),
        radius_m: int = Query(default=800, ge=100, le=2000),
        category: PoiCategory = Query(default="all"),
        limit: int = Query(default=25, ge=1, le=50),
    ) -> dict[str, Any]:
        try:
            return active_client.find_pois(
                lat=lat, lon=lon, radius_m=radius_m, category=category, limit=limit
            )
        except (OsmTimeoutError, OsmRateLimitError, OsmBadGatewayError) as err:
            raise _map_osm_error(err) from err

    @app.get("/api/pins")
    def list_pins(category: str | None = Query(default=None)) -> dict[str, Any]:
        items = active_db.list_pins(category=category)
        return {"pins": items, "count": len(items)}

    @app.post("/api/pins", status_code=status.HTTP_201_CREATED)
    def create_pin(payload: PinCreate) -> dict[str, Any]:
        return active_db.create_pin(payload)

    # Register static /api/pins/geojson before parameterized /api/pins/{pin_id}
    @app.get("/api/pins/geojson")
    def export_pins_geojson() -> JSONResponse:
        pins = active_db.list_pins()
        fc = build_pins_geojson(pins)
        return JSONResponse(
            content=fc,
            media_type="application/geo+json",
            headers={
                "Content-Disposition": 'attachment; filename="osm-atlas-pins.geojson"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.patch("/api/pins/{pin_id}")
    def update_pin(pin_id: int, payload: PinUpdate) -> dict[str, Any]:
        updated = active_db.update_pin(pin_id, payload)
        if updated is None:
            raise HTTPException(status_code=404, detail="Map pin not found.")
        return updated

    @app.delete("/api/pins/{pin_id}")
    def delete_pin(pin_id: int) -> dict[str, Any]:
        if not active_db.delete_pin(pin_id):
            raise HTTPException(status_code=404, detail="Map pin not found.")
        return {"deleted": True, "id": pin_id}

    @app.get("/api/distance")
    def measure_distance(
        from_pin_id: int = Query(..., ge=1),
        to_pin_id: int = Query(..., ge=1),
    ) -> dict[str, Any]:
        pin_a = active_db.get_pin(from_pin_id)
        pin_b = active_db.get_pin(to_pin_id)
        if pin_a is None or pin_b is None:
            raise HTTPException(status_code=404, detail="One or both pins were not found.")
        meters = haversine_distance(pin_a["lat"], pin_a["lon"], pin_b["lat"], pin_b["lon"])
        return {
            "from_pin": pin_a,
            "to_pin": pin_b,
            "distance_m": round(meters, 1),
            "distance_km": round(meters / 1000.0, 3),
            "distance_miles": round((meters / 1000.0) * 0.621371, 3),
        }

    return app


app = create_app()
