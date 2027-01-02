/* Service worker: exists only so the browser treats the app as installable. Pure network passthrough -
 * nothing is cached or served stale (the app is fully real-time), so there is no offline support. */
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) { event.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', function (event) {
  // the large speech recognition files go straight to the network, so that the page can pace their download;
  // so do the model files of the synthesis speed test (/tts-test/<tag>/...) and of the recognition comparison page
  var path = new URL(event.request.url).pathname;
  if (path.indexOf('/stt/') === 0 || path.indexOf('/tts-test/') === 0 || path.indexOf('/stt-test/') === 0) return;
  event.respondWith(fetch(event.request));
});
