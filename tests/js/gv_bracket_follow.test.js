'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(
  __dirname, '../../sites/genial-verplant/static/behavior/gv-bracket.js'
), 'utf8');

const MATCHES = [{
  contestants: [
    { team_id: 'team-a', name: 'Alpha' },
    { team_id: 'team-b', name: 'Bravo' }
  ]
}];

function element(className = '') {
  return {
    className, dataset: {}, attributes: {}, listeners: {}, options: [],
    children: [], hidden: false, value: '',
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute(key, value) { this.attributes[key] = value; },
    addEventListener(type, listener) { this.listeners[type] = listener; },
    append(...nodes) {
      this.children.push(...nodes);
      this.options.push(...nodes);
    },
    before() {},
    querySelector: () => null,
    querySelectorAll: () => []
  };
}

function load(ownEntrant, hash = '') {
  const created = [];
  const frames = [];
  const bracket = element();
  bracket.dataset.ownEntrant = ownEntrant;
  bracket.querySelector = (selector) =>
    selector === '.lt-match' ? element() : null;
  const data = { textContent: JSON.stringify({ matches: MATCHES }) };
  const create = () => {
    const node = element();
    created.push(node);
    return node;
  };

  vm.runInNewContext(SOURCE, {
    document: {
      getElementById: (id) =>
        ({ 'bracket-app': bracket, 'bracket-data': data })[id] || null,
      createElement: create,
      createElementNS: create,
      querySelector: () => null,
      addEventListener() {}
    },
    window: {
      location: { hash },
      matchMedia: () => ({ matches: false }),
      requestAnimationFrame: (callback) => frames.push(callback)
    },
    MutationObserver: class { observe() {} },
    Option: function Option(text, value) { return { text, value }; }
  });

  const byClass = (name) => created.find((node) => node.className === name);
  return { follow: byClass('gv-follow'), picker: byClass('gv-pick'), frames };
}

test('an entrant of the tree can follow their team', () => {
  const { follow, picker } = load('team-b');
  assert.equal(follow.hidden, false);
  follow.listeners.click();
  assert.equal(follow.attributes['aria-pressed'], 'true');
  assert.equal(picker.value, 'team-b');
});

test('an entrant who is not in the tree gets no follow button', () => {
  const { follow, picker } = load('team-z');
  assert.equal(follow.hidden, true);
  assert.equal(picker.hidden, false);
  assert.deepEqual(
    picker.options.map((option) => option.value), ['', 'team-a', 'team-b']
  );
});

test('#verfolgen follows the own team only if it is in the tree', () => {
  const inTree = load('team-a', '#verfolgen');
  assert.equal(inTree.picker.value, 'team-a');
  assert.equal(inTree.frames.length, 1);

  const outside = load('team-z', '#verfolgen');
  assert.equal(outside.picker.value, '');
  assert.equal(outside.follow.attributes['aria-pressed'], 'false');
  assert.equal(outside.frames.length, 0);
});
