'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const live = require('../../byceps/static/behavior/lan_tournament_live.js');

const ORIGIN = 'https://lan.example';
const OLD = 'a'.repeat(32);
const NEW = 'b'.repeat(32);

// A small DOM: `*`, tag, class, attribute and `:not([attr])` selectors only.

const PART = /^([a-z]*)((?:\.[\w-]+|\[[^\]]+\]|:not\(\[[^\]]+\]\))*)$/i;
const PIECE = /\.[\w-]+|:not\(\[[^\]]+\]\)|\[[^\]]+\]/g;

function matchesOne(node, selector) {
  if (selector.trim() === '*') {
    return true;
  }
  const found = PART.exec(selector.trim());
  assert.ok(found, `unsupported selector ${selector}`);
  const [, tag, rest] = found;
  if (tag && node.tagName !== tag.toUpperCase()) {
    return false;
  }
  return (rest.match(PIECE) || []).every((piece) => {
    if (piece.startsWith('.')) {
      return node.classList.contains(piece.slice(1));
    }
    if (piece.startsWith(':not(')) {
      return node.getAttribute(piece.slice(6, -2)) === null;
    }
    const [name, value] = piece.slice(1, -1).split('=');
    const actual = node.getAttribute(name);
    return value === undefined
      ? actual !== null
      : actual === value.replace(/"/g, '');
  });
}

class Node {
  constructor(tag, attrs = {}, children = []) {
    this.tagName = tag.toUpperCase();
    this.attrs = { ...attrs };
    this.children = [];
    this.parentElement = null;
    this.listeners = {};
    this.textContent = '';
    this.scrollLeft = 0;
    this.scrollTop = 0;
    this.rects = 1;
    this.hidden = 'hidden' in attrs;
    this.disabled = 'disabled' in attrs;
    this.type = attrs.type || (tag === 'input' ? 'text' : '');
    this.defaultValue = attrs.value || '';
    this.value = this.defaultValue;
    this.defaultChecked = 'checked' in attrs;
    this.checked = this.defaultChecked;
    this.multiple = 'multiple' in attrs;
    const classes = new Set((attrs.class || '').split(' ').filter(Boolean));
    this.classList = {
      contains: (name) => classes.has(name),
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
    };
    children.forEach((child) => this.appendChild(child));
  }

  get open() {
    return 'open' in this.attrs;
  }

  set open(value) {
    if (value) {
      this.attrs.open = '';
    } else {
      delete this.attrs.open;
    }
  }

  getAttribute(name) {
    return name in this.attrs ? this.attrs[name] : null;
  }

  setAttribute(name, value) {
    this.attrs[name] = String(value);
  }

  appendChild(child) {
    if (child.parentElement) {
      const siblings = child.parentElement.children;
      siblings.splice(siblings.indexOf(child), 1);
    }
    child.parentElement = this;
    this.children.push(child);
    return child;
  }

  matches(selector) {
    return selector.split(',').some((part) => matchesOne(this, part));
  }

  closest(selector) {
    let node = this;
    while (node && !node.matches(selector)) {
      node = node.parentElement;
    }
    return node;
  }

  descendants() {
    return this.children.flatMap((child) => [child, ...child.descendants()]);
  }

  querySelectorAll(selector) {
    return this.descendants().filter((node) => node.matches(selector));
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  getClientRects() {
    return { length: this.rects };
  }

  root() {
    return this.parentElement ? this.parentElement.root() : this;
  }

  contains(node) {
    return node === this || Boolean(node && this.contains(node.parentElement));
  }

  // As in a browser, a removed element loses the focus to the body.
  replaceChildren(...nodes) {
    const root = this.root();
    this.children.forEach((child) => (child.parentElement = null));
    this.children = [];
    if (root.activeElement && root.activeElement.root() !== root) {
      root.activeElement = root.body;
    }
    nodes.forEach((node) => this.appendChild(node));
  }

  replaceWith(node) {
    const parent = this.parentElement;
    if (node.parentElement) {
      const siblings = node.parentElement.children;
      siblings.splice(siblings.indexOf(node), 1);
    }
    parent.children.splice(parent.children.indexOf(this), 1, node);
    node.parentElement = parent;
    this.parentElement = null;
  }

  cloneNode() {
    const children = this.children.map((child) => child.cloneNode());
    const copy = new Node(this.tagName.toLowerCase(), this.attrs, children);
    copy.textContent = this.textContent;
    return copy;
  }

  prepend(node) {
    this.appendChild(node);
    this.children.unshift(this.children.pop());
  }

  focus(options) {
    const root = this.root();
    if (!this.disabled) {
      root.activeElement = this;
      root.focusOptions = options;
    }
  }

  scrollTo(options) {
    this.scrolledBy = options.behavior;
    this.scrollLeft = options.left;
    this.scrollTop = options.top;
  }

  get childNodes() {
    return this.children.slice();
  }

  get form() {
    if (!['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA'].includes(this.tagName)) {
      return undefined;
    }
    const id = this.getAttribute('form');
    return id === null
      ? this.closest('form')
      : this.root()
          .querySelectorAll('form')
          .find((form) => form.getAttribute('id') === id) || null;
  }

  get elements() {
    return this.root()
      .descendants()
      .filter((node) => node.form === this);
  }

  addEventListener(type, listener) {
    (this.listeners[type] = this.listeners[type] || []).push(listener);
  }

  fire(type, event = {}) {
    (this.listeners[type] || []).forEach((listener) => listener(event));
  }
}

const el = (tag, attrs, children) => new Node(tag, attrs, children);

// Matches no selector.
class TextNode extends Node {
  constructor(data) {
    super('#text');
    this.textContent = data;
  }

  matches() {
    return false;
  }
}

// A boundary point `[node, offset]` as its path from the root.
function pathOf([node, offset]) {
  const path = [offset];
  for (; node.parentElement; node = node.parentElement) {
    path.unshift(node.parentElement.children.indexOf(node));
  }
  return path;
}

// -1, 0 or 1; of two paths with a common start, the shorter comes first.
function compare(x, y) {
  const [a, b] = [pathOf(x), pathOf(y)];
  const at = a.findIndex((step, i) => i < b.length && step !== b[i]);
  return Math.sign(at < 0 ? a.length - b.length : a[at] - b[at]);
}

class Range {
  constructor(start, end) {
    this.start = start;
    this.end = end;
    this.START_TO_START = 0;
    this.END_TO_END = 2;
  }

  get startContainer() {
    return this.start[0];
  }

  get startOffset() {
    return this.start[1];
  }

  get endContainer() {
    return this.end[0];
  }

  get endOffset() {
    return this.end[1];
  }

  cloneRange() {
    return new Range(this.start, this.end);
  }

  selectNodeContents(node) {
    this.start = [node, 0];
    this.end = [node, node.children.length];
  }

  setStart(node, offset) {
    this.start = [node, offset];
    if (compare(this.start, this.end) > 0) {
      this.end = this.start;
    }
  }

  setEnd(node, offset) {
    this.end = [node, offset];
    if (compare(this.start, this.end) > 0) {
      this.start = this.end;
    }
  }

  compareBoundaryPoints(how, source) {
    assert.ok(how === this.START_TO_START || how === this.END_TO_END);
    const side = how === this.START_TO_START ? 'start' : 'end';
    return compare(this[side], source[side]);
  }

  intersectsNode(node) {
    const parent = node.parentElement;
    if (!parent) {
      return true;
    }
    const at = parent.children.indexOf(node);
    return (
      compare([parent, at], this.end) < 0 &&
      compare([parent, at + 1], this.start) > 0
    );
  }

  toString() {
    return this.start[0]
      .root()
      .descendants()
      .filter((node) => node instanceof TextNode)
      .map((node) =>
        node.textContent
          .split('')
          .filter(
            (_, i) =>
              compare([node, i], this.start) >= 0 &&
              compare([node, i + 1], this.end) <= 0
          )
          .join('')
      )
      .join('');
  }
}

// Selects from `start` to `end`, each a `[node, offset]`. `shown` is the text
// of the selection where it differs from that of the range.
function mark(page, start, end, { isCollapsed = false, shown } = {}) {
  const range = new Range(start, end);
  page.document.getSelection = () => ({
    isCollapsed,
    rangeCount: 1,
    getRangeAt: () => range,
    toString: () => (shown === undefined ? range.toString() : shown),
  });
  return range;
}

function select(attrs, values, { defaultAt = -1, at } = {}) {
  const node = el('select', attrs);
  node.options = values.map((value, i) => ({
    value,
    defaultSelected: i === defaultAt,
    selected: i === Math.max(defaultAt, 0),
  }));
  node.selectedIndex = at === undefined ? Math.max(defaultAt, 0) : at;
  return node;
}

function json(payload, overrides = {}) {
  return {
    status: 200,
    type: 'basic',
    redirected: false,
    headers: { get: () => 'application/json' },
    json: () => Promise.resolve(payload),
    ...overrides,
  };
}

function htmlPage(overrides = {}) {
  return {
    status: 200,
    type: 'basic',
    redirected: false,
    headers: { get: () => 'text/html; charset=utf-8' },
    text: () => Promise.resolve('<main></main>'),
    ...overrides,
  };
}

function nextPage({ state = NEW, main = [], extra = [] } = {}) {
  const bar = state ? [el('div', { 'data-lt-live': '', 'data-state': state })] : [];
  return el('html', {}, [el('main', {}, main), ...bar, ...extra]);
}

function setup({
  content = [],
  attrs = {},
  random = 0.5,
  assets = [],
  next = nextPage(),
  swap = () => Promise.resolve(),
} = {}) {
  const text = el('p', { 'data-lt-live-text': '', 'data-text': 'Neu.' });
  const button = el('button', { 'data-lt-live-button': '', hidden: '' });
  const bar = el(
    'div',
    {
      'data-lt-live': '',
      'data-url': '/lan-tournaments/t1/live',
      'data-state': OLD,
      'data-page-url': '/lan-tournaments/t1',
      ...attrs,
    },
    [text, button]
  );
  const main = el('main', {}, content);
  const body = el('body', {}, [main, bar, ...assets]);
  const document = el('html', {}, [body]);
  document.body = body;
  document.hidden = false;
  document.activeElement = body;
  document.getSelection = () => null;
  document.createRange = () => new Range([document, 0], [document, 0]);

  let time = 0;
  let nextId = 1;
  const timers = new Map();
  const requests = [];
  const reloads = [];
  const replaced = [];
  const swaps = [];
  const asked = [];
  const window = el('window');
  const env = {
    fetch: (url, options) =>
      new Promise((resolve, reject) => {
        requests.push({ url, options, resolve, reject, at: time });
        options.signal.addEventListener('abort', () =>
          reject(new Error('aborted'))
        );
      }),
    setTimeout: (callback, ms) => {
      timers.set(nextId, { callback, at: time + ms, ms });
      return nextId++;
    },
    clearTimeout: (id) => timers.delete(id),
    addEventListener: (type, listener) =>
      window.addEventListener(type, listener),
    random: () => random,
    AbortController,
    location: { origin: ORIGIN, href: `${ORIGIN}/lan-tournaments/t1?q=1` },
    reload: () => reloads.push(time),
    replace: (url) => replaced.push(url),
    parse: () => next,
    swap: (page, byButton) => {
      swaps.push(page);
      asked.push(byButton);
      return swap();
    },
  };

  const settle = () => new Promise((resolve) => setImmediate(resolve));

  async function advance(ms) {
    const end = time + ms;
    for (;;) {
      const due = [...timers]
        .filter(([, timer]) => timer.at <= end)
        .sort((x, y) => x[1].at - y[1].at)[0];
      if (!due) {
        break;
      }
      timers.delete(due[0]);
      time = due[1].at;
      due[1].callback();
      await settle();
    }
    time = end;
  }

  async function answer(result) {
    requests[requests.length - 1].resolve(result);
    await settle();
  }

  async function change(state = NEW) {
    await advance(15000);
    const count = requests.length;
    await answer(json({ state }));
    if (requests.length > count) {
      await answer(htmlPage());
    }
  }

  const started = live.init(document, env);
  return {
    document,
    main,
    bar,
    text,
    button,
    window,
    started,
    timers,
    requests,
    reloads,
    replaced,
    swaps,
    asked,
    advance,
    answer,
    change,
    settle,
  };
}

function assertNotice(page) {
  assert.deepEqual(page.reloads, []);
  assert.deepEqual(page.swaps, []);
  assert.ok(page.bar.classList.contains('is-shown'));
  assert.equal(page.text.textContent, 'Neu.');
  assert.equal(page.button.hidden, false);
}

function assertSwap(page) {
  assert.equal(page.swaps.length, 1);
  assert.deepEqual(page.reloads, []);
  assert.ok(!page.bar.classList.contains('is-shown'));
  assert.equal(page.text.textContent, '');
}

test('delays are 15, 30 and 60 seconds with up to two seconds jitter', () => {
  for (const [failures, base] of [
    [0, 15000],
    [1, 30000],
    [2, 60000],
    [9, 60000],
  ]) {
    assert.equal(live.nextDelay(failures, () => 0.5), base);
    assert.equal(live.nextDelay(failures, () => 0), base - 2000);
    assert.equal(live.nextDelay(failures, () => 1), base + 2000);
  }
});

test('asks by GET for same-origin JSON and follows no redirect', async () => {
  const page = setup();

  await page.advance(14999);
  assert.equal(page.requests.length, 0);
  await page.advance(1);

  const { url, options } = page.requests[0];
  assert.equal(url, `${ORIGIN}/lan-tournaments/t1/live`);
  assert.equal(options.method, undefined);
  assert.equal(options.credentials, 'same-origin');
  assert.equal(options.cache, 'no-store');
  assert.equal(options.redirect, 'manual');
  assert.equal(options.headers.Accept, 'application/json');
});

test('a foreign URL or a bad page state starts no checks', async () => {
  for (const attrs of [
    { 'data-url': 'https://evil.example/live' },
    { 'data-url': '//evil.example/live' },
    { 'data-url': '' },
    { 'data-state': '' },
    { 'data-state': 'xyz' },
  ]) {
    const page = setup({ attrs });

    assert.equal(page.started, null, JSON.stringify(attrs));
    await page.advance(100000);
    assert.equal(page.requests.length, 0);
  }
});

test('the same state keeps asking', async () => {
  const page = setup();

  for (let i = 0; i < 3; i++) {
    await page.change(OLD);
  }

  assert.equal(page.requests.length, 3);
  assert.deepEqual(page.reloads, []);
  assert.ok(!page.bar.classList.contains('is-shown'));
});

test('401, 403, 404 and redirects stop the checks', async () => {
  for (const overrides of [
    { status: 401 },
    { status: 403 },
    { status: 404 },
    { status: 302 },
    { status: 0, type: 'opaqueredirect' },
    { redirected: true },
  ]) {
    const page = setup();

    await page.advance(15000);
    await page.answer(json({ state: NEW }, overrides));
    await page.advance(600000);
    page.document.fire('visibilitychange');
    page.window.fire('pageshow', { persisted: true });
    await page.settle();

    assert.equal(page.requests.length, 1, JSON.stringify(overrides));
    assert.deepEqual(page.reloads, []);
    assert.equal(page.timers.size, 0);
  }
});

const FAILURES = {
  'server error': json({ state: NEW }, { status: 500 }),
  'HTML page': json(
    { state: NEW },
    { headers: { get: () => 'text/html; charset=utf-8' } }
  ),
  'bad JSON': json(null, { json: () => Promise.reject(new Error('bad')) }),
  'no object': json(null),
  'no state': json({}),
  'empty state': json({ state: '' }),
  'short state': json({ state: 'b'.repeat(31) }),
  'long state': json({ state: 'b'.repeat(33) }),
  'not hex': json({ state: 'g'.repeat(32) }),
  'state list': json({ state: [NEW] }),
};

for (const [name, failure] of Object.entries(FAILURES)) {
  test(`${name} counts as a failure and backs off`, async () => {
    const page = setup();
    const waits = [30000, 60000, 60000];

    await page.advance(15000);
    for (const wait of waits) {
      const count = page.requests.length;
      await page.answer(failure);
      await page.advance(wait - 1);
      assert.equal(page.requests.length, count);
      await page.advance(1);
      assert.equal(page.requests.length, count + 1);
    }
    await page.answer(json({ state: OLD }));
    await page.advance(15000);

    assert.equal(page.requests.length, waits.length + 2);
    assert.deepEqual(page.reloads, []);
    assert.ok(!page.bar.classList.contains('is-shown'));
  });
}

test('one request at a time, aborted after ten seconds', async () => {
  const page = setup();

  await page.advance(15000);
  await page.advance(9999);
  page.document.fire('visibilitychange');
  page.window.fire('pageshow', { persisted: true });
  assert.equal(page.requests.length, 1);
  assert.equal(page.requests[0].options.signal.aborted, false);
  assert.equal(page.timers.size, 1);
  await page.advance(1);
  assert.equal(page.requests[0].options.signal.aborted, true);

  await page.advance(30000);
  assert.equal(page.requests.length, 2);
});

test('a hidden tab asks nothing and asks at once when shown', async () => {
  const page = setup();

  page.document.hidden = true;
  page.document.fire('visibilitychange');
  await page.advance(600000);
  assert.equal(page.requests.length, 0);

  page.document.hidden = false;
  page.document.fire('visibilitychange');
  assert.equal(page.requests.length, 1);
  await page.answer(json({ state: OLD }));
  assert.equal(page.timers.size, 1);
});

test('submit and pagehide abort and drop a late answer', async () => {
  for (const type of ['submit', 'pagehide']) {
    const page = setup();
    await page.advance(15000);
    // Not aborted through the signal: the answer still arrives.
    const late = page.requests[0];
    late.options = { signal: late.options.signal };

    page.window.fire(type, { defaultPrevented: false });
    late.resolve(json({ state: NEW }));
    await page.settle();
    await page.advance(600000);
    page.document.fire('visibilitychange');

    assert.equal(late.options.signal.aborted, true, type);
    assert.equal(page.requests.length, 1, type);
    assert.equal(page.timers.size, 0, type);
    assert.deepEqual(page.reloads, [], type);
    assert.ok(!page.bar.classList.contains('is-shown'), type);
  }
});

test('an answer that is read late changes nothing after a submit', async () => {
  const page = setup();
  let read;
  await page.advance(15000);
  await page.answer(
    json(null, { json: () => new Promise((resolve) => (read = resolve)) })
  );

  page.window.fire('submit', { defaultPrevented: false });
  read({ state: NEW });
  await page.settle();

  assert.deepEqual(page.reloads, []);
  assert.ok(!page.bar.classList.contains('is-shown'));
});

test('a cancelled submit keeps the checks', async () => {
  const page = setup();
  await page.advance(15000);

  page.window.fire('submit', { defaultPrevented: true });
  assert.equal(page.requests[0].options.signal.aborted, false);
  await page.answer(json({ state: NEW }));
  await page.answer(htmlPage());

  assertSwap(page);
});

test('a page from the back cache asks at once', async () => {
  const page = setup();
  page.window.fire('pagehide', {});

  page.window.fire('pageshow', { persisted: false });
  assert.equal(page.requests.length, 0);
  page.window.fire('pageshow', { persisted: true });

  assert.equal(page.requests.length, 1);
});

// Each case builds the content, then acts like the visitor or a script.

function control(tag, attrs, act) {
  return () => {
    const node = el(tag, attrs);
    return { content: [node], act: () => act(node) };
  };
}

function chosen(attrs, options, at, then = () => {}) {
  return () => {
    const node = select(attrs, ['', 'x', 'y'], options);
    return {
      content: [node],
      act: (page) => {
        node.selectedIndex = at;
        then(node, page);
      },
    };
  };
}

function focused(tag, attrs, props = {}) {
  return () => {
    const node = Object.assign(el(tag, attrs), props);
    return {
      content: [node],
      act: (page) => (page.document.activeElement = node),
    };
  };
}

function bracket(eventType, on, scrollTo) {
  return () => {
    const scroller = el('div', { class: 'lt-bracket-scroll' }, [
      el('a', { href: '#' }),
    ]);
    const step = el('button', { class: 'gv-step' });
    const outside = el('a', { href: '#' });
    scroller.scrollLeft = 40;
    return {
      content: [scroller, step, outside],
      act: (page) => {
        const target = { scroller: scroller.children[0], step, outside }[on];
        page.document.fire(eventType, { target });
        scroller.scrollLeft = scrollTo;
      },
    };
  };
}

// A page with text above, in and below the content. `pick` returns the two
// ends of the selection.
function selection(pick, options) {
  return () => {
    const gap = new TextNode('\n ');
    const text = new TextNode('Team A');
    return {
      content: [el('p', {}, [gap, text])],
      act: (page) => {
        const title = new TextNode('Menu');
        const note = new TextNode('Imprint');
        page.document.body.prepend(el('header', {}, [title]));
        page.document.body.appendChild(el('footer', {}, [note]));
        const [start, end] = pick({
          main: page.main,
          gap,
          text,
          title,
          note,
        });
        mark(page, start, end, options);
      },
    };
  };
}

const someText = selection(({ text }) => [
  [text, 0],
  [text, 4],
]);

const IN_USE = {
  'selected text': someText,
  'selection from the header into the content': selection(
    ({ title, text }) => [
      [title, 0],
      [text, 4],
    ]
  ),
  'selection from the content into the footer': selection(({ text, note }) => [
    [text, 5],
    [note, 3],
  ]),
  'focus in a text field': focused('input', { type: 'text' }),
  'focus in a number field': focused('input', { type: 'number' }),
  'focus in a textarea': focused('textarea', {}),
  'focus in a select': focused('select', {}, { options: [] }),
  'focus in editable text': focused('div', {}, { isContentEditable: true }),
  'typed text': control('textarea', {}, (node) => (node.value = 'gg')),
  'typed number': control(
    'input',
    { type: 'number', value: '1' },
    (node) => (node.value = '2')
  ),
  'field bound by a form attribute': control(
    'input',
    { form: 'elsewhere' },
    (node) => (node.value = 'x')
  ),
  'restored search': control(
    'input',
    { type: 'search' },
    (node) => (node.value = 'cs')
  ),
  'checked box': control(
    'input',
    { type: 'checkbox' },
    (node) => (node.checked = true)
  ),
  'unchecked radio': control(
    'input',
    { type: 'radio', checked: '' },
    (node) => (node.checked = false)
  ),
  'select off its default option': chosen({}, { defaultAt: 1 }, 2),
  'select off its first option': chosen({}, {}, 1),
  'multiple select': chosen(
    { multiple: '' },
    {},
    0,
    (node) => (node.options[1].selected = true)
  ),
  'form value restored over a default option': () => ({
    content: [select({}, ['', 'x', 'y'], { defaultAt: 1, at: 2 })],
    act: () => {},
  }),
  'picked entrant': chosen({ class: 'gv-pick' }, {}, 1),
  'view select hidden by the theme': chosen(
    { class: 'view-select' },
    {},
    1,
    (node) => (node.rects = 0)
  ),
  'view select of a new rendering': () => ({
    content: [],
    act: (page) =>
      page.main.appendChild(
        select({ class: 'view-select' }, ['full', 'winners'], { at: 1 })
      ),
  }),
  'status changed again after a restored one': chosen({}, { at: 1 }, 2),
  'value in a closed details': () => {
    const field = el('input');
    field.rects = 0;
    return {
      content: [el('details', {}, [field])],
      act: () => (field.value = 'x'),
    };
  },
  'changed hidden input': control(
    'input',
    { type: 'hidden', value: '1' },
    (node) => (node.value = '2')
  ),
  'moved tie order': () => {
    const rows = ['p1', 'p2'].map((id) =>
      el('li', {}, [el('input', { type: 'hidden', value: id })])
    );
    const list = el('ol', {}, rows);
    return { content: [list], act: () => list.appendChild(rows[0]) };
  },
  'opened details': () => {
    const node = el('details');
    return { content: [node], act: () => (node.open = true) };
  },
  'closed details': () => {
    const node = el('details', { open: '' });
    return { content: [node], act: () => (node.open = false) };
  },
  'role dialog': () => ({
    content: [],
    act: (page) => page.main.appendChild(el('div', { role: 'dialog' })),
  }),
  'open dialog': () => ({
    content: [],
    act: (page) => page.main.appendChild(el('dialog', { open: '' })),
  }),
  'full screen bracket': () => ({
    content: [],
    act: (page) =>
      page.main.appendChild(el('div', { class: 'gv-tree gv-maxed' })),
  }),
  'followed entrant': control(
    'button',
    { class: 'gv-follow', 'aria-pressed': 'false' },
    (node) => node.setAttribute('aria-pressed', 'true')
  ),
  'bracket dragged': bracket('pointerdown', 'scroller', 300),
  'bracket wheeled': bracket('wheel', 'scroller', 0),
  'bracket swiped': bracket('touchstart', 'scroller', 90),
  'bracket moved by key': bracket('keydown', 'scroller', 41),
  'bracket moved by its step button': bracket('pointerdown', 'step', 300),
};

for (const [name, build] of Object.entries(IN_USE)) {
  test(`in use: ${name}`, async () => {
    const { content, act } = build();
    const page = setup({ content });

    act(page);
    await page.change();

    assertNotice(page);
  });
}

const IDLE = {
  'selection outside the content': selection(({ title }) => [
    [title, 0],
    [title, 4],
  ]),
  'collapsed selection': selection(
    ({ text }) => [
      [text, 1],
      [text, 1],
    ],
    { isCollapsed: true }
  ),
  'blank selection over text that cannot be selected': selection(
    ({ text }) => [
      [text, 0],
      [text, 6],
    ],
    { shown: '\n' }
  ),
  'selection from the header into white space of the content': selection(
    ({ title, gap }) => [
      [title, 0],
      [gap, 2],
    ]
  ),
  'selected blank': selection(({ text }) => [
    [text, 4],
    [text, 5],
  ]),
  'selection that ends at the start of the content': selection(
    ({ title, main }) => [
      [title, 0],
      [main, 0],
    ]
  ),
  'selection that starts at the end of the content': selection(
    ({ main, note }) => [
      [main, main.children.length],
      [note, 4],
    ]
  ),
  'empty page': () => ({ content: [], act: () => {} }),
  'untouched controls': () => ({
    content: [
      el('input', { type: 'number', value: '3' }),
      el('input', { type: 'checkbox', checked: '' }),
      el('input', { type: 'hidden', value: 'token' }),
      el('textarea'),
      select({}, ['a', 'b'], { defaultAt: 1 }),
      select({ class: 'gv-pick' }, ['', 'p1']),
      el('details', { open: '' }),
      el('details'),
      el('div', { class: 'gv-tree' }),
      el('button', { class: 'gv-follow', 'aria-pressed': 'false' }),
    ],
    act: () => {},
  }),
  'script select that starts on a later option': () => ({
    content: [select({}, ['', 'open', 'done'], { at: 2 })],
    act: () => {},
  }),
  'focus on a button': focused('button', {}),
  'focus on a checkbox': focused('input', { type: 'checkbox' }),
  'buttons and disabled controls': () => {
    const nodes = [
      el('input', { type: 'submit', value: 'Go' }),
      el('input', { disabled: '' }),
      el('input'),
    ];
    const fieldset = el('fieldset', { disabled: '' }, [nodes[2]]);
    return {
      content: [nodes[0], nodes[1], fieldset],
      act: () => nodes.forEach((node) => (node.value = 'changed')),
    };
  },
  'control that is not shown': control('input', {}, (node) => {
    node.rects = 0;
    node.value = 'x';
  }),
  'control inside the notice bar': () => ({
    content: [],
    act: (page) => {
      const field = el('input');
      page.bar.appendChild(field);
      page.main.appendChild(page.bar);
      field.value = 'x';
    },
  }),
  'bracket touched but not moved': bracket('pointerdown', 'scroller', 40),
  'bracket scrolled by a script': bracket('pointerdown', 'outside', 300),
};

for (const [name, build] of Object.entries(IDLE)) {
  test(`idle: ${name}`, async () => {
    const { content, act } = build();
    const page = setup({ content });

    act(page);
    await page.change();

    assertSwap(page);
  });
}

test('the bracket is still watched after a new rendering', async () => {
  const app = el('div');
  const page = setup({ content: [app] });
  const scroller = el('div', { class: 'lt-bracket-scroll' });
  app.appendChild(scroller);

  page.document.fire('wheel', { target: scroller });
  scroller.scrollLeft = 120;
  await page.change();

  assertNotice(page);
});

test('an idle page fetches itself, swaps and keeps asking', async () => {
  const page = setup();

  await page.change();

  const [, request] = page.requests;
  assert.equal(request.url, `${ORIGIN}/lan-tournaments/t1?q=1`);
  assert.equal(request.options.headers.Accept, 'text/html');
  assert.equal(request.options.redirect, 'manual');

  // The new state is the page's own now.
  await page.advance(15000);
  await page.answer(json({ state: NEW }));
  assertSwap(page);

  await page.change('c'.repeat(32));
  assert.equal(page.swaps.length, 2);
});

test('a page without a check of its own is final', async () => {
  const page = setup({ next: nextPage({ state: null }) });

  await page.change();
  await page.advance(600000);

  assertSwap(page);
  assert.equal(page.requests.length, 2);
});

test('input during the request keeps the old page', async () => {
  const field = el('textarea');
  const page = setup({ content: [field] });
  await page.advance(15000);
  await page.answer(json({ state: NEW }));

  field.value = 'gg';
  await page.answer(htmlPage());

  assertNotice(page);
});

test('a failed page request leaves the page and is repeated', async () => {
  const page = setup();
  await page.advance(15000);
  await page.answer(json({ state: NEW }));

  await page.answer(htmlPage({ status: 502 }));
  assert.deepEqual(page.swaps, []);
  assert.deepEqual(page.reloads, []);

  await page.advance(30000);
  await page.answer(json({ state: NEW }));
  await page.answer(htmlPage());
  assertSwap(page);
});

test('a submit drops the page that is under way', async () => {
  const page = setup();
  await page.advance(15000);
  await page.answer(json({ state: NEW }));

  page.window.fire('submit', { defaultPrevented: false });
  await page.answer(htmlPage());

  assert.deepEqual(page.swaps, []);
  assert.deepEqual(page.reloads, []);
});

const script = (src, attrs = {}) => el('script', { src, ...attrs });
const RELOADS = {
  'a script that cannot start again': { assets: [script('/a.js')] },
  'a new script': { next: nextPage({ extra: [script('/new.js')] }) },
  'a new style sheet': {
    next: nextPage({
      extra: [el('link', { rel: 'stylesheet', href: '/new.css' })],
    }),
  },
  'a script in the content': { next: nextPage({ main: [el('script')] }) },
  'no content': { next: el('html') },
  'a failed swap': { swap: () => Promise.reject(new Error('broken')) },
};

for (const [name, options] of Object.entries(RELOADS)) {
  test(`reload instead of a swap: ${name}`, async () => {
    const page = setup(options);

    await page.change();
    await page.advance(600000);

    assert.equal(page.reloads.length, 1);
    assert.equal(page.requests.length, 2);
  });
}

test('marked scripts and JSON data allow a swap', async () => {
  const marked = () => script('/a.js', { 'data-lt-swap': '' });
  const page = setup({
    assets: [marked()],
    next: nextPage({
      main: [el('script', { type: 'application/json' })],
      extra: [marked()],
    }),
  });

  await page.change();

  assertSwap(page);
});

test('after the notice no request and no reload of its own', async () => {
  const field = el('textarea');
  const page = setup({ content: [field] });
  field.value = 'gg';

  await page.change();
  field.value = '';
  await page.advance(600000);
  page.document.fire('visibilitychange');
  page.window.fire('pagehide', {});
  page.window.fire('pageshow', { persisted: true });

  assertNotice(page);
  assert.equal(page.requests.length, 1);
  assert.equal(page.timers.size, 0);

  field.value = 'gg';
  page.button.fire('click');
  assert.equal(page.button.disabled, true);
  await page.answer(htmlPage());

  assertSwap(page);
  assert.equal(page.button.hidden, true);
  assert.equal(page.button.disabled, false);
  assert.deepEqual(page.replaced, []);
});

test('the button reloads if the page cannot be fetched', async () => {
  const field = el('textarea');
  const page = setup({ content: [field] });
  field.value = 'gg';
  await page.change();

  page.button.fire('click');
  await page.answer(htmlPage({ status: 500 }));

  assert.equal(page.reloads.length, 1);
});

test('a held page never reloads and its button opens the GET URL', async () => {
  const page = setup({ attrs: { 'data-held': '' } });

  await page.change();

  assertNotice(page);
  page.button.fire('click');
  assert.deepEqual(page.reloads, []);
  assert.deepEqual(page.replaced, [`${ORIGIN}/lan-tournaments/t1`]);
});

test('a held page with a foreign page URL stays on its own URL', async () => {
  const page = setup({
    attrs: { 'data-held': '', 'data-page-url': 'https://evil.example/' },
  });

  await page.change();
  page.button.fire('click');

  assert.deepEqual(page.replaced, [`${ORIGIN}/lan-tournaments/t1?q=1`]);
});

test('the bar moves into the bracket tree and takes no focus', async () => {
  const tree = el('div', { class: 'gv-tree gv-maxed' });
  const page = setup({ content: [tree] });
  const focus = page.document.activeElement;

  await page.change();

  assertNotice(page);
  assert.equal(page.bar.parentElement, tree);
  assert.equal(page.document.activeElement, focus);
});

test('without a tree the bar stays where it is', async () => {
  const page = setup({ attrs: { 'data-held': '' } });
  const parent = page.bar.parentElement;

  await page.change();

  assert.equal(page.bar.parentElement, parent);
});

// The real `swap`: `next` is the content of the fetched page.

function browser(content, next, onSwap = () => {}) {
  const main = el('main', {}, content);
  const button = el('button', { 'data-lt-live-button': '' });
  const bar = el('div', { 'data-lt-live': '' }, [button]);
  const link = el('a', { href: '/' });
  const body = el('body', {}, [link, main, bar]);
  const document = el('html', {}, [body]);
  document.body = body;
  document.activeElement = body;
  document.importNode = (node) => node.cloneNode();
  document.dispatchEvent = (event) => document.fire(event.type, event);
  document.addEventListener('lt:swap', () => onSwap(main, link));
  const scrolls = [];
  const window = {
    document,
    scrollX: 0,
    scrollY: 180,
    scrollTo: (options) => scrolls.push(options),
    CustomEvent: class {
      constructor(type) {
        this.type = type;
      }
    },
  };
  const fetched = el('html', {}, [el('main', {}, next)]);
  fetched.title = 'Neu';
  return {
    document,
    main,
    button,
    link,
    scrolls,
    all: (selector) => main.querySelectorAll(selector),
    swap: (asked = false) => live.swap(window, fetched, asked),
  };
}

function labelled(tag, attrs, label, children) {
  const node = el(tag, attrs, children);
  node.textContent = label;
  return node;
}

function form(action, hidden, label = 'Annehmen') {
  const inputs = Object.entries(hidden).map(([name, value]) =>
    el('input', { type: 'hidden', name, value })
  );
  const submit = labelled('button', { type: 'submit' }, label);
  return el('form', { action }, [...inputs, submit]);
}

// Focuses the old element at `from`, swaps, returns the focused new one as
// its position among its kind, or `main`.
async function refocus(content, next, selector, from) {
  const page = browser(content, next);
  page.all(selector)[from].focus();

  await page.swap();

  const active = page.document.activeElement;
  if (active === page.main) {
    return 'main';
  }
  return page.all(selector).indexOf(active);
}

const invitations = (...ids) =>
  ids.map((id) => form(`/invitations/${id}/accept`, { next: 'list' }));
const readiness = (revision) =>
  ['a', 'b'].map((side) => form('/ready', { side, revision }, 'Bereit'));

test('focus: the same button of another form is never taken', async () => {
  const old = invitations('one', 'two');

  assert.equal(
    await refocus(old, invitations('new', 'one', 'two'), 'button', 1),
    2
  );
  assert.equal(
    await refocus(
      invitations('one', 'two'),
      invitations('one', 'new'),
      'button',
      1
    ),
    'main'
  );
});

test('focus: forms with one action differ by hidden values', async () => {
  assert.equal(await refocus(readiness('1'), readiness('1'), 'button', 1), 1);
  assert.equal(
    await refocus(readiness('1'), readiness('2'), 'button', 1),
    'main'
  );
});

test('focus: equal buttons without a form are not guessed', async () => {
  const pair = () => [
    labelled('button', {}, 'Mehr'),
    labelled('button', {}, 'Mehr'),
  ];

  assert.equal(await refocus(pair(), pair(), 'button', 0), 'main');
  assert.equal(await refocus(pair(), pair(), 'button', 1), 'main');
});

test('focus: a link takes the first equal one, and no other', async () => {
  const links = (...hrefs) =>
    hrefs.map((href) => labelled('a', { href }, 'Zur Partie'));

  assert.equal(await refocus(links('/1', '/1'), links('/1', '/1'), 'a', 1), 0);
  assert.equal(
    await refocus(links('/1', '/2'), links('/3', '/2'), 'a', 0),
    'main'
  );
});

test('focus: icon buttons differ by their label', async () => {
  const icons = (...labels) =>
    labels.map((label) => el('button', { 'aria-label': label }));

  assert.equal(
    await refocus(
      icons('Zurück', 'Weiter'),
      icons('Zurück', 'Weiter'),
      'button',
      1
    ),
    1
  );
});

for (const [attribute, values] of Object.entries({
  name: ['up', 'down'],
  value: ['1', '2'],
  formaction: ['/confirm', '/remove'],
  type: ['submit', 'reset'],
})) {
  test(`focus: buttons differ by ${attribute}`, async () => {
    const buttons = () =>
      values.map((value) =>
        labelled('button', { [attribute]: value }, 'Los')
      );

    assert.equal(await refocus(buttons(), buttons(), 'button', 1), 1);
  });
}

test('focus: a button bound by a form attribute takes that form', async () => {
  const content = (...ids) =>
    ids.flatMap((id) => [
      el('form', { id, action: `/matches/${id}` }),
      labelled('button', { form: id }, 'Bestätigen'),
    ]);

  assert.equal(
    await refocus(content('m1', 'm2'), content('m3', 'm1', 'm2'), 'button', 1),
    2
  );
});

test('focus: a control inside a link goes by that link', async () => {
  const names = (...hrefs) =>
    hrefs.map((href) =>
      el('a', { href }, [labelled('span', { tabindex: '0' }, 'Team A')])
    );

  assert.equal(
    await refocus(names('/1', '/2'), names('/0', '/1', '/2'), 'span', 1),
    2
  );
});

test('focus: without focus in the content nothing is focused', () => {
  const page = browser([], []);
  page.link.focus();

  live.noteFocus(page.document, page.main)();

  assert.equal(page.document.activeElement, page.link);
});

test('swap: replaces the content and keeps the window scroll', async () => {
  const page = browser([el('p')], [el('ul'), el('ol')]);

  await page.swap();

  assert.deepEqual(
    page.main.children.map((node) => node.tagName),
    ['UL', 'OL']
  );
  assert.equal(page.document.title, 'Neu');
  assert.deepEqual(page.scrolls, [
    { left: 0, top: 180, behavior: 'instant' },
  ]);
});

const area = (name, top = 0, left = 0) =>
  Object.assign(el('div', { class: name }), {
    scrollTop: top,
    scrollLeft: left,
  });
const positions = (page) =>
  page.all('div').map((node) => [node.scrollTop, node.scrollLeft]);

test('scroll: inner areas keep their position', async () => {
  const page = browser(
    [area('gv-rows'), area('gv-rows', 120), area('gv-wide', 0, 30)],
    [area('gv-rows'), area('gv-rows'), area('gv-wide')]
  );

  await page.swap();

  assert.deepEqual(positions(page), [
    [0, 0],
    [120, 0],
    [0, 30],
  ]);
  assert.equal(page.all('div')[1].scrolledBy, 'instant');
});

test('scroll: not restored when the number of such areas changed', async () => {
  const page = browser(
    [area('gv-rows'), area('gv-rows', 120)],
    [area('gv-rows'), area('gv-rows'), area('gv-rows')]
  );

  await page.swap();

  assert.deepEqual(positions(page), [
    [0, 0],
    [0, 0],
    [0, 0],
  ]);
});

test('scroll: the bracket scroller is left to its script', async () => {
  const page = browser(
    [area('lt-bracket-scroll', 0, 90)],
    [area('lt-bracket-scroll')]
  );

  await page.swap();

  assert.deepEqual(positions(page), [[0, 0]]);
});

test('scroll: an area that a script builds is restored', async () => {
  const page = browser([area('gv-rows', 120)], [], (main) =>
    main.appendChild(area('gv-rows'))
  );

  await page.swap();

  assert.deepEqual(positions(page), [[120, 0]]);
});

const BUTTON_FOCUS = {
  'on the body': (page) => (page.document.activeElement = page.document.body),
  'missing': (page) => (page.document.activeElement = null),
  'on the hidden button': (page) => page.button.focus(),
};

for (const [name, place] of Object.entries(BUTTON_FOCUS)) {
  test(`button: a focus ${name} goes to the content`, async () => {
    const page = browser([], [el('p')]);
    place(page);

    await page.swap(true);

    assert.equal(page.document.activeElement, page.main);
    assert.deepEqual(page.document.focusOptions, { preventScroll: true });
  });
}

test('button: a focus set by a script stays', async () => {
  const page = browser([], [el('button')], (main) =>
    main.querySelector('button').focus()
  );
  page.button.focus();

  await page.swap(true);

  assert.equal(page.document.activeElement, page.all('button')[0]);
});

test('button: a focus moved in the meantime stays', async () => {
  const page = browser([], []);

  const swapped = page.swap(true);
  page.link.focus();
  await swapped;

  assert.equal(page.document.activeElement, page.link);
});

test('an automatic swap moves no focus into the content', async () => {
  const page = browser([], [el('p')]);

  await page.swap(false);
  assert.equal(page.document.activeElement, page.document.body);

  page.link.focus();
  await page.swap(false);
  assert.equal(page.document.activeElement, page.link);
});

test('only the swap by the button is marked as asked', async () => {
  const field = el('textarea');
  const page = setup({ content: [field] });
  await page.change();
  await page.advance(15000);
  field.value = 'gg';
  await page.change('c'.repeat(32));
  page.button.fire('click');
  await page.answer(htmlPage());

  assert.deepEqual(page.asked, [false, true]);
});

test('the button swaps although text is selected', async () => {
  const { content, act } = someText();
  const page = setup({ content });
  act(page);
  await page.change();

  page.button.fire('click');
  await page.answer(htmlPage());

  assertSwap(page);
});

test('the selection of the visitor stays as it is', async () => {
  const title = new TextNode('Menu');
  const note = new TextNode('Imprint');
  const page = setup({ content: [el('p', {}, [new TextNode('Team A')])] });
  page.document.body.prepend(el('header', {}, [title]));
  page.document.body.appendChild(el('footer', {}, [note]));
  const range = mark(page, [title, 1], [note, 3]);

  await page.change();

  assertNotice(page);
  assert.equal(range.startContainer, title);
  assert.equal(range.startOffset, 1);
  assert.equal(range.endContainer, note);
  assert.equal(range.endOffset, 3);
});

const image = (src) => el('img', { src, class: 'gv-logo', alt: 'Logo' });

test('images: a loaded picture is used again, each one once', () => {
  const [first, second] = [image('/a.png'), image('/a.png')];
  const main = el('main', {}, [first, second]);
  const content = el('main', {}, [
    image('/a.png'),
    image('/b.png'),
    image('/a.png'),
    image('/a.png'),
  ]);
  const fresh = content.children.slice();

  live.keepImages(main, content);

  assert.equal(content.children[0], first);
  assert.equal(content.children[1], fresh[1]);
  assert.equal(content.children[2], second);
  assert.equal(content.children[3], fresh[3]);
});

test('images: a swap shows the loaded picture again', async () => {
  const loaded = image('/a.png');
  const page = browser([loaded], [image('/a.png')]);

  await page.swap();

  assert.equal(page.all('img')[0], loaded);
});
