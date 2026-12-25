{
  const editor = document.querySelector("#group-editor");
  let drag;

  editor.addEventListener("pointerdown", event => {
    const handle = event.target.closest("[data-drag]");
    if (!handle || event.button !== 0 || !event.isPrimary) return;
    const row = handle.closest("li");
    drag = { row, pointerId: event.pointerId, y: event.clientY };
    editor.setPointerCapture(event.pointerId);
    row.classList.add("is-dragging");
  });

  editor.addEventListener("pointermove", event => {
    if (!drag || drag.pointerId !== event.pointerId || drag.y === event.clientY) return;
    const movingDown = event.clientY > drag.y;
    drag.y = event.clientY;

    // Follow vertical movement even when the pointer leaves the list sideways.
    // Only cross rows in the direction of travel so a swap cannot undo itself.
    let neighbor = movingDown ? drag.row.nextElementSibling : drag.row.previousElementSibling;
    while (neighbor) {
      const bounds = neighbor.getBoundingClientRect();
      const crossed = movingDown ? drag.y >= bounds.top + 8 : drag.y <= bounds.bottom - 8;
      if (!crossed) break;
      if (movingDown) neighbor.after(drag.row);
      else neighbor.before(drag.row);
      neighbor = movingDown ? drag.row.nextElementSibling : drag.row.previousElementSibling;
    }
  });

  editor.addEventListener("lostpointercapture", event => {
    if (drag?.pointerId !== event.pointerId) return;
    drag.row.classList.remove("is-dragging");
    drag = null;
  });

  editor.addEventListener("click", event => {
    const button = event.target.closest("[data-move]");
    if (!button) return;
    const row = button.closest("li");
    if (button.dataset.move === "up") row.previousElementSibling?.before(row);
    else row.nextElementSibling?.after(row);
    button.focus();
  });
}
