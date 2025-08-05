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


