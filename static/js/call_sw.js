/* Shows "<broker> is calling" when the CRM is closed. Caches nothing and intercepts no requests. */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });

self.addEventListener("push", function (event) {
  var d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = {}; }
  event.waitUntil(self.registration.showNotification(d.title || "Incoming call", {
    body: d.body || "Tap to open the app and answer.",
    tag: "crm-call", renotify: true, requireInteraction: true, silent: false,      // same tag + renotify: every repeat sounds and vibrates again
    vibrate: [600, 250, 600, 250, 600, 250, 600],
    icon: "/static/img/stg-mark.png",
    data: { url: d.url || "/client/?incoming=1" }
  }));
});

// Tap: bring the open CRM forward, or open it. The page then registers and the agent's call rings.
self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  var url = (event.notification.data && event.notification.data.url) || "/client/?incoming=1";
  event.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) { if ("focus" in list[i]) { return list[i].focus(); } }
    return self.clients.openWindow(url);
  }));
});
