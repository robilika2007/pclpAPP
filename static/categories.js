const tabletLayout = matchMedia("(max-width: 900px)");
const groupPicker = document.querySelector('details.category[data-collapse="tablet"]');
const sectionNav = document.querySelector("[data-section-nav]");
const sectionLinks = [...(sectionNav?.querySelectorAll('a[href^="#"]') ?? [])];
const sections = [...document.querySelectorAll("[data-group-section]")];

function revealSection(target) {
  const active = target?.closest("[data-group-section]") ?? sections[0];
  for (const section of sections) section.hidden = section !== active;
  for (const link of sectionLinks) {
    if (link.hash.slice(1) === active.id) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
  for (let details = target?.closest("details"); details; details = details.parentElement.closest("details")) {
    details.open = true;
  }
}

function revealHash() {
  revealSection(document.getElementById(location.hash.slice(1)));
}

if (groupPicker) {
  let pickerUsed = false;
  const applyDefault = () => {
    if (!pickerUsed) groupPicker.open = !tabletLayout.matches;
  };
  groupPicker.querySelector("summary").addEventListener("click", () => { pickerUsed = true; });
  tabletLayout.addEventListener("change", applyDefault);
  applyDefault();
}

for (const link of document.querySelectorAll('a[href^="#"]')) {
  link.addEventListener("click", event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    revealSection(document.getElementById(link.hash.slice(1)));
    if (sectionLinks.includes(link)) {
      event.preventDefault();
      if (location.hash !== link.hash) history.pushState(null, "", link.hash);
    }
  });
}

revealHash();
window.addEventListener("hashchange", revealHash);

let pendingCorrection;
document.addEventListener("submit", event => {
  if (event.defaultPrevented || !event.target.matches("[data-correction-form]")) return;
  if (pendingCorrection) {
    event.preventDefault();
    return;
  }
  pendingCorrection = event.target.closest(".activity-row, .payment-entry");
  pendingCorrection.classList.add("correction-pending");
});

window.addEventListener("pageshow", () => {
  pendingCorrection?.classList.remove("correction-pending");
  pendingCorrection = null;
});
