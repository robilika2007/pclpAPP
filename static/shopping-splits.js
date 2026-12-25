for (const editor of document.querySelectorAll("[data-item-split]")) {
  const method = editor.querySelector("select");
  function showSelectedMethod() {
    for (const fields of editor.querySelectorAll("[data-method]")) {
      fields.hidden = fields.disabled = fields.dataset.method !== method.value;
    }
  }
  method.addEventListener("change", showSelectedMethod);
  showSelectedMethod();
}
