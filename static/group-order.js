{
  const editor = document.querySelector("#group-editor");
  const motion = matchMedia("(prefers-reduced-motion: no-preference)");
  const animations = new WeakMap();
  let drag;

  const canAnimate = () => motion.matches && typeof editor.animate === "function";

  function animateShift(row, distance) {
    if (!canAnimate() || !distance) return;
    animations.set(row, row.animate([
      { transform: `translateY(${distance}px)` },
      { transform: "none" },
    ], { duration: 170, easing: "cubic-bezier(.2, .75, .3, 1)" }));
  }

  function reorder(move, heldRow) {
    if (!canAnimate()) {
      move();
      return;
    }

    // Measure visual positions first so rapid swaps carry on from the current frame.
    const positions = [...editor.children].filter(row => row !== heldRow)
      .map(row => [row, row.getBoundingClientRect().top]);
    move();
    for (const [row, before] of positions) {
      animations.get(row)?.cancel();
      animateShift(row, before - row.getBoundingClientRect().top);
    }
  }

  function rowTop(row) {
    return editor.getBoundingClientRect().top + row.offsetTop;
  }

  editor.addEventListener("pointerdown", event => {
    const handle = event.target.closest("[data-drag]");
    if (drag || !handle || event.button !== 0 || !event.isPrimary) return;
    const row = handle.closest("li");
    const gripOffset = event.clientY - row.getBoundingClientRect().top;
    animations.get(row)?.cancel();
    const shift = canAnimate() ? event.clientY - gripOffset - rowTop(row) : 0;
    drag = { row, pointerId: event.pointerId, y: event.clientY, gripOffset, shift };
    editor.setPointerCapture(event.pointerId);
    row.classList.add("is-dragging");
    if (shift) row.style.translate = `0 ${shift}px`;
  });

  editor.addEventListener("pointermove", event => {
    if (!drag || drag.pointerId !== event.pointerId || drag.y === event.clientY) return;
    const movingDown = event.clientY > drag.y;
    drag.y = event.clientY;

    // Follow vertical movement even when the pointer leaves the list sideways.
    // Only cross rows in the direction of travel so a swap cannot undo itself.
    const neighborOf = () => movingDown ? drag.row.nextElementSibling : drag.row.previousElementSibling;
    const crossed = row => row && (movingDown
      ? drag.y >= rowTop(row) + 8
      : drag.y <= rowTop(row) + row.offsetHeight - 8);
    if (crossed(neighborOf())) {
      reorder(() => {
        let neighbor = neighborOf();
        while (crossed(neighbor)) {
          if (movingDown) neighbor.after(drag.row);
          else neighbor.before(drag.row);
          neighbor = neighborOf();
        }
      }, drag.row);
    }

    drag.shift = canAnimate() ? drag.y - drag.gripOffset - rowTop(drag.row) : 0;
    drag.row.style.translate = drag.shift ? `0 ${drag.shift}px` : "";
  });

  editor.addEventListener("lostpointercapture", event => {
    if (drag?.pointerId !== event.pointerId) return;
    drag.row.classList.remove("is-dragging");
    drag.row.style.translate = "";
    animateShift(drag.row, drag.shift);
    drag = null;
  });

  editor.addEventListener("click", event => {
    const button = event.target.closest("[data-move]");
    if (!button) return;
    const row = button.closest("li");
    const up = button.dataset.move === "up";
    const neighbor = up ? row.previousElementSibling : row.nextElementSibling;
    if (!neighbor) return;
    reorder(() => up ? neighbor.before(row) : neighbor.after(row));
    button.focus();
  });
}
