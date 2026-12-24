document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("[data-payment-info]").forEach((trigger) => {
    const dialog = document.getElementById(trigger.dataset.paymentInfo);
    if (!dialog) return;
    trigger.addEventListener("click", () => dialog.showModal());
    dialog.querySelector(".dialog-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
  });
});
