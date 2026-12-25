// Mobile keyboards may resize the visual viewport without resizing the page.
const visibleViewport = window.visualViewport;
if (visibleViewport) {
  const fitSheet = () => {
    const zoomed = visibleViewport.scale !== 1;
    const style = document.documentElement.style;
    style.setProperty("--sheet-height", zoomed ? "" : `${visibleViewport.height}px`);
    const inset = Math.max(0, window.innerHeight - visibleViewport.height - visibleViewport.offsetTop);
    style.setProperty("--sheet-bottom", zoomed ? "" : `${inset}px`);
  };
  visibleViewport.addEventListener("resize", fitSheet);
  visibleViewport.addEventListener("scroll", fitSheet);
  fitSheet();
}

for (const trigger of document.querySelectorAll("[data-open-dialog]")) {
  const dialog = document.getElementById(trigger.dataset.openDialog);
  const open = event => {
    dialog.showModal();
    if (event?.pointerType !== "touch" && matchMedia("(pointer: fine)").matches) {
      dialog.querySelector("[data-dialog-initial-focus]")?.focus();
    }
    dialog.addEventListener("close", () => trigger.focus({ preventScroll: true }), { once: true });
  };
  trigger.addEventListener("click", open);
  if (dialog.hasAttribute("data-show-on-load")) open();
}

for (const dialog of document.querySelectorAll(".dashboard-dialog")) {
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented || event.target.closest("dialog") !== dialog) return;
    event.preventDefault();
    dialog.close();
  });
  dialog.querySelector("[data-close-dialog]").addEventListener("click", () => dialog.close());
}
