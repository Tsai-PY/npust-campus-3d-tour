/* NPUST 3D Campus Tour — Service Worker (Offline App Shell Cache) */
const CACHE_NAME = "npust-campus-3d-v8";
const APP_SHELL = [
  "./",
  "./index.html",
  "./manifest.webmanifest",
  "./css/style.css",
  "./js/scene_builder.js?v=8",
  "./js/app.js?v=8",
  "./data/npust_campus_bundle.js?v=8",
  "./libs/three.min.js",
  "./libs/OrbitControls.js",
  "./libs/tween.umd.js",
  "./assets/maps/npust_satellite.jpg?v=6",
  "./assets/maps/npust_campus_map.jpg",
  "./assets/icons/apple-touch-icon-180.png",
  "./assets/icons/icon-192.png",
  "./assets/icons/icon-512.png",
  "./assets/icons/icon-512-maskable.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(APP_SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") return;
  const url = new URL(event.request.url);
  if (url.origin !== location.origin) return;

  const isCoreDoc = /\.(html|css|js|webmanifest)$/i.test(url.pathname) || url.pathname.endsWith("/");
  if (isCoreDoc) {
    // Network-first for app logic/styles so updates apply immediately while staying offline-capable
    event.respondWith(
      fetch(event.request)
        .then((response) => {
          if (response && response.status === 200 && response.type === "basic") {
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
          }
          return response;
        })
        .catch(() => caches.match(event.request))
    );
    return;
  }

  // Cache-first for heavy static imagery & vendor libs
  event.respondWith(
    caches.match(event.request).then((cached) => {
      if (cached) return cached;
      return fetch(event.request).then((response) => {
        if (response && response.status === 200 && response.type === "basic") {
          const clone = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
        }
        return response;
      });
    })
  );
});
