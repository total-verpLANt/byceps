'use strict';

// Steps, steppers and the order summary of the shop. The server decides
// prices, stock and validity; this script only displays.

(() => {
  const KEY = 'gv-shop';
  const STEPS = ['quantity', 'address', 'check'];
  // All amounts are integer cents.
  const total = (lines) =>
    lines.reduce((sum, line) => sum + line.quantity * line.cents, 0);

  const includedTax = (cents, rate) => Math.round(cents - cents / (1 + rate));

  // The largest allowed quantity not above the value; `options` ascend.
  const clamp = (value, options) => {
    const number = Number(value);
    let result = options[0] ?? 0;
    if (Number.isNaN(number)) return result;
    for (const option of options) {
      if (option <= number) result = option;
    }
    return result;
  };

  // Saved quantities of the given products; anything else is dropped.
  const parseSaved = (raw, ids) => {
    let data;
    try {
      data = JSON.parse(raw);
    } catch {
      return {};
    }
    if (!data || typeof data !== 'object') return {};
    const result = {};
    for (const id of ids) {
      if (Object.hasOwn(data, id) && typeof data[id] === 'number') {
        result[id] = data[id];
      }
    }
    return result;
  };

  window.gvShop = { total, includedTax, clamp, parseSaved };

  const root = document.querySelector('[data-gv-shop]');
  if (!root) return;

  const all = (selector, scope = root) =>
    Array.from(scope.querySelectorAll(selector));
  const one = (selector, scope = root) => scope.querySelector(selector);
  const isOrder = root.dataset.gvShop === 'order';

  // The server formats item prices in the user's locale; sums must match.
  const currency = { style: 'currency', currency: 'EUR' };
  const formatter = () => {
    const tag = (root.dataset.gvLocale || '').split('.')[0].replace(/_/g, '-');
    try {
      return new Intl.NumberFormat(tag || 'de-DE', currency);
    } catch {
      return new Intl.NumberFormat('de-DE', currency);
    }
  };
  const euro = formatter();
  const money = (cents) => euro.format(cents / 100);

  // storage, which may be missing or throw

  const store = (quantities) => {
    try {
      if (Object.keys(quantities).length) {
        window.sessionStorage.setItem(KEY, JSON.stringify(quantities));
      } else {
        window.sessionStorage.removeItem(KEY);
      }
    } catch {
      // no storage: the choice lasts until the page is left
    }
  };
  const load = () => {
    try {
      return window.sessionStorage.getItem(KEY);
    } catch {
      return null;
    }
  };

  // product rows

  const rows = all('[data-gv-product]').map((row) => {
    const control = one('[data-gv-quantity]', row);
    let options = [];
    if (control?.options) {
      options = Array.from(control.options, (option) => Number(option.value));
    } else if (control) {
      const min = Number(control.min) || 0;
      const max = Math.max(min, Number(control.max) || 0);
      options = Array.from({ length: max - min + 1 }, (_, i) => min + i);
    }
    const rate = Number(row.dataset.gvTax);
    return {
      id: row.dataset.gvProduct,
      name: row.dataset.gvName,
      note: row.dataset.gvNote || '',
      cents: Number(row.dataset.gvCents) || 0,
      rate: rate >= 0 ? rate : 0,
      rateLabel: row.dataset.gvTaxLabel,
      fixed: Number(row.dataset.gvFixed) || 0,
      control,
      options,
      minus: one('[data-gv-minus]', row),
      plus: one('[data-gv-plus]', row)
    };
  });

  const chosen = (row) =>
    row.control ? clamp(row.control.value, row.options) : 0;
  const lines = () =>
    rows
      .map((row) => ({ ...row, quantity: row.fixed || chosen(row) }))
      .filter((line) => line.quantity > 0);
  const anythingChosen = () => rows.some((row) => chosen(row) > 0);

  // order summary

  const summary = one('[data-gv-summary]');
  const fill = (template, texts) => {
    const node = template.content.firstElementChild.cloneNode(true);
    for (const [selector, text] of Object.entries(texts)) {
      const target = one(selector, node);
      target.textContent = text;
      target.hidden = !text;
    }
    return node;
  };

  const hint = document.createElement('p');
  hint.className = 'gv-shop-hint';
  hint.setAttribute('aria-live', 'polite');

  const render = () => {
    const current = lines();
    one('[data-gv-lines]').replaceChildren(
      ...current.map((line) =>
        fill(one('[data-gv-line-template]'), {
          '[data-gv-line-name]': `${line.quantity} × ${line.name}`,
          '[data-gv-line-note]': line.note,
          '[data-gv-line-sum]': money(total([line]))
        })
      )
    );
    one('[data-gv-total]').textContent = money(total(current));
    const rates = new Map();
    for (const line of current) {
      const group = rates.get(line.rateLabel) || { rate: line.rate, lines: [] };
      group.lines.push(line);
      rates.set(line.rateLabel, group);
    }
    one('[data-gv-taxes]').replaceChildren(
      ...Array.from(rates, ([label, group]) => {
        const node = one('[data-gv-tax-template]')
          .content.firstElementChild.cloneNode(true);
        const tax = includedTax(total(group.lines), group.rate);
        node.textContent = `Enthaltene MwSt. (${label}) · ${money(tax)}`;
        return node;
      })
    );
    const items = one('[data-gv-items]');
    if (items) {
      items.textContent = current
        .map((line) => `${line.quantity} × ${line.name}`)
        .join(', ');
    }
    for (const row of rows) {
      if (!row.control) continue;
      const quantity = chosen(row);
      row.minus.disabled = quantity <= row.options[0];
      row.plus.disabled = quantity >= row.options[row.options.length - 1];
    }
    if (anythingChosen()) hint.textContent = '';
  };

  const changed = () => {
    const quantities = {};
    for (const row of rows) {
      const quantity = chosen(row);
      if (quantity > 0) quantities[row.id] = quantity;
    }
    store(quantities);
    render();
  };

  // Values the server rendered, as after an error, win over saved ones.
  const serverValues =
    Boolean(one('.invalid')) || rows.some((row) => chosen(row) > 0);
  const saved = serverValues
    ? {}
    : parseSaved(load(), rows.filter((row) => row.control).map((row) => row.id));

  for (const row of rows) {
    if (!row.control) continue;
    if (Object.hasOwn(saved, row.id)) {
      row.control.value = String(clamp(saved[row.id], row.options));
    }
    const step = (direction) => {
      const index = row.options.indexOf(chosen(row)) + direction;
      if (index < 0 || index >= row.options.length) return;
      row.control.value = String(row.options[index]);
      changed();
    };
    row.minus.addEventListener('click', () => step(-1));
    row.plus.addEventListener('click', () => step(1));
    row.minus.hidden = false;
    row.plus.hidden = false;
    row.control.addEventListener('input', changed);
    row.control.addEventListener('change', () => {
      row.control.value = String(chosen(row));
      changed();
    });
  }

  summary.hidden = false;
  // The browser restores form values only after this script has run.
  window.addEventListener('pageshow', render);
  render();

  if (!isOrder) return;

  // address

  const fields = all('input', one('[data-gv-step="address"]'));
  const field = (name) =>
    fields.find((input) => input.name === name)?.value.trim() || '';

  const problem = (input) => {
    // Count characters as the server does, not UTF-16 units.
    const length = Array.from(input.value).length;
    if (!input.value.trim()) return 'Bitte ausfüllen.';
    if (input.minLength > 0 && length < input.minLength) {
      return `Mindestens ${input.minLength} Zeichen.`;
    }
    if (input.maxLength > 0 && length > input.maxLength) {
      return `Höchstens ${input.maxLength} Zeichen.`;
    }
    return '';
  };

  const mark = (input, message) => {
    const block = input.closest('.form-control-block');
    one('.form-errors', block)?.remove();
    block.classList.toggle('invalid', Boolean(message));
    if (!message) {
      input.removeAttribute('aria-invalid');
      input.removeAttribute('aria-describedby');
      return;
    }
    const list = document.createElement('ol');
    list.className = 'form-errors';
    list.id = `${input.id}-error`;
    // Same shape as the errors the server renders.
    const item = document.createElement('li');
    const label = document.createElement('strong');
    label.textContent = 'Fehler: ';
    const text = document.createElement('span');
    text.textContent = message;
    item.append(label, text);
    list.append(item);
    block.append(list);
    input.setAttribute('aria-invalid', 'true');
    input.setAttribute('aria-describedby', list.id);
  };

  const invalidFields = () =>
    fields.filter((input) => input.name !== 'company' && problem(input));

  for (const input of fields) {
    input.addEventListener('input', () => {
      if (input.getAttribute('aria-invalid') && !problem(input)) {
        mark(input, '');
      }
    });
  }

  // steps

  const sections = all('[data-gv-step]');
  const section = (name) => one(`[data-gv-step="${name}"]`);
  let current = 'quantity';

  const show = (name) => {
    current = name;
    if (name === 'check') {
      const place = `${field('postal_code')} ${field('city')}`;
      one('[data-gv-address]').textContent = [
        field('company'),
        `${field('first_name')} ${field('last_name')}`,
        field('street'),
        `${place}, ${field('country')}`
      ].filter(Boolean).join('\n');
    }
    for (const step of sections) step.hidden = step.dataset.gvStep !== name;
    for (const button of all('[data-gv-for-step]')) {
      button.hidden = button.dataset.gvForStep !== name;
    }
    const title = document.querySelector('.gv-band-title');
    if (title) title.textContent = section(name).dataset.gvTitle;
  };

  // Shows the wanted step, or the first one before it that is not complete.
  const go = (wanted, push = true) => {
    let target = STEPS.includes(wanted) ? wanted : 'quantity';
    let focus = null;
    hint.textContent = '';
    if (target !== 'quantity' && !anythingChosen()) {
      target = 'quantity';
      hint.textContent = 'Bitte wähle zuerst mindestens 1 Artikel.';
      focus = rows.find((row) => row.control)?.control;
    } else if (target === 'check') {
      for (const input of fields) {
        if (input.name !== 'company') mark(input, problem(input));
      }
      [focus] = invalidFields();
      if (focus) target = 'address';
    }
    const moved = target !== current;
    show(target);
    if (moved && push) window.history.pushState({ gvShop: target }, '');
    if (focus) {
      focus.focus();
    } else if (moved) {
      section(target).focus({ preventScroll: true });
      document.querySelector('.gv-band')?.scrollIntoView();
    }
  };

  one('[data-gv-for-step="quantity"]').before(hint);
  for (const button of all('[data-gv-next]')) {
    button.addEventListener('click', () => go(button.dataset.gvNext));
  }
  for (const button of all('[data-gv-to]')) {
    button.hidden = false;
    button.addEventListener('click', () => go(button.dataset.gvTo));
  }
  window.addEventListener('popstate', (event) => {
    if (event.state?.gvShop) go(event.state.gvShop, false);
  });

  // This listener is added before the one of common.js, which disables the
  // button on every submit, so it can keep that one from running.
  root.addEventListener('submit', (event) => {
    const ready =
      current === 'check' && anythingChosen() && !invalidFields().length;
    if (!ready) {
      event.preventDefault();
      event.stopImmediatePropagation();
      go(STEPS[STEPS.indexOf(current) + 1] || 'check');
      return;
    }
    store({});
  });

  const invalid = one('.invalid');
  show(invalid?.closest('[data-gv-step]')?.dataset.gvStep || 'quantity');
  window.history.replaceState({ gvShop: current }, '');
})();
