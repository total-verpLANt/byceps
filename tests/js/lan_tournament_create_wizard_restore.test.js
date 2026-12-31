// Restoring a session of the creation wizard, run with `node --test` against a
// small fake DOM (the repo ships no jsdom).
'use strict';

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const BEHAVIOR = path.join(__dirname, '../../byceps/static/behavior');
const SOURCES = [
  'lan_tournament_create_wizard_rules.js',
  'lan_tournament_create_wizard.js',
].map((name) => fs.readFileSync(path.join(BEHAVIOR, name), 'utf8'));

const COMPOUND = /([a-z][\w-]*)|\.([\w-]+)|#([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]/gi;

function matchesCompound(node, compound) {
  return Array.from(compound.matchAll(COMPOUND)).every(
    ([, tag, cls, id, attr, value]) => {
      if (tag) return node.tagName === tag.toUpperCase();
      if (cls) return node.classList.contains(cls);
      if (id) return node.getAttribute('id') === id;
      return node.hasAttribute(attr) &&
        (value === undefined || node.getAttribute(attr) === value);
    }
  );
}

function matchesSelector(node, selector) {
  return selector.split(',').some((alternative) => {
    const parts = alternative.trim().split(/[\s>]+/);
    if (!matchesCompound(node, parts.pop())) return false;
    for (let up = node.parentNode; up && parts.length; up = up.parentNode) {
      if (up.tagName && matchesCompound(up, parts[parts.length - 1])) {
        parts.pop();
      }
    }
    return parts.length === 0;
  });
}

class Node {
  constructor(tagName, text) {
    this.tagName = tagName;
    this.nodeType = tagName ? 1 : 3;
    this.nodeValue = tagName ? null : String(text);
    this.childNodes = [];
    this.parentNode = null;
    this.attrs = {};
    this.style = {};
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.classList = {
      contains: (name) => this.className.split(' ').includes(name),
      add: (...names) => names.forEach((n) => this.classList.toggle(n, true)),
      remove: (...names) => names.forEach((n) => this.classList.toggle(n, false)),
      toggle: (name, force) => {
        const names = new Set(this.className.split(' ').filter(Boolean));
        const on = force === undefined ? !names.has(name) : !!force;
        names[on ? 'add' : 'delete'](name);
        this.className = Array.from(names).join(' ');
      },
    };
  }
  get className() { return this.attrs.class || ''; }
  set className(value) { this.attrs.class = value; }
  get id() { return this.attrs.id || ''; }
  set id(value) { this.attrs.id = value; }
  get name() { return this.attrs.name || ''; }
  get type() { return this.attrs.type || ''; }
  set type(value) { this.attrs.type = value; }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get options() { return this.querySelectorAll('option'); }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get nextSibling() {
    const all = this.parentNode ? this.parentNode.childNodes : [];
    return all[all.indexOf(this) + 1] || null;
  }
  get textContent() {
    return this.nodeType === 3
      ? this.nodeValue
      : this.childNodes.map((n) => n.textContent).join('');
  }
  set textContent(value) {
    this.childNodes = [];
    if (value !== '') this.appendChild(new Node(null, value));
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  hasAttribute(name) { return name in this.attrs; }
  removeAttribute(name) { delete this.attrs[name]; }
  insertBefore(child, before) {
    if (child.tagName === '#FRAGMENT') {
      child.childNodes.slice().forEach((n) => this.insertBefore(n, before));
      return child;
    }
    if (child.parentNode) child.parentNode.removeChild(child);
    const at = before ? this.childNodes.indexOf(before) : -1;
    this.childNodes.splice(at < 0 ? this.childNodes.length : at, 0, child);
    child.parentNode = this;
    return child;
  }
  appendChild(child) { return this.insertBefore(child, null); }
  removeChild(child) {
    this.childNodes.splice(this.childNodes.indexOf(child), 1);
    child.parentNode = null;
    return child;
  }
  querySelectorAll(selector) {
    const found = [];
    const walk = (node) => node.children.forEach((child) => {
      if (matchesSelector(child, selector)) found.push(child);
      walk(child);
    });
    walk(this);
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  matches(selector) { return matchesSelector(this, selector); }
  closest(selector) {
    for (let node = this; node && node.tagName; node = node.parentNode) {
      if (node.matches(selector)) return node;
    }
    return null;
  }
  addEventListener() {}
  dispatchEvent() {}
  focus() {}
}

function h(tag, attrs, ...children) {
  const node = new Node(tag.toUpperCase());
  Object.entries(attrs).forEach(([name, value]) => {
    node.setAttribute(name, value);
    if (name === 'value') node.value = value;
  });
  children.forEach((child) => node.appendChild(child));
  return node;
}

function restore(stored) {
  const input = (name, attrs) => h('input', {type: 'text', name, ...attrs});
  const pointTable = input('point_table');
  const preview = h('div', {'data-wiz-preview': ''});
  const review = h('div', {'data-wiz-review': ''});
  const steps = Array.from({length: 7}, (_, i) =>
    h('section', {'data-wiz-step': String(i)}));
  const category = h('select', {name: 'category'});
  category.selectedOptions = [];
  steps[0].appendChild(category);
  steps[2].appendChild(input('game_format'));
  steps[2].appendChild(input('contestant_type'));
  steps[3].appendChild(input('group_size_min'));
  steps[3].appendChild(input('group_size_max'));
  steps[3].appendChild(pointTable);
  steps[3].appendChild(preview);
  steps[6].appendChild(review);
  const form = h('form', {'data-lt-wizard': ''},
    ...steps,
    h('div', {'data-wiz-nav': ''}),
    h('button', {type: 'submit', 'data-wiz-submit': ''}));
  const config = h('script', {id: 'lt-create-wizard-config'});
  config.textContent = JSON.stringify({sessionKey: 'wiz'});
  const body = h('body', {},
    h('div', {}, h('div', {class: 'lt-wiz-layout'}, form)), config);

  const document = {
    readyState: 'complete',
    querySelector: (selector) => body.querySelector(selector),
    querySelectorAll: (selector) => body.querySelectorAll(selector),
    getElementById: (id) => body.querySelector('#' + id),
    createElement: (tag) => new Node(tag.toUpperCase()),
    createElementNS: (ns, tag) => new Node(tag.toUpperCase()),
    createTextNode: (text) => new Node(null, text),
    createDocumentFragment: () => new Node('#FRAGMENT'),
    addEventListener() {},
    dispatchEvent() {},
  };
  const store = new Map([['wiz', JSON.stringify(stored)]]);
  const sandbox = vm.createContext({
    document, URLSearchParams, setTimeout, clearTimeout,
    CustomEvent: class {},
    location: {search: ''},
    sessionStorage: {
      getItem: (key) => store.get(key) || null,
      setItem: (key, value) => store.set(key, value),
      removeItem: (key) => store.delete(key),
    },
    addEventListener() {},
  });
  sandbox.window = sandbox;
  SOURCES.forEach((source) => vm.runInContext(source, sandbox));

  return {pointTable, preview, review, store};
}

test('a restored session shows its point table', () => {
  const page = restore({
    steps: 7,
    step: 6,
    visited: {},
    seen: {},
    values: {
      game_format: 'FREE_FOR_ALL',
      contestant_type: 'SOLO',
      group_size_min: '2',
      group_size_max: '4',
      point_table: '10, 8, 6',
    },
  });

  assert.strictEqual(page.pointTable.value, '10, 8, 6');
  assert.deepStrictEqual(
    page.preview.querySelectorAll('td.number').map((td) => td.textContent),
    ['10', '8', '6', '0']
  );
  assert.deepStrictEqual(
    page.review.querySelectorAll('.ptl b').map((b) => b.parentNode.textContent),
    ['1. 10', '2. 8', '3. 6']
  );
  assert.strictEqual(
    JSON.parse(page.store.get('wiz')).values.point_table,
    '10, 8, 6'
  );
});
