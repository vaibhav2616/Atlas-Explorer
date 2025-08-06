"""Offline deterministic API, geospatial, security, and asset tests for osm-atlas-explorer."""

from pathlib import Path
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from geo import haversine_distance
from main import AtlasDB, create_app
from osm_client import OsmClient


def make_client(
    tmp_path: Path,
    handler,
    *,
    max_wait_s: float = 1.1,
    clock_ref: list[float] | None = None,
    sleeps: list[float] | None = None,
):
    now = clock_ref if clock_ref is not None else [100.0]
    sleep_log = sleeps if sleeps is not None else []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        sleep_log.append(seconds)
        now[0] += seconds

    transport = httpx.MockTransport(handler)
    osm_client = OsmClient(
        transport=transport,
        clock=fake_clock,
        sleeper=fake_sleep,
        max_wait_s=max_wait_s,
    )
    db = AtlasDB(tmp_path / "atlas.db")
    app = create_app(db=db, osm_client=osm_client)
    return TestClient(app), now, sleep_log


def test_serves_ui_vendored_leaflet_and_seeded_pins(tmp_path: Path):
    vendor_dir = Path(__file__).resolve().parent.parent / "static" / "vendor"
    assert (vendor_dir / "leaflet.js").is_file()
    assert (vendor_dir / "leaflet.css").is_file()
    assert (vendor_dir / "LICENSE").is_file()
    assert (vendor_dir / "images" / "marker-icon.png").is_file()

    client, _, _ = make_client(tmp_path, lambda req: httpx.Response(200, json={}))
    home = client.get("/")
    assert home.status_code == 200
    assert "AtlasPin" in home.text

    ljs = client.get("/static/vendor/leaflet.js")
    assert ljs.status_code == 200
    assert len(ljs.text) > 50_000
    assert "1.9.4" in ljs.text or "L.version" in ljs.text

    lcss = client.get("/static/vendor/leaflet.css")
    assert lcss.status_code == 200
    assert ".leaflet-container" in lcss.text

    assert client.get("/static/vendor/images/marker-icon.png").status_code == 200

    pins = client.get("/api/pins")
    assert pins.status_code == 200
    assert pins.json()["count"] >= 3


def test_static_html_js_ids_and_xss_hygiene():
    static_dir = Path(__file__).resolve().parent.parent / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")

    html_ids = set(re.findall(r'\bid="([^"]+)"', html))
    js_ids = set(re.findall(r'getElementById\("([^"]+)"\)', js))
    assert not (js_ids - html_ids), f"Missing HTML IDs: {js_ids - html_ids}"

    for match in re.findall(r'\.innerHTML\s*=\s*([^\n;]+)', js):
        assert match.strip() == '""'


def test_rejects_nan_inf_bounds_and_invalid_category(tmp_path: Path):
    client, _, _ = make_client(tmp_path, lambda req: httpx.Response(200, json={}))

    for qs in [
        "/api/geocode/reverse?lat=nan&lon=77.5",
        "/api/geocode/reverse?lat=inf&lon=77.5",
        "/api/geocode/reverse?lat=91&lon=77.5",
        "/api/pois?lat=12.9&lon=-181&category=cafe",
        "/api/pois?lat=12.9&lon=77.5&category=invalid_cat",
        "/api/pois?lat=12.9&lon=77.5&radius_m=99999&category=cafe",
    ]:
        assert client.get(qs).status_code == 422

    bad_post = client.post(
        "/api/pins",
        json={"name": "Bad", "category": "Food", "lat": 95.0, "lon": 10.0},
    )
    assert bad_post.status_code == 422

    raw_nan = client.post(
        "/api/pins",
        content='{"name":"Bad","category":"Food","lat":NaN,"lon":10.0}',
        headers={"Content-Type": "application/json"},
    )
    assert raw_nan.status_code == 422


def test_nominatim_user_agent_rate_limiting_and_cache_bypass(tmp_path: Path):
    seen_agents: list[str] = []
    call_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_agents.append(request.headers.get("user-agent", ""))
        call_count["n"] += 1
        if "/reverse" in request.url.path:
            if request.url.params.get("lat") == "0.0":
                return httpx.Response(200, json={"error": "Unable to geocode"})
            return httpx.Response(
                200,
                json={
                    "display_name": "Cubbon Park, Bengaluru, India",
                    "name": "Cubbon Park",
                },
            )
        return httpx.Response(
            200,
            json=[
                {
                    "display_name": "Bengaluru, Karnataka, India",
                    "name": "Bengaluru",
                    "lat": "12.9716",
                    "lon": "77.5946",
                    "type": "city",
                }
            ],
        )

    client, now, sleeps = make_client(tmp_path, handler, max_wait_s=1.1)

    # Search sets compliant User-Agent
    s1 = client.get("/api/geocode/search?q=Bengaluru&limit=5")
    assert s1.status_code == 200
    assert s1.json()["cached"] is False
    assert seen_agents[0].startswith("osm-atlas-explorer/")

    # Immediate repeat hits cache without sleeping or calling upstream
    s2 = client.get("/api/geocode/search?q=bengaluru&limit=5")
    assert s2.status_code == 200
    assert s2.json()["cached"] is True
    assert call_count["n"] == 1
    assert sleeps == []

    # Immediate reverse geocode (cache miss) within <1s triggers rate-limiter sleep
    r1 = client.get("/api/geocode/reverse?lat=12.9763&lon=77.5929")
    assert r1.status_code == 200
    assert r1.json()["display_name"] == "Cubbon Park, Bengaluru, India"
    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(1.0)

    # Ocean/unmapped reverse geocode returns 404
    now[0] += 2.0
    r_ocean = client.get("/api/geocode/reverse?lat=0.0&lon=0.0")
    assert r_ocean.status_code == 404

    # Strict 0-wait limiter rejects rapid concurrent miss with 429
    strict_client, _, _ = make_client(tmp_path / "strict", handler, max_wait_s=0.0)
    assert strict_client.get("/api/geocode/search?q=Tokyo").status_code == 200
    assert strict_client.get("/api/geocode/search?q=Paris").status_code == 429


def test_overpass_pois_way_center_and_error_mapping(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        if "overpass-api.de" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "node",
                            "id": 101,
                            "lat": 12.972,
                            "lon": 77.641,
                            "tags": {"name": "Cafe Node", "amenity": "cafe", "website": "https://example.com"},
                        },
                        {
                            "type": "way",
                            "id": 202,
                            "center": {"lat": 12.976, "lon": 77.593},
                            "tags": {"name": "Park Way", "leisure": "park"},
                        },
                        {
                            "type": "relation",
                            "id": 303,
                            "center": {"lat": 12.979, "lon": 77.591},
                            "tags": {"name": "Museum Relation", "tourism": "museum"},
                        },
                        {
                            "type": "node",
                            "id": 404,
                            "tags": {"name": "Missing Coords"},
                        },
                    ]
                },
            )
        return httpx.Response(200, json={})

    client, _, _ = make_client(tmp_path, handler)
    resp = client.get("/api/pois?lat=12.975&lon=77.600&radius_m=800&category=all")
    assert resp.status_code == 200
    pois = resp.json()["pois"]
    assert len(pois) == 3
    assert [p["name"] for p in pois] == ["Cafe Node", "Park Way", "Museum Relation"]

    # Overpass HTTP 200 timeout remark maps to 504
    c_to, _, _ = make_client(
        tmp_path / "to",
        lambda req: httpx.Response(200, json={"remark": "runtime error: Query timed out", "elements": []}),
    )
    assert c_to.get("/api/pois?lat=12.975&lon=77.600&category=cafe").status_code == 504

    # Redirect maps to 502
    c_redir, _, _ = make_client(
        tmp_path / "redir",
        lambda req: httpx.Response(302, headers={"Location": "http://127.0.0.1/"}),
    )
    assert c_redir.get("/api/pois?lat=12.975&lon=77.600&category=cafe").status_code == 502


def test_pins_crud_haversine_and_geojson_lon_lat_order(tmp_path: Path):
    client, _, _ = make_client(tmp_path, lambda req: httpx.Response(200, json={}))

    # Distinct lat != lon to verify GeoJSON [lon, lat] order
    created = client.post(
        "/api/pins",
        json={
            "name": "India Gate",
            "category": "Travel",
            "lat": 28.6129,
            "lon": 77.2295,
            "address": "New Delhi, India",
            "note": "Evening visit",
        },
    )
    assert created.status_code == 201
    pin_id = created.json()["id"]

    # PATCH update
    patched = client.patch(
        f"/api/pins/{pin_id}",
        json={"note": "Updated note", "category": "Nature"},
    )
    assert patched.status_code == 200
    assert patched.json()["note"] == "Updated note"
    assert patched.json()["category"] == "Nature"

    # GeoJSON endpoint returns RFC 7946 [lon, lat] and proper headers
    geo = client.get("/api/pins/geojson")
    assert geo.status_code == 200
    assert "application/geo+json" in geo.headers["content-type"]
    assert geo.headers.get("x-content-type-options") == "nosniff"
    assert "attachment" in geo.headers.get("content-disposition", "")
    fc = geo.json()
    assert fc["type"] == "FeatureCollection"
    india_gate = next(f for f in fc["features"] if f["properties"]["id"] == pin_id)
    assert india_gate["geometry"]["type"] == "Point"
    assert india_gate["geometry"]["coordinates"] == [77.2295, 28.6129]

    # Haversine distance between two seeded pins
    pins = client.get("/api/pins").json()["pins"]
    dist = client.get(f"/api/distance?from_pin_id={pins[0]['id']}&to_pin_id={pins[1]['id']}")
    assert dist.status_code == 200
    ddata = dist.json()
    expected_m = haversine_distance(pins[0]["lat"], pins[0]["lon"], pins[1]["lat"], pins[1]["lon"])
    assert ddata["distance_m"] == pytest.approx(expected_m, rel=1e-3)
    assert ddata["distance_km"] == pytest.approx(expected_m / 1000.0, rel=1e-2)

    assert client.get("/api/distance?from_pin_id=1&to_pin_id=99999").status_code == 404

    # Delete pin
    assert client.delete(f"/api/pins/{pin_id}").status_code == 200
    assert client.delete(f"/api/pins/{pin_id}").status_code == 404
