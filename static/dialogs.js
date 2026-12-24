for (const trigger of document.querySelectorAll("[data-open-dialog]")) {
  const dialog = document.getElementById(trigger.dataset.openDialog);
  trigger.addEventListener("click", () => {
    dialog.showModal();
    dialog.addEventListener("close", () => trigger.focus({ preventScroll: true }), { once: true });
  });
}

for (const dialog of document.querySelectorAll(".dashboard-dialog")) {
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.querySelector("[data-close-dialog]").addEventListener("click", () => dialog.close());
}
