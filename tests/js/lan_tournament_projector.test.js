'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const projector = require('../../byceps/static/behavior/lan_tournament_projector.js');

const AGE_TEXT = 'Stand vor {minutes} Minuten';
const NOW = '2026-12-28T19:35:00Z';

function element(attrs = {}) {
  return {
    attrs,
    children: [],
    className: '',
    textContent: '',
    props: {},
    style: {
      setProperty(name, value) {
        this.owner.props[name] = value;
      },
    },
    getAttribute(name) {
      return name in this.attrs ? this.attrs[name] : null;
    },
    replaceChildren(...nodes) {
      this.children = nodes;
    },
  };
}

function section(key) {
  const node = element({ 'data-page-key': key });
  node.outerHTML = `<section data-page-key="${key}">`;
  return node;
}

function json(pages, extra = {}) {
  return {
    seconds: 20,
    now: NOW,
    pages: pages.map((key) => ({ key, html: `<section ${key}>` })),
    ...extra,
  };
}

function response(payload, overrides = {}) {
  return {
    status: 200,
    redirected: false,
    headers: { get: () => 'application/json' },
    json: () => Promise.resolve(payload),
    ...overrides,
  };
}

function setup({
  keys = ['a', 'b', 'c'],
  seconds = '20',
  attrs = {},
  search = '',
  storage,
} = {}) {
  const stage = element();
  stage.children = keys.map(section);
  const clock = element();
  const age = element();
  const bars = element();
  bars.style.owner = bars;
  const parts = {
    '[data-projector-stage]': stage,
    '[data-projector-clock]': clock,
    '[data-projector-age]': age,
    '[data-projector-bars]': bars,
  };
  const root = element({
    'data-state-url': '/lan-tournaments/screens/halle/state',
    'data-seconds': seconds,
    'data-age-text': AGE_TEXT,
    ...attrs,
  });
  root.querySelector = (selector) => parts[selector] || null;
  const document = {
    querySelector: (selector) =>
      selector === '[data-projector]' ? root : null,
    createElement: (tag) => {
      if (tag !== 'template') {
        return element();
      }
      return {
        set innerHTML(html) {
          this.content = { html };
        },
      };
    },
  };

  let time = 0;
  let nextId = 1;
  const timers = new Map();
  const requests = [];
  const env = {
    fetch: (url, options) =>
      new Promise((resolve, reject) => {
        requests.push({ url, options, resolve, reject });
        options.signal.addEventListener('abort', () =>
          reject(new Error('aborted'))
        );
      }),
    setTimeout: (callback, ms) => {
      timers.set(nextId, { callback, at: time + ms });
      return nextId++;
    },
    clearTimeout: (id) => timers.delete(id),
    now: () => time,
    AbortController,
    search,
    storage,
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

  async function refuse(error) {
    requests[requests.length - 1].reject(error);
    await settle();
  }

  projector.init(document, env);
  const shown = () => stage.children.map((node) => node.html);
  return {
    stage,
    clock,
    age,
    bars,
    requests,
    advance,
    answer,
    refuse,
    shown,
  };
}

test('next page follows the current one and wraps', () => {
  const pages = [{ key: 'a' }, { key: 'b' }, { key: 'c' }];

  assert.equal(projector.nextKey(pages, 'a', 0), 'b');
  assert.equal(projector.nextKey(pages, 'c', 2), 'a');
});

test('missing key takes the page at the same index', () => {
  const pages = [{ key: 'a' }, { key: 'b' }, { key: 'c' }];

  assert.equal(projector.nextKey(pages, 'gone', 1), 'b');
  assert.equal(projector.nextKey(pages, 'gone', 3), 'a');
  assert.equal(projector.nextKey([], 'a', 0), undefined);
});

test('404, redirect, non-JSON and empty answers are errors', () => {
  const payload = json(['a']);
  const html = { headers: { get: () => 'text/html; charset=utf-8' } };

  assert.equal(projector.isUsable(response(payload), payload), true);
  for (const overrides of [
    { status: 404 },
    { status: 503 },
    { redirected: true },
    html,
  ]) {
    assert.equal(
      projector.isUsable(response(payload, overrides), payload),
      false
    );
  }
  for (const bad of [null, {}, json([]), { pages: [{ key: 'a' }] }]) {
    assert.equal(projector.isUsable(response(bad), bad), false);
  }
});

test('age is empty below two minutes', () => {
  assert.equal(projector.ageText(119999, AGE_TEXT), '');
  assert.equal(projector.ageText(120000, AGE_TEXT), 'Stand vor 2 Minuten');
  assert.equal(projector.ageText(600000, AGE_TEXT), 'Stand vor 10 Minuten');
});

test('fetches with same-origin credentials and shows the fetched next page', async () => {
  const screen = setup();

  await screen.advance(19999);
  assert.equal(screen.requests.length, 0);
  await screen.advance(1);
  const request = screen.requests[0];
  assert.equal(request.url, '/lan-tournaments/screens/halle/state');
  assert.equal(request.options.credentials, 'same-origin');
  await screen.answer(response(json(['a', 'b'])));

  assert.deepEqual(screen.shown(), ['<section b>']);
});

test('errors keep the pages and the rotation goes on', async () => {
  const screen = setup();
  const failures = [
    response(json(['x']), { status: 404 }),
    response(json(['x']), { status: 500 }),
    response(json(['x']), { redirected: true }),
    response(null, { json: () => Promise.reject(new Error('no JSON')) }),
  ];

  for (const [i, failure] of failures.entries()) {
    await screen.advance(20000);
    await screen.answer(failure);
    const key = ['b', 'c', 'a', 'b'][i];
    assert.deepEqual(screen.shown(), [`<section data-page-key="${key}">`]);
  }
  await screen.advance(20000);
  await screen.refuse(new Error('offline'));

  assert.deepEqual(screen.shown(), ['<section data-page-key="c">']);
});

test('requests never overlap and are aborted after ten seconds', async () => {
  const screen = setup();

  await screen.advance(20000);
  await screen.advance(9999);
  assert.equal(screen.requests.length, 1);
  assert.equal(screen.requests[0].options.signal.aborted, false);
  await screen.advance(1);
  assert.equal(screen.requests[0].options.signal.aborted, true);
  assert.deepEqual(screen.shown(), ['<section data-page-key="b">']);

  await screen.advance(19999);
  assert.equal(screen.requests.length, 1);
  await screen.advance(1);
  assert.equal(screen.requests.length, 2);
});

test('one page polls within 15 to 30 seconds', async () => {
  for (const [seconds, expected] of [
    ['5', 15],
    ['20', 20],
    ['120', 30],
  ]) {
    const screen = setup({ keys: ['a'], seconds });

    await screen.advance(expected * 1000 - 1);
    assert.equal(screen.requests.length, 0, seconds);
    await screen.advance(1);
    assert.equal(screen.requests.length, 1, seconds);
  }
});

test('new seconds apply at the next change', async () => {
  const screen = setup();

  await screen.advance(20000);
  await screen.answer(response(json(['a', 'b'], { seconds: 7 })));
  assert.equal(screen.bars.props['--ltp-duration'], '7s');
  await screen.advance(6999);
  assert.equal(screen.requests.length, 1);
  await screen.advance(1);
  assert.equal(screen.requests.length, 2);
});

test('one bar per page, none for a single page', async () => {
  const screen = setup();
  const classes = () => screen.bars.children.map((bar) => bar.className);

  assert.deepEqual(classes(), ['ltp-on', '', '']);
  await screen.advance(20000);
  await screen.answer(response(json(['a', 'b', 'c'])));
  assert.deepEqual(classes(), ['ltp-done', 'ltp-on', '']);
  await screen.advance(20000);
  await screen.answer(response(json(['a'])));
  assert.deepEqual(classes(), []);
});

test('age text comes from the page and clears after an answer', async () => {
  const screen = setup();

  for (let i = 0; i < 6; i++) {
    await screen.advance(20000);
    await screen.answer(response(json(['a']), { status: 502 }));
  }
  assert.equal(screen.age.textContent, 'Stand vor 2 Minuten');

  await screen.advance(20000);
  await screen.answer(response(json(['a'])));
  assert.equal(screen.age.textContent, '');
});

test('clock runs on from the time of the last answer', async () => {
  const screen = setup({ keys: ['a'] });
  const at = (iso) =>
    new Date(iso).toLocaleTimeString('de-DE', {
      hour: '2-digit',
      minute: '2-digit',
    });

  // No `data-now`: the server-rendered text stays until an answer.
  assert.equal(screen.clock.textContent, '');
  await screen.advance(20000);
  await screen.answer(response(json(['a'])));
  assert.equal(screen.clock.textContent, at(NOW));

  await screen.advance(20000);
  await screen.answer(response(json(['a']), { status: 500 }));
  await screen.advance(100000);
  assert.equal(screen.clock.textContent, at('2026-12-28T19:37:00Z'));
});

test('no age while the answers are good, however slow the interval', async () => {
  const screen = setup({ seconds: '120' });

  for (let i = 0; i < 3; i++) {
    await screen.advance(120000);
    assert.equal(screen.age.textContent, '');
    await screen.answer(response(json(['a', 'b'], { seconds: 120 })));
  }
  await screen.advance(120000);
  await screen.answer(response(json(['a']), { status: 500 }));
  await screen.advance(1000);
  assert.equal(screen.age.textContent, 'Stand vor 2 Minuten');
});

test('clock runs from the start in the time zone of the site', async () => {
  const screen = setup({
    attrs: { 'data-now': NOW, 'data-time-zone': 'Asia/Kolkata' },
  });

  assert.equal(screen.clock.textContent, '01:05');
  await screen.advance(60000);
  assert.equal(screen.clock.textContent, '01:06');
});

test('missing or unknown time zone falls back to the browser', () => {
  const local = new Date(NOW).toLocaleTimeString('de-DE', {
    hour: '2-digit',
    minute: '2-digit',
  });

  for (const zone of [{}, { 'data-time-zone': 'Mars/Olympus' }]) {
    const screen = setup({ attrs: { 'data-now': NOW, ...zone } });

    assert.equal(screen.clock.textContent, local);
  }
});

function memory() {
  const items = new Map();
  const storage = {
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => items.set(key, value),
  };
  return () => storage;
}

// One turn of a combined show: a new page of the same screen.
async function turn(options, ms = 20000) {
  const screen = setup(options);
  const shown = () => {
    const [node] = screen.stage.children;
    return screen.stage.children.length === 1
      ? node.html.match(/(?:key="|<section (?!data))(\w+)/)[1]
      : node.attrs['data-page-key'];
  };
  const seen = [shown()];
  if (ms >= 15000) {
    await screen.advance(15000);
    await screen.answer(response(json(options.keys || ['a', 'b', 'c'])));
    seen.push(shown());
  }
  return seen;
}

test('in a show each turn goes on after the page shown last', async () => {
  const options = {
    seconds: '15',
    search: '?embedded=1',
    storage: memory(),
  };

  assert.deepEqual(await turn(options), ['a', 'b']);
  assert.deepEqual(await turn(options), ['c', 'a']);
  assert.deepEqual(await turn(options), ['b', 'c']);
  // A turn shorter than a page still moves on.
  assert.deepEqual(await turn(options, 0), ['a']);
  assert.deepEqual(await turn(options, 0), ['b']);
});

test('a vanished page is followed by the one in its place', async () => {
  const options = { search: '?x=1&embedded=1', storage: memory() };
  await turn({ ...options, keys: ['a', 'b', 'c'] }, 0);
  await turn({ ...options, keys: ['a', 'b', 'c'] }, 0);

  // `b` is gone: `c` has moved into its place.
  assert.deepEqual(await turn({ ...options, keys: ['a', 'c'] }, 0), ['c']);
});

test('a stand-alone screen starts with its first page', async () => {
  const storage = memory();
  for (let i = 0; i < 2; i++) {
    assert.deepEqual(await turn({ seconds: '15', storage }), ['a', 'b']);
  }
  assert.equal(storage().getItem('ltp-page:/lan-tournaments/screens/halle/state'), null);
});

test('a show without usable storage gives no error', async () => {
  const refused = () => {
    throw new Error('SecurityError');
  };
  const full = () => ({ getItem: () => 'no JSON', setItem: refused });

  for (const storage of [undefined, refused, full]) {
    const options = { seconds: '15', search: '?embedded=1', storage };
    assert.deepEqual(await turn(options), ['a', 'b']);
    assert.deepEqual(await turn(options), ['a', 'b']);
  }
});
