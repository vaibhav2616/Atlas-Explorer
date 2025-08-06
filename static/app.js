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

