"use strict";

// Google Maps location picker for the report form. Loaded after app.js.
(() => {
  const mapElement = document.getElementById("map");
  if (!mapElement) return;
  const latitude = document.getElementById("id_latitude");
  const longitude = document.getElementById("id_longitude");
  const status = document.getElementById("location-status");
  const message = document.getElementById("map-message");
  const RWANDA = { north: -1.04, south: -2.85, west: 28.85, east: 30.91 };
  let map;
  let marker;

  const savedPoint = () => latitude.value && longitude.value
    ? { lat: Number(latitude.value), lng: Number(longitude.value) } : null;

  function showMarker(point) {
    if (!map) return;
    if (marker) { marker.position = point; return; }
    marker = new google.maps.marker.AdvancedMarkerElement({ map, position: point, gmpDraggable: true, title: "Issue location" });
    marker.addListener("dragend", () => {
      const { lat, lng } = marker.position;
      setLocation({ lat: typeof lat === "function" ? lat() : lat, lng: typeof lng === "function" ? lng() : lng });
    });
  }

  function setLocation(point) {
    latitude.value = point.lat.toFixed(6);
    longitude.value = point.lng.toFixed(6);
    showMarker(point);
    status.textContent = map ? "Location marked. Drag the pin to adjust it." : "Your current location was added.";
  }

  document.getElementById("use-location").addEventListener("click", () => {
    if (!navigator.geolocation) { status.textContent = "This browser cannot share your location."; return; }
    status.textContent = "Finding your location…";
    navigator.geolocation.getCurrentPosition((position) => {
      const point = { lat: position.coords.latitude, lng: position.coords.longitude };
      setLocation(point);
      // In one step: centring while zoomed out is limited by the Rwanda bounds and misses the pin.
      if (map) map.moveCamera({ center: point, zoom: 17 });
    }, () => { status.textContent = "Your location is not available. Mark the place on the map instead."; },
    { enableHighAccuracy: true, timeout: 10000 });
  });

  if (mapElement.dataset.load !== "true") {
    status.textContent = "Use your current location to mark the place.";
    return;
  }

  // Google calls this when the key is missing, wrong or not allowed for this address.
  window.gm_authFailure = () => {
    status.textContent = mapElement.dataset.key
      ? "Google rejected the Maps API key. Check GOOGLE_MAPS_API_KEY."
      : "Google Maps preview without a key. Set GOOGLE_MAPS_API_KEY to remove the warning.";
  };

  window.initReportMap = () => {
    const point = savedPoint();
    mapElement.replaceChildren();
    map = new google.maps.Map(mapElement, {
      center: point || { lat: -1.94, lng: 29.87 },
      zoom: point ? 16 : 9,
      mapId: mapElement.dataset.mapId,
      colorScheme: "FOLLOW_SYSTEM",
      restriction: { latLngBounds: RWANDA, strictBounds: false },
      gestureHandling: "greedy",
      mapTypeControl: true,
      streetViewControl: false,
      clickableIcons: false,
    });
    map.addListener("click", (event) => setLocation(event.latLng.toJSON()));
    if (point) showMarker(point);
  };

  const script = document.createElement("script");
  const query = new URLSearchParams({ v: "quarterly", loading: "async", libraries: "marker", region: "RW", callback: "initReportMap" });
  if (mapElement.dataset.key) query.set("key", mapElement.dataset.key);
  script.src = `https://maps.googleapis.com/maps/api/js?${query}`;
  script.async = true;
  script.onerror = () => {
    message.textContent = "Google Maps could not load. Check the internet connection.";
    status.textContent = "You can still use your current location.";
  };
  document.head.append(script);
})();
