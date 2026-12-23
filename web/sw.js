/* Service worker: exists only so the browser treats the app as installable. Pure network passthrough -
 * nothing is cached or served stale (the app is fully real-time), so there is no offline support. */
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) { event.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', function (event) { event.respondWith(fetch(event.request)); });
