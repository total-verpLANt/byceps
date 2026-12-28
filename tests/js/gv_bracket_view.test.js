'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(
  __dirname, '../../sites/genial-verplant/static/behavior/gv-bracket.js'
), 'utf8');

const ALL_VIEWS = ['full', 'winners', 'losers', 'top8'];
const SIDES = {
  full: ['winners', 'losers'],
  winners: ['winners'],
  losers: ['losers'],
  top8: ['winners', 'losers']
};

function element(className = '') {
  return {
    className, dataset: {}, attributes: {}, listeners: {}, options: [],
    children: [], hidden: false, value: '',
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute(key, value) { this.attributes[key] = value; },
    removeAttribute(key) { delete this.attributes[key]; },
    addEventListener(type, listener) { this.listeners[type] = listener; },
    append(...nodes) {
      this.children.push(...nodes);
      this.options.push(...nodes);
    },
    before() {},
    focus() {},
    querySelector: () => null,
    querySelectorAll: () => []
  };
}

const title = (left) => ({
  querySelector: () => ({ textContent: 'Runde' }),
  getBoundingClientRect: () => ({ left })
});

function scroller(side) {
  return {
    side,
    scrollWidth: 500,
    clientWidth: 100,
    scrollLeft: 0,
    jumps: 0,
    before() { this.jumps += 1; },
    scrollTo() {},
    closest: () => ({ dataset: { bracketView: side } }),
    getBoundingClientRect: () => ({ left: 0, top: 0, bottom: 100 }),
    querySelectorAll: () => [title(0), title(300)]
  };
}

// Stands for lan_tournament_bracket.js, which draws after gv-bracket.js.
function load() {
  const created = [];
  const listeners = [];
  const observers = [];
  let bracket;
  let views = ALL_VIEWS;

  const draw = (target, mode) => {
    const select = element('view-select');
    select.options = views.map((value) => ({ value, textContent: value }));
    select.value = mode;
    select.matches = (selector) => selector === '.view-select';
    select.dispatchEvent = () => {
      target.listeners.change?.({ target: select });
      if (select.value !== target.mode) draw(target, select.value);
    };
    target.mode = mode;
    target.select = select;
    target.scrollers = SIDES[mode].map(scroller);
    observers
      .filter((observer) => observer.target === target)
      .forEach((observer) => { observer.pending = true; });
  };

  const flush = () => {
    for (let round = 0; round < 10; round++) {
      const due = observers.filter((observer) => observer.pending);
      if (!due.length) return;
      due.forEach((observer) => {
        observer.pending = false;
        observer.callback();
      });
    }
    assert.fail('the bracket keeps rendering');
  };

  const newBracket = () => {
    const node = element();
    node.clientWidth = 800;
    node.scrollers = [];
    node.querySelector = (selector) =>
      selector === '.view-select' ? node.select || null : null;
    node.querySelectorAll = (selector) =>
      selector === '.lt-bracket-scroll' ? node.scrollers : [];
    return node;
  };

  const create = () => {
    const node = element();
    created.push(node);
    return node;
  };
  const emit = (type) =>
    listeners
      .filter((entry) => entry.type === type && !entry.signal?.aborted)
      .forEach((entry) => entry.listener({}));

  bracket = newBracket();
  vm.runInNewContext(SOURCE, {
    AbortController,
    Event,
    document: {
      body: element(),
      getElementById: (id) => (id === 'bracket-app' ? bracket : null),
      createElement: create,
      createElementNS: create,
      querySelector: () => null,
      addEventListener(type, listener, options) {
        listeners.push({ type, listener, signal: options?.signal });
      }
    },
    window: {
      location: { hash: '' },
      innerHeight: 800,
      matchMedia: () => ({ matches: false }),
      requestAnimationFrame() {},
      dispatchEvent() {}
    },
    MutationObserver: class {
      constructor(callback) {
        this.callback = callback;
        observers.push(this);
      }
      observe(target) { this.target = target; }
      takeRecords() {
        this.pending = false;
        return [];
      }
    },
    Option: function Option(text, value) { return { text, value }; }
  });
  draw(bracket, 'full');
  flush();

  const buttons = () =>
    created.findLast((node) => node.className === 'gv-tree-views').children;
  return {
    get mode() { return bracket.mode; },
    get pressed() {
      return buttons()
        .filter((button) => button.attributes['aria-pressed'] === 'true')
        .map((button) => button.dataset.view);
    },
    get sides() {
      return Object.fromEntries(
        bracket.scrollers.map((item) => [item.side, item.scrollLeft])
      );
    },
    get jumps() { return bracket.scrollers.map((item) => item.jumps); },
    choose(view) {
      buttons()
        .find((button) => button.dataset.view === view)
        .listeners.click();
      flush();
    },
    select(view) {
      bracket.select.value = view;
      bracket.select.dispatchEvent();
      flush();
    },
    scroll(side, left) {
      bracket.scrollers.find((item) => item.side === side).scrollLeft = left;
      emit('scroll');
    },
    resize() {
      draw(bracket, bracket.mode);
      flush();
    },
    swap(offered = ALL_VIEWS) {
      views = offered;
      bracket = newBracket();
      emit('lt:swap');
      draw(bracket, 'full');
      flush();
    }
  };
}

test('swapped content shows the chosen side again', () => {
  const page = load();
  page.choose('losers');

  page.swap();
  page.swap();

  assert.equal(page.mode, 'losers');
  assert.deepEqual(page.pressed, ['losers']);
});

test('a view set on the select itself is kept, too', () => {
  const page = load();
  page.select('winners');

  page.swap();

  assert.equal(page.mode, 'winners');
  assert.deepEqual(page.pressed, ['winners']);
});

test('the kept side gets its scroll position and one round picker', () => {
  const page = load();
  page.scroll('winners', 40);
  page.choose('losers');
  page.scroll('losers', 120);

  page.swap();

  assert.deepEqual(page.sides, { losers: 120 });
  assert.deepEqual(page.jumps, [1]);
  page.choose('full');
  assert.deepEqual(page.sides, { winners: 40, losers: 120 });
});

test('a view that is gone leaves the default view', () => {
  const page = load();
  page.choose('losers');

  page.swap(['full', 'winners']);

  assert.equal(page.mode, 'full');
  assert.deepEqual(page.pressed, ['full']);
});

test('a visitor who is back on all sides stays there', () => {
  const page = load();
  page.choose('losers');
  page.swap();
  page.choose('full');
  page.resize();

  assert.equal(page.mode, 'full');
  page.swap();
  assert.equal(page.mode, 'full');
  assert.deepEqual(page.pressed, ['full']);
});
