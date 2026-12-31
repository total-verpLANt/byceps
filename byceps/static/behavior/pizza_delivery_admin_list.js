/* Search, selection and questions of the pizza list. Typing never changes data. */
(() => {
  'use strict';

  const search = document.getElementById('pizza-delivery-search');
  if (!search) return;

  const field = search.elements.q;
  const clear = search.querySelector('[data-pizza-clear]');
  const hint = document.getElementById('pizza-delivery-hint');
  const add = document.getElementById('pizza-delivery-add');
  const addButton = add.querySelector('button[type="submit"]');
  const table = document.querySelector('table[data-pizza-delivery-sortable]');
  const noMatch = document.getElementById('pizza-delivery-no-match');
  const selection = document.getElementById('pizza-delivery-selection');
  const dialog = document.querySelector('.pizza-ask');
  const rows = table ? [...table.tBodies[0].rows] : [];

  const fill = (template, key, value) => template.split(`{${key}}`).join(value);
  const getQuery = () => field.value.trim().toUpperCase();
  const findRow = (number) => rows.find((row) => row.dataset.number === number);
  const matchesGuest = (query) =>
    rows.some((row) => row.dataset.guest.toUpperCase().includes(query));
  const getDeliverButton = (row) =>
    row.querySelector('button[form="pizza-delivery-deliver"]');

  function mark(element, query) {
    const text = element.textContent;
    const start = query ? text.toUpperCase().indexOf(query) : -1;
    if (start < 0) {
      element.textContent = text;
      return;
    }
    const end = start + query.length;
    const found = document.createElement('mark');
    found.textContent = text.slice(start, end);
    element.replaceChildren(text.slice(0, start), found, text.slice(end));
  }

  function getHint(query, exact) {
    if (!query) return '';
    if (exact) {
      const key = 'pending' in exact.dataset ? 'deliver' : 'delivered';
      return fill(hint.dataset[key], 'number', exact.dataset.number);
    }
    return matchesGuest(query) ? '' : hint.dataset.add;
  }

  function filter() {
    const query = getQuery();
    const exact = findRow(query);
    let count = 0;

    for (const row of rows) {
      const { number, guest } = row.dataset;
      const matches =
        number.includes(query) || guest.toUpperCase().includes(query);
      row.hidden = !matches;
      if (matches) count++;
      row.querySelectorAll('[data-pizza-mark]').forEach((e) => mark(e, query));
      getDeliverButton(row)?.classList.toggle('color-info', row === exact);
    }

    if (table) {
      table.hidden = !count;
      noMatch.hidden = count > 0;
    }
    clear.hidden = !field.value;
    hint.textContent = getHint(query, exact);

    add.hidden = !query || Boolean(exact);
    add.elements.number.value = query;
    add.querySelector('[data-pizza-add-number]').textContent = query;

    updateSelection();
  }

  function reset() {
    field.value = '';
    filter();
    field.focus();
  }

  field.addEventListener('input', () => {
    // The error belongs to the number that was sent.
    add.querySelector('.pizza-add-error')?.remove();
    add.elements.username.removeAttribute('aria-invalid');
    filter();
  });
  field.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') reset();
  });
  clear.addEventListener('click', reset);

  // Enter only moves to the button. A second Enter presses it.
  search.addEventListener('submit', (event) => {
    event.preventDefault();
    const query = getQuery();
    const exact = findRow(query);
    if (exact) {
      getDeliverButton(exact)?.focus();
    } else if (query && !matchesGuest(query)) {
      addButton.focus();
    }
  });

  // --- questions ---

  let onConfirm;

  function ask({ title, text, label, destructive = false }, callback) {
    const confirmButton = dialog.querySelector('[data-pizza-ask-confirm]');
    dialog.querySelector('h2').textContent = title;
    dialog.querySelector('p').textContent = text;
    confirmButton.textContent = label;
    confirmButton.classList.toggle('is-destructive', destructive);
    confirmButton.classList.toggle('color-info', !destructive);
    onConfirm = callback;
    dialog.showModal();
    dialog.querySelector('[data-pizza-ask-cancel]').focus();
  }

  if (dialog) {
    dialog
      .querySelector('[data-pizza-ask-cancel]')
      .addEventListener('click', () => dialog.close());
    dialog
      .querySelector('[data-pizza-ask-confirm]')
      .addEventListener('click', () => {
        dialog.close();
        onConfirm();
      });
  }

  for (const button of document.querySelectorAll('[data-pizza-method]')) {
    button.addEventListener('click', () => {
      const { pizzaMethod: method, url, title, text, label } = button.dataset;
      const question = {
        title,
        text,
        label: label || button.textContent,
        destructive: method === 'DELETE',
      };
      ask(question, () => {
        // The list shows the message, also if the pizza is already gone.
        fetch(url, { method }).finally(() => {
          window.location.assign(search.action);
        });
      });
    });
  }

  // --- selection ---

  const selectAll = document.querySelector('[data-pizza-delivery-select-all]');
  const boxes = rows
    .map((row) => row.querySelector('.pizza-select input'))
    .filter(Boolean);
  const getSelected = () => boxes.filter((box) => box.checked);

  function updateSelection() {
    if (!selection) return;

    let visibleCount = 0;
    for (const box of boxes) {
      const row = box.closest('tr');
      // Never deliver a pizza that is not visible.
      if (row.hidden) box.checked = false;
      else visibleCount++;
      row.classList.toggle('is-selected', box.checked);
    }

    const count = getSelected().length;
    selectAll.checked = count > 0 && count === visibleCount;
    selectAll.indeterminate = count > 0 && count < visibleCount;
    selectAll.disabled = !visibleCount;

    const button = selection.querySelector('button');
    button.hidden = !count;
    button.textContent = fill(selection.dataset.labelCount, 'count', count);
    selection.querySelector('[data-pizza-pending]').hidden = count > 0;
  }

  if (selection) {
    selectAll.addEventListener('change', () => {
      for (const box of boxes) {
        box.checked = selectAll.checked && !box.closest('tr').hidden;
      }
      updateSelection();
    });

    for (const box of boxes) box.addEventListener('change', updateSelection);

    selection.addEventListener('submit', (event) => {
      event.preventDefault();
      const numbers = getSelected().map((box) => box.value);
      const { titleOne, titleMany, text, label } = selection.dataset;
      const rest = numbers.length - 20;
      const list = numbers.slice(0, 20).join(', ') + (rest > 0 ? `, +${rest}` : '');
      const question = {
        title:
          numbers.length === 1
            ? titleOne
            : fill(titleMany, 'count', numbers.length),
        text: fill(text, 'numbers', list),
        label,
      };
      // `submit()` does not fire the submit event, so this does not ask again.
      ask(question, () => selection.submit());
    });
  }

  // A page from the back/forward cache keeps its search and selection.
  window.addEventListener('pageshow', filter);
  filter();

  // After adding, the new pizza can be delivered at once.
  const added = getQuery() && findRow(getQuery());
  if (added) getDeliverButton(added)?.focus();
})();
