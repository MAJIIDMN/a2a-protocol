// Shows the hub's push notes and opens the approval app when one is tapped. On Android and desktop
// an approval note carries Approve once and Deny buttons, answered here with the device key, unless
// the hub says the request needs the app (a new device).
"use strict";

importScripts("/hub.js");

self.addEventListener("push", (event) => {
  const note = event.data ? event.data.json() : {};
  const approval = note.type === "approval" && note.requestId;
  event.waitUntil(
    self.registration.showNotification(note.title || "A2A hub", {
      body: note.body || "",
      tag: note.requestId || note.taskId || "a2a",
      icon: "/icon.svg",
      data: { url: note.url || "/app", requestId: approval ? note.requestId : null },
      actions: approval && note.buttons !== false
        ? [
            { action: "approve", title: "Approve once" },
            { action: "reject", title: "Deny" },
          ]
        : [],
    }),
  );
});

function openApp(path) {
  const url = new URL(path, self.location.origin).href;
  return self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
    const open = windows.find((w) => new URL(w.url).pathname === "/app");
    if (!open) return self.clients.openWindow(url);
    // navigate() works only on a page this worker controls; focusing is enough otherwise.
    return open.focus().then(() => open.navigate(url)).catch(() => {});
  });
}

async function decide(notification, decision) {
  try {
    device = await loadDevice();
    if (!device) throw new Error("no device in this browser");
    await rpc("approval/Decide", { requestId: notification.data.requestId, decision });
    await self.registration.showNotification(decision === "approve" ? "Approved once" : "Denied", {
      body: notification.body,
      tag: notification.data.requestId,
      icon: "/icon.svg",
      data: { url: "/app" },
    });
  } catch (error) {
    await openApp("/app");
  }
}

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const { requestId, url } = event.notification.data;
  if (requestId && (event.action === "approve" || event.action === "reject")) {
    event.waitUntil(decide(event.notification, event.action));
    return;
  }
  event.waitUntil(openApp(url));
});
