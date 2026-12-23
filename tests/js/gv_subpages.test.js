'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(
  __dirname, '../../sites/genial-verplant/static/behavior/gv-site.js'
), 'utf8');

// Selectors the script uses: tag, .class, [attr], [attr="v"], [attr^="v"],
// lists, and a run of these on one element.
function matches(element, selector) {
  return selector.split(',').some((part) => {
    const tokens = part.trim().match(/\[[^\]]+\]|\.[\w-]+|^[a-z]+/g) || [];
    return tokens.every((token) => {
      if (token.startsWith('.')) {
        return element.className.split(' ').includes(token.slice(1));
      }
      if (!token.startsWith('[')) return element.tagName === token.toUpperCase();
      const [, name, operator, value] =
        token.match(/^\[([\w-]+)(?:(\^?=)"([^"]*)")?\]$/);
      const actual = element.getAttribute(name);
      if (actual === null) return false;
      if (!operator) return true;
      return operator === '=' ? actual === value : actual.startsWith(value);
    });
  });
}

const camel = (name) => name.replace(/-(\w)/g, (_, c) => c.toUpperCase());

function el(tag, attributes = {}, ...children) {
  const node = {
    tagName: tag.toUpperCase(), attributes: {}, dataset: {}, children: [],
    listeners: {}, parent: null, className: '', hidden: false,
    checked: false, open: false, value: '', textContent: '',
    classList: {
      add: (name) => { node.className = `${node.className} ${name}`.trim(); },
      contains: (name) => node.className.split(' ').includes(name)
    },
    setAttribute(key, value) {
      this.attributes[key] = String(value);
      if (key === 'class') this.className = String(value);
      if (key === 'id') this.id = String(value);
      if (key.startsWith('data-')) {
        this.dataset[camel(key.slice(5))] = String(value);
      }
    },
    getAttribute(key) {
      if (key === 'hidden') return this.hidden ? '' : null;
      if (key === 'href' && this.href) return this.href;
      return this.attributes[key] ?? null;
    },
    addEventListener(type, listener) { this.listeners[type] = listener; },
    append(...nodes) {
      for (const child of nodes) {
        child.parent = this;
        this.children.push(child);
      }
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
    }
  };
  for (const [key, value] of Object.entries(attributes)) {
    node.setAttribute(key, value);
  }
  for (const child of children) {
    if (typeof child === 'string') node.textContent += child;
    else node.append(child);
  }
  return node;
}

function load(body, { storage = new Map(), hash = '' } = {}) {
  const assigned = [];
  const replaced = [];
  const listeners = {};
  const document = {
    body,
    documentElement: el('html'),
    querySelectorAll: (selector) => body.querySelectorAll(selector),
    querySelector: (selector) => body.querySelector(selector),
    getElementById: (id) => body.querySelector(`[id="${id}"]`),
    createElement: (tag) => el(tag),
    addEventListener() {},
    dispatchEvent() {}
  };
  const window = {
    location: {
      href: 'https://lan.example/dashboard', origin: 'https://lan.example',
      hostname: 'lan.example', pathname: '/dashboard', hash,
      assign: (url) => assigned.push(url)
    },
    history: { replaceState: (state, title, url) => replaced.push(url) },
    addEventListener(type, listener) { listeners[type] = listener; },
    localStorage: {
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value)
    }
  };
  vm.runInNewContext(SOURCE, { window, document, URL, CustomEvent: class {} });
  return { assigned, replaced, storage, window, listeners };
}

const click = (node) => node.listeners.click();

function gotoSelect(wrapper) {
  const select = el('select', { 'data-gv-goto': '' });
  const label = el('label', { class: wrapper }, select);
  label.hidden = true;
  const { assigned } = load(el('body', {}, label));
  const choose = (value) => {
    select.value = value;
    select.listeners.change();
  };
  return { label, assigned, choose };
}

for (const wrapper of ['gv-account-switch', 'gv-area-switch']) {
  test(`the ${wrapper} is shown and goes to a page of the site`, () => {
    const { label, assigned, choose } = gotoSelect(wrapper);
    assert.equal(label.hidden, false);
    choose('/tickets/mine');
    assert.deepEqual(assigned, ['https://lan.example/tickets/mine']);
  });
}

test('data-gv-goto refuses a foreign origin and an empty value', () => {
  const { assigned, choose } = gotoSelect('gv-area-switch');
  for (const value of [
    '', 'https://evil.example/', '//evil.example/x', '/\\evil.example',
    'javascript:alert(1)', 'data:text/html,x', 'http://lan.example/'
  ]) {
    choose(value);
  }
  assert.deepEqual(assigned, []);
});

function contents() {
  const link = (id, text) => el('a', { href: `#${id}` }, text);
  const toc = el('nav', { class: 'gv-toc' },
    el('details', {}, link('agb-i', ' § I '), link('agb-ii', '§ II')));
  const sections = ['agb-i', 'agb-ii'].map(
    (id) => el('section', {}, el('h2', { id }))
  );
  const scrolled = [];
  for (const section of sections) {
    const heading = section.children[0];
    heading.scrollIntoView = () => scrolled.push(heading.id);
  }
  const { replaced } = load(el('body', {}, toc, ...sections));
  return { toc, sections, scrolled, replaced };
}

test('the contents list gets a select of its sections', () => {
  const { toc, scrolled, replaced } = contents();
  const select = toc.querySelector('select');
  assert.equal(toc.classList.contains('gv-toc-ready'), true);
  assert.equal(toc.querySelector('label').textContent, 'Inhalt');
  assert.deepEqual(
    select.children.map((option) => [option.value, option.textContent]),
    [['', 'Abschnitt auswählen'], ['#agb-i', '§ I'], ['#agb-ii', '§ II']]
  );
  select.value = '#agb-ii';
  select.listeners.change();
  select.value = '';
  select.listeners.change();
  assert.deepEqual(scrolled, ['agb-ii']);
  assert.deepEqual(replaced, ['#agb-ii']);
});

test('every section ends with a link back to the contents', () => {
  const { toc, sections } = contents();
  for (const section of sections) {
    const up = section.children.at(-1);
    assert.equal(up.className, 'gv-toc-up');
    assert.equal(up.href, `#${toc.id}`);
    assert.equal(up.textContent, 'Zum Inhalt');
  }
});

test('the age filter hides the other rows of its section', () => {
  const buttons = ['all', '6', '12'].map(
    (value) => el('button', { 'data-gv-filter': value })
  );
  const tools = el('div', { class: 'gv-tools' }, ...buttons);
  tools.hidden = true;
  const rows = ['6', '12'].map((usk) => el('div', { 'data-gv-usk': usk }));
  const outside = el('div', { 'data-gv-usk': '6' });
  load(el('body', {}, el('section', {}, tools, ...rows), outside));
  assert.equal(tools.hidden, false);

  click(buttons[2]);
  assert.deepEqual(rows.map((row) => row.hidden), [true, false]);
  assert.equal(outside.hidden, false);
  assert.deepEqual(
    buttons.map((button) => button.getAttribute('aria-pressed')),
    ['false', 'false', 'true']
  );

  click(buttons[0]);
  assert.deepEqual(rows.map((row) => row.hidden), [false, false]);
});

function packing(storage) {
  const item = (text) => {
    const input = el('input', { type: 'checkbox' });
    el('label', {}, input, text);
    return input;
  };
  const pc = [item('Headset'), item('Maus'), item('Tastatur')];
  const console_ = [item('Headset'), item('Controller')];
  const own = [item('Kopfkissen')];
  const wrap = (attributes, boxes) =>
    el('div', attributes, ...boxes.map((input) => input.parent));
  const pcPanel = wrap({ 'data-gv-for': 'pc' }, pc);
  const consolePanel = wrap({ 'data-gv-for': 'konsole' }, console_);
  const buttons = ['pc', 'konsole'].map(
    (device) => el('button', { 'data-gv-device': device })
  );
  const tally = el('b', { 'data-gv-tally': '' });
  const progress = el('progress');
  const list = el('div', { 'data-gv-checklist': 'gv-gn-packliste' },
    el('div', { class: 'gv-tools' }, ...buttons, tally),
    progress, pcPanel, consolePanel, wrap({}, own));
  const state = load(el('body', {}, list), { storage });
  const tick = (input) => {
    input.checked = true;
    list.listeners.change({ target: Object.assign(input, { type: 'checkbox' }) });
  };
  return {
    pc, console_, own, pcPanel, consolePanel, buttons, tally, progress, tick,
    storage: state.storage
  };
}

test('the device choice counts visible boxes only', () => {
  const list = packing();
  assert.deepEqual(
    [list.pcPanel.hidden, list.consolePanel.hidden], [false, true]
  );
  assert.equal(list.tally.textContent, '0 von 4 eingepackt');

  list.tick(list.pc[1]);
  assert.equal(list.tally.textContent, '1 von 4 eingepackt');

  click(list.buttons[1]);
  assert.deepEqual(
    [list.pcPanel.hidden, list.consolePanel.hidden], [true, false]
  );
  assert.equal(list.tally.textContent, '0 von 3 eingepackt');
  assert.equal(list.progress.max, 3);
  assert.equal(list.buttons[1].getAttribute('aria-pressed'), 'true');
});

test('the storage keeps its key and every tick, shown or not', () => {
  const list = packing();
  list.tick(list.pc[1]);
  click(list.buttons[1]);
  list.tick(list.own[0]);
  assert.deepEqual(
    JSON.parse(list.storage.get('gv-checklist-gv-gn-packliste')),
    ['Maus', 'Kopfkissen']
  );
});

test('a thing on both device lists is ticked on both', () => {
  const list = packing();
  list.tick(list.pc[0]);
  assert.equal(list.console_[0].checked, true);
});

test('one button opens and closes all details of its section', () => {
  const button = el('button', {
    'data-gv-open-all': 'Alle Paragraphen schließen'
  }, 'Alle Paragraphen öffnen');
  button.hidden = true;
  const folds = [el('details'), el('details')];
  const other = el('details');
  load(el('body', {}, el('section', {}, button, ...folds), other));
  assert.equal(button.hidden, false);

  folds[0].open = true;
  click(button);
  assert.deepEqual(folds.map((fold) => fold.open), [true, true]);
  assert.equal(button.textContent, 'Alle Paragraphen schließen');
  assert.equal(other.open, false);

  click(button);
  assert.deepEqual(folds.map((fold) => fold.open), [false, false]);
  assert.equal(button.textContent, 'Alle Paragraphen öffnen');
});

test('a link to a closed fold or its summary opens only that fold', () => {
  const folds = ['a', 'b', 'c'].map((name) =>
    el('details', { id: name }, el('summary', { id: `${name}-title` })));
  const scrolled = [];
  for (const node of folds.flatMap((fold) => [fold, ...fold.children])) {
    node.scrollIntoView = () => scrolled.push(node.getAttribute('id'));
  }
  const page = load(el('body', {}, ...folds), { hash: '#a' });
  assert.deepEqual(folds.map((fold) => fold.open), [true, false, false]);

  page.window.location.hash = '#b-title';
  page.listeners.hashchange();
  assert.deepEqual(folds.map((fold) => fold.open), [true, true, false]);

  page.window.location.hash = '#unknown';
  page.listeners.hashchange();
  assert.deepEqual(scrolled, ['a', 'b-title']);
});
