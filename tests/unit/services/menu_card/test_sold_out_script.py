import pytest

from .test_admin_script import _CHROMIUM_BIN, _HARNESS, _load, _ROOT


_BEHAVIOR = _ROOT / 'byceps/static/behavior'

pytestmark = pytest.mark.skipif(
    _CHROMIUM_BIN is None, reason='Chromium is not installed'
)

_RETURN = '/menu-cards/parties/p?dialog=sold-out'

# A network the scenario answers by hand, on top of the recorded form posts.
_NETWORK = f"""
const RETURN = new URL('{_RETURN}', location.href).href;
const requests = [];
const timeouts = [];
const abort = new AbortController();
AbortSignal.timeout = (ms) => (timeouts.push(ms), abort.signal);
window.fetch = (url, options) =>
  new Promise((resolve, reject) => {{
    requests.push({{
      url,
      method: options.method,
      body: String(options.body),
      resolve,
      reject,
    }});
    options.signal.addEventListener('abort', () => reject(new Error('abort')));
  }});

const connected = [];
const recordSubmit = HTMLFormElement.prototype.submit;
HTMLFormElement.prototype.submit = function () {{
  connected.push(this.isConnected);
  recordSubmit.call(this);
}};
// Stops the navigation of a submit that the script has left to the browser.
const native = [];
window.addEventListener('submit', (event) => {{
  if (!event.defaultPrevented) native.push(event.target.getAttribute('action'));
  event.preventDefault();
}});

const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const page = (list, cards) => `<!doctype html>
  ${{list === null ? '' : `<div data-mcs-list>${{list}}</div>`}}
  ${{cards === null ? '' : `<div data-mcl-cards>${{cards}}</div>`}}`;
const answer = async (number, overrides = {{}}) => {{
  requests[number].resolve({{
    ok: true,
    url: RETURN,
    text: async () => page($('#next-list').innerHTML, 'new cards'),
    ...overrides,
  }});
  await settle();
}};
const button = (id) => $(`#item-${{id}} button`);
const type = (text) => {{
  const input = $('[data-mcs-search] input');
  input.value = text;
  input.dispatchEvent(new Event('input', {{ bubbles: true }}));
}};
"""


def _entry(number: int, name: str, action: str, label: str) -> str:
    return f"""
    <li id="item-{number}"><b>{name}</b>
      <form action="/items/{number}/{action}" method="post">
        <input type="hidden" name="next" value="list">
        <button type="submit">{label}</button>
      </form>
    </li>"""


def _entries(cola: tuple[str, str], water: tuple[str, str]) -> str:
    return f"""
    <section data-mcs-menu><h3>Bar</h3><ul>
      {_entry(1, 'Cola', *cola)}{_entry(2, 'Wasser', *water)}
    </ul></section>
    <p data-mcs-nothing hidden>Nothing found.</p>"""


_OPEN = ('sold-out', 'Sold out')
_SOLD = ('available', 'Available again')

_SEARCH = """
<div data-mcs-search hidden>
  <input type="search" autofocus>
  <p data-mcs-hits data-mcs-text="Hits: {number}"></p>
</div>"""

_LIST = f"""
{_SEARCH}
<div data-mcs-list>{_entries(_OPEN, _OPEN)}</div>"""

# What the server answers after "Cola" was reported as sold out.
_NEXT = f'<template id="next-list">{_entries(_SOLD, _OPEN)}</template>'


def _dialog(*, opened: bool = True) -> str:
    return f"""
<a id="report" href="/sold-out" data-mca-open="mca-sold-out">Report</a>
<div data-mcl-cards>old cards</div>
<dialog class="mca-dialog mce-dialog" id="mca-sold-out"
        {'open' if opened else ''}>
  <div data-mcs-return="{_RETURN}">
    <a href="/list" data-mca-close>x</a>
    {_LIST}
  </div>
</dialog>
{_NEXT}
"""


def run_scenario(tmp_path, scenario: str, *, body: str | None = None) -> None:
    scripts = ''.join(
        f'<script src="{(_BEHAVIOR / name).as_uri()}"></script>'
        for name in ('menu_card_admin.js', 'menu_card_sold_out.js')
    )
    page = tmp_path / 'page.html'
    page.write_text(
        f"""<!doctype html><meta charset="utf-8">
<body>{_dialog() if body is None else body}
<script>{_HARNESS}\n{_NETWORK}</script>
{scripts}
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

    result, errors = _load(tmp_path, page.as_uri())
    assert (result, errors) == ('done', [])


def test_report_in_the_dialog_updates_list_and_cards(tmp_path):
    run_scenario(
        tmp_path,
        """
    type('col');
    button(1).focus();
    button(1).click();
    await settle();

    same(requests.length, 1);
    same(requests[0].url.endsWith('/items/1/sold-out'), true);
    same([requests[0].method, requests[0].body], ['POST', 'next=list']);
    same(timeouts, [10000]);

    await answer(0);

    same(button(1).textContent, 'Available again');
    same($('[data-mcl-cards]').textContent, 'new cards');
    same($('[data-mcs-search] input').value, 'col');
    // the filter applies to the new list too
    same([$('#item-1').hidden, $('#item-2').hidden], [false, true]);
    same($('[data-mcs-hits]').textContent, 'Hits: 1');
    same(document.activeElement === button(1), true);
    same($('#mca-sold-out').open, true);
    same([sent, native], [[], []]);
    """,
    )


def test_focus_is_not_taken_from_the_search_field(tmp_path):
    run_scenario(
        tmp_path,
        """
    button(1).focus();
    button(1).click();
    $('[data-mcs-search] input').focus();
    await settle();
    await answer(0);

    same(document.activeElement === $('[data-mcs-search] input'), true);
    """,
    )


def test_focus_returns_to_an_entry_that_was_clicked_without_focus(tmp_path):
    run_scenario(
        tmp_path,
        """
    document.activeElement.blur();
    button(2).click();
    await settle();
    await answer(0);

    same(document.activeElement === button(2), true);
    """,
    )


# fmt: off
@pytest.mark.parametrize(
    'failure',
    [
        "requests[0].reject(new TypeError('offline'))",
        'abort.abort()',
        'answer(0, { ok: false })',
        "answer(0, { url: new URL('/authentication/log_in', RETURN).href })",
        "answer(0, { url: RETURN.replace('?dialog=sold-out', '') })",
        "answer(0, { url: RETURN.replace('parties/p', 'parties/q') })",
        "answer(0, { text: () => Promise.reject(new TypeError('cut off')) })",
        "answer(0, { text: async () => page(null, 'new cards') })",
        "answer(0, { text: async () => page('new list', null) })",
    ],
    ids=[
        'network', 'timeout', 'status', 'login', 'no-dialog', 'other-party',
        'body', 'no-list', 'no-cards',
    ],
)
# fmt: on
def test_a_failed_request_submits_the_form_normally(tmp_path, failure):
    run_scenario(
        tmp_path,
        f"""
    button(1).click();
    await settle();
    {failure};
    await settle();

    same(sent.map((form) => [form.action, form.method, form.data]), [
      ['/items/1/sold-out', 'post', {{ next: 'list' }}],
    ]);
    same(connected, [true]);
    same($('[data-mcl-cards]').textContent, 'old cards');
    same(button(1).textContent, 'Sold out');

    // the page is on its way out, so later taps are left to the browser
    button(2).click();
    await settle();
    same(requests.length, 1);
    same(native, ['/items/2/sold-out']);
    """,
    )


def test_taps_are_sent_one_after_the_other_and_only_once(tmp_path):
    run_scenario(
        tmp_path,
        """
    button(1).click();
    button(1).click();
    button(2).click();
    await settle();
    same(requests.length, 1);

    await answer(0);

    // the second form was replaced in the meantime and is still sent
    same(requests.length, 2);
    same(requests[1].url.endsWith('/items/2/sold-out'), true);
    same(requests[1].body, 'next=list');

    await answer(1);
    button(1).click();
    await settle();
    same(requests.length, 3);
    same([sent, native], [[], []]);
    """,
    )


def test_a_replaced_form_can_still_be_submitted_normally(tmp_path):
    run_scenario(
        tmp_path,
        """
    button(1).click();
    button(2).click();
    await settle();
    await answer(0);
    requests[1].reject(new TypeError('offline'));
    await settle();

    same(sent.map((form) => form.action), ['/items/2/sold-out']);
    same(connected, [true]);
    """,
    )


def test_a_page_from_the_history_cache_sends_again(tmp_path):
    run_scenario(
        tmp_path,
        """
    button(1).click();
    await settle();
    requests[0].reject(new TypeError('offline'));
    await settle();

    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: true })
    );
    button(1).click();
    await settle();
    same(requests.length, 2);
    """,
    )


def test_opening_the_dialog_focuses_the_search_field(tmp_path):
    # opened by the server
    run_scenario(
        tmp_path,
        """
    assert($('#mca-sold-out').matches(':modal'), 'dialog is not modal');
    same(document.activeElement === $('[data-mcs-search] input'), true);
    """,
    )
    # opened by the button
    run_scenario(
        tmp_path,
        """
    same($('#mca-sold-out').open, false);
    $('#report').click();
    assert($('#mca-sold-out').matches(':modal'), 'dialog is not modal');
    same(document.activeElement === $('[data-mcs-search] input'), true);
    """,
        body=_dialog(opened=False),
    )


def test_stand_alone_page_filters_and_submits_as_usual(tmp_path):
    run_scenario(
        tmp_path,
        """
    same($('[data-mcs-search]').hidden, false);
    type('WASSER');
    same([$('#item-1').hidden, $('#item-2').hidden], [true, false]);
    type('nothing like it');
    same($('[data-mcs-menu]').hidden, true);
    same($('[data-mcs-nothing]').hidden, false);
    type('');
    same($('[data-mcs-hits]').textContent, '');

    button(1).click();
    await settle();
    same(requests, []);
    same(native, ['/items/1/sold-out']);
    """,
        body=_LIST,
    )


# fmt: off
@pytest.mark.parametrize(
    'body',
    [
        '<p>a page without any of the parts</p>',
        '<div data-mcs-list><p>No published menu has entries yet.</p></div>',
        (
            '<dialog class="mca-dialog" id="d"><div data-mcs-return="/x">'
            '<div data-mcs-list></div></div></dialog>'
        ),
    ],
    ids=['no-parts', 'no-menus', 'empty-dialog'],
)
# fmt: on
def test_missing_parts_raise_no_error(tmp_path, body):
    run_scenario(tmp_path, 'await settle();', body=body)
