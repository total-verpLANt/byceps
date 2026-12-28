/* Reload a pizza page, but not while a number is being entered. */
(() => {
  'use strict';

  const PERIOD = 30_000;
  const HOLD = 120_000;

  // Only set while the script runs, so read it here.
  const target = document.currentScript?.dataset.url;

  const field = document.getElementById('gv-pz-number');
  const loaded = Date.now();
  let used = -Infinity;

  if (field) {
    const touch = () => {
      used = Date.now();
    };
    for (const type of ['focus', 'input', 'blur']) {
      field.addEventListener(type, touch);
    }
    // Entered before this script was loaded.
    if (field.value || document.activeElement === field) touch();
  }

  // The hold ends, so that a forgotten entry does not leave the board stale.
  window.setInterval(() => {
    const now = Date.now();
    if (now - loaded < PERIOD || now - used < HOLD) return;
    if (document.querySelector('dialog[open]')) return;

    // A reload could send a form again; the target URL is fetched with GET.
    if (target) {
      window.location.replace(target);
    } else {
      window.location.reload();
    }
  }, 1000);
})();
