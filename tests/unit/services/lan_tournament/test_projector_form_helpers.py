"""
tests.unit.services.lan_tournament.test_projector_form_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from jinja2 import Environment, FileSystemLoader, StrictUndefined
import pytest
from werkzeug.datastructures import MultiDict

from byceps.services.lan_tournament.models.projector_screen import (
    ProjectorScreen,
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
from byceps.services.lan_tournament.projector_form_helpers import (
    build_form_context,
    parse_settings_form,
    SETTINGS_INVALID_ERROR,
)
from byceps.services.lan_tournament.tournament_projector_service import (
    SCREEN_SECONDS_ERROR,
)


ID_1 = '0190a1b2-0000-7000-8000-000000000001'
ID_2 = '0190a1b2-0000-7000-8000-000000000002'


def _form(**overrides):
    values = {
        'mode': 'show',
        'tournament_id': [ID_2, ID_1],
        'view': ['winners', 'now'],
        'seconds': '30',
        'bracket_tournament_id': '',
        'expected_revision': '3',
        'csrf_token': 'token',
    } | overrides
    return MultiDict(
        (name, item)
        for name, value in values.items()
        if value is not None
        for item in (value if isinstance(value, list) else [value])
    )


def _screen(**settings):
    return ProjectorScreen(
        id=UUID(ID_1),
        party_id='party',
        slug='halle',
        name='Halle',
        settings=ScreenSettings(**settings),
        revision=4,
        created_at=datetime(2026, 12, 28),
        updated_at=datetime(2026, 12, 28),
        updated_by=UUID(ID_1),
    )


TOURNAMENTS = [
    SimpleNamespace(id=UUID(ID_1), name='<b>CS</b>'),
    SimpleNamespace(id=UUID(ID_2), name='Rocket League'),
]


def _render(context):
    root = Path('byceps/services/lan_tournament/blueprints/common/templates')
    env = Environment(
        loader=FileSystemLoader(root),
        undefined=StrictUndefined,
        autoescape=True,
    )
    env.globals['_'] = lambda s: s
    template = env.get_template('common/lan_tournament/_projector_form.html')
    return template.render(projector_form=context | {'csrf_token': 'tok'})


def test_valid_form():
    parsed = parse_settings_form(_form()).unwrap()

    assert parsed.expected_revision == 3
    assert parsed.settings == ScreenSettings(
        mode=ScreenMode.SHOW,
        tournament_ids=(UUID(ID_2), UUID(ID_1)),
        views=(ScreenView.NOW, ScreenView.WINNERS),
        seconds_per_view=30,
        bracket_tournament_id=None,
    )


def test_valid_form_with_all_tournaments_and_bracket():
    form = _form(
        mode='bracket', all_tournaments='1', bracket_tournament_id=ID_1
    )

    settings = parse_settings_form(form).unwrap().settings

    assert settings.mode == ScreenMode.BRACKET
    assert settings.tournament_ids is None
    assert settings.bracket_tournament_id == UUID(ID_1)


@pytest.mark.parametrize('seconds', ['5', '120'])
def test_seconds_limits_are_accepted(seconds):
    parsed = parse_settings_form(_form(seconds=seconds)).unwrap()

    assert parsed.settings.seconds_per_view == int(seconds)


# fmt: off
@pytest.mark.parametrize(
    ('overrides', 'error'),
    [
        ({'mode': 'show\x00'},                        SETTINGS_INVALID_ERROR),
        ({'mode': 'slideshow'},                       SETTINGS_INVALID_ERROR),
        ({'view': ['now', 'seats']},                  SETTINGS_INVALID_ERROR),
        ({'view': ['now\x00']},                       SETTINGS_INVALID_ERROR),
        ({'all_tournaments': '\x00'},                 SETTINGS_INVALID_ERROR),
        ({'tournament_id': ['nope']},                 SETTINGS_INVALID_ERROR),
        ({'tournament_id': [ID_1 + '\x00']},          SETTINGS_INVALID_ERROR),
        ({'tournament_id': ['{' + ID_1 + '}']},       SETTINGS_INVALID_ERROR),
        ({'tournament_id': [ID_1] * 201},             SETTINGS_INVALID_ERROR),
        ({'all_tournaments': '1',
          'tournament_id': ['nope']},                 SETTINGS_INVALID_ERROR),
        ({'bracket_tournament_id': 'nope'},           SETTINGS_INVALID_ERROR),
        ({'expected_revision': '0'},                  SETTINGS_INVALID_ERROR),
        ({'expected_revision': '-1'},                 SETTINGS_INVALID_ERROR),
        ({'expected_revision': '9' * 5000},           SETTINGS_INVALID_ERROR),
        ({'seconds': '4'},                            SCREEN_SECONDS_ERROR),
        ({'seconds': '121'},                          SCREEN_SECONDS_ERROR),
        ({'seconds': '1e3'},                          SCREEN_SECONDS_ERROR),
        ({'seconds': ''},                             SCREEN_SECONDS_ERROR),
        ({'seconds': '30\x00'},                       SETTINGS_INVALID_ERROR),
        ({'seconds': ' 30'},                          SCREEN_SECONDS_ERROR),
        ({'seconds': '\u0663\u0660'},                 SCREEN_SECONDS_ERROR),
    ],
)
# fmt: on
def test_hostile_values_are_refused(overrides, error):
    result = parse_settings_form(_form(**overrides))

    assert result.is_err()
    assert result.unwrap_err() == error


@pytest.mark.parametrize('field', ['mode', 'seconds', 'expected_revision'])
def test_missing_fields(field):
    assert parse_settings_form(_form(**{field: None})).is_err()


def test_missing_checkboxes_mean_nothing_is_chosen():
    form = _form(tournament_id=None, view=None, bracket_tournament_id=None)

    settings = parse_settings_form(form).unwrap().settings

    assert settings.tournament_ids == ()
    assert settings.views == ()
    assert settings.bracket_tournament_id is None


def test_context_of_a_stored_screen():
    screen = _screen(tournament_ids=(UUID(ID_2),), views=(ScreenView.NOW,))

    context = build_form_context(screen, TOURNAMENTS)

    assert context['expected_revision'] == '4'
    assert context['all_tournaments'] is False
    assert context['views'] == ['now']
    assert [x['selected'] for x in context['tournaments']] == [False, True]


def test_context_keeps_the_sent_values():
    screen = _screen()

    context = build_form_context(screen, TOURNAMENTS, _form(seconds='4'))

    assert context['seconds'] == '4'
    assert context['expected_revision'] == '3'
    assert context['all_tournaments'] is False
    assert context['views'] == ['winners', 'now']


def test_rendered_form_escapes_names_and_marks_choices():
    screen = _screen(mode=ScreenMode.BRACKET, bracket_tournament_id=UUID(ID_2))

    html = _render(build_form_context(screen, TOURNAMENTS))

    assert '&lt;b&gt;CS&lt;/b&gt;' in html
    assert '<b>CS' not in html
    assert f'<option value="{ID_2}" selected>' in html
    assert 'name="csrf_token" value="tok"' in html
    assert 'name="expected_revision" value="4"' in html
    assert '<form' not in html
