"""
tests.unit.services.lan_tournament.test_start_flow_render
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import dataclasses
from datetime import datetime
import pathlib
import re
from types import SimpleNamespace

from jinja2 import DictLoader, Environment, StrictUndefined
import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as helpers,
)
from byceps.services.lan_tournament.tournament_seeding_service import (
    GenerationStatus,
)

from .test_seeding_render import (
    _ADMIN_BOARD,
    _ADMIN_SUBNAV,
    _ADMIN_TEMPLATE,
    _board,
    _LAYOUT,
    _ntranslate,
    _payload,
    _translate,
    FFA,
    SE,
)


_FLOW_TEMPLATE = pathlib.Path(
    'byceps/services/lan_tournament/blueprints/admin/templates'
    '/admin/lan_tournament/_start_flow.html'
)


@pytest.fixture(scope='module')
def flow_macros():
    env = Environment(
        undefined=StrictUndefined,
        autoescape=True,
        loader=DictLoader(
            {'_start_flow.html': _FLOW_TEMPLATE.read_text(encoding='utf-8')}
        ),
    )
    env.globals['_'] = lambda message: message
    return env.get_template('_start_flow.html').module


def _flow(*states):
    steps = tuple(
        SimpleNamespace(label=f'Step {number}', state=state)
        for number, state in enumerate(states, start=1)
    )
    return SimpleNamespace(steps=steps)


# fmt: off
@pytest.mark.parametrize(
    ('states', 'markers', 'current'),
    [
        (('current', 'todo', 'todo', 'todo'), ['1', '2', '3', '4'], 'Step 1'),
        (('done', 'current', 'todo', 'todo'), ['✓', '2', '3', '4'], 'Step 2'),
        (('done', 'done', 'current'),         ['✓', '✓', '3'],      'Step 3'),
        (('todo', 'todo', 'todo', 'todo'),    ['1', '2', '3', '4'], None),
    ],
)
# fmt: on
def test_stepper_marks_the_current_step(flow_macros, states, markers, current):
    html = str(flow_macros.stepper(_flow(*states)))

    assert re.findall(r'<li class="is-(\w+)"', html) == list(states)
    assert re.findall(r'<b aria-hidden="true">([^<]*)</b>', html) == markers
    assert re.findall(
        r'aria-current="step"><b[^>]*>[^<]*</b><span>([^<]*)</span>', html
    ) == ([current] if current else [])
    assert html.count('aria-current') == (1 if current else 0)
    assert re.findall(r'<li class="is-(\w+)".*?</li>', html) == list(states)
    hidden = {'done': ['Step done'], 'todo': ['Step open'], 'current': []}
    assert [
        re.findall(r'<span class="lt-flow-sr">([^<]*)</span>', item)
        for item in re.findall(r'<li .*?</li>', html)
    ] == [hidden[state] for state in states]


_GENERATED = 'S1A8EZAJYXM0155F'


@pytest.fixture(scope='module')
def board_env():
    env = Environment(
        undefined=StrictUndefined,
        autoescape=True,
        loader=DictLoader(
            {
                'layout/admin/lan_tournament.html': _LAYOUT,
                'admin': _ADMIN_TEMPLATE.read_text(),
                'admin/lan_tournament/_seeding_board.html': (
                    _ADMIN_BOARD.read_text()
                ),
                'admin/lan_tournament/_subnav.html': (
                    _ADMIN_SUBNAV.read_text()
                ),
                'admin/lan_tournament/_start_flow.html': (
                    _FLOW_TEMPLATE.read_text(encoding='utf-8')
                ),
            }
        ),
    )
    env.globals['_'] = _translate
    env.globals['ngettext'] = _ntranslate
    env.globals['url_for'] = lambda endpoint, **k: '/' + k.get(
        'filename', endpoint.lstrip('.')
    )
    return env


@pytest.fixture(autouse=True)
def plain_board_translations(monkeypatch):
    monkeypatch.setattr(helpers, 'gettext', _translate)
    monkeypatch.setattr(helpers, 'ngettext', _ntranslate)


def _render_board(env, board, *, flow=True, template='admin', **context):
    if flow:
        context['start_flow'] = _flow('done', 'current', 'todo', 'todo')
    html = env.get_template(template).render(
        party=SimpleNamespace(id='p0', title='Party'),
        tournament=SimpleNamespace(
            id='t0',
            name='Blitzschach am Kamin',
            tournament_status=SimpleNamespace(name='REGISTRATION_CLOSED'),
            contestant_type=SimpleNamespace(name='SOLO'),
            game_format=SimpleNamespace(name='SINGLE_ELIMINATION'),
            has_playoffs=False,
            elimination_mode=None,
        ),
        board=_payload(board),
        audit_rows=[],
        **context,
    )
    return re.sub(r'<script.*?</script>', '', html, flags=re.S)


def _split_at_bar(html):
    assert html.count('lt-flow-bar--sticky') == 1
    at = html.index('<div class="lt-flow-bar lt-flow-bar--sticky">')
    return html[:at], html[at:]


def _generate_forms(html):
    return re.findall(
        r'<form[^>]*action="/seeding_generate".*?</form>', html, re.S
    )


def _next_controls(html):
    return re.findall(r'<(?:a|button)\b[^>]*data-lt-flow-next[^>]*>', html)


# fmt: off
@pytest.mark.parametrize(
    ('generation', 'generate_forms', 'primary'),
    [
        (GenerationStatus.NOT_GENERATED, 1, '<button type="submit"'),
        (GenerationStatus.DIFFERS,       1, '<button type="submit"'),
        (GenerationStatus.MATCHES,       0, '<a class="button color-primary" href="/view"'),
    ],
)
# fmt: on
def test_board_bar_per_generation_state(
    board_env, generation, generate_forms, primary
):
    board = _board(generation=generation, generated_code=_GENERATED)

    html = _render_board(board_env, board)
    panels, bar = _split_at_bar(html)

    assert len(_next_controls(html)) == 1
    assert _next_controls(bar)[0].startswith(primary)
    assert _generate_forms(panels) == []
    assert len(_generate_forms(bar)) == generate_forms
    assert panels.count('class="lt-seed-panel lt-seed-auditp"') == 1
    assert html.count('aria-current="step"><b') == 1
    assert 'href="/style/lan_tournament_start_flow.css"' in html
    confirms = [form for form in _generate_forms(bar) if 'confirm' in form]
    assert len(confirms) == (generation == GenerationStatus.DIFFERS)


def _reseed_forms(html):
    return [
        form
        for form in re.findall(r'<form[^>]*>.*?</form>', html, re.S)
        if 'value="reseed_keep_tiers"' in form
    ]


def _open_registration_forms(html):
    return re.findall(
        r'<form[^>]*action="/open_registration"[^>]*method="post".*?</form>',
        html,
        re.S,
    )


_STALE_GENERATIONS = [
    GenerationStatus.NOT_GENERATED,
    GenerationStatus.MATCHES,
    GenerationStatus.DIFFERS,
]


@pytest.mark.parametrize('invalid', [False, True])
@pytest.mark.parametrize('generation', _STALE_GENERATIONS)
def test_board_bar_marks_the_reseed_of_an_outdated_board(
    board_env, generation, invalid
):
    board = _board(
        generation=generation,
        generated_code=_GENERATED,
        stale=True,
        layout_swaps=[(4, 1)] if invalid else (),
    )

    html = _render_board(board_env, board, replay_possible=True)
    panels, bar = _split_at_bar(html)

    assert 'The seed code is outdated. Re-seed first.</span>' in bar
    (form,) = _reseed_forms(html)
    assert form in bar
    assert 'action="/seeding_action"' in form
    assert 'name="version" value="3"' in form
    assert 'Re-seed, keep tiers</button>' in form
    assert len(_next_controls(html)) == 1
    assert len(_next_controls(form)) == 1
    assert _generate_forms(html) == []
    assert 'Use the generated seeding' not in html
    # The red notice keeps its text, not its button.
    assert 'The roster changed since the seed code was made.' in panels
    assert 'Layout invalid. Generating is blocked.' not in html


@pytest.mark.parametrize('stale', [False, True])
@pytest.mark.parametrize('generation', _STALE_GENERATIONS)
def test_board_bar_marks_the_registration_on_a_shortage(
    board_env, generation, stale
):
    board = _board(
        generation=generation, generated_code=_GENERATED, stale=stale
    )

    html = _render_board(
        board_env,
        board,
        start_shortage='Four are needed.',
        replay_possible=True,
    )
    _, bar = _split_at_bar(html)

    assert (
        'Four are needed. Reopen the registration and add participants.</span>'
        in bar
    )
    (form,) = _open_registration_forms(bar)
    assert 'Reopen registration</button>' in form
    assert len(_next_controls(html)) == 1
    assert len(_next_controls(form)) == 1
    assert _generate_forms(html) == []
    assert _reseed_forms(bar) == []


def test_board_without_a_flow_keeps_the_notices_of_an_outdated_board(
    board_env,
):
    board = _board(stale=True, layout_swaps=[(4, 1)])

    html = _render_board(
        board_env, board, flow=False, start_shortage='Four are needed.'
    )

    assert len(_reseed_forms(html)) == 1
    assert 'Layout invalid. Generating is blocked.' in html
    assert 'Four are needed.' not in html


_USES_GENERATED = 'Starting the tournament uses the generated state.'


@pytest.mark.parametrize(
    ('flow', 'replay_possible', 'shown'),
    [(True, True, True), (True, False, False), (False, False, True)],
)
def test_differing_board_promises_the_generated_state_only_if_it_starts(
    board_env, flow, replay_possible, shown
):
    board = _board(
        generation=GenerationStatus.DIFFERS, generated_code=_GENERATED
    )

    html = _render_board(
        board_env, board, flow=flow, replay_possible=replay_possible
    )

    assert (_USES_GENERATED in html) is shown


@pytest.mark.parametrize('stale', [False, True])
def test_board_bar_offers_the_generated_seeding(board_env, stale):
    board = _board(
        generation=GenerationStatus.DIFFERS,
        generated_code=_GENERATED,
        stale=stale,
    )

    _, bar = _split_at_bar(
        _render_board(board_env, board, replay_possible=True)
    )

    replays = [
        form
        for form in re.findall(r'<form[^>]*>.*?</form>', bar, re.S)
        if 'value="replay"' in form
    ]
    assert len(replays) == (0 if stale else 1)
    for form in replays:
        assert 'action="/seeding_action"' in form
        assert f'name="code" value="{_GENERATED}"' in form
        assert 'name="version" value="3"' in form
        assert 'data-replay' not in form
        assert 'data-lt-flow-next' not in form
        assert 'Use the generated seeding' in form


@pytest.mark.parametrize('context', [{}, {'replay_possible': False}])
def test_board_bar_hides_a_replay_that_must_fail(board_env, context):
    board = _board(
        generation=GenerationStatus.DIFFERS, generated_code=_GENERATED
    )

    _, bar = _split_at_bar(_render_board(board_env, board, **context))

    assert 'Use the generated seeding' not in bar
    assert len(_next_controls(bar)) == 1


@pytest.mark.parametrize(
    'generation', [GenerationStatus.NOT_GENERATED, GenerationStatus.DIFFERS]
)
@pytest.mark.parametrize('condition', ['invalid', 'refused'])
def test_board_bar_keeps_a_refused_generation_disabled(
    board_env, generation, condition
):
    board = _board(
        generation=generation,
        generated_code=_GENERATED,
        layout_swaps=[(4, 1)] if condition == 'invalid' else (),
    )
    if condition == 'refused':
        board = dataclasses.replace(board, regenerate_refusal='Not now.')

    _, bar = _split_at_bar(_render_board(board_env, board))

    (form,) = _generate_forms(bar)
    (control,) = _next_controls(form)
    assert ' disabled' in control
    assert 'class="lt-seed-why"' in form
    assert 'data-confirm-title' not in form


@pytest.mark.parametrize(
    'board_args',
    [
        {'target': 'playoff'},
        {'target': 'ffa:1:1', 'fmt': FFA, 'param': 5, 'tier_count': 4},
        {'generation': GenerationStatus.LOCKED, 'locked_reason': 'Running.'},
    ],
)
def test_board_without_a_flow_has_no_bar(board_env, board_args):
    board = _board(**({'fmt': SE} | board_args))

    with_flow = _render_board(board_env, board)
    without_flow = _render_board(board_env, board, flow=False)

    assert 'lt-flow-bar' not in with_flow
    assert 'lt-flow-bar' not in without_flow
    assert _generate_forms(with_flow) == _generate_forms(without_flow)


@pytest.mark.parametrize(
    'generation',
    [
        GenerationStatus.NOT_GENERATED,
        GenerationStatus.DIFFERS,
        GenerationStatus.MATCHES,
    ],
)
def test_board_without_a_flow_keeps_the_forms_in_the_panel(
    board_env, generation
):
    board = _board(generation=generation, generated_code=_GENERATED)

    html = _render_board(board_env, board, flow=False)

    assert 'lt-flow' not in html
    assert 'lan_tournament_start_flow.css' not in html
    assert len(_generate_forms(html)) == (
        generation != GenerationStatus.MATCHES
    )


def test_qualification_board_has_no_bar(board_env):
    board = _board(target='playoff')

    html = _render_board(
        board_env,
        board,
        flow=False,
        template='admin/lan_tournament/_seeding_board.html',
        seed_embedded=True,
        seed_action_url='/seeding_action',
        seed_page_url='/qualification',
    )

    assert 'lt-flow' not in html


_TEMPLATE_DIR = _FLOW_TEMPLATE.parent


@pytest.fixture(scope='module')
def panel_env():
    sources = {
        f'admin/lan_tournament/{name}': (_TEMPLATE_DIR / name).read_text(
            encoding='utf-8'
        )
        for name in (
            '_start_panels.html',
            '_start_flow.html',
            '_start_check.html',
            '_status_fields.html',
        )
    }
    sources['macros/lan_tournament.html'] = (
        '{% macro render_match_ref(match) %}M{% endmacro %}'
    )
    env = Environment(
        undefined=StrictUndefined, autoescape=True, loader=DictLoader(sources)
    )
    env.globals['_'] = _translate
    env.globals['ngettext'] = _ntranslate
    env.globals['url_for'] = lambda endpoint, **k: '/' + endpoint.lstrip('.')
    env.filters['dateformat'] = lambda value: value.strftime('%Y-%m-%d')
    env.filters['timeformat'] = lambda value, kind='short': value.strftime(
        '%H:%M'
    )
    return env


def _gate(state='open', **kwargs):
    values = {
        'state': state,
        'reason': 'Gate reason.',
        'seeding_reason': 'Generate brackets first.',
        'notices': (),
        'incomplete_teams': (),
        'coin_conflicts': (),
        'missing': None,
    }
    return SimpleNamespace(**(values | kwargs))


def _missing(n, total):
    players = [
        SimpleNamespace(
            user=SimpleNamespace(id=f'u{i}', screen_name=f'Player {i}'),
            team_name=None,
            reason='no_ticket',
        )
        for i in range(n)
    ]
    return SimpleNamespace(
        missing=players, total=total, has_seeding=True, fingerprint='abc'
    )


def _render_panel(env, step, **context):
    values = {
        'start_flow': SimpleNamespace(current=step, has_seeding=True),
        'start_gate': _gate(),
        'layout_changed': None,
        'places_text': '3',
        'is_team_tournament': False,
        'tournament': SimpleNamespace(id='t0'),
        'round_one': (),
        'seed_code_display': None,
        'start_checklist': (),
    }
    return env.get_template(
        'admin/lan_tournament/_start_panels.html'
    ).render(**(values | context))


@pytest.mark.parametrize(
    ('step', 'context'),
    [
        ('draft', {}),
        ('registration', {}),
        ('seeding', {}),
        ('check', {}),
    ],
)
def test_panel_names_the_next_planned_action(panel_env, step, context):
    planned = {
        'kind_label': 'Close registration',
        'due_at': datetime(2026, 12, 29, 3, 15),
    }

    html = _render_panel(
        panel_env, step, next_planned_action=planned, **context
    )
    without = _render_panel(panel_env, step, **context)

    assert (
        'Next planned action: Close registration, 2026-12-29, 03:15' in html
    )
    assert html.count('Next planned action') == 1
    assert 'Next planned action' not in without


@pytest.mark.parametrize('kind', ['reseed', 'generate'])
def test_seeding_panel_shows_the_step_text(panel_env, kind):
    step = {'kind': kind, 'text': 'Do this now.'}

    html = _render_panel(panel_env, 'seeding', seeding_step=step)

    assert '<p>Do this now.</p>' in html
    assert 'Generate brackets first.' not in html
    (control,) = _next_controls(html)
    assert 'href="/seeding"' in control
    assert _open_registration_forms(html) == []


def test_seeding_panel_falls_back_to_the_gate_reason(panel_env):
    html = _render_panel(panel_env, 'seeding')

    assert '<p>Generate brackets first.</p>' in html
    assert 'href="/seeding"' in _next_controls(html)[0]


def test_seeding_panel_leads_to_the_registration_on_a_shortage(panel_env):
    step = {'kind': 'players', 'text': 'Four are needed.'}

    html = _render_panel(panel_env, 'seeding', seeding_step=step)

    assert '<p>Four are needed.</p>' in html
    (form,) = _open_registration_forms(html)
    assert 'data-overview-open-registration' not in form
    (control,) = _next_controls(html)
    assert control in form
    assert 'Reopen registration</button>' in form
    assert 'Open seeding' not in html


def test_seeding_panel_says_a_shortage_once(panel_env):
    gate = _gate('blocked', notices=('Four are needed.', 'Two qualify.'))
    step = {'kind': 'players', 'text': 'Four are needed. Reopen it.'}

    html = _render_panel(
        panel_env, 'seeding', start_gate=gate, seeding_step=step
    )

    assert html.count('Four are needed.') == 1
    assert '<p>Two qualify.</p>' in html


@pytest.mark.parametrize('state', ['open', 'confirm'])
def test_start_forms_send_the_generated_code(panel_env, state):
    gate = _gate(state)

    html = _render_panel(
        panel_env, 'check', start_gate=gate, generated_code=_GENERATED
    )
    without = _render_panel(panel_env, 'check', start_gate=gate)

    (form,) = re.findall(r'<form action="/start".*?</form>', html, re.S)
    assert (
        f'<input type="hidden" name="generated_code" value="{_GENERATED}">'
        in form
    )
    assert 'generated_code' not in without


@pytest.mark.parametrize(
    ('is_team', 'label', 'target'),
    [
        (False, 'Participants', '/participants_for_tournament'),
        (True, 'Teams', '/teams_for_tournament'),
    ],
)
def test_registration_line_counts_what_takes_part(
    panel_env, is_team, label, target
):
    html = _render_panel(
        panel_env, 'registration', is_team_tournament=is_team
    )

    assert f'<p><a href="{target}">{label}</a>: 3</p>' in html


@pytest.mark.parametrize(
    ('state', 'hidden'),
    [
        ('ok', 'Condition met'),
        ('warn', 'Condition with a warning'),
        ('err', 'Condition blocks the start'),
    ],
)
def test_checklist_line_names_its_state(panel_env, state, hidden):
    item = SimpleNamespace(state=state, text='8 participants')

    html = _render_panel(panel_env, 'check', start_checklist=[item])

    assert (
        f'<li class="is-{state}"><span class="lt-flow-sr">{hidden}: </span>'
        '8 participants</li>' in html
    )


@pytest.mark.parametrize(
    ('step', 'n', 'total'),
    [('seeding', 2, 8), ('check', 1, 8), ('seeding', 3, 3), ('check', 1, 1)],
)
def test_removal_asks_before_it_removes(panel_env, step, n, total):
    html = _render_panel(
        panel_env, step, start_gate=_gate(missing=_missing(n, total))
    )

    (form,) = re.findall(
        r'<form method="post" action="/remove_missing_players".*?</form>',
        html,
        re.S,
    )
    label = 'Remove this player' if n == 1 else f'Remove these {n}'
    (details,) = re.findall(
        r'<details class="lt-start-check__remove">.*?</details>', form, re.S
    )
    assert f'<summary class="button">{label}</summary>' in details
    assert (
        f'Remove {n} of {total} participants from the tournament?' in details
    )
    assert ('These are all participants.' in details) is (n == total)
    assert (
        '<button type="submit" class="button color-danger">Yes, remove</button>'
        in details
    )
    # Nothing outside the box submits, and the box starts closed.
    assert '<button' not in form.replace(details, '')
    assert form.count('name="user_id"') == n
