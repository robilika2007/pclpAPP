const panel = document.querySelector("[data-push]");
const toggle = panel.querySelector("[data-push-toggle]");
const status = panel.querySelector("[data-push-status]");
const csrfToken = panel.querySelector('[name="csrf_token"]').value;
const supported = window.isSecureContext && "serviceWorker" in navigator &&
  "PushManager" in window && "Notification" in window;
let enabled = panel.dataset.enabled === "yes";
let pushSettings;

function renderToggle() {
  toggle.hidden = !supported && !enabled;
  toggle.textContent = enabled ? "Turn off on this device" : "Enable on this device";
}

async function preparePush() {
  const [keyResponse] = await Promise.all([
    fetch(panel.dataset.keyUrl),
    navigator.serviceWorker.register(panel.dataset.workerUrl),
  ]);
  if (!keyResponse.ok || keyResponse.redirected) throw new Error("Missing application server key");
  const { key } = await keyResponse.json();
  const registration = await navigator.serviceWorker.ready;
  return { key, manager: registration.pushManager };
}

async function updateDevice(action, subscription) {
  const form = new URLSearchParams({ action, csrf_token: csrfToken });
  if (subscription) {
    const { endpoint, keys } = subscription.toJSON();
    form.set("endpoint", endpoint);
    form.set("p256dh", keys.p256dh);
    form.set("auth", keys.auth);
  }
  const response = await fetch(panel.dataset.settingsUrl, { method: "POST", body: form });
  if (response.status !== 204) throw new Error("Could not save your phone alert setting. Reload and try again.");
}

renderToggle();
if (!supported) {
  const apple = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  status.textContent = apple
    ? "On iPhone or iPad, add Split Ledger to your Home Screen, then open it there to enable alerts."
    : "Phone alerts need a supported browser and a secure connection.";
} else if (enabled) {
  status.textContent = "Alerts are enabled on this device.";
} else {
  toggle.disabled = true;
  preparePush().then(settings => {
    pushSettings = settings;
    toggle.disabled = false;
  }).catch(() => {
    status.textContent = "Couldn’t load phone alert settings. Reload the page and try again.";
  });
}

toggle.addEventListener("click", async () => {
  toggle.disabled = true;
  try {
    if (enabled) {
      await updateDevice("disable");
      enabled = false;
      if (supported) {
        const registration = await navigator.serviceWorker.getRegistration(panel.dataset.workerUrl);
        const subscription = await registration?.pushManager.getSubscription();
        await subscription?.unsubscribe().catch(() => {});
        pushSettings = await preparePush();
      }
      status.textContent = "Alerts are off on this device.";
    } else {
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        status.textContent = permission === "denied"
          ? "Notifications are blocked. Allow them in this device’s settings, then try again."
          : "Permission wasn’t granted. You can try again whenever you’re ready.";
        return;
      }
      const { key, manager } = pushSettings ?? await preparePush();
      const existing = await manager.getSubscription();
      // Re-create any stale browser subscription after logout or push service expiry.
      if (existing) await existing.unsubscribe();
      const subscription = await manager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
      await updateDevice("enable", subscription);
      enabled = true;
      status.textContent = "Alerts are enabled on this device.";
    }
  } catch {
    status.textContent = "Couldn’t update phone alerts. Reload the page and try again.";
  } finally {
    renderToggle();
    toggle.disabled = false;
  }
});
