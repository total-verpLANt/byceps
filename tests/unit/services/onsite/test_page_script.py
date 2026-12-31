"""
tests.unit.services.onsite.test_page_script
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import shutil
import subprocess

import pytest


_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = _ROOT / 'byceps/static/behavior/onsite.js'

_NODE_BIN = shutil.which('node')

pytestmark = pytest.mark.skipif(
    _NODE_BIN is None, reason='Node.js is not installed'
)

# A fake page, clock and network around the script. The content of an answer
# is a JSON list of the attributes of its elements.
_HARNESS = """
const assert = require('node:assert/strict');
const script = require(process.argv[1]);

let focused = null;
let scroll = [0, 0];
const element = (attrs) => ({
  attrs: { ...attrs },
  hidden: 'hidden' in attrs,
  open: false,
  value: '',
  textContent: '',
  selectionStart: 0,
  selectionEnd: 0,
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; },
  setAttribute(name, value) { this.attrs[name] = value; },
  hasAttribute(name) { return name in this.attrs; },
  focus() { focused = this; },
  setSelectionRange(start, end) {
    this.selectionStart = start;
    this.selectionEnd = end;
  },
  closest(selector) { return matches(this, selector) ? this : null; },
});
const matches = (el, selectors) =>
  selectors.split(',').some((selector) =>
    [...selector.matchAll(/\\[([\\w-]+)(?:="([^"]*)")?\\]/g)].every(
      ([, name, value]) =>
        el.hasAttribute(name) &&
        (value === undefined || el.attrs[name] === value),
    ),
  );

const message = (category, status, unread, text) => ({
  'data-ons-message': '',
  'data-ons-category-value': category,
  'data-ons-status-value': status,
  'data-ons-unread': unread,
  'data-ons-text': text,
});
const markup = (extra = []) =>
  JSON.stringify([
    { 'data-ons-script': '', hidden: '' },
    { 'data-ons-category': 'all', 'data-ons-focus': 'tab-all' },
    { 'data-ons-category': 'tech', 'data-ons-focus': 'tab-tech' },
    { 'data-ons-search': '', 'data-ons-focus': 'search' },
    { 'data-ons-status': '', 'data-ons-focus': 'status' },
    { 'data-ons-date': '', id: 'day1' },
    message('tech', 'active', '1', 'switch broken'),
    { 'data-ons-date': '', id: 'day2' },
    message('orga', 'resolved', '0', 'showers closed'),
    { 'data-ons-empty': '', hidden: '' },
    { 'data-ons-short': '' },
    { 'data-ons-key': 'allplan' },
    { 'data-ons-key': 'note-1' },
    { 'data-ons-copy': '10.0.0.1:27015', 'data-ons-clipboard': '', hidden: '' },
    ...extra,
  ]);

const listeners = {};
const content = {
  elements: [],
  set innerHTML(html) {
    this.html = html;
    this.elements = JSON.parse(html).map(element);
    focused = null;
    scroll = [0, 0]; // as if the page had been rebuilt
  },
  get innerHTML() { return this.html; },
  querySelectorAll(selector) {
    return this.elements.filter((el) => matches(el, selector));
  },
  addEventListener: (name, listener) => (listeners[name] = listener),
};
content.innerHTML = markup();

const toast = element({ 'data-copied': 'Copied' });
const badge = element({ 'data-onsite-unread': '' });
const stale = element({ 'data-ons-stale': '', hidden: '' });
let reloads = 0;
let dialog = null;
const root = {
  getAttribute: () => '/state',
  querySelector: (selector) =>
    ({ '[data-ons-content]': content, '[data-ons-stale]': stale })[selector] ||
    toast,
};
const page = {
  hidden: false,
  get activeElement() { return focused; },
  querySelector: (selector) =>
    selector === 'dialog[open]' ? dialog : root,
  querySelectorAll: () => [badge],
  addEventListener: (name, listener) => (listeners[name] = listener),
};

let time = 0;
let nextId = 1;
const copied = [];
const timers = new Map();
const requests = [];
const env = {
  fetch: (url, options) =>
    new Promise((resolve, reject) => {
      requests.push({ url, options, resolve, reject, at: time });
      options.signal.addEventListener('abort', () => reject(new Error()));
    }),
  setTimeout(callback, ms) {
    timers.set(nextId, { callback, at: time + ms });
    return nextId++;
  },
  clearTimeout: (id) => timers.delete(id),
  AbortController,
  clipboard: { writeText: async (text) => copied.push(text) },
  getScroll: () => scroll,
  scrollTo: (x, y) => (scroll = [x, y]),
  now: () => time,
  reload: () => reloads++,
};
const settle = () => new Promise((resolve) => setImmediate(resolve));
async function advance(ms) {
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
}
async function answer(payload, { status = 200, redirected = false,
                                 type = 'application/json' } = {}) {
  requests.at(-1).resolve({
    status, redirected, headers: { get: () => type },
    json: async () => payload,
  });
  await settle();
}

const find = (name, value) =>
  content.querySelectorAll(
    value === undefined ? `[${name}]` : `[${name}="${value}"]`,
  )[0];
const messages = () =>
  content.querySelectorAll('[data-ons-message]').map((el) => !el.hidden);
const dates = () =>
  content.querySelectorAll('[data-ons-date]').map((el) => !el.hidden);
const fire = (name, target) =>
  listeners[name]({ target, preventDefault: () => {} });
const type = (value) => {
  const input = find('data-ons-search');
  input.value = value;
  fire('input', input);
};
const choose = (value) => {
  const select = find('data-ons-status');
  select.value = value;
  fire('change', select);
};

script.init(page, env);
(async () => {
%s
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
"""


def _run(body: str) -> None:
    assert _NODE_BIN
    result = subprocess.run(  # noqa: S603
        [_NODE_BIN, '-e', _HARNESS.replace('%s', body), str(_SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_enhances_the_page_and_asks_every_30_seconds():
    _run("""
  assert.equal(find('data-ons-script').hidden, false);
  assert.equal(find('data-ons-copy').hidden, false);
  await advance(29999);
  assert.equal(requests.length, 0);
  await advance(1);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/state');
  assert.equal(requests[0].options.cache, 'no-store');
  await answer({ html: markup(), unread: 0 });
  await advance(30000);
  assert.equal(requests.length, 2);
""")


def test_filters_by_category_text_and_status():
    _run("""
  fire('click', find('data-ons-category', 'tech'));
  assert.deepEqual(messages(), [true, false]);
  assert.deepEqual(dates(), [true, false]);
  assert.equal(find('data-ons-category', 'tech').attrs['aria-pressed'], 'true');
  fire('click', find('data-ons-category', 'all'));
  type('SHOWER');
  assert.deepEqual(messages(), [false, true]);
  assert.deepEqual(dates(), [false, true]);
  type('');
  choose('new');
  assert.deepEqual(messages(), [true, false]);
  choose('resolved');
  assert.deepEqual(messages(), [false, true]);
  assert.equal(find('data-ons-empty').hidden, true);
  type('nothing like this');
  assert.equal(find('data-ons-empty').hidden, false);
""")


def test_refresh_keeps_what_the_guest_has_set():
    _run("""
  fire('click', find('data-ons-category', 'tech'));
  choose('new');
  type('switch');
  find('data-ons-key', 'note-1').open = true;
  const input = find('data-ons-search');
  input.focus();
  input.selectionStart = 2;
  input.selectionEnd = 4;
  scroll = [0, 420];
  await advance(30000);
  await answer({ html: markup([{ id: 'fresh' }]), unread: 3 });

  assert.ok(find('id', 'fresh'));
  assert.notEqual(find('data-ons-search'), input);
  assert.equal(find('data-ons-search').value, 'switch');
  assert.equal(find('data-ons-status').value, 'new');
  assert.equal(find('data-ons-category', 'tech').attrs['aria-pressed'], 'true');
  assert.deepEqual(messages(), [true, false]);
  assert.equal(find('data-ons-key', 'note-1').open, true);
  assert.equal(find('data-ons-key', 'allplan').open, false);
  assert.equal(focused, find('data-ons-search'));
  assert.deepEqual([focused.selectionStart, focused.selectionEnd], [2, 4]);
  assert.deepEqual(scroll, [0, 420]);
  assert.equal(badge.textContent, '3');
""")


def test_full_timetable_replaces_the_short_list():
    _run("""
  const details = find('data-ons-key', 'allplan');
  details.open = true;
  fire('toggle', details);
  assert.equal(find('data-ons-short').hidden, true);
  await advance(30000);
  await answer({ html: markup(), unread: 0 });
  assert.equal(find('data-ons-key', 'allplan').open, true);
  assert.equal(find('data-ons-short').hidden, true);
""")


@pytest.mark.parametrize(
    'reply',
    [
        '{}, { status: 403 }',
        "{ html: markup([{ id: 'fresh' }]) }, { redirected: true }",
        "{ html: markup([{ id: 'fresh' }]) }, { type: 'text/html' }",
        "{ html: '' }",
    ],
)
def test_failed_answer_keeps_the_content(reply):
    _run(f"""
  const before = content.elements;
  await advance(30000);
  await answer({reply});
  assert.equal(content.elements, before);
  await advance(30000);
  assert.equal(requests.length, 2);
""")


def test_times_out_and_goes_on():
    _run("""
  await advance(30000);
  await advance(10000);
  assert.equal(requests[0].options.signal.aborted, true);
  await advance(30000);
  assert.equal(requests.length, 2);
""")


def test_no_refresh_while_hidden_or_with_an_open_dialog():
    _run("""
  page.hidden = true;
  await advance(60000);
  page.hidden = false;
  dialog = {};
  await advance(60000);
  assert.equal(requests.length, 0);
  dialog = null;
  await advance(30000);
  assert.equal(requests.length, 1);

  // Opened while the answer was on its way.
  const before = content.elements;
  dialog = {};
  await answer({ html: markup([{ id: 'fresh' }]), unread: 0 });
  assert.equal(content.elements, before);
""")


def test_copies_an_address():
    _run("""
  fire('click', find('data-ons-copy'));
  await settle();
  assert.deepEqual(copied, ['10.0.0.1:27015']);
  assert.equal(toast.textContent, 'Copied');
  await advance(3200);
  assert.equal(toast.textContent, '');
""")


def test_marks_as_read_by_post_and_refreshes():
    _run("""
  const form = {
    hasAttribute: (name) => name === 'data-ons-read',
    getAttribute: () => '/read',
    querySelectorAll: () => [{ value: 'a:1' }, { value: 'b:2' }],
  };
  let prevented = false;
  listeners.submit({ target: form, preventDefault: () => (prevented = true) });
  assert.equal(prevented, true);
  assert.equal(requests[0].url, '/read');
  assert.equal(requests[0].options.method, 'POST');
  assert.equal(requests[0].options.redirect, 'manual');
  assert.equal(String(requests[0].options.body), 'read=a%3A1&read=b%3A2');
  await answer({}, { status: 0 });
  assert.equal(requests[1].url, '/state');
""")
