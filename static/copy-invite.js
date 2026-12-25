document.getElementById("copy-invite").addEventListener("click", async () => {
  const field = document.getElementById("invite-link");
  const status = document.getElementById("copy-status");
  try {
    await navigator.clipboard.writeText(field.value);
    status.textContent = "Link copied.";
  } catch {
    field.focus();
    field.select();
    status.textContent = document.execCommand("copy") ? "Link copied." : "Link selected. Choose Copy.";
  }
});
