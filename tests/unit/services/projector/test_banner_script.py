"""
tests.unit.services.projector.test_banner_script
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import shutil
import subprocess

import pytest


_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = _ROOT / 'byceps/static/behavior/projector_banner.js'

_NODE_BIN = shutil.which('node')

pytestmark = pytest.mark.skipif(
    _NODE_BIN is None, reason='Node.js is not installed'
)

# A fake page, clock and network around the script.
_HARNESS = """
const assert = require('node:assert/strict');
const banner = require(process.argv[1]);

// Setting `innerHTML` on any node fails the test.
function node(tag, attrs = {}) {
  const classes = new Set();
  const properties = {};
  return {
    tag,
    children: [],
    className: '',
    text: '',
    offsetHeight: 100,
    scrollHeight: 0,
    scrollWidth: 0,
    clientHeight: 0,
    clientWidth: 0,
    properties,
    style: { setProperty: (name, value) => (properties[name] = value) },
    classList: {
      has: (name) => classes.has(name),
      toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
    },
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
    getAttribute: (name) => (name in attrs ? attrs[name] : null),
    querySelector() {
      return this.children.find((c) => c.className === 'pb-copy') || null;
    },
  };
}

const attrs = {
  'data-messages-url': '/messages',
  'data-brand': 'Party 1',
  'data-label': 'Orga info',
  'data-count': 'No. {number} of {total}',
  'data-pause': 'Break',
};
const frame = node('div', attrs);
const root = node('html');
const page = {
  documentElement: root,
  querySelector: () => frame,
  createElement: (tag) => node(tag),
};

let time = 0;
let nextId = 1;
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
  search: '',
  height: () => 1000,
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

function message(id, overrides = {}) {
  return {
    id, revision: 1, title: id, highlight: '', text: 'text ' + id,
    accent: 'orange', mode: 'banner', at_top: false, seconds: 10,
    seconds_left: 3600, ...overrides,
  };
}

async function answer(messages, overrides = {}) {
  requests.at(-1).resolve({
    status: 200,
    redirected: false,
    headers: { get: () => 'application/json' },
    json: () => Promise.resolve({ messages }),
    ...overrides,
  });
  await settle();
}

const shown = () => (frame.children[0] ? frame.children[0].textContent : '');
"""


def run_scenario(scenario: str) -> None:
    source = f'{_HARNESS}\n(async () => {{\n{scenario}\n}})();'
    result = subprocess.run(  # noqa: S603 -- fixed local node binary
        [_NODE_BIN, '-e', source, str(_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == 'done', result.stdout + result.stderr


def test_messages_take_turns():
    run_scenario("""
    const a = message('a');
    const b = message('b');
    const r = message('r', { mode: 'rotation' });
    const f = message('f', { mode: 'fullscreen' });
    const turns = (messages, only = false) =>
      [0, 1, 2, 3].map((turn) => {
        const out = banner.chooseOutput(messages, turn, only);
        return (out.full ? 'full:' : '') + (out.message?.id ?? '-');
      });

    assert.deepEqual(turns([a, b]), ['a', 'b', 'a', 'b']);
    assert.deepEqual(turns([r]), ['-', 'full:r', '-', 'full:r']);
    // Banners still take turns between the rotation messages.
    assert.deepEqual(turns([a, b, r]), ['a', 'full:r', 'b', 'full:r']);
    assert.deepEqual(turns([a, r, f]), Array(4).fill('full:f'));
    assert.deepEqual(turns([a, r], true), ['full:a', 'full:r', 'full:a', 'full:r']);
    assert.deepEqual(turns([], true), Array(4).fill('full:-'));

    banner.init(page, env);
    await answer([a, message('b', { seconds: 20 })]);
    assert.equal(shown(), 'a|text a');
    await advance(10000);
    assert.equal(shown(), 'b|text b');
    await advance(19000);
    assert.equal(shown(), 'b|text b');
    await advance(1000);
    assert.equal(shown(), 'a|text a');
    console.log('done');
    """)


def test_banner_takes_room_and_gives_it_back():
    run_scenario("""
    banner.init(page, env);
    await answer([message('a', { at_top: true })]);
    assert.ok(root.classList.has('pb-has-banner'));
    assert.ok(root.classList.has('pb-banner-top'));
    assert.equal(root.properties['--pb-band'], '100px');
    assert.equal(root.properties['--pb-scale'], '0.9');

    await advance(15000);
    await answer([message('f', { mode: 'fullscreen' })]);
    assert.ok(!root.classList.has('pb-has-banner'));
    assert.equal(shown(), 'Party 1|Orga info|f|text f|No. 1 of 1');

    await advance(15000);
    await answer([]);
    assert.ok(!root.classList.has('pb-has-banner'));
    assert.equal(frame.children.length, 0);
    console.log('done');
    """)


def test_no_banner_when_embedded():
    run_scenario("""
    env.search = '?a=1&embedded=1';
    banner.init(page, env);
    await advance(60000);
    assert.equal(requests.length, 0);
    assert.equal(timers.size, 0);
    assert.equal(frame.children.length, 0);
    console.log('done');
    """)


def test_old_messages_leave_after_two_minutes_offline():
    run_scenario("""
    banner.init(page, env);
    await answer([message('a')]);
    const failures = [
      { status: 500 },
      { status: 404 },
      { redirected: true },
      { headers: { get: () => 'text/html' } },
    ];
    for (let i = 0; i < 7; i++) {
      await advance(15000);
      await answer([], failures[i % failures.length]);
    }
    await advance(14000);
    assert.equal(shown(), 'a|text a');
    await advance(1000);
    assert.equal(shown(), '');
    assert.ok(!root.classList.has('pb-has-banner'));
    console.log('done');
    """)


def test_message_leaves_when_its_time_is_over():
    run_scenario("""
    banner.init(page, env);
    await answer([message('a', { seconds_left: 5 })]);
    await advance(4000);
    assert.equal(shown(), 'a|text a');
    await advance(1000);
    assert.equal(shown(), '');
    console.log('done');
    """)


def test_markup_in_a_message_stays_text():
    run_scenario("""
    const hostile = '<img src=x onerror=alert(1)>';
    const fields = { title: hostile, highlight: hostile, text: hostile };
    banner.init(page, env);
    await answer([message('a', fields)]);
    assert.equal(shown(), [hostile, hostile, hostile].join('|'));
    const slide = banner.renderSlide(
      page, message('a', fields), 0, 1, { brand: hostile, label: '',
      count: '', pause: '' });
    assert.equal(slide.textContent.split(hostile).length - 1, 4);
    console.log('done');
    """)


def test_text_shrinks_until_it_fits():
    run_scenario("""
    const box = (fitsAt) => {
      const el = node('div');
      el.clientHeight = 100;
      Object.defineProperty(el, 'scrollHeight', {
        get: () => (Number(el.properties['--pb-z']) <= fitsAt ? 100 : 200),
      });
      return el;
    };
    const fitting = box(0.8);
    assert.equal(banner.fitText(fitting), true);
    assert.equal(fitting.properties['--pb-z'], '0.8');
    assert.equal(banner.fitText(box(0.5)), false);
    assert.equal(banner.fitText(box(0)), false);
    console.log('done');
    """)


def test_slide_takes_the_brand_mark_of_the_page():
    run_scenario("""
    const mark = node('span');
    mark.textContent = 'Owl Party #37';
    mark.cloneNode = () => mark;
    const template = {
      content: {
        cloneNode: () => mark,
        querySelector: (wanted) =>
          wanted === '[data-projector-name]' ? { textContent: 'Owl Party' } : null,
      },
    };
    const branded = { ...page, querySelector: () => template };
    const texts = { brand: 'Party 1', label: 'Info', count: '', pause: 'Break' };
    const pause = banner.renderSlide(branded, null, 0, 0, texts);
    assert.equal(pause.textContent, 'Owl Party #37|Info|Owl Party|Break');

    const plain = { ...page, querySelector: () => null };
    assert.equal(
      banner.renderSlide(plain, null, 0, 0, texts).textContent,
      'Party 1|Info|Party 1|Break');
    console.log('done');
    """)
