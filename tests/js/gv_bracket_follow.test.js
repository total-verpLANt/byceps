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

function load(ownEntrant, hash = '', globals = {}) {
  const created = [];
  const listeners = {};
  const frames = [];
  const bracket = element();
  bracket.dataset.ownEntrant = ownEntrant;
  const scrolls = [];
  const record = (options) => scrolls.push(options.behavior);
  const card = { ...element(), scrollIntoView: record };
  const scroller = {
    scrollWidth: 500,
    clientWidth: 100,
    scrollLeft: 0,
    scrollTo: record,
    closest: () => null,
    getBoundingClientRect: () => ({ left: 0 }),
    querySelectorAll: () => [
      { getBoundingClientRect: () => ({ left: 300 }) }
    ]
  };
  bracket.querySelector = (selector) =>
    selector.startsWith('.lt-match') ? card : null;
  bracket.querySelectorAll = (selector) =>
    selector === '.lt-bracket-scroll' ? [scroller] : [];
  const data = { textContent: JSON.stringify({ matches: MATCHES }) };
  const create = () => {
    const node = element();
    created.push(node);
    return node;
  };

  vm.runInNewContext(SOURCE, {
    AbortController,
    document: {
      body: element(),
      getElementById: (id) =>
        ({ 'bracket-app': bracket, 'bracket-data': data })[id] || null,
      createElement: create,
      createElementNS: create,
      querySelector: () => null,
      addEventListener(type, listener) { listeners[type] = listener; }
    },
    window: {
      location: { hash },
      matchMedia: () => ({ matches: false }),
      requestAnimationFrame: (callback) => frames.push(callback),
      ...globals
    },
    MutationObserver: class { observe() {} },
    Option: function Option(text, value) { return { text, value }; }
  });

  const byClass = (name) => created.findLast((node) => node.className === name);
  const steps = created.filter((node) => node.className === 'gv-step');
  return {
    get follow() { return byClass('gv-follow'); },
    get picker() { return byClass('gv-pick'); },
    frames,
    scrolls,
    swap: () => listeners['lt:swap'](),
    step: () => steps.forEach((button) => button.listeners.click())
  };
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

test('swapped content keeps the followed team and does not jump', () => {
  const page = load('team-a', '#verfolgen');
  const { picker } = page;
  picker.value = 'team-b';
  picker.listeners.change();

  page.swap();

  assert.notEqual(page.picker, picker);
  assert.equal(page.picker.value, 'team-b');
  assert.equal(page.frames.length, 1);
});

// #verfolgen scrolls on load, the round buttons scroll on a click.
function behaviors({ frames, scrolls, step }) {
  frames.forEach((callback) => callback());
  step();
  return scrolls;
}

const system = (matches) => ({ matchMedia: () => ({ matches }) });

test('the motion switch is read at every scroll', () => {
  const gvMotion = { reduced: false };
  const tree = load('team-a', '#verfolgen', { ...system(true), gvMotion });
  // Changed after the script has loaded.
  gvMotion.reduced = true;
  assert.deepEqual(behaviors(tree), ['auto', 'auto']);
  gvMotion.reduced = false;
  tree.step();
  assert.equal(tree.scrolls.at(-1), 'smooth');
});

test('the system setting counts only without the shell script', () => {
  const stored = load('team-a', '#verfolgen', {
    ...system(true),
    gvMotion: { reduced: false }
  });
  assert.deepEqual(behaviors(stored), ['smooth', 'smooth']);
  for (const [matches, expected] of [[true, 'auto'], [false, 'smooth']]) {
    const tree = load('team-a', '#verfolgen', system(matches));
    assert.deepEqual(behaviors(tree), [expected, expected]);
  }
});
