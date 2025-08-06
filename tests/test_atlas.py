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


