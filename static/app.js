const state = {
  pins: [],
  pois: [],
  map: null,
  pinsLayer: null,
  poisLayer: null,
  inspectMarker: null,
  distanceLine: null,
};

const el = {
  placeSearchForm: document.getElementById("place-search-form"),
  placeQuery: document.getElementById("place-query"),
  placeSubmit: document.getElementById("place-submit"),
  searchResults: document.getElementById("search-results"),
  mapStatus: document.getElementById("map-status"),
  poiCategory: document.getElementById("poi-category"),
  findPoisBtn: document.getElementById("find-pois-btn"),
  mapViewport: document.getElementById("map-viewport"),
  mapFallback: document.getElementById("map-fallback"),
  pinForm: document.getElementById("pin-form"),
  pinName: document.getElementById("pin-name"),
  pinCategory: document.getElementById("pin-category"),
  pinLat: document.getElementById("pin-lat"),
  pinLon: document.getElementById("pin-lon"),
  pinAddress: document.getElementById("pin-address"),
  pinNote: document.getElementById("pin-note"),
  distFrom: document.getElementById("dist-from"),
  distTo: document.getElementById("dist-to"),
  measureBtn: document.getElementById("measure-btn"),
  distanceResult: document.getElementById("distance-result"),
  filterPinCategory: document.getElementById("filter-pin-category"),
  pinsList: document.getElementById("pins-list"),
};

// Centralized polite live region for deferred validation and map status updates
const announcer = document.createElement("div");
announcer.setAttribute("aria-live", "polite");
announcer.className = "visually-hidden";
document.body.append(announcer);
let announceTimer = null;

function announce(msg) {
  clearTimeout(announceTimer);
  announcer.textContent = "";
  announceTimer = setTimeout(() => {
    announcer.textContent = msg;
  }, 150);
}

function wireDeferredValidation(field) {
  field.setAttribute("aria-invalid", "false");
  const sync = (shouldAnnounce) => {
    const errorId = field.dataset.error;
    const invalid = field.matches(":user-invalid") || field.classList.contains("user-invalid-fallback");
    field.setAttribute("aria-invalid", invalid ? "true" : "false");
    if (errorId) {
      const ids = (field.getAttribute("aria-describedby") || "")
        .split(/\s+/)
        .filter((id) => id && id !== errorId);
      if (invalid) ids.push(errorId);
      if (ids.length) field.setAttribute("aria-describedby", ids.join(" "));
      else field.removeAttribute("aria-describedby");
      if (invalid && shouldAnnounce) {
        const errEl = document.getElementById(errorId);
        if (errEl) announce(errEl.textContent.trim());
      }
    }
  };
  field.addEventListener("blur", () => {
    if (!field.checkValidity()) field.classList.add("user-invalid-fallback");
    sync(true);
  });
  field.addEventListener("input", () => {
    if (field.checkValidity()) field.classList.remove("user-invalid-fallback");
    sync(false);
  });
  field.addEventListener("invalid", () => {
    field.classList.add("user-invalid-fallback");
    sync(false);
  });
  return sync;
}

const syncPlaceValidation = wireDeferredValidation(el.placeQuery);
const syncPinNameValidation = wireDeferredValidation(el.pinName);

async function apiJson(url, options = {}) {
  const res = await fetch(url, options);
  const data = await res.json();
  if (!res.ok) {
    const detail = Array.isArray(data.detail)
      ? data.detail.map((d) => d.msg).join(", ")
      : data.detail || `Request failed (${res.status})`;
    throw new Error(detail);
  }
  return data;
}

function safeHttpUrl(rawUrl) {
  if (!rawUrl) return null;
  try {
    const parsed = new URL(rawUrl);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

// XSS-safe DOM builder for Leaflet marker popups (never passes raw HTML strings)
function buildPopupDom(titleText, subtitleText, noteText, websiteUrl = "") {
  const box = document.createElement("div");
  box.className = "popup-box";

  const title = document.createElement("strong");
  title.className = "popup-title";
  title.textContent = titleText;
  box.appendChild(title);

  if (subtitleText) {
    const sub = document.createElement("p");
    sub.className = "popup-sub";
    sub.textContent = subtitleText;
    box.appendChild(sub);
  }

  if (noteText) {
    const note = document.createElement("p");
    note.className = "popup-sub";
    note.textContent = noteText;
    box.appendChild(note);
  }

  const safeHref = safeHttpUrl(websiteUrl);
  if (safeHref) {
    const link = document.createElement("a");
    link.href = safeHref;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "Visit Website ↗";
    box.appendChild(link);
  }
  return box;
}

function showMapFallback(message) {
  el.mapFallback.textContent = message;
  el.mapFallback.classList.remove("hidden");
}

function initMap() {
  if (typeof L === "undefined") {
    el.mapViewport.classList.add("hidden");
    showMapFallback("Map library unavailable offline; saved pins, distance calculation, and GeoJSON export remain active.");
    return;
  }

  L.Icon.Default.imagePath = "/static/vendor/images/";
  state.map = L.map("map-viewport").setView([12.9716, 77.5946], 13);

  const tileLayer = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "© OpenStreetMap contributors",
  });
  tileLayer.on("tileerror", () => {
    showMapFallback("OpenStreetMap tiles could not load right now; saved pins and coordinate tools remain active.");
  });
  tileLayer.addTo(state.map);

  state.pinsLayer = L.layerGroup().addTo(state.map);
  state.poisLayer = L.layerGroup().addTo(state.map);

  state.map.on("click", (ev) => {
    inspectCoordinates(ev.latlng.lat, ev.latlng.lng);
  });
}

async function inspectCoordinates(lat, lon) {
  const fixedLat = Number(lat).toFixed(5);
  const fixedLon = Number(lon).toFixed(5);
  el.pinLat.value = fixedLat;
  el.pinLon.value = fixedLon;
  el.mapStatus.textContent = `Inspecting (${fixedLat}, ${fixedLon})...`;

  if (state.map) {
    if (state.inspectMarker) state.map.removeLayer(state.inspectMarker);
    state.inspectMarker = L.circleMarker([lat, lon], {
      radius: 8,
      color: "#0f766e",
      fillColor: "#14b8a6",
      fillOpacity: 0.85,
    }).addTo(state.map);
  }

  try {
    const rev = await apiJson(`/api/geocode/reverse?lat=${encodeURIComponent(fixedLat)}&lon=${encodeURIComponent(fixedLon)}`);
    el.pinName.value = rev.name || "Inspected Location";
    el.pinAddress.value = rev.display_name || "";
    el.mapStatus.textContent = `Address: ${rev.display_name || rev.name}`;
    if (state.inspectMarker) {
      state.inspectMarker.bindPopup(buildPopupDom(rev.name, rev.display_name, `${fixedLat}, ${fixedLon}`)).openPopup();
    }
  } catch (err) {
    el.pinAddress.value = "";
    el.mapStatus.textContent = err.message;
  }
}

function renderPinMarkers() {
  if (!state.pinsLayer) return;
  state.pinsLayer.clearLayers();
  for (const pin of state.pins) {
    const marker = L.marker([pin.lat, pin.lon]);
    marker.bindPopup(
      buildPopupDom(`${pin.name} (${pin.category})`, pin.address, pin.note)
    );
    marker.addTo(state.pinsLayer);
  }
}

function renderPoiMarkers() {
  if (!state.poisLayer) return;
  state.poisLayer.clearLayers();
  for (const poi of state.pois) {
    const marker = L.circleMarker([poi.lat, poi.lon], {
      radius: 6,
      color: "#b45309",
      fillColor: "#f59e0b",
      fillOpacity: 0.9,
    });
    marker.bindPopup(
      buildPopupDom(poi.name, `OSM ${poi.kind} (${poi.osm_id})`, `${poi.lat}, ${poi.lon}`, poi.website)
    );
    marker.addTo(state.poisLayer);
  }
}

function renderPinsSidebar() {
  el.pinsList.innerHTML = "";
  if (state.pins.length === 0) {
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent = "No saved pins match that category.";
    el.pinsList.appendChild(p);
  } else {
    for (const pin of state.pins) {
      const li = document.createElement("li");
      li.className = "pin-card";

      const focusBtn = document.createElement("button");
      focusBtn.type = "button";
      focusBtn.className = "pin-focus-btn";

      const title = document.createElement("span");
      title.className = "pin-title";
      title.textContent = `${pin.name} • ${pin.category}`;

      const meta = document.createElement("span");
      meta.className = "pin-meta";
      meta.textContent = pin.address || `${pin.lat}, ${pin.lon}`;

      focusBtn.append(title, meta);
      focusBtn.addEventListener("click", () => {
        el.pinLat.value = String(pin.lat);
        el.pinLon.value = String(pin.lon);
        el.pinName.value = pin.name;
        el.pinAddress.value = pin.address || "";
        if (state.map) state.map.setView([pin.lat, pin.lon], 15);
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger";
      delBtn.setAttribute("aria-label", `Delete ${pin.name}`);
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        await apiJson(`/api/pins/${pin.id}`, { method: "DELETE" });
        await loadPins();
      });

      li.append(focusBtn, delBtn);
      el.pinsList.appendChild(li);
    }
  }

  // Sync distance dropdowns
  const prevFrom = el.distFrom.value;
  const prevTo = el.distTo.value;
  el.distFrom.innerHTML = "";
  el.distTo.innerHTML = "";
  for (const pin of state.pins) {
    const optA = document.createElement("option");
    optA.value = String(pin.id);
    optA.textContent = pin.name;
    el.distFrom.appendChild(optA);

    const optB = document.createElement("option");
    optB.value = String(pin.id);
    optB.textContent = pin.name;
    el.distTo.appendChild(optB);
  }
  if (state.pins.some((p) => String(p.id) === prevFrom)) el.distFrom.value = prevFrom;
  if (state.pins.some((p) => String(p.id) === prevTo)) el.distTo.value = prevTo;
  else if (state.pins.length > 1) el.distTo.value = String(state.pins[1].id);
}

async function loadPins() {
  const cat = el.filterPinCategory.value;
  const qs = cat && cat !== "All" ? `?category=${encodeURIComponent(cat)}` : "";
  const data = await apiJson(`/api/pins${qs}`);
  state.pins = data.pins;
  renderPinsSidebar();
  renderPinMarkers();
}

el.placeSearchForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!el.placeQuery.checkValidity()) {
    el.placeQuery.classList.add("user-invalid-fallback");
    syncPlaceValidation(true);
    el.placeQuery.focus();
    return;
  }

  el.placeSubmit.disabled = true;
  el.searchResults.innerHTML = "";
  el.mapStatus.textContent = "Searching OpenStreetMap Nominatim...";
  try {
    const data = await apiJson(`/api/geocode/search?q=${encodeURIComponent(el.placeQuery.value.trim())}&limit=5`);
    if (data.results.length === 0) {
      el.mapStatus.textContent = "No matching OpenStreetMap places found.";
      return;
    }

    el.mapStatus.textContent = `Found ${data.results.length} place(s).`;
    for (const place of data.results) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "result-pill";
      btn.textContent = place.display_name || place.name;
      btn.addEventListener("click", () => {
        el.pinLat.value = String(place.lat);
        el.pinLon.value = String(place.lon);
        el.pinName.value = place.name;
        el.pinAddress.value = place.display_name || "";
        if (state.map) state.map.setView([place.lat, place.lon], 15);
      });
      el.searchResults.appendChild(btn);
    }

    const first = data.results[0];
    el.pinLat.value = String(first.lat);
    el.pinLon.value = String(first.lon);
    el.pinName.value = first.name;
    el.pinAddress.value = first.display_name || "";
    if (state.map) state.map.setView([first.lat, first.lon], 14);
  } catch (err) {
    el.mapStatus.textContent = err.message;
    announce(err.message);
  } finally {
    el.placeSubmit.disabled = false;
  }
});

el.findPoisBtn.addEventListener("click", async () => {
  const lat = Number(el.pinLat.value);
  const lon = Number(el.pinLon.value);
  const cat = el.poiCategory.value;
  el.mapStatus.textContent = "Querying Overpass API for nearby places...";
  try {
    const data = await apiJson(
      `/api/pois?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lon)}&radius_m=800&category=${encodeURIComponent(cat)}`
    );
    state.pois = data.pois;
    renderPoiMarkers();
    el.mapStatus.textContent = `Found ${data.count} nearby POI(s) around (${lat.toFixed(3)}, ${lon.toFixed(3)}).`;
  } catch (err) {
    el.mapStatus.textContent = err.message;
  }
});

el.pinForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!el.pinName.checkValidity()) {
    el.pinName.classList.add("user-invalid-fallback");
    syncPinNameValidation(true);
    el.pinName.focus();
    return;
  }

  try {
    await apiJson("/api/pins", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: el.pinName.value,
        category: el.pinCategory.value,
        lat: Number(el.pinLat.value),
        lon: Number(el.pinLon.value),
        address: el.pinAddress.value,
        note: el.pinNote.value,
        source: "map_click",
      }),
    });
    el.pinNote.value = "";
    el.mapStatus.textContent = `Saved pin "${el.pinName.value}".`;
    await loadPins();
  } catch (err) {
    el.mapStatus.textContent = err.message;
  }
});

el.measureBtn.addEventListener("click", async () => {
  const fromId = el.distFrom.value;
  const toId = el.distTo.value;
  if (!fromId || !toId) return;
  try {
    const data = await apiJson(`/api/distance?from_pin_id=${encodeURIComponent(fromId)}&to_pin_id=${encodeURIComponent(toId)}`);
    el.distanceResult.textContent =
      `${data.from_pin.name} ↔ ${data.to_pin.name}: ${data.distance_km} km (${data.distance_miles} mi)`;

    if (state.map) {
      if (state.distanceLine) state.map.removeLayer(state.distanceLine);
      state.distanceLine = L.polyline(
        [
          [data.from_pin.lat, data.from_pin.lon],
          [data.to_pin.lat, data.to_pin.lon],
        ],
        { color: "#0f766e", weight: 3, dashArray: "6 6" }
      ).addTo(state.map);
      state.map.fitBounds(state.distanceLine.getBounds(), { padding: [40, 40] });
    }
  } catch (err) {
    el.distanceResult.textContent = err.message;
  }
});

el.filterPinCategory.addEventListener("change", loadPins);

(async function init() {
  initMap();
  await loadPins();
})();
