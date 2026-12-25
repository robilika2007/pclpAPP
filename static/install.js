const installButton = document.querySelector("#install-app");
const installStatus = document.querySelector("#install-status");
const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone;

if (standalone) {
  const remember = document.querySelector('input[name="remember_device"]');
  if (remember) remember.checked = true;
}

if (installButton) {
  let installPrompt;
  if (standalone) document.querySelector("#install-panel").hidden = true;
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    installPrompt = event;
  });
  window.addEventListener("appinstalled", () => {
    document.querySelector("#install-panel").hidden = true;
  });
  installButton.addEventListener("click", async () => {
    if (installPrompt) {
      const prompt = installPrompt;
      installPrompt = null;
      await prompt.prompt();
      return;
    }
    const apple = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    installStatus.textContent = apple
      ? "In Safari, tap Share, then Add to Home Screen and Add."
      : "Open your browser menu and choose Install app or Add to Home screen.";
  });
}
