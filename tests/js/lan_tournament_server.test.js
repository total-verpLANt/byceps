'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const server = require('../../byceps/static/behavior/lan_tournament_server.js');
const live = require('../../byceps/static/behavior/lan_tournament_live.js');

// The nodes the script touches, and nothing else.
function node(attrs = {}, parts = {}) {
  const element = {
    textContent: '',
    hidden: false,
    disabled: false,
    listeners: {},
    getAttribute: (name) => (name in attrs ? attrs[name] : null),
    querySelector: (selector) => (parts[selector] || [])[0] || null,
    querySelectorAll: (selector) => parts[selector] || [],
    closest: (selector) => parts[`closest ${selector}`] || null,
    addEventListener(type, listener) {
      element.listeners[type] = listener;
    },
  };
  return element;
}

function fakeEnv() {
  const env = {
    time: 0,
    intervals: new Map(),
    timeouts: [],
    now: () => env.time,
    setInterval(callback) {
      const id = env.intervals.size + 1;
      env.intervals.set(id, callback);
      return id;
    },
    clearInterval: (id) => env.intervals.delete(id),
    setTimeout: (callback) => env.timeouts.push(callback),
    tick(seconds) {
      env.time += seconds * 1000;
      Array.from(env.intervals.values()).forEach((callback) => callback());
    },
  };
  return env;
}

function vetoPage(remaining) {
  const radios = [{ checked: false }, { checked: true }];
  const button = node();
  const form = node(
    { 'data-label': '__MAP__ bannen' },
    { 'input[name="map"]': radios, 'button[type="submit"]': [button] }
  );
  const text = node();
  const clock = node(
    { 'data-remaining': String(remaining) },
    { '[data-clock]': [text] }
  );
  const document = node(
    {},
    { '[data-server-veto]': [form], '[data-remaining]': [clock] }
  );
  return { radios, button, form, text, document };
}

test('countdown stops at zero and frees the form', () => {
  const env = fakeEnv();
  const page = vetoPage(62);

  server.init(page.document, {}, env);
  assert.equal(page.text.textContent, '1:02');
  env.tick(3);
  assert.equal(page.text.textContent, '0:59');
  assert.equal(page.radios[1].checked, true);
  assert.equal(page.button.disabled, false);

  // A late timer of a background tab does not count below zero.
  env.tick(600);
  assert.equal(page.text.textContent, '0:00');
  assert.equal(env.intervals.size, 0);
  assert.deepEqual(
    page.radios.map((radio) => radio.checked),
    [false, false]
  );
  assert.equal(page.button.disabled, true);
});

test('a new start stops the old countdown', () => {
  const env = fakeEnv();
  const page = vetoPage(30);

  const stop = server.init(page.document, {}, env);
  stop();

  assert.equal(env.intervals.size, 0);
});

test('the button names the chosen map', () => {
  const page = vetoPage(30);
  server.init(page.document, {}, fakeEnv());

  const tile = node({}, { b: [Object.assign(node(), { textContent: 'Nuke' })] });
  page.form.listeners.change({
    target: { name: 'map', closest: () => tile },
  });

  assert.equal(page.button.textContent, 'Nuke bannen');
});

test('copy uses the text of its row', async () => {
  const env = fakeEnv();
  const written = [];
  const window = {
    navigator: {
      clipboard: {
        writeText: (text) => Promise.resolve(written.push(text)),
      },
    },
  };
  const rows = ['password "x"; connect 10.0.0.1:27015', 'say .ready'].map(
    (text) => {
      const code = Object.assign(node(), { textContent: text });
      const line = node({}, { code: [code] });
      const button = node(
        { 'data-copied': 'Kopiert' },
        { 'closest .lt-line': line }
      );
      button.textContent = 'Kopieren';
      button.hidden = true;
      return button;
    }
  );

  server.init(node({}, { '[data-copy]': rows }), window, env);
  assert.equal(rows[0].hidden, false);
  rows[1].listeners.click();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(written, ['say .ready']);
  assert.equal(rows[1].textContent, 'Kopiert');
  assert.equal(rows[0].textContent, 'Kopieren');
  env.timeouts.forEach((callback) => callback());
  assert.equal(rows[1].textContent, 'Kopieren');
});

test('a fast page is asked every few seconds', () => {
  const half = () => 0.5;

  assert.equal(live.nextDelay(0, half, true), 3000);
  assert.equal(live.nextDelay(0, half, false), 15000);
  assert.equal(live.nextDelay(0, half), 15000);
  // Failed checks keep the slow steps.
  assert.equal(live.nextDelay(1, half, true), 30000);
});
