const APP_CACHE = "ner-ews-app-v2";
const VENDOR_CACHE = "ner-ews-vendor-v1";
const SHELL = ["/", "/static/siren.js", "/static/manifest.webmanifest", "/static/icon.svg"];
const VENDOR = [
  "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
  "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
];

self.addEventListener("install", event => {
  event.waitUntil((async () => {
    const cache = await caches.open(APP_CACHE);
    await Promise.all(SHELL.map(async path => {
      try { await cache.add(path); } catch (_) { /* The next online visit can refresh this asset. */ }
    }));
    const vendorCache = await caches.open(VENDOR_CACHE);
    await Promise.all(VENDOR.map(async url => {
      try {
        const response = await fetch(new Request(url, { mode: "cors" }));
        if (response.ok) await vendorCache.put(url, response);
      } catch (_) { /* Continue install; map assets retry when online. */ }
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", event => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(key => ![APP_CACHE, VENDOR_CACHE].includes(key)).map(key => caches.delete(key)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", event => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.pathname.startsWith("/api/")) return;

  if (VENDOR.includes(url.href)) {
    event.respondWith((async () => {
      const cache = await caches.open(VENDOR_CACHE);
      const saved = await cache.match(request);
      if (saved) return saved;
      const response = await fetch(request);
      if (response.ok) await cache.put(request, response.clone());
      return response;
    })());
    return;
  }

  if (request.mode === "navigate") {
    event.respondWith((async () => {
      try {
        const response = await fetch(request);
        if (response.ok) (await caches.open(APP_CACHE)).put("/", response.clone());
        return response;
      } catch (_) {
        return (await caches.match("/")) || new Response("Open the app online once to prepare offline use.", { status: 503, headers: { "Content-Type": "text/plain" } });
      }
    })());
    return;
  }

  if (url.origin === self.location.origin) {
    event.respondWith((async () => {
      const cache = await caches.open(APP_CACHE);
      const saved = await cache.match(request);
      if (saved) return saved;
      const response = await fetch(request);
      if (response.ok) await cache.put(request, response.clone());
      return response;
    })());
  }
});

