// Minimal pass-through Service Worker for PWA installability (Chrome/Edge/iOS).
self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", () => {
  // Always use network so live files, video streams, and API calls stay fresh.
});
