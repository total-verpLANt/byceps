"""
tests.unit.services.announcement.test_editor_script
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import shutil
import subprocess

import pytest


_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = _ROOT / 'byceps/static/behavior/announcement_admin.js'

_NODE_BIN = shutil.which('node')

pytestmark = pytest.mark.skipif(
    _NODE_BIN is None, reason='Node.js is not installed'
)

# A fake page that keeps what the script stores across its page loads.
_HARNESS = """
const assert = require('node:assert/strict');
const script = require(process.argv[1]);

const store = new Map();
globalThis.sessionStorage = {
  getItem: (key) => store.get(key) ?? null,
  setItem: (key, value) => store.set(key, value),
  removeItem: (key) => store.delete(key),
};
const scrolled = [];
globalThis.window = { scrollY: 0, scrollTo: (to) => scrolled.push(to.top) };

const load = (pathname, dialog = null) => {
  globalThis.location = { pathname };
  const listeners = {};
  script.init({
    addEventListener: (name, listener) => (listeners[name] = listener),
    querySelector: () => dialog,
    querySelectorAll: () => [],
  });
  return listeners;
};
const open = (listeners, pathname) =>
  listeners.click({ target: { closest: () => ({ pathname }) } });
"""


def _run(body: str) -> None:
    result = subprocess.run(  # noqa: S603
        [_NODE_BIN, '-e', _HARNESS + body, str(_SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_times_read_like_those_of_the_server():
    _run("""
  const at = (value) => script.formatTime(
    value, '2026-06-20T10:00', '2026-06-18T17:00 2026-06-22T14:00',
    'So Mo Di Mi Do Fr Sa');

  assert.equal(at('2026-06-20T15:00'), '15:00');
  assert.equal(at('2026-06-19T21:45'), 'Fr 21:45');
  assert.equal(at('2026-06-10T21:45'), '10.6. 21:45');
""")


def test_keeps_the_position_across_the_loads_of_a_dialog():
    _run("""
  window.scrollY = 300;
  open(load('/onsite/'), '/onsite/');

  // The page with the dialog, then the same page after closing or saving.
  load('/onsite/');
  assert.deepEqual(scrolled, [300]);

  // A position is used once, and only on its page.
  load('/onsite/');
  open(load('/onsite/'), '/onsite/');
  load('/other/');
  assert.deepEqual(scrolled, [300]);
""")


def test_keeps_the_position_when_saving_is_refused():
    _run("""
  let submit;
  const dialog = {
    querySelector: () => ({ pathname: '/onsite/' }),
    addEventListener: (name, listener) => (submit = listener),
  };
  window.scrollY = 120;
  load('/onsite/', dialog);
  submit();

  // The refused page has the address of the POST, its close link the old one.
  load('/onsite/messages', dialog);

  assert.deepEqual(scrolled, [120]);
""")


def test_closing_a_dialog_without_a_close_link_cleans_the_address():
    _run("""
  const replaced = [];
  globalThis.history = { replaceState: (a, b, url) => replaced.push(url) };
  const run = (link) => {
    const listeners = {};
    const dialog = {
      removeAttribute: () => {},
      showModal: () => {},
      addEventListener: (name, listener) => (listeners[name] = listener),
      querySelector: (selector) =>
        selector === 'a[data-ann-close]' ? link : null,
    };
    globalThis.location = {
      pathname: '/edit',
      href: 'https://admin.example/edit?tpl=1&dialog=delete',
    };
    script.init({
      addEventListener: () => {},
      querySelector: () => dialog,
      querySelectorAll: () => [dialog],
    });
    listeners.close();
  };

  run(null);
  run({ pathname: '/list', href: 'https://admin.example/list' });

  assert.deepEqual(replaced, [
    'https://admin.example/edit?tpl=1',
    'https://admin.example/list',
  ]);
""")
