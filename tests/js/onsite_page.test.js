'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const script = require(path.join(
  __dirname, '../../byceps/static/behavior/onsite.js'
));

const settle = () => new Promise((resolve) => setImmediate(resolve));

// The guest page with a fake clock and network around the script.
function load() {
  const content = {
    innerHTML: 'first',
    querySelectorAll: () => [],
    addEventListener() {},
  };
  const stale = { hidden: true };
  const root = {
    getAttribute: () => '/state',
    querySelector: (selector) => ({
      '[data-ons-content]': content,
      '[data-ons-stale]': stale,
    })[selector] || {},
  };
  let dialog = null;
  const document = {
    hidden: false,
    activeElement: null,
    querySelector: (selector) =>
      selector === 'dialog[open]' ? dialog : root,
    querySelectorAll: () => [],
    addEventListener() {},
  };

  let time = 0;
  let nextId = 1;
  const timers = new Map();
  const requests = [];
  const page = {
    content,
    stale,
    requests,
    reloads: 0,
    openDialog: () => (dialog = {}),
    async advance(ms) {
      const end = time + ms;
      for (;;) {
        const due = [...timers].filter(([, t]) => t.at <= end)
          .sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        time = due[1].at;
        due[1].callback();
        await settle();
      }
      time = end;
      await settle();
    },
    async answer(status = 200, payload = { html: 'fresh', unread: 0 }) {
      requests.at(-1).resolve({
        status,
        redirected: false,
        headers: { get: () => 'application/json' },
        json: async () => {
          if (status !== 200) throw new Error('an error page');
          return payload;
        },
      });
      await settle();
    },
  };
  script.init(document, {
    fetch: (url, options) =>
      new Promise((resolve, reject) => {
        requests.push({ resolve });
        options.signal.addEventListener('abort', () => reject(new Error()));
      }),
    setTimeout(callback, ms) {
      timers.set(nextId, { callback, at: time + ms });
      return nextId++;
    },
    clearTimeout: (id) => timers.delete(id),
    AbortController,
    getScroll: () => [0, 0],
    scrollTo() {},
    now: () => time,
    reload: () => page.reloads++,
  });
  return page;
}

test('a notice appears after two minutes without a good answer', async () => {
  const page = load();
  for (let i = 0; i < 3; i++) {
    await page.advance(30000);
    await page.answer(500);
    assert.equal(page.stale.hidden, true);
  }
  await page.advance(30000);
  await page.answer(500);
  assert.equal(page.stale.hidden, false);
  assert.equal(page.content.innerHTML, 'first');

  await page.advance(30000);
  await page.answer();
  assert.equal(page.stale.hidden, true);
  assert.equal(page.content.innerHTML, 'fresh');
  assert.equal(page.reloads, 0);
});

test('requests without any answer count as well', async () => {
  const page = load();
  await page.advance(119000);
  assert.equal(page.stale.hidden, true);
  await page.advance(1000);
  assert.equal(page.stale.hidden, false);
});

for (const status of [403, 404]) {
  test(`a ${status} loads the page again, but only once`, async () => {
    const page = load();
    await page.advance(30000);
    await page.answer(status);
    assert.equal(page.reloads, 1);
    await page.advance(30000);
    await page.answer(status);
    assert.equal(page.reloads, 1);
  });
}

test('no reload while a dialog is open', async () => {
  const page = load();
  await page.advance(30000);
  page.openDialog();
  await page.answer(403);
  assert.equal(page.reloads, 0);
});
