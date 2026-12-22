// Minimal service worker: installability plus offline shell for the two pages.
// Audio (m3u8/m4s) is never cached — it must stay live as it grows.
const SHELL = "chapter-stream-v1";
const SHELL_FILES = ["/", "/player", "/player/index.html", "/player/home.html",
                     "/player/hls.min.js", "/manifest.webmanifest",
                     "/icon-192.png", "/icon-512.png"];

self.addEventListener("install", event => {
  event.waitUntil(caches.open(SHELL).then(c => c.addAll(SHELL_FILES)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener("activate", event => {
  event.waitUntil(caches.keys().then(keys =>
    Promise.all(keys.filter(k => k !== SHELL).map(k => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET") return;
  if (url.pathname.startsWith("/api/") ||
      url.pathname.endsWith(".m3u8") || url.pathname.endsWith(".m4s") ||
      url.pathname.endsWith(".mp4")) return;          // always network

  event.respondWith(
    fetch(event.request).then(res => {
      if (res.ok && url.origin === location.origin) {
        const copy = res.clone();
        caches.open(SHELL).then(c => c.put(event.request, copy)).catch(() => {});
      }
      return res;
    }).catch(() => caches.match(event.request).then(r => r || caches.match("/")))
  );
});
