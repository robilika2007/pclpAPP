const phoneLayout = matchMedia("(max-width: 640px)");
const tabletLayout = matchMedia("(max-width: 900px)");
const categories = document.querySelectorAll("details.category");
const chosenCategories = new Set();

function revealCategory(target) {
  for (let details = target?.closest("details"); details; details = details.parentElement.closest("details")) {
    details.open = true;
    chosenCategories.add(details);
  }
}

function applyCategoryDefaults() {
  for (const category of categories) {
    if (chosenCategories.has(category)) continue;
    const rule = category.dataset.collapse;
    category.open = !(rule === "always" || (rule === "phone" && phoneLayout.matches)
      || (rule === "tablet" && tabletLayout.matches));
  }
}

function revealHash() {
  revealCategory(document.getElementById(location.hash.slice(1)));
}

for (const category of categories) {
  category.querySelector("summary").addEventListener("click", () => chosenCategories.add(category));
}
for (const link of document.querySelectorAll('a[href^="#"]')) {
  link.addEventListener("click", () => revealCategory(document.getElementById(link.hash.slice(1))));
}
revealCategory(document.getElementById("expense-error"));
revealHash();
applyCategoryDefaults();
window.addEventListener("hashchange", revealHash);
phoneLayout.addEventListener("change", applyCategoryDefaults);
tabletLayout.addEventListener("change", applyCategoryDefaults);
