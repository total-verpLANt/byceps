'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(
  path.join(__dirname, '../../byceps/static/behavior/lan_tournament_user_search.js'),
  'utf8'
);

function element(properties) {
  const listeners = {};
  const attributes = {};
  return Object.assign(
    {
      children: [],
      dataset: {},
      hidden: false,
      classList: { add() {} },
      setAttribute: (name, value) => (attributes[name] = String(value)),
      getAttribute: (name) => (name in attributes ? attributes[name] : null),
      removeAttribute(name) {
        delete attributes[name];
        if (name === 'name') this.name = '';
      },
      hasAttribute: (name) => name in attributes,
      addEventListener: (type, fn) => (listeners[type] ||= []).push(fn),
      appendChild(child) {
        this.children.push(child);
      },
      append(...nodes) {
        this.children.push(...nodes);
      },
      replaceChildren(...nodes) {
        this.children = nodes;
      },
      getBoundingClientRect: () => ({ top: 0, bottom: 0 }),
      fire(type, event = {}) {
        for (const fn of listeners[type] || []) {
          fn({ preventDefault() {}, ...event });
        }
      },
    },
    properties
  );
}

// One search field with two people; `mode` is the value of `data-user-search`.
function load({ mode = '', filtered = false, invalid = false } = {}) {
  const form = element({
    submits: 0,
    requestSubmit() {
      this.submits++;
      this.fire('submit');
    },
  });
  const created = [];
  const input = element({ form, value: '', name: 'username' });
  input.parentNode = element({});
  input.focus = () => input.fire('focus');
  if (invalid) input.setAttribute('aria-invalid', 'true');
  const datalist = {
    id: 'people',
    options: [
      { value: 'Anna', dataset: {} },
      { value: 'Zoe', dataset: { meta: '#1' } },
    ],
  };
  const root = element({ dataset: { userSearch: mode, empty: 'none' } });
  root.querySelector = (selector) => (selector === 'input' ? input : datalist);
  if (filtered) root.setAttribute('data-filtered', '');

  const document = {
    activeElement: null,
    querySelectorAll: () => [root],
    createElement: (tag) => {
      const node = element({ tag });
      created.push(node);
      return node;
    },
    createElementNS: () => element({}),
  };
  vm.runInNewContext(source, {
    document,
    window: element({}),
    setTimeout: (fn) => fn(),
  });

  const find = (className) => created.find((n) => n.className === className);
  const popup = find('user-search-popup');
  const list = find('user-search-list');
  return {
    form,
    input,
    popup,
    clear: find('user-search-clear'),
    option: (i) => list.children[i],
    key: (key) => input.fire('keydown', { key }),
  };
}

test('fill mode: a click fills the field, the next Enter submits', () => {
  const page = load({ mode: 'fill' });
  page.input.fire('focus');
  page.option(1).fire('click');

  assert.strictEqual(page.input.value, 'Zoe');
  assert.strictEqual(page.popup.hidden, true);
  assert.strictEqual(page.form.submits, 0);

  page.key('Enter');
  assert.strictEqual(page.form.submits, 1);
});

test('fill mode: Enter on an option fills, a second Enter submits', () => {
  const page = load({ mode: 'fill' });
  page.input.fire('focus');
  page.key('ArrowDown');
  page.key('Enter');

  assert.strictEqual(page.input.value, 'Anna');
  assert.strictEqual(page.popup.hidden, true);
  assert.strictEqual(page.form.submits, 0);

  page.key('Enter');
  assert.strictEqual(page.form.submits, 1);
});

test('fill mode: an empty field is sent and clearing does not submit', () => {
  const page = load({ mode: 'fill', filtered: true });
  page.clear.fire('click');
  assert.strictEqual(page.form.submits, 0);

  let nameAtSubmit;
  page.form.addEventListener('submit', () => (nameAtSubmit = page.input.name));
  page.key('Enter');
  assert.strictEqual(nameAtSubmit, 'username');
});

test('fill mode: a rejected name keeps the list closed until typing', () => {
  const page = load({ mode: 'fill', invalid: true });
  page.input.fire('focus');
  assert.strictEqual(page.popup.hidden, true);

  page.input.fire('input');
  assert.strictEqual(page.popup.hidden, false);
});

test('filter mode: a click and Enter on an option submit', () => {
  const page = load();
  page.input.fire('focus');
  page.option(1).fire('click');
  assert.strictEqual(page.form.submits, 1);

  page.input.value = '';
  page.input.fire('focus');
  page.key('ArrowDown');
  page.key('Enter');
  assert.strictEqual(page.input.value, 'Anna');
  assert.strictEqual(page.form.submits, 2);
});

test('filter mode: an empty search loses its name, clearing submits', () => {
  const page = load({ filtered: true });
  let removed = false;
  const remove = page.input.removeAttribute;
  page.input.removeAttribute = function (name) {
    removed ||= name === 'name';
    remove.call(this, name);
  };
  page.clear.fire('click');

  assert.strictEqual(page.form.submits, 1);
  assert.strictEqual(removed, true);
  assert.strictEqual(page.input.name, 'username');
});
