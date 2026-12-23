'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(
  __dirname, '../../sites/genial-verplant/static/behavior/gv-shop.js'
), 'utf8');

const camel = (name) => name.replace(/-(\w)/g, (_, c) => c.toUpperCase());

// Selectors the script uses: tag, .class and [attr] or [attr="v"].
function matches(element, selector) {
  const tokens = selector.match(/\[[^\]]+\]|\.[\w-]+|^[a-z]+/g) || [];
  return tokens.every((token) => {
    if (token.startsWith('.')) {
      return element.className.split(' ').includes(token.slice(1));
    }
    if (!token.startsWith('[')) return element.tagName === token.toUpperCase();
    const [, name, value] = token.match(/^\[([\w-]+)(?:="([^"]*)")?\]$/);
    const actual = element.attributes[name] ?? null;
    return actual !== null && (value === undefined || actual === value);
  });
}

function el(tag, attributes = {}, ...children) {
  const node = {
    tagName: tag.toUpperCase(), attributes: {}, dataset: {}, children: [],
    listeners: {}, parent: null, className: '', hidden: false, value: '',
    textContent: '', disabled: false, focused: false,
    setAttribute(key, value) {
      this.attributes[key] = String(value);
      if (key === 'class') this.className = String(value);
      if (key.startsWith('data-')) {
        this.dataset[camel(key.slice(5))] = String(value);
      }
      if (['name', 'value', 'min', 'max', 'type'].includes(key)) {
        this[key] = String(value);
      }
    },
    getAttribute(key) { return this.attributes[key] ?? null; },
    removeAttribute(key) { delete this.attributes[key]; },
    classList: {
      toggle(name, on) {
        const names = node.className.split(' ').filter((n) => n && n !== name);
        node.className = [...names, ...(on ? [name] : [])].join(' ');
      }
    },
    addEventListener(type, listener) { this.listeners[type] = listener; },
    append(...nodes) {
      for (const child of nodes) {
        child.parent = this;
        this.children.push(child);
      }
    },
    before(sibling) {
      sibling.parent = this.parent;
      this.parent.children.splice(
        this.parent.children.indexOf(this), 0, sibling
      );
    },
    replaceChildren(...nodes) {
      this.children = [];
      this.append(...nodes);
    },
    remove() {
      this.parent.children.splice(this.parent.children.indexOf(this), 1);
    },
    cloneNode() {
      const copy = el(this.tagName.toLowerCase(), { ...this.attributes });
      copy.append(...this.children.map((child) => child.cloneNode()));
      return copy;
    },
    closest(selector) {
      let current = this;
      while (current && !matches(current, selector)) current = current.parent;
      return current;
    },
    querySelectorAll(selector) {
      return this.children.flatMap((child) => [
        ...(matches(child, selector) ? [child] : []),
        ...child.querySelectorAll(selector)
      ]);
    },
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    },
    focus() { this.focused = true; },
    scrollIntoView() {}
  };
  for (const [key, value] of Object.entries(attributes)) {
    node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

function template(attribute, content) {
  const node = el('template', { [attribute]: '' });
  node.content = { firstElementChild: content };
  return node;
}

function productRow(id, selected = 0) {
  const select = el('select', { 'data-gv-quantity': '' });
  select.options = [0, 1, 2, 3].map((n) => ({ value: String(n) }));
  select.value = String(selected);
  return el('div', {
    'data-gv-product': id, 'data-gv-name': 'Ticket', 'data-gv-cents': '3500',
    'data-gv-tax': '0.19', 'data-gv-tax-label': '19,0 %'
  },
  el('button', { 'data-gv-minus': '' }),
  select,
  el('button', { 'data-gv-plus': '' }));
}

const ADDRESS = {
  company: '', first_name: 'Alex', last_name: 'Muster', street: 'Weg 5',
  postal_code: '26919', city: 'Brake', country: 'Deutschland'
};

function shop({
  saved, selected = 0, storage, address = {}, invalid, locale
} = {}) {
  const data = new Map();
  if (saved !== undefined) data.set('gv-shop', saved);
  const sessionStorage = storage || {
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value),
    removeItem: (key) => data.delete(key)
  };

  const fields = Object.entries({ ...ADDRESS, ...address }).map(
    ([name, value]) => {
      const input = el('input', { name, value });
      input.minLength = name === 'postal_code' ? 4 : 2;
      input.maxLength = -1;
      return el('div', { class: 'form-control-block' }, input);
    }
  );
  const next = (step) => el('button', {
    'data-gv-next': step, 'data-gv-for-step': step === 'address'
      ? 'quantity' : 'address'
  });
  const row = productRow('a', selected);
  if (invalid === 'address') fields[5].className += ' invalid';
  const root = el('form', { 'data-gv-shop': 'order' },
    el('section', { 'data-gv-step': 'quantity', 'data-gv-title': 'Q' }, row),
    el('section', { 'data-gv-step': 'address', 'data-gv-title': 'A' },
      ...fields),
    el('section', { 'data-gv-step': 'check', 'data-gv-title': 'C' },
      el('p', { 'data-gv-address': '' }),
      el('small', { 'data-gv-items': '' })),
    el('section', {},
      el('div', { 'data-gv-summary': '' },
        el('div', { 'data-gv-lines': '' }),
        el('strong', { 'data-gv-total': '' }),
        el('div', { 'data-gv-taxes': '' })),
      template('data-gv-line-template', el('div', {},
        el('span', { 'data-gv-line-name': '' }),
        el('small', { 'data-gv-line-note': '' }),
        el('b', { 'data-gv-line-sum': '' }))),
      template('data-gv-tax-template', el('p')),
      next('address'), next('check'),
      el('button', { 'data-gv-for-step': 'check', type: 'submit' })));
  if (locale !== undefined) root.setAttribute('data-gv-locale', locale);
  const page = el('body', {}, root);
  const pushed = [];
  const listeners = {};
  const window = {
    sessionStorage,
    history: {
      pushState: (state) => pushed.push(state.gvShop),
      replaceState() {}
    },
    addEventListener(type, listener) { listeners[type] = listener; }
  };
  const document = {
    querySelector: (selector) => page.querySelector(selector),
    createElement: (tag) => el(tag)
  };
  vm.runInNewContext(SOURCE, { window, document, Intl });

  const find = (selector) => root.querySelector(selector);
  const submit = () => {
    const event = { prevented: false, stopped: false,
      preventDefault() { this.prevented = true; },
      stopImmediatePropagation() { this.stopped = true; } };
    root.listeners.submit(event);
    return event;
  };
  return {
    data, find, pushed, row, submit,
    popstate: (state) => listeners.popstate({ state }),
    select: row.querySelector('[data-gv-quantity]'),
    total: () => find('[data-gv-total]').textContent.replace(/\s/g, ' '),
    steps: () => root.querySelectorAll('[data-gv-step]')
      .filter((step) => !step.hidden).map((step) => step.dataset.gvStep),
    press: (selector) => find(selector).listeners.click()
  };
}

function pure() {
  const window = {};
  vm.runInNewContext(SOURCE, {
    window, Intl, document: { querySelector: () => null }
  });
  return window.gvShop;
}

// Values made inside the vm have their own prototypes.
const plain = (value) => JSON.parse(JSON.stringify(value));

test('the total is a sum of integer cents', () => {
  const { total } = pure();
  assert.equal(total([]), 0);
  assert.equal(total([
    { quantity: 3, cents: 1010 }, { quantity: 1, cents: 5 }
  ]), 3035);
});

test('the included tax is rounded to cents', () => {
  const { includedTax } = pure();
  assert.equal(includedTax(3500, 0.19), 559);
  assert.equal(includedTax(1000, 0.07), 65);
  assert.equal(includedTax(3000, 0), 0);
});

test('clamp keeps a value inside the options', () => {
  const { clamp } = pure();
  const options = [0, 1, 2, 3];
  for (const [value, expected] of [
    [2, 2], ['3', 3], [-5, 0], [1e308, 3], [Infinity, 3], [1.7, 1],
    ['abc', 0], [NaN, 0], ['', 0]
  ]) {
    assert.equal(clamp(value, options), expected, String(value));
  }
});

test('only numbers of products on the page are restored', () => {
  const { parseSaved } = pure();
  const raw = JSON.stringify({ a: 2, b: '3', gone: 1, __proto__: 5 });
  assert.deepEqual(plain(parseSaved(raw, ['a', 'b', 'c'])), { a: 2 });
  for (const broken of ['{', 'null', '7', '"a"', '', null, undefined]) {
    assert.deepEqual(plain(parseSaved(broken, ['a'])), {}, String(broken));
  }
});

test('a saved quantity is restored and clamped', () => {
  assert.equal(shop({ saved: '{"a":2}' }).total(), '70,00 €');
  assert.equal(shop({ saved: '{"a":999}' }).select.value, '3');
  assert.equal(shop({ saved: '{"a":-4}' }).select.value, '0');
});

test('the sums use the number format of the server', () => {
  for (const [locale, expected] of [
    ['en', '€70.00'], ['de', '70,00 €'], ['de_DE.UTF-8', '70,00 €'],
    ['', '70,00 €'], ['not a locale', '70,00 €']
  ]) {
    assert.equal(shop({ selected: 2, locale }).total(), expected, locale);
  }
});

test('values from the server win over the saved ones', () => {
  assert.equal(shop({ saved: '{"a":2}', selected: 1 }).select.value, '1');
  const failed = shop({ saved: '{"a":2}', invalid: 'address' });
  assert.equal(failed.select.value, '0');
  assert.deepEqual(failed.steps(), ['address']);
});

test('broken or throwing storage does not break the page', () => {
  assert.equal(shop({ saved: '{broken' }).total(), '0,00 €');
  const fail = () => { throw new Error('denied'); };
  const page = shop({
    storage: { getItem: fail, setItem: fail, removeItem: fail }
  });
  page.press('[data-gv-plus]');
  assert.equal(page.total(), '35,00 €');
  assert.deepEqual(page.steps(), ['quantity']);
});

test('the quantity is saved by product', () => {
  const page = shop();
  page.press('[data-gv-plus]');
  assert.equal(page.data.get('gv-shop'), '{"a":1}');
  page.press('[data-gv-minus]');
  assert.equal(page.data.has('gv-shop'), false);
});

test('an empty order stays at the quantity and says why', () => {
  const page = shop();
  page.press('[data-gv-next="address"]');
  assert.deepEqual(page.steps(), ['quantity']);
  const hint = page.find('.gv-shop-hint');
  assert.equal(hint.getAttribute('aria-live'), 'polite');
  assert.match(hint.textContent, /mindestens 1/);
  assert.equal(page.select.focused, true);
});

test('an early submit goes on and keeps other listeners out', () => {
  const page = shop({ selected: 1 });
  for (const step of ['address', 'check']) {
    const event = page.submit();
    assert.equal(event.prevented, true);
    assert.equal(event.stopped, true);
    assert.deepEqual(page.steps(), [step]);
  }
  assert.deepEqual(page.pushed, ['address', 'check']);
});

test('the submit of the check step passes and clears the storage', () => {
  const page = shop({ saved: '{"a":1}' });
  page.submit();
  page.submit();
  const event = page.submit();
  assert.equal(event.prevented, false);
  assert.equal(event.stopped, false);
  assert.equal(page.data.has('gv-shop'), false);
});

test('a short field keeps the address step and is marked', () => {
  for (const address of [
    { postal_code: '123' }, { city: '  ' }, { first_name: 'A' }
  ]) {
    const page = shop({ selected: 1, address });
    page.press('[data-gv-next="address"]');
    page.press('[data-gv-next="check"]');
    assert.deepEqual(page.steps(), ['address'], JSON.stringify(address));
    const [name] = Object.keys(address);
    const input = page.find(`[name="${name}"]`)
      || page.find('input[aria-invalid="true"]');
    assert.equal(input.name, name);
    assert.equal(input.focused, true);
    assert.equal(input.parent.className.includes('invalid'), true);
  }
});

test('the check step lists the address and the items', () => {
  const page = shop({ selected: 2 });
  page.press('[data-gv-next="address"]');
  page.press('[data-gv-next="check"]');
  assert.equal(page.find('[data-gv-address]').textContent,
    'Alex Muster\nWeg 5\n26919 Brake, Deutschland');
  assert.equal(page.find('[data-gv-items]').textContent, '2 × Ticket');
});

test('a popstate without a shop state keeps the step', () => {
  const page = shop({ selected: 1 });
  for (const step of ['address', 'check']) {
    page.press(`[data-gv-next="${step}"]`);
    page.popstate(null);
    assert.deepEqual(page.steps(), [step]);
  }
});

test('a popstate with a shop state goes back and pushes nothing', () => {
  const page = shop({ selected: 1 });
  page.press('[data-gv-next="address"]');
  page.popstate({ gvShop: 'quantity' });
  assert.deepEqual(page.steps(), ['quantity']);
  assert.deepEqual(page.pushed, ['address']);
});
