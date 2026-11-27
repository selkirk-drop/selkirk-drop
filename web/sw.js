const C = "drop-v2", FILES = ["./", "index.html", "merchant.html", "manifest.json", "icon-192.png"];
self.addEventListener("install", e => e.waitUntil(caches.open(C).then(c => c.addAll(FILES))));
self.addEventListener("fetch", e => {
  // Pages come from the network first (so updates show up); cache is only the offline fallback. API calls are never cached.
  if (e.request.method !== "GET" || new URL(e.request.url).origin !== location.origin) return;
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
});

// Push notifications (new offers for drivers, new orders for restaurants, order updates for customers)
self.addEventListener("push", e => {
  let d = {}; try { d = e.data.json(); } catch {}
  e.waitUntil(self.registration.showNotification(d.title || "DROP", { body: d.body || "", icon: "icon-192.png", badge: "icon-192.png", data: { url: d.url || "/" } }));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  e.waitUntil(clients.matchAll({ type: "window" }).then(list => {
    for (const w of list) if ("focus" in w) return w.focus();
    return clients.openWindow(e.notification.data.url || "/");
  }));
});
