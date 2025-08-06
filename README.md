# AtlasPin OSM Explorer

**Level 7 — Beginner Foundation**

An interactive OpenStreetMap explorer built with **FastAPI**, **SQLite**, **Leaflet 1.9.4 (vendored)**, **Nominatim** geocoding, and **Overpass API** points-of-interest discovery.

![AtlasPin OSM Explorer Preview](preview.png)

## What You Will Learn

- Serving OpenStreetMap tile layers in Leaflet with proper attribution and offline fallback handling
- Proxying OpenStreetMap **Nominatim** (`/search`, `/reverse`) with a compliant `User-Agent`, TTL caching, and a thread-safe 1 req/s `RateLimiter`
- Querying **Overpass API** using a strict allowlist (preventing Overpass QL injection) and normalizing `node` + `way.center` + `relation.center` elements
- Computing great-circle distances in pure Python with the **Haversine formula**
- Exporting saved SQLite map markers as RFC 7946 **GeoJSON** (`[lon, lat]` coordinate order)
- Building XSS-safe Leaflet popups using DOM nodes (`document.createElement` + `textContent`)

## How to Run

```bash
pip install -r requirements.txt
python app.py
```

- Web UI: **http://127.0.0.1:8000**
- Interactive Swagger Docs: **http://127.0.0.1:8000/docs**

## API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/geocode/search` | Forward place search via Nominatim (`?q=`, `?limit=`) |
| `GET` | `/api/geocode/reverse` | Reverse geocode coordinates (`?lat=`, `?lon=`) |
| `GET` | `/api/pois` | Nearby OpenStreetMap POIs via Overpass (`?lat=`, `?lon=`, `?radius_m=`, `?category=`) |
| `GET` | `/api/pins` | List saved SQLite pins (`?category=`) |
| `POST` | `/api/pins` | Save a new pin |
| `PATCH` | `/api/pins/{pin_id}` | Update pin title, category, or note |
| `DELETE` | `/api/pins/{pin_id}` | Delete a pin |
| `GET` | `/api/pins/geojson` | Download all pins as RFC 7946 GeoJSON |
| `GET` | `/api/distance` | Compute Haversine distance (`?from_pin_id=`, `?to_pin_id=`) |

## Running Tests (100% Offline)

```bash
python -m pytest -v
```
