const splitMode = document.getElementById("split-mode");
const splitFields = document.querySelectorAll("[data-split-mode]");
const totalInput = document.getElementById("expense-amount");
const splitStatus = document.getElementById("split-status");

function readBani(value) {
  const amount = value.trim();
  if (!/^\d{1,9}([.,]\d{1,2})?$/.test(amount)) return NaN;
  const [whole, fraction = ""] = amount.replace(",", ".").split(".");
  return Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
}

function updateSplit() {
  const mode = splitMode.value;
  for (const fieldset of splitFields) {
    const active = fieldset.dataset.splitMode === mode;
    fieldset.hidden = !active;
    fieldset.disabled = !active;
  }
  splitStatus.textContent = "";
  if (mode === "equal") return;

  const fieldset = document.querySelector("[data-split-mode]:not([hidden])");
  let assigned = 0;
  for (const input of fieldset.querySelectorAll("input")) {
    const value = input.value.trim() || "0";
    if (mode === "weighted") {
      if (!/^\d{1,9}$/.test(value)) return;
      assigned += Number(value);
    } else {
      assigned += readBani(value);
    }
  }

  if (mode === "weighted") {
    splitStatus.textContent = `${assigned} total shares.`;
    return;
  }

  const total = mode === "percent" ? 10000 : readBani(totalInput.value);
  const unit = mode === "percent" ? "%" : " RON";
  const difference = total - assigned;
  if (!Number.isFinite(difference) || total <= 0) {
    splitStatus.textContent = "";
  } else if (difference === 0) {
    splitStatus.textContent = mode === "percent" ? "Percentages add up to 100%." : "Shares match the total.";
  } else {
    const amount = (Math.abs(difference) / 100).toFixed(2);
    splitStatus.textContent = difference > 0
      ? `${amount}${unit} left to assign.`
      : `The split exceeds the total by ${amount}${unit}.`;
  }
}

splitMode.addEventListener("change", updateSplit);
totalInput.addEventListener("input", updateSplit);
for (const fieldset of splitFields) fieldset.addEventListener("input", updateSplit);
updateSplit();
document.getElementById("expense-error")?.focus();
