const splitMode = document.getElementById("split-mode");
const exactShares = document.getElementById("exact-shares");
const equalShares = document.getElementById("equal-shares");
const totalInput = document.getElementById("expense-amount");
const shareInputs = exactShares.querySelectorAll("input");
const splitStatus = document.getElementById("split-status");

function readBani(value) {
  const amount = value.trim();
  if (!/^\d{1,9}([.,]\d{1,2})?$/.test(amount)) return NaN;
  const [whole, fraction = ""] = amount.replace(",", ".").split(".");
  return Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
}

function updateSplit() {
  const isExact = splitMode.value === "exact";
  exactShares.hidden = !isExact;
  exactShares.disabled = !isExact;
  equalShares.hidden = isExact;
  equalShares.disabled = isExact;
  if (!isExact) return;

  const total = readBani(totalInput.value);
  let assigned = 0;
  for (const input of shareInputs) {
    assigned += readBani(input.value.trim() || "0");
  }

  const difference = total - assigned;
  if (!Number.isFinite(difference) || total <= 0) {
    splitStatus.textContent = "";
  } else if (difference === 0) {
    splitStatus.textContent = "Shares match the total.";
  } else {
    const amount = (Math.abs(difference) / 100).toFixed(2);
    splitStatus.textContent = difference > 0
      ? `${amount} RON left to assign.`
      : `Shares exceed the total by ${amount} RON.`;
  }
}

splitMode.addEventListener("change", updateSplit);
totalInput.addEventListener("input", updateSplit);
exactShares.addEventListener("input", updateSplit);
updateSplit();
document.getElementById("expense-error")?.focus();
