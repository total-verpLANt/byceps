from base64 import b64decode
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time
from types import SimpleNamespace
from urllib.parse import unquote

from jinja2 import Environment
import pytest


_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = _ROOT / 'byceps/static/behavior/menu_card_admin.js'
_OVERVIEW = _ROOT / (
    'byceps/services/menu_card/blueprints/admin/templates'
    '/admin/menu_card/index_for_party.html'
)

_CHROMIUM_BIN = shutil.which('chromium') or shutil.which('chromium-browser')

pytestmark = pytest.mark.skipif(
    _CHROMIUM_BIN is None, reason='Chromium is not installed'
)

# Records what would leave the page: form posts and clipboard writes.
_HARNESS = """
const sent = [];
const copied = [];
const errors = [];
window.onerror = (message) => errors.push(message);
window.onunhandledrejection = (event) => errors.push(String(event.reason));
HTMLFormElement.prototype.submit = HTMLFormElement.prototype.requestSubmit =
  function () {
    sent.push({
      action: this.getAttribute('action'),
      method: this.method,
      data: Object.fromEntries(new FormData(this)),
    });
  };
Object.defineProperty(navigator, 'clipboard', {
  value: { writeText: async (text) => void copied.push(text) },
});

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
// Resolves after the listeners of the script, as they were added first.
const closed = (selector, close) =>
  new Promise((resolve) => {
    $(selector).addEventListener('close', resolve, { once: true });
    close();
  });
const key = (element, name) =>
  element.dispatchEvent(
    new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true })
  );

function assert(condition, message) {
  if (!condition) throw new Error(message || 'assertion failed');
}
function same(actual, expected) {
  const [a, e] = [JSON.stringify(actual), JSON.stringify(expected)];
  assert(a === e, `${a} != ${e}`);
}

function fire(element, type, init = {}) {
  const event = new DragEvent(type, {
    bubbles: true,
    cancelable: true,
    dataTransfer: new DataTransfer(),
    ...init,
  });
  element.dispatchEvent(event);
  return event;
}
// Drags an entry by its grip and drops it on the upper or lower half.
function drag(from, onto, half) {
  const target = $(`#${onto}`);
  const box = target.getBoundingClientRect();
  const clientY = box.top + box.height * (half === 'after' ? 0.75 : 0.25);
  fire($(`#${from} .mce-grip`), 'dragstart');
  const over = fire(target, 'dragover', { clientY });
  const line = [...target.classList].filter((c) => c.startsWith('mce-drop-'));
  if (over.defaultPrevented) fire(target, 'drop', { clientY });
  fire($(`#${from} .mce-grip`), 'dragend');
  return { accepted: over.defaultPrevented, line };
}
"""


def _item(number: int) -> str:
    return f"""
    <li class="mce-item" id="item-{number}"
        data-mce-position-url="/items/{number}/position">
      <details class="mce-menu" id="order-{number}">
        <summary class="mce-grip">::</summary>
        <div class="mce-menu-list"><button type="button">Up</button></div>
      </details>
      <span>Entry {number}</span>
    </li>"""


def _section(name: str, numbers: range) -> str:
    items = ''.join(_item(number) for number in numbers)
    return f"""
    <section id="section-{name}">
      <button type="button" data-mce-collapse="rows-{name}"
              aria-expanded="true" hidden>v</button>
      <div id="rows-{name}">
        <ul class="mce-items" data-mce-sortable>{items}</ul>
      </div>
    </section>"""


def _code_field(prefix: str) -> str:
    return f"""
    <textarea class="mce-image-code" id="{prefix}-1" readonly>&lt;img
 src="/{prefix}.svg"&gt;</textarea>
    <button type="button" data-mca-copy="{prefix}-1" data-mca-copied="Copied"
            hidden><span aria-live="polite">Copy code</span></button>"""


_EDITOR = f"""
<details class="mce-menu" id="status"><summary>Published</summary>
  <div class="mce-menu-list"><a class="mce-choice" href="#x">Open</a></div>
</details>
<details class="mce-menu" id="options"><summary>Options</summary>
  <div class="mce-menu-list"><a class="mce-choice" href="#y">Edit</a></div>
</details>
<p id="outside">outside</p>
{_section('a', range(1, 5))}
{_section('b', range(5, 7))}
<form action="/edit" method="get">
  <select name="view" data-mce-view>
    <option value="poster" data-src="poster.html" selected>P</option>
    <option value="portrait" data-src="portrait.html">H</option>
  </select>
</form>
<iframe id="mce-frame" class="mce-frame mce-frame-poster"
        src="poster.html"></iframe>
<a id="zoom-link" data-mca-open="mce-zoom" data-mce-zoom
   href="poster.html">Zoom</a>
<dialog class="mca-dialog mce-dialog mce-zoom" id="mce-zoom">
  <button type="button" data-mca-close>x</button>
  <iframe class="mce-frame" data-mce-zoom-frame></iframe>
</dialog>
{_code_field('mce-image')}
<a id="embed-link" href="#mce-image" data-mca-open="mce-embed">Embed</a>
<dialog class="mca-dialog mce-dialog" id="mce-embed">
  <button type="button" data-mca-close>x</button>
  {_code_field('mce-embed')}
</dialog>
<dialog class="mca-dialog mce-dialog" id="mce-form" open>
  <form class="mce-form"><input name="name"></form>
</dialog>
"""


def run_scenario(
    tmp_path: Path,
    scenario: str,
    *,
    body: str = _EDITOR,
    before: str = '',
    url_hash: str = '',
) -> None:
    for name in ('poster', 'portrait'):
        (tmp_path / f'{name}.html').write_text(name, encoding='utf-8')
    page = tmp_path / 'page.html'
    page.write_text(
        f"""<!doctype html><meta charset="utf-8">
<style>li {{ height: 40px; }} details {{ display: inline-block; }}</style>
<body>{body}
<script>{_HARNESS}\n{before}</script>
<script src="{_SCRIPT.as_uri()}"></script>
<script>
(async () => {{
  let result = 'done';
  try {{
    {scenario}
    await tick();
  }} catch (error) {{
    result = String(error.stack);
  }}
  console.log(`RESULT:${{btoa(encodeURIComponent(JSON.stringify([result, errors])))}}:`);
}})();
</script>""",
        encoding='utf-8',
    )

    result, errors = _load(tmp_path, page.as_uri() + url_hash)
    assert (result, errors) == ('done', [])


def _load(tmp_path: Path, url: str) -> list:
    """Open the page and wait until it logs its result."""
    log = tmp_path / 'chromium.log'
    with log.open('wb') as stderr:
        browser = subprocess.Popen(  # noqa: S603 -- fixed local chromium binary
            [
                _CHROMIUM_BIN,
                '--headless',
                '--no-sandbox',
                '--disable-gpu',
                '--enable-logging=stderr',
                f'--user-data-dir={tmp_path / "profile"}',
                url,
            ],
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            start_new_session=True,
        )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            output = log.read_text(errors='replace')
            found = re.search(r'RESULT:([A-Za-z0-9+/=]+):', output)
            if found:
                return json.loads(unquote(b64decode(found[1]).decode()))
            time.sleep(0.05)
        raise AssertionError(f'no result from the page:\n{output}')
    finally:
        os.killpg(browser.pid, signal.SIGKILL)
        browser.wait()


def test_only_one_menu_is_open_and_outside_click_closes(tmp_path):
    run_scenario(
        tmp_path,
        """
    const [status, options] = [$('#status'), $('#options')];
    status.querySelector('summary').click();
    same([status.open, options.open], [true, false]);
    options.querySelector('summary').click();
    same([status.open, options.open], [false, true]);
    options.querySelector('.mce-menu-list').click();
    same(options.open, true);
    $('#outside').click();
    same(options.open, false);
    """,
    )


def test_escape_closes_the_menu_and_focuses_its_summary(tmp_path):
    run_scenario(
        tmp_path,
        """
    $('#mce-form').close();
    const options = $('#options');
    options.querySelector('summary').click();
    options.querySelector('a').focus();
    key(options.querySelector('a'), 'Tab');
    same(options.open, true);
    key(options.querySelector('a'), 'Escape');
    same(options.open, false);
    same(document.activeElement === options.querySelector('summary'), true);
    """,
    )


def test_dialogs_become_modal_and_return_the_focus(tmp_path):
    run_scenario(
        tmp_path,
        """
    assert($('#mce-form').matches(':modal'), 'server dialog is not modal');
    await closed('#mce-form', () => $('#mce-form').close());

    const link = $('#embed-link');
    link.click();
    assert($('#mce-embed').matches(':modal'), 'embed dialog is not modal');
    same(location.hash, '');
    await closed('#mce-embed', () => $('#mce-embed [data-mca-close]').click());
    same($('#mce-embed').open, false);
    same(document.activeElement === link, true);
    """,
    )


def test_closing_a_server_dialog_leaves_its_url(tmp_path):
    run_scenario(
        tmp_path,
        """
    const steps = history.length;
    same(location.hash, '#edit-1');
    await closed('#mce-form', () => $('#mce-form').close());
    same([location.search, location.hash], ['?tab=entries', '#item-1']);
    same(history.length, steps);
    """,
        body="""
<dialog class="mca-dialog mce-dialog" id="mce-form" open>
  <a href="?tab=entries#item-1" data-mca-back>Close</a>
</dialog>
""",
        url_hash='#edit-1',
    )


def test_copy_buttons_work_with_text_areas(tmp_path):
    run_scenario(
        tmp_path,
        """
    for (const prefix of ['mce-image', 'mce-embed']) {
      const button = $(`[data-mca-copy="${prefix}-1"]`);
      same(button.hidden, false);
      button.click();
      await tick();
      const field = $(`#${prefix}-1`);
      same(copied.at(-1), field.value);
      same([field.selectionStart, field.selectionEnd], [0, field.value.length]);
      same(button.textContent, 'Copied');
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
    same($('[data-mca-copy]').textContent, 'Copy code');
    """,
    )


def test_view_switch_and_zoom_without_history_steps(tmp_path):
    run_scenario(
        tmp_path,
        """
    const loaded = () =>
      new Promise((resolve) => setTimeout(resolve, 300));
    $('#mce-form').close();
    await loaded();
    const steps = history.length;
    const select = $('[data-mce-view]');
    const choose = (view) => {
      select.value = view;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    };

    choose('portrait');
    await loaded();
    let frame = $('#mce-frame');
    same(frame.getAttribute('src'), 'portrait.html');
    same(frame.className, 'mce-frame mce-frame-portrait');
    same($('#zoom-link').getAttribute('href'), 'portrait.html');
    same(sent, []);

    $('#zoom-link').click();
    let zoom = $('[data-mce-zoom-frame]');
    assert($('#mce-zoom').matches(':modal'), 'zoom is not modal');
    same(zoom.getAttribute('src'), 'portrait.html');
    same(zoom.className, 'mce-frame mce-frame-portrait');

    await loaded();
    $('#mce-zoom').close();
    choose('poster');
    await loaded();
    $('#zoom-link').click();
    zoom = $('[data-mce-zoom-frame]');
    same(zoom.getAttribute('src'), 'poster.html');
    same(zoom.className, 'mce-frame mce-frame-poster');
    await loaded();
    same(history.length, steps);
    """,
    )


# fmt: off
@pytest.mark.parametrize(
    ('dragged', 'target', 'half', 'position'),
    [
        # forwards: the index counts without the dragged entry
        ('item-1', 'item-3', 'before', '1'),
        ('item-1', 'item-3', 'after',  '2'),
        ('item-1', 'item-4', 'after',  '3'),
        # backwards
        ('item-4', 'item-1', 'before', '0'),
        ('item-4', 'item-2', 'before', '1'),
        ('item-3', 'item-1', 'after',  '1'),
    ],
)
# fmt: on
def test_drop_posts_the_final_index(tmp_path, dragged, target, half, position):
    number = dragged.removeprefix('item-')
    run_scenario(
        tmp_path,
        f"""
    $('#mce-form').close();
    $('#order-2 summary').click();
    const moved = drag('{dragged}', '{target}', '{half}');
    same(moved, {{ accepted: true, line: ['mce-drop-{half}'] }});
    same(sent, [{{
      action: '/items/{number}/position',
      method: 'post',
      data: {{ position: '{position}' }},
    }}]);
    same($('#order-2').open, false);
    same($$('.mce-drop-before, .mce-drop-after').length, 0);
    """,
    )


def test_drop_without_a_move_or_outside_the_list_posts_nothing(tmp_path):
    run_scenario(
        tmp_path,
        """
    $('#mce-form').close();
    same($('#item-1 .mce-grip').draggable, true);
    drag('item-2', 'item-1', 'after');
    drag('item-2', 'item-3', 'before');
    drag('item-2', 'item-2', 'after');
    same(drag('item-2', 'item-5', 'after'), { accepted: false, line: [] });
    // Something else than the grip, such as a link or a text selection.
    fire($('#item-1 span'), 'dragstart');
    same(fire($('#item-3'), 'dragover').defaultPrevented, false);
    same(sent, []);
    """,
    )


def test_sections_collapse_and_are_remembered(tmp_path):
    run_scenario(
        tmp_path,
        """
    const [a, b] = $$('[data-mce-collapse]');
    same([a.hidden, b.hidden], [false, false]);
    same([$('#rows-a').hidden, $('#rows-b').hidden], [false, true]);
    same(b.getAttribute('aria-expanded'), 'false');

    a.click();
    same($('#rows-a').hidden, true);
    same(a.getAttribute('aria-expanded'), 'false');
    same(sessionStorage.getItem('mce-closed-rows-a'), '1');
    b.click();
    same($('#rows-b').hidden, false);
    same(b.getAttribute('aria-expanded'), 'true');
    same(sessionStorage.getItem('mce-closed-rows-b'), null);
    """,
        before="sessionStorage.setItem('mce-closed-rows-b', '1');",
    )


def test_a_hash_into_a_closed_section_opens_it(tmp_path):
    run_scenario(
        tmp_path,
        """
    same([$('#rows-a').hidden, $('#rows-b').hidden], [true, false]);
    same(sessionStorage.getItem('mce-closed-rows-b'), null);

    location.hash = '#item-2';
    await new Promise((resolve) => setTimeout(resolve, 100));
    same($('#rows-a').hidden, false);
    """,
        before="""
        sessionStorage.setItem('mce-closed-rows-a', '1');
        sessionStorage.setItem('mce-closed-rows-b', '1');
        """,
        url_hash='#item-6',
    )


def test_storage_that_throws_leaves_the_page_working(tmp_path):
    run_scenario(
        tmp_path,
        """
    const [a] = $$('[data-mce-collapse]');
    same($('#rows-a').hidden, false);
    a.click();
    same($('#rows-a').hidden, true);
    a.click();
    same($('#rows-a').hidden, false);
    $('#mce-form').close();
    drag('item-1', 'item-2', 'after');
    same(sent.length, 1);
    """,
        before="""
        Object.defineProperty(window, 'sessionStorage', {
          get() { throw new DOMException('denied', 'SecurityError'); },
        });
        """,
    )


def test_list_page_dialogs_and_autosubmit_without_editor_parts(tmp_path):
    run_scenario(
        tmp_path,
        """
    assert($('#mca-copy').matches(':modal'), 'server dialog is not modal');
    const select = $('[data-mca-autosubmit]');
    select.value = '2';
    select.dispatchEvent(new Event('change', { bubbles: true }));
    same(sent.map((form) => form.data), [{ source: '2' }]);

    await closed('#mca-copy', () => $('#mca-copy [data-mca-close]').click());
    same($('#mca-copy').open, false);
    same(document.activeElement === $('#open-copy'), true);

    $('#open-new').click();
    assert($('#mca-new').matches(':modal'), 'dialog is not modal');
    key(document.body, 'Escape');
    """,
        body="""
<a id="open-copy" href="?dialog=copy" data-mca-open="mca-copy">Copy</a>
<a id="open-new" href="?dialog=new" data-mca-open="mca-new">New</a>
<dialog class="mca-dialog" id="mca-new"><p>New</p></dialog>
<dialog class="mca-dialog" id="mca-copy" open>
  <form action="/copy"><select name="source" data-mca-autosubmit>
    <option value="1">1</option><option value="2">2</option>
  </select></form>
  <a href="?" data-mca-close>Cancel</a>
</dialog>
""",
    )


_LOADED = """
    if (document.readyState !== 'complete') {
      await new Promise((resolve) => addEventListener('load', resolve));
    }
    // Chromium goes to the target of a hash around this time.
    await new Promise((resolve) => setTimeout(resolve, 300));
"""

_SERVER_DIALOG = """
<section id="section-a">
  <a id="opener" href="?add=a">Add entry</a>
  <dialog class="mca-dialog" id="add-a" open data-mca-focus="#opener">
    <a href="?#section-a" data-mca-close data-mca-back>x</a>
    <input id="name" autofocus>
  </dialog>
</section>
"""


@pytest.mark.parametrize('url_hash', ['#add-a', '#section-a'])
def test_a_hash_does_not_take_the_focus_from_the_form(tmp_path, url_hash):
    run_scenario(
        tmp_path,
        _LOADED
        + """
    same(document.activeElement.id, 'name');
    same(location.hash, '');
    """,
        body=_SERVER_DIALOG,
        url_hash=url_hash,
    )


@pytest.mark.parametrize(
    'close',
    ["$('#add-a').close()", "$('#add-a [data-mca-close]').click()"],
)
def test_closing_a_server_dialog_focuses_its_control(tmp_path, close):
    run_scenario(
        tmp_path,
        _LOADED
        + f"""
    await closed('#add-a', () => {close});
    same($('#add-a').open, false);
    same(document.activeElement.id, 'opener');
    same(location.hash, '#section-a');
    """,
        body=_SERVER_DIALOG,
        url_hash='#add-a',
    )


def test_the_control_behind_a_dialog_is_shown_and_near(tmp_path):
    run_scenario(
        tmp_path,
        _LOADED
        + """
    same($('#rows-a').hidden, false);
    const box = $('#opener').getBoundingClientRect();
    assert(box.top >= 0 && box.bottom <= innerHeight, `top: ${box.top}`);
    await closed('#edit-1', () => $('#edit-1').close());
    same(document.activeElement.id, 'opener');
    """,
        body="""
<div style="height: 3000px"></div>
<button type="button" data-mce-collapse="rows-a" hidden>v</button>
<div id="rows-a"><a id="opener" href="?item=1">Edit</a></div>
<dialog class="mca-dialog" id="edit-1" open data-mca-focus="#opener">
  <input>
</dialog>
<div style="height: 3000px"></div>
""",
        before="sessionStorage.setItem('mce-closed-rows-a', '1');",
        url_hash='#edit-1',
    )


def test_a_closed_overview_dialog_leaves_its_url(tmp_path):
    # New, copy, delete and sold-out close through such a link.
    run_scenario(
        tmp_path,
        """
    same(location.search, '?dialog=x');
    await closed('#dialog', () => $('#dialog [data-mca-close]').click());
    same(location.search, '?list');
    """,
        body="""
<dialog class="mca-dialog" id="dialog" open>
  <a href="?list" data-mca-close>x</a>
</dialog>
""",
        url_hash='?dialog=x',
    )


def _overview_dialog(name: str, *, opened: bool) -> str:
    """Render one dialog of the overview template."""
    source = _OVERVIEW.read_text(encoding='utf-8')
    head = re.search(
        r'\{%- macro dialog_head.*?endmacro %\}', source, re.DOTALL
    )
    dialog = re.search(
        rf'<dialog [^\n]*id="mca-{name}" aria.*?</dialog>', source, re.DOTALL
    )
    template = Environment(autoescape=True).from_string(head[0] + dialog[0])

    party = SimpleNamespace(id='p', title='Party')
    return template.render(
        _=lambda text, **kwargs: text,
        icon=lambda name: '',
        url_for=lambda *args, **kwargs: '#',
        party=party,
        source=party,
        sources=[party],
        source_cards=[],
        templates=[],
        open_dialog=name if opened else None,
    )


@pytest.mark.parametrize('by_server', [False, True])
@pytest.mark.parametrize(
    ('name', 'field'), [('new', 'mca-title'), ('copy', 'mca-source')]
)
def test_overview_dialog_opens_on_its_first_field(
    tmp_path, name, field, by_server
):
    opener = f'<a id="open" href="#" data-mca-open="mca-{name}">Open</a>'
    click = '' if by_server else "$('#open').click();"
    run_scenario(
        tmp_path,
        _LOADED
        + f"""
    {click}
    assert($('#mca-{name}').matches(':modal'), 'dialog is not modal');
    same(document.activeElement.id, '{field}');
    """,
        body=opener + _overview_dialog(name, opened=by_server),
    )
