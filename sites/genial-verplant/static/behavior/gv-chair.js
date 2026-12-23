(() => {
  'use strict';

  document.querySelectorAll('[data-gv-chair]').forEach((form) => {
    const radios = [...form.querySelectorAll('input[type="radio"]')];
    const save = form.querySelector('[type="submit"]');
    const reset = form.querySelector('[data-gv-chair-reset]');
    const status = form.querySelector('[aria-live]');
    const saved = status.textContent;

    const changed = () =>
      radios.find((r) => r.checked && r.value !== form.dataset.current);

    const update = () => {
      save.disabled = !changed();
      status.textContent = changed() ? 'Noch nicht gespeichert.' : saved;
    };

    // Reload only on success; a login redirect counts as a failure.
    const send = async (url) => {
      save.disabled = true;
      if (reset) reset.disabled = true;
      status.textContent = 'Wird gespeichert …';
      try {
        const response = await fetch(url, { method: 'POST' });
        if (response.ok && !response.redirected) {
          window.location.reload();
          return;
        }
      } catch {
        // Reported below, like an error response.
      }
      save.disabled = !changed();
      if (reset) reset.disabled = false;
      status.textContent =
        'Speichern fehlgeschlagen. Bitte lade die Seite neu und versuche es noch einmal.';
    };

    radios.forEach((radio) => radio.addEventListener('change', update));
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const radio = changed();
      if (radio) send(radio.dataset.url);
    });
    if (reset) reset.addEventListener('click', () => send(reset.dataset.url));
    update();
  });
})();
