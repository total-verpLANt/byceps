'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(
  __dirname,
  '../../sites/genial-verplant/static/behavior/gv-tournament.js'
), 'utf8');

// Selectors the script uses: tag, .class, [attr], :not(.class) and lists.
function matches(element, selector) {
  return selector.split(',').some((part) => {
    const excluded = [...part.matchAll(/:not\(\.([\w-]+)\)/g)];
    if (excluded.some(([, name]) => element.classList.contains(name))) {
      return false;
    }
    const plain = part.replace(/:not\([^)]*\)/g, '').trim();
    const tokens = plain.match(/\[[^\]]+\]|\.[\w-]+|^[a-z]+/g) || [];
    return tokens.every((token) => {
      if (token.startsWith('.')) {
        return element.classList.contains(token.slice(1));
      }
      if (token.startsWith('[')) {
        return element.getAttribute(token.slice(1, -1)) !== null;
      }
      return element.tagName === token.toUpperCase();
    });
  });
}

const camel = (name) => name.replace(/-(\w)/g, (_, c) => c.toUpperCase());

function el(tag, attributes = {}, ...children) {
  const node = {
    tagName: tag.toUpperCase(), attributes: {}, dataset: {}, children: [],
    listeners: {}, parent: null, className: '', hidden: false, value: '',
    textContent: '',
    get parentElement() { return this.parent; },
    get options() { return this.children; },
    setAttribute(key, value) {
      this.attributes[key] = String(value);
      if (key === 'class') this.className = String(value);
      if (key.startsWith('data-')) {
        this.dataset[camel(key.slice(5))] = String(value);
      }
    },
    getAttribute(key) { return this.attributes[key] ?? null; },
    classList: {
      contains: (name) => node.className.split(' ').includes(name),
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
    insert(offset, nodes) {
      const at = this.parent.children.indexOf(this) + offset;
      for (const child of nodes) child.parent = this.parent;
      this.parent.children.splice(at, 0, ...nodes);
    },
    before(...nodes) { this.insert(0, nodes); },
    after(...nodes) { this.insert(1, nodes); },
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
  node.append(...children);
  return node;
}

const text = (tag, className, content) => {
  const node = el(tag, { class: className });
  node.textContent = content;
  return node;
};

const card = (name, status) => el('article', {
  class: 'tournament-card', 'data-status': status
}, text('h3', 'tournament-name', name), text('span', 'gv-state', status));

const BASE = 'https://lan.example/lan-tournaments/';

function page({ search = '', category = 'ALL', cards } = {}) {
  const link = (value) => {
    const attributes = { href: `/lan-tournaments/?category=${value}` };
    if (value === category) attributes['aria-current'] = 'true';
    return el('a', attributes);
  };
  const all = link('ALL');
  const fun = link('fun');
  const filter = el('nav', { class: 'tournament-category-filter' }, all, fun);
  const toolbar = el('div', { class: 'gv-toolbar' },
    el('div', { 'data-gv-tools': '' }), filter);
  const list = el('div', { class: 'main-body-box' },
    ...(cards ?? [card('Double Cup', 'open'), card('Highscore', 'done')]));
  const body = el('body', {}, toolbar, list);
  const location = new URL(search, BASE);
  location.assigned = [];
  location.assign = (url) => location.assigned.push(url);
  const replaced = [];
  const window = {
    location,
    history: {
      state: null,
      replaceState: (state, title, url) => replaced.push(url)
    }
  };
  const document = {
    querySelector: (selector) => body.querySelector(selector),
    querySelectorAll: (selector) => body.querySelectorAll(selector),
    createElement: (tag) => el(tag),
    addEventListener() {}
  };
  function Option(label, value) {
    const option = el('option');
    option.textContent = label;
    option.value = value;
    return option;
  }
  vm.runInNewContext(SOURCE, {
    window, document, Option, URL, URLSearchParams
  });
  const find = (selector) => body.querySelector(selector);
  return {
    all, fun, replaced, location, find,
    input: () => find('input'),
    status: () => find('select'),
    empty: () => find('.gv-search-empty')?.textContent,
    reset: () => find('.gv-quick'),
    shown: () => body.querySelectorAll('.tournament-card:not(.gv-nomatch)')
      .map((node) => node.querySelector('.tournament-name').textContent),
    type(value) {
      this.input().value = value;
      this.input().listeners.input();
    }
  };
}

test('search and status of the URL apply after a page load', () => {
  const list = page({ search: '?category=ALL&q=double&status=open' });
  assert.equal(list.input().value, 'double');
  assert.equal(list.status().value, 'open');
  assert.deepEqual(list.shown(), ['Double Cup']);
  assert.equal(list.empty(), '');
});

test('the category links carry search and status, escaped', () => {
  const list = page();
  list.type('a&b #1');
  const href = new URL(list.fun.getAttribute('href'), BASE);
  assert.equal(href.searchParams.get('category'), 'fun');
  assert.equal(href.searchParams.get('q'), 'a&b #1');
  assert.equal(list.replaced.length, 1);
  assert.equal(
    new URL(list.replaced[0], BASE).searchParams.get('q'), 'a&b #1');
  list.type('');
  assert.equal(
    list.fun.getAttribute('href'), '/lan-tournaments/?category=fun');
});

test('no match shows the message and one reset', () => {
  const list = page({ search: '?q=nothing' });
  assert.equal(list.empty(), 'Kein Turnier gefunden.');
  assert.equal(list.reset().hidden, false);
  list.reset().listeners.click();
  assert.equal(list.empty(), '');
  assert.equal(list.input().value, '');
  assert.equal(list.reset().hidden, true);
  assert.deepEqual(list.location.assigned, []);
  assert.equal(list.replaced.at(-1), '/lan-tournaments/');
});

test('reset leaves the category too', () => {
  const list = page({ search: '?category=fun&q=double', category: 'fun' });
  list.reset().listeners.click();
  assert.deepEqual(
    list.location.assigned, ['/lan-tournaments/?category=ALL']);
});

test('a category without tournaments keeps message and reset', () => {
  const list = page({
    search: '?category=fun&q=double&status=open', category: 'fun', cards: []
  });
  assert.equal(list.input().value, 'double');
  assert.equal(list.status().value, 'open');
  assert.equal(list.empty(), 'Kein Turnier gefunden.');
  assert.equal(list.reset().hidden, false);
});

test('a status that no card has still filters', () => {
  const list = page({ search: '?status=cancelled' });
  assert.equal(list.status().value, 'cancelled');
  assert.deepEqual(list.shown(), []);
});

test('a page without cards and filters stays untouched', () => {
  const list = page({ cards: [] });
  assert.equal(list.input(), null);
});
