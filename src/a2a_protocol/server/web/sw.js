// Shows the hub's push notes and opens the approval app when one is tapped.
"use strict";

self.addEventListener("push", (event) => {
  const note = event.data ? event.data.json() : {};
  event.waitUntil(
    self.registration.showNotification(note.title || "A2A hub", {
      body: note.body || "",
      tag: note.requestId || "a2a",
      icon: "/icon.svg",
      data: { url: note.url || "/app" },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL(event.notification.data.url, self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      const open = windows.find((w) => new URL(w.url).pathname === "/app");
      return open ? open.focus() : self.clients.openWindow(url);
    }),
  );
});
