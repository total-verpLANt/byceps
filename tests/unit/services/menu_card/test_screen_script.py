from pathlib import Path
import shutil
import subprocess

import pytest


_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = _ROOT / 'byceps/static/behavior/menu_card_screen.js'

_NODE_BIN = shutil.which('node')

pytestmark = pytest.mark.skipif(
    _NODE_BIN is None, reason='Node.js is not installed'
)

# A fake page, clock and network around the script.
_HARNESS = """
const assert = require('node:assert/strict');
const screen = require(process.argv[1]);

const attrs = { 'data-state-url': '/state', 'data-revision': '3' };
// The pages of the stage are the `<main>` elements of its content.
const stage = {
  set innerHTML(html) {
    this.html = html;
    this.children = [...html.matchAll(/<main/g)].map(() => ({}));
  },
  get innerHTML() {
    return this.html;
  },
  getAttribute: (name) => attrs[name],
  setAttribute: (name, value) => (attrs[name] = value),
};
stage.innerHTML = 'old';

const pages = (count, text = '') => `${'<main>'.repeat(count)}${text}`;
// Without `data-turning` the style sheet shows the first page only.
const visible = () =>
  stage.children.flatMap((page, index) => {
    const shown = 'data-turning' in attrs ? !page.hidden : index === 0;
    return shown ? [index + 1] : [];
  });
const listeners = {};
const page = {
  visibilityState: 'visible',
  querySelector: () => stage,
  addEventListener: (name, listener) => (listeners[name] = listener),
};

let time = 0;
let nextId = 1;
const timers = new Map();
const requests = [];
const items = new Map();
const storage = {
  getItem: (key) => items.get(key) ?? null,
  setItem: (key, value) => items.set(key, value),
};
const env = {
  search: '',
  storage: () => storage,
  fetch: (url, options) =>
    new Promise((resolve, reject) => {
      requests.push({ url, options, resolve, reject, at: time });
      options.signal.addEventListener('abort', () => reject(new Error()));
    }),
  setTimeout: (callback, ms) => {
    timers.set(nextId, { callback, at: time + ms });
    return nextId++;
  },
  clearTimeout: (id) => timers.delete(id),
  AbortController,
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

function response(payload, overrides = {}) {
  return {
    status: 200,
    redirected: false,
    headers: { get: () => 'application/json' },
    json: () => Promise.resolve(payload),
    ...overrides,
  };
}

async function answer(result) {
  requests.at(-1).resolve(result);
  await settle();
}

// One turn of a combined show: the screen loads anew.
function reload(count) {
  stage.innerHTML = pages(count);
  delete attrs['data-turning'];
  timers.clear();
  screen.init(page, env);
}

screen.init(page, env);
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


def test_new_revision_replaces_the_content():
    run_scenario("""
    await advance(14999);
    assert.equal(requests.length, 0);
    await advance(1);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].url, '/state');

    await answer(response({ revision: 3, html: 'same' }));
    assert.equal(stage.innerHTML, 'old');

    await advance(15000);
    await answer(response({ revision: 4, html: 'new' }));
    assert.equal(stage.innerHTML, 'new');

    await advance(15000);
    await answer(response({ revision: 4, html: 'again' }));
    assert.equal(stage.innerHTML, 'new');
    console.log('done');
    """)


def test_failed_or_redirected_answer_keeps_the_content():
    run_scenario("""
    const newer = { revision: 9, html: 'bad' };
    const answers = [
      response(newer, { status: 404 }),
      response(newer, { status: 500 }),
      response(newer, { redirected: true }),
      response(newer, { headers: { get: () => 'text/html' } }),
      response(newer, { json: () => Promise.reject(new SyntaxError()) }),
      response(null),
      response({ revision: '9', html: 'bad' }),
      response({ revision: 9 }),
      response({ revision: 9, html: '' }),
    ];
    for (const bad of answers) {
      await advance(15000);
      await answer(bad);
      assert.equal(stage.innerHTML, 'old');
    }

    await advance(15000);
    requests.at(-1).reject(new TypeError('offline'));
    await settle();
    assert.equal(stage.innerHTML, 'old');

    await advance(15000);
    await answer(response({ revision: 4, html: 'new' }));
    assert.equal(stage.innerHTML, 'new');
    assert.equal(requests.length, answers.length + 2);
    console.log('done');
    """)


def test_hanging_request_is_aborted_and_never_doubled():
    run_scenario("""
    await advance(15000);
    listeners.visibilitychange();
    assert.equal(requests.length, 1);
    assert.equal(requests[0].options.signal.aborted, false);

    await advance(9999);
    assert.equal(requests.length, 1);
    await advance(1);
    assert.equal(requests[0].options.signal.aborted, true);
    // The wish of the wake-up is served right after the aborted request.
    assert.equal(requests.length, 2);

    await answer(response({ revision: 4, html: 'new' }));
    assert.equal(stage.innerHTML, 'new');
    await advance(15000);
    assert.equal(requests.length, 3);
    console.log('done');
    """)


def test_wake_up_polls_at_once():
    run_scenario("""
    await advance(5000);
    page.visibilityState = 'hidden';
    listeners.visibilitychange();
    assert.equal(requests.length, 0);

    page.visibilityState = 'visible';
    listeners.visibilitychange();
    assert.equal(requests.length, 1);
    await answer(response({ revision: 3, html: 'same' }));

    // The timer of before the wake-up is gone.
    await advance(14999);
    assert.equal(requests.length, 1);
    await advance(1);
    assert.equal(requests.length, 2);
    console.log('done');
    """)


def test_pages_take_turns_in_an_endless_loop():
    run_scenario("""
    stage.innerHTML = pages(3);
    assert.deepEqual(visible(), [1]);
    await advance(14999);
    assert.deepEqual(visible(), [1]);
    await advance(1);
    assert.deepEqual(visible(), [2]);

    for (const number of [3, 1, 2, 3, 1]) {
      await answer(response({ revision: 3, html: 'same' }));
      await advance(15000);
      assert.deepEqual(visible(), [number]);
    }
    console.log('done');
    """)


def test_one_page_never_rotates():
    run_scenario("""
    stage.innerHTML = pages(1);
    for (let turn = 0; turn < 4; turn++) {
      await advance(15000);
      assert.deepEqual(visible(), [1]);
      await answer(response({ revision: 3, html: 'same' }));
    }
    console.log('done');
    """)


def test_new_content_keeps_the_page_number_if_it_still_exists():
    run_scenario("""
    stage.innerHTML = pages(2);
    await advance(15000);
    assert.deepEqual(visible(), [2]);

    await answer(response({ revision: 4, html: pages(3, 'new') }));
    assert.equal(stage.innerHTML, pages(3, 'new'));
    assert.deepEqual(visible(), [2]);
    await advance(15000);
    assert.deepEqual(visible(), [3]);

    await answer(response({ revision: 5, html: pages(2, 'short') }));
    assert.deepEqual(visible(), [1]);
    await advance(15000);
    assert.deepEqual(visible(), [2]);
    console.log('done');
    """)


def test_a_menu_that_grows_to_two_pages_starts_to_rotate():
    run_scenario("""
    stage.innerHTML = pages(1);
    await advance(15000);
    await answer(response({ revision: 4, html: pages(2) }));
    assert.deepEqual(visible(), [1]);
    await advance(15000);
    assert.deepEqual(visible(), [2]);
    console.log('done');
    """)


def test_pages_take_turns_while_the_server_cannot_be_reached():
    run_scenario("""
    stage.innerHTML = pages(2);
    for (const number of [2, 1, 2, 1]) {
      await advance(15000);
      assert.deepEqual(visible(), [number]);
      requests.at(-1).reject(new TypeError('offline'));
      await settle();
    }
    assert.equal(requests.length, 4);

    // A request that hangs does not stop the turns either.
    await advance(15000);
    assert.deepEqual(visible(), [2]);
    await advance(9000);
    await advance(6000);
    assert.deepEqual(visible(), [1]);
    console.log('done');
    """)


def test_in_a_show_each_turn_goes_on_after_the_page_shown_last():
    run_scenario("""
    env.search = '?embedded=1';
    reload(3);
    assert.deepEqual(visible(), [1]);
    await advance(15000);
    assert.deepEqual(visible(), [2]);

    reload(3);
    assert.deepEqual(visible(), [3]);
    reload(3);
    assert.deepEqual(visible(), [1]);
    reload(3);
    assert.deepEqual(visible(), [2]);
    reload(1);
    assert.deepEqual(visible(), [1]);
    console.log('done');
    """)


def test_a_stand_alone_screen_starts_with_its_first_page():
    run_scenario("""
    for (let turn = 0; turn < 2; turn++) {
      reload(3);
      assert.deepEqual(visible(), [1]);
      await advance(15000);
      assert.deepEqual(visible(), [2]);
    }
    assert.equal(items.size, 0);
    console.log('done');
    """)


def test_a_show_without_usable_storage_gives_no_error():
    run_scenario("""
    env.search = '?embedded=1';
    const refused = () => {
      throw new Error('SecurityError');
    };
    for (const broken of [undefined, refused]) {
      env.storage = broken;
      reload(2);
      assert.deepEqual(visible(), [1]);
      await advance(15000);
      assert.deepEqual(visible(), [2]);
    }
    console.log('done');
    """)
