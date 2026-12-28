/* Dialogs, unsaved changes and preview of the projector screens (admin). */
(() => {
  'use strict';

  // --- dialogs ---

  function openDialog(dialog) {
    dialog.showModal();
    dialog.querySelector('input[type="text"]')?.select();
  }

  for (const button of document.querySelectorAll('[data-ltp-dialog]')) {
    const dialog = document.getElementById(button.dataset.ltpDialog);
    button.addEventListener('click', () => {
      dialog.querySelector('form').reset();
      openDialog(dialog);
    });
  }

  for (const button of document.querySelectorAll('[data-ltp-close]')) {
    button.addEventListener('click', () => button.closest('dialog').close());
  }

  // The server sends a refused dialog open; only a script can make it modal.
  const refused = document.querySelector('[data-ltp-reopen]');
  if (refused) {
    refused.close();
    openDialog(refused);
  }

  // --- public address and preview ---

  const copy = document.querySelector('[data-ltp-copy]');
  if (copy) {
    const label = copy.textContent;
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(copy.dataset.ltpCopy);
        copy.textContent = copy.dataset.copied;
      } catch {
        copy.textContent = copy.dataset.failed;
      }
      setTimeout(() => {
        copy.textContent = label;
      }, 2000);
    });
  }

  const preview = document.querySelector('[data-ltp-preview]');
  if (preview) {
    const frame = preview.querySelector('iframe');
    new ResizeObserver(() => {
      frame.style.transform = `scale(${preview.clientWidth / frame.width})`;
    }).observe(preview);
  }

  // --- unsaved changes ---

  const form = document.querySelector('[data-ltp-settings]');
  if (!form) return;

  const bar = form.querySelector('[data-ltp-save]');
  const status = bar.querySelector('[role="status"]');
  const save = bar.querySelector('button');
  const discard = bar.querySelector('[data-ltp-discard]');
  const question = document.getElementById('ltp-dialog-discard');

  const read = () => new URLSearchParams(new FormData(form)).toString();
  const saved = 'ltpUnsaved' in form.dataset ? null : read();
  const isUnsaved = () => read() !== saved;
  let isLeaving = false;

  function update() {
    const unsaved = isUnsaved();
    const text = unsaved ? bar.dataset.unsaved : bar.dataset.saved;
    if (status.textContent !== text) status.textContent = text;
    bar.classList.toggle('is-unsaved', unsaved);
    save.disabled = !unsaved;
    discard.hidden = !unsaved;
  }

  form.addEventListener('input', update);
  form.addEventListener('change', update);
  update();

  const leave = (url) => {
    isLeaving = true;
    window.location.assign(url);
  };

  discard.addEventListener('click', (event) => {
    event.preventDefault();
    leave(discard.href);
  });

  let target;
  for (const link of document.querySelectorAll('.ltp-list a')) {
    link.addEventListener('click', (event) => {
      const newTab = event.ctrlKey || event.metaKey || event.shiftKey;
      if (newTab || !isUnsaved()) return;
      event.preventDefault();
      target = link.href;
      question.showModal();
    });
  }
  question
    .querySelector('[data-ltp-confirm-discard]')
    .addEventListener('click', () => leave(target));

  // Every other way off the page: the browser asks.
  form.addEventListener('submit', () => {
    isLeaving = true;
  });
  document
    .querySelector('#ltp-dialog-delete form')
    .addEventListener('submit', () => {
      isLeaving = true;
    });
  window.addEventListener('beforeunload', (event) => {
    if (!isLeaving && isUnsaved()) event.preventDefault();
  });
  window.addEventListener('pageshow', () => {
    isLeaving = false;
    update();
  });
})();
