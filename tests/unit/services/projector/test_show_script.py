"""
tests.unit.services.projector.test_show_script
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import shutil
import subprocess

import pytest


_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = _ROOT / 'byceps/static/behavior/projector_show.js'
_BANNER_SCRIPT = _ROOT / 'byceps/static/behavior/projector_banner.js'

_NODE_BIN = shutil.which('node')

pytestmark = pytest.mark.skipif(
    _NODE_BIN is None, reason='Node.js is not installed'
)

# A fake page, clock and network around the script.
_HARNESS = """
const assert = require('node:assert/strict');
const show = require(process.argv[1]);

// Setting `innerHTML` on any node fails the test.
function node(tag, attrs = {}) {
  const listeners = {};
  return {
    tag,
    attrs,
    listeners,
    children: [],
    className: '',
    text: '',
    scrollHeight: 0,
    scrollWidth: 0,
    clientHeight: 0,
    clientWidth: 0,
    style: { setProperty: () => {} },
    set textContent(value) {
      this.children = [];
      this.text = String(value);
    },
    get textContent() {
      return this.text + this.children.map((c) => c.textContent).join('|');
    },
    set innerHTML(value) {
      throw new Error('innerHTML');
    },
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      const index = this.children.indexOf(child);
      assert.ok(index >= 0);
      this.children.splice(index, 1);
    },
    getAttribute(name) {
      return name in this.attrs ? this.attrs[name] : null;
    },
    setAttribute(name, value) {
      this.attrs[name] = value;
    },
    addEventListener: (name, callback) => (listeners[name] = callback),
    querySelector() {
      return this.children.find((c) => c.className === 'pb-copy') || null;
    },
  };
}

const texts = {
  'data-state-url': '/state',
  'data-brand': 'Party 1',
  'data-label': 'Orga info',
  'data-count': 'No. {number} of {total}',
  'data-pause': 'Break',
};
const root = node('div', { ...texts });
let selector = '[data-projector-show]';
let covered = false;
const page = {
  querySelector(wanted) {
    if (wanted === '[data-projector-banner] .pb-slide') {
      return covered ? {} : null;
    }
    return wanted === selector ? root : null;
  },
  createElement: (tag) => node(tag),
};

let time = 0;
let nextId = 1;
let reloads = 0;
const timers = new Map();
const requests = [];
const env = {
  fetch: (url, options) =>
    new Promise((resolve, reject) => {
      requests.push({ url, options, resolve, reject });
      options.signal.addEventListener('abort', () => reject(new Error()));
    }),
  setTimeout: (callback, ms) => {
    timers.set(nextId, { callback, at: time + ms });
    return nextId++;
  },
  clearTimeout: (id) => timers.delete(id),
  now: () => time,
  AbortController,
  banner: require(process.argv[2]),
  reload: () => reloads++,
  onResize: () => {},
};

const settle = () => new Promise((resolve) => setImmediate(resolve));

async function advance(ms) {
  const end = time + ms;
  for (;;) {
    const due = [...timers]
      .filter(([, timer]) => timer.at <= end)
      .sort((a, b) => a[1].at - b[1].at)[0];
    if (!due) break;
    timers.delete(due[0]);
    time = due[1].at;
    due[1].callback();
    await settle();
  }
  time = end;
}

async function answer(payload, overrides = {}) {
  requests.at(-1).resolve({
    status: 200,
    redirected: false,
    headers: { get: () => 'application/json' },
    json: () => Promise.resolve(payload),
    ...overrides,
  });
  await settle();
}

const state = (...items) => ({
  revision: 1,
  announcements_only: false,
  items: items.map(([url, seconds]) => ({ url, seconds })),
});

const frames = () => root.children.filter((c) => c.tag === 'iframe');
const visible = () =>
  frames().filter((f) => f.className === '').map((f) => f.attrs.src);
const loading = () =>
  frames().filter((f) => f.className !== '').map((f) => f.attrs.src);

// The loading iframe arrives: as a screen, or as an error page.
function arrive(isScreen = true) {
  const frame = frames().find((f) => f.className !== '');
  frame.contentDocument = {
    querySelector: () => (isScreen ? {} : null),
  };
  frame.listeners.load();
}

const a = 'a?embedded=1';
const b = 'b?embedded=1';
const c = 'c?embedded=1';
"""


def run_scenario(scenario: str) -> None:
    source = f'{_HARNESS}\n(async () => {{\n{scenario}\n}})();'
    result = subprocess.run(  # noqa: S603 -- fixed local node binary
        [_NODE_BIN, '-e', source, str(_SCRIPT), str(_BANNER_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == 'done', result.stdout + result.stderr


def test_next_screen_loads_hidden_before_it_replaces_the_present_one():
    run_scenario("""
    show.init(page, env);
    await answer(state(['a', 10], ['b', 20]));
    await advance(1000);
    assert.deepEqual([visible(), loading()], [[], [a]]);
    arrive();
    assert.deepEqual([visible(), loading()], [[a], []]);
    await advance(9000);
    assert.deepEqual(loading(), []);
    await advance(1000);
    assert.deepEqual([visible(), loading()], [[a], [b]]);
    arrive();
    assert.deepEqual([visible(), loading()], [[b], []]);
    await advance(19000);
    assert.deepEqual(loading(), []);
    await advance(1000);
    assert.deepEqual(loading(), [a]);
    console.log('done');
    """)


def test_screen_that_does_not_load_is_skipped():
    run_scenario("""
    show.init(page, env);
    await answer(state(['a', 10], ['b', 10], ['c', 10]));
    await advance(1000);
    arrive();
    await advance(10000);
    assert.deepEqual(loading(), [b]);
    arrive(false);
    assert.deepEqual([visible(), loading()], [[a], [c]]);
    // No answer at all: the time limit skips it, too.
    await advance(10000);
    assert.deepEqual([visible(), loading()], [[a], []]);
    assert.ok(frames().length === 1);
    console.log('done');
    """)


def test_pause_picture_if_no_screen_loads():
    run_scenario("""
    show.init(page, env);
    await answer(state(['a', 10]));
    await advance(1000);
    arrive(false);
    assert.equal(frames().length, 0);
    assert.equal(root.textContent, 'Party 1|Orga info|Party 1|Break');
    await advance(15000);
    assert.deepEqual(loading(), [a]);
    arrive();
    assert.equal(root.children.length, 1);
    console.log('done');
    """)


def test_time_stands_still_while_a_message_covers_the_screen():
    run_scenario("""
    show.init(page, env);
    await answer(state(['a', 10], ['b', 10]));
    await advance(1000);
    arrive();
    await advance(4000);
    covered = true;
    await advance(120000);
    assert.deepEqual([visible(), loading()], [[a], []]);
    covered = false;
    await advance(5000);
    assert.deepEqual(loading(), []);
    await advance(1000);
    assert.deepEqual(loading(), [b]);
    console.log('done');
    """)


def test_vanished_and_returned_screens_change_the_show():
    run_scenario("""
    show.init(page, env);
    await answer(state(['a', 10], ['b', 10]));
    await advance(1000);
    arrive();
    // Same revision, one screen less.
    await advance(15000);
    arrive();
    await answer(state(['a', 10]));
    assert.deepEqual([visible(), loading()], [[b], [a]]);
    arrive();
    assert.deepEqual(visible(), [a]);
    // A single screen is not loaded again and again.
    await advance(15000);
    await answer(state(['a', 10]));
    assert.deepEqual(loading(), []);
    await advance(15000);
    await answer(state());
    assert.equal(frames().length, 0);
    assert.equal(root.textContent, 'Party 1|Orga info|Party 1|Break');
    await advance(15000);
    await answer(state(['c', 10]));
    arrive();
    assert.deepEqual(visible(), [c]);
    assert.equal(root.children.length, 1);
    console.log('done');
    """)


def test_failed_answer_keeps_the_show():
    run_scenario("""
    show.init(page, env);
    await answer(state(['a', 10]));
    await advance(1000);
    arrive();
    for (const overrides of [
      { status: 404 },
      { redirected: true },
      { headers: { get: () => 'text/html' } },
    ]) {
      await advance(15000);
      await answer(state(), overrides);
      assert.deepEqual(visible(), [a]);
    }
    console.log('done');
    """)


def test_page_starts_anew_if_the_show_becomes_announcements_only():
    run_scenario("""
    show.init(page, env);
    await answer(state(['a', 10]));
    assert.equal(reloads, 0);
    await advance(15000);
    await answer({ ...state(), announcements_only: true });
    assert.equal(reloads, 1);
    console.log('done');
    """)


def test_single_message_gives_way_to_the_pause_picture():
    run_scenario("""
    selector = '[data-single-message]';
    const hostile = '<img src=x onerror=alert(1)>';
    const message = (seconds_left) => ({
      message: { revision: 1, title: hostile, highlight: '', text: 'go',
        accent: 'red', seconds_left },
    });
    const pause = 'Party 1|Orga info|Party 1|Break';
    const on = `Party 1|Orga info|${hostile}|go|No. 1 of 1`;

    show.init(page, env);
    assert.equal(root.textContent, pause);
    await answer(message(20));
    assert.equal(root.textContent, on);
    // Its time is over.
    await advance(15000);
    await answer({}, { status: 500 });
    await advance(5000);
    assert.equal(root.textContent, pause);

    // Without network, it leaves after two minutes.
    await advance(10000);
    await answer(message(3600));
    for (let i = 0; i < 7; i++) {
      await advance(15000);
      await answer({}, { status: 500 });
    }
    await advance(14000);
    assert.equal(root.textContent, on);
    await advance(1000);
    assert.equal(root.textContent, pause);

    // Withdrawn. The unanswered request runs into its time limit first.
    await advance(25000);
    await answer(message(3600));
    assert.equal(root.textContent, on);
    await advance(15000);
    await answer({ message: null });
    assert.equal(root.textContent, pause);
    console.log('done');
    """)
