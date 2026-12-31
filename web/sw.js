/* Service worker: exists only so the browser treats the app as installable. Pure network passthrough -
 * nothing is cached or served stale (the app is fully real-time), so there is no offline support. */
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) { event.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', function (event) {
  // the large speech recognition files go straight to the network, so that the page can pace their download
  if (new URL(event.request.url).pathname.indexOf('/stt/') === 0) return;
  event.respondWith(fetch(event.request));
});
