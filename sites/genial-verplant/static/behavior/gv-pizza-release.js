/* Ask before a pizza number is released. Without a script the form is sent directly. */
(() => {
  'use strict';

  const dialog = document.querySelector('.gv-pz-ask');
  if (!dialog) return;

  const number = dialog.querySelector('[data-gv-pz-ask-number]');
  const waitText = dialog.querySelector('[data-gv-pz-ask-wait]');
  const readyText = dialog.querySelector('[data-gv-pz-ask-ready]');
  const keep = dialog.querySelector('[data-gv-pz-ask-keep]');
  let form;

  for (const release of document.querySelectorAll('[data-gv-pz-release]')) {
    release.addEventListener('submit', (event) => {
      event.preventDefault();
      form = release;
      const ready = 'ready' in release.dataset;
      number.textContent = release.dataset.number;
      waitText.hidden = ready;
      readyText.hidden = !ready;
      dialog.showModal();
      keep.focus();
    });
  }

  // `submit()` does not fire the submit event, so this does not ask again.
  dialog.querySelector('[data-gv-pz-ask-release]').addEventListener('click', () => form.submit());
  keep.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (event) => {
    if (event.target !== dialog) return;
    const box = dialog.getBoundingClientRect();
    if (
      event.clientX < box.left ||
      event.clientX > box.right ||
      event.clientY < box.top ||
      event.clientY > box.bottom
    ) {
      dialog.close();
    }
  });
})();
