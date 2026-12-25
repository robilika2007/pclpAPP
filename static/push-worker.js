self.addEventListener("push", event => {
  if (!event.data) return;
  const { body } = event.data.json();
  event.waitUntil(self.registration.showNotification("Split Ledger", {
    body,
    icon: new URL("static/icon-192.png", self.registration.scope).href,
  }));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const inbox = new URL("notifications", self.registration.scope).href;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const existing = windows.find(client => client.url === inbox);
    if (existing) {
      await existing.navigate(inbox);
      return existing.focus();
    }
    return self.clients.openWindow(inbox);
  })());
});
