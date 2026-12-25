const initialItems = 5;
const pageSize = 10;

for (const [index, list] of [...document.querySelectorAll("[data-paged-list]")].entries()) {
  const items = [...list.children];
  if (items.length <= initialItems) continue;

  list.id ||= `paged-list-${index}`;
  for (const item of items.slice(initialItems)) item.hidden = true;

  const footer = document.createElement("div");
  footer.className = "list-pagination";
  function makeButton(label) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button secondary";
    button.textContent = label;
    button.setAttribute("aria-label", `${label} ${list.dataset.pagedList}`);
    button.setAttribute("aria-controls", list.id);
    return button;
  }
  const more = makeButton("Show more");
  const less = makeButton("Show less");

  const count = document.createElement("span");
  count.setAttribute("role", "status");
  count.setAttribute("aria-atomic", "true");
  footer.append(more, less, count);
  list.after(footer);

  let visible = initialItems;
  function updateCount() {
    count.textContent = `${visible} of ${items.length}`;
    more.hidden = visible === items.length;
    less.hidden = visible === initialItems;
  }
  updateCount();

  more.addEventListener("click", () => {
    const firstNewItem = items[visible];
    const next = Math.min(visible + pageSize, items.length);
    for (const item of items.slice(visible, next)) {
      item.classList.add("list-reveal");
      item.hidden = false;
    }
    visible = next;
    const focusable = "a[href], button, summary";
    const focusTarget = firstNewItem.matches(focusable)
      ? firstNewItem
      : firstNewItem.querySelector(focusable) || firstNewItem;
    if (focusTarget === firstNewItem && !focusTarget.matches(focusable)) focusTarget.tabIndex = -1;
    focusTarget.focus();
    updateCount();
  });

  less.addEventListener("click", () => {
    for (const item of items.slice(initialItems, visible)) item.hidden = true;
    visible = initialItems;
    updateCount();
    more.focus();
  });
}
