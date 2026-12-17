const CACHE = "spimas-shell-v4";
const SHELL = ["/", "/offline/", "/static/core/tokens.css", "/static/core/components.css", "/static/core/app.js", "/static/core/icons.svg", "/static/core/icon.svg", "/static/core/fonts/google-sans-flex.woff2"];
self.addEventListener("install", (event) => event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL))));
self.addEventListener("activate", (event) => event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((key) => key.startsWith("spimas-shell-") && key !== CACHE).map((key) => caches.delete(key))))));
self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/accounts/") || url.pathname.startsWith("/dashboard/") || url.pathname.startsWith("/admin")) return;
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).then((response) => {
      if (response.ok && url.pathname === "/") caches.open(CACHE).then((cache) => cache.put("/", response.clone()));
      return response;
    }).catch(async () => (await caches.match(request)) || (await caches.match("/offline/"))));
  }
});
