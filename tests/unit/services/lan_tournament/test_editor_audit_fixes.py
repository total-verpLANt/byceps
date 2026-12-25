"""
tests.unit.services.lan_tournament.test_editor_audit_fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# The imported fixtures are used as test parameters.
# ruff: noqa: F811

from datetime import datetime
from html import unescape
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from byceps.services.lan_tournament import tournament_config_domain_service
from byceps.services.lan_tournament.blueprints.admin import views
from byceps.services.lan_tournament.blueprints.admin.forms import (
    TournamentCreateForm,
)
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    build_create_wizard_context,
    build_simulation_config,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    TournamentDetails,
)

from tests.unit.services.lan_tournament import (
    test_create_wizard_render as render,
    test_edit_wizard_render as edit_render,
)
from tests.unit.services.lan_tournament.test_edit_wizard_render import (  # noqa: F401
    app,
    coins_disabled,
    ctx,
    env,
)
from tests.unit.services.lan_tournament.test_editor_participant_preview import (
    _render as _render_preview,
)


_ROOT = Path(__file__).resolve().parents[4]
_STATIC = _ROOT / 'byceps/static'
_TEMPLATES = _ROOT / (
    'byceps/services/lan_tournament/blueprints/admin/templates/admin/'
    'lan_tournament'
)


def _render_create_with(env, form):
    wizard = build_create_wizard_context(
        render._party(),
        form,
        source_request=None,
        source_proposer_name=None,
        staged_image=None,
        urls={'create': '/create'},
    )
    return env.get_template('admin/lan_tournament/create_form.html').render(
        party=render._party(),
        form=form,
        wizard=wizard,
        source_request=None,
        source_proposer_name=None,
        source_request_blocking_field_labels=[],
    )


def _form():
    form = TournamentCreateForm()
    form.set_contestant_type_choices()
    form.set_game_format_choices()
    form.set_elimination_mode_choices()
    form.set_score_ordering_choices()
    return form


def test_waitlist_switches_stand_outside_the_solo_and_team_fields(env, ctx):
    out = edit_render._visible(edit_render._render_create(env))

    marker = out.index('name="has_signup_switches"')
    fieldset = out[out.rindex('<fieldset', 0, marker) : marker]
    assert 'data-wiz-scope' not in fieldset
    for name in ('waitlist_enabled', 'waitlist_auto_promote'):
        assert out.count(f'name="{name}"') == 1
    assert 'move up automatically.' not in out


def test_max_players_has_no_solo_only_waitlist_hint(ctx):
    assert not _form().max_players.description


def test_lock_banner_names_what_can_still_change(env, ctx):
    out = edit_render._render(
        env, edit_render._tournament(**edit_render._ONGOING)
    )

    assert (
        'Description, image, rules and the information fields can still be '
        'changed.'
    ) in out


@pytest.mark.parametrize(
    ('field', 'label', 'words'),
    [
        ('max_players', 'Min. players', 'Minimum players'),
        ('max_teams', 'Min. teams', 'Minimum teams'),
        (
            'max_players_in_team',
            'Min. players per team',
            'Minimum line-up to start',
        ),
    ],
)
def test_error_summary_uses_the_words_of_the_fields(
    env, ctx, field, label, words
):
    form = _form()
    form[field].errors = [f'Must be at least "{label}" (5).']
    form.validate = lambda: False
    form._errors = {field: form[field].errors}

    out = unescape(_render_create_with(env, form))

    start = out.index('data-wiz-errsum')
    summary = out[start : out.index('</div>', start)]
    assert f'"{words}" (5).' in summary
    assert label not in summary


def _preview(**kwargs):
    details = TournamentDetails(
        checkin_opens_at=datetime(2027, 4, 3, 11, 30),
        checkin_closes_at=datetime(2027, 4, 3, 11, 55),
        registration_opens_at=datetime(2027, 3, 20, 9, 0),
        planned_end=datetime(2027, 4, 3, 17, 0),
        contact='Orga desk',
    )
    kwargs.setdefault('details', details)
    return _render_preview(coins_enabled=False, coin_cost=0, **kwargs)


def test_preview_shows_the_lines_of_the_design():
    out = _preview()

    labels = re.findall(r'<dt>(.*?)</dt>', out)
    assert labels == [
        'Begins',
        'Players',
        'Check-in',
        'Tournament management',
        'Contact',
    ]
    assert '11:30 – 11:55' in ' '.join(out.split())
    assert 'Orga desk' in out


def test_preview_keeps_the_rules_collapsed():
    out = _preview(ruleset='Fair play.')

    assert re.search(r'<details>\s*<summary>Ruleset</summary>', out)
    assert '<h4>' not in out


def test_preview_shows_the_date_outside_the_party():
    assert 'medium:03.04.' not in _preview()
    assert 'medium:03.04.' in _preview(outside=True)


def test_preview_says_off_without_checkin():
    details = TournamentDetails(checkin_mode=CheckinMode.OFF)

    assert '<dd>Off</dd>' in ' '.join(_preview(details=details).split())


@pytest.mark.parametrize(
    ('mode', 'words'),
    [
        (CheckinMode.CAPTAIN, 'Team captain'),
        (CheckinMode.EVERYONE, 'Every player'),
        (None, 'Not set'),
    ],
)
def test_preview_names_the_checkin_mode_without_times(mode, words):
    details = TournamentDetails(checkin_mode=mode)

    out = ' '.join(_preview(details=details).split())

    assert f'<dt>Check-in</dt> <dd>{words}</dd>' in out


@pytest.mark.parametrize(
    ('moment', 'outside'),
    [
        (datetime(2027, 3, 20, 9, 0), True),
        (datetime(2027, 4, 2, 9, 0), False),
        (datetime(2027, 4, 5, 21, 0), False),
        # 22:30 UTC is already the next local day.
        (datetime(2027, 4, 5, 22, 30), True),
    ],
)
def test_outside_party_reads_local_party_days(ctx, moment, outside):
    party = SimpleNamespace(
        starts_at=datetime(2027, 4, 2, 14, 0),
        ends_at=datetime(2027, 4, 5, 12, 0),
    )
    with patch.object(views.party_service, 'get_party', return_value=party):
        assert views._is_outside_party(moment, 'p') is outside


@pytest.mark.parametrize(
    ('values', 'expected'),
    [
        (
            {'game_format': 'HIGHSCORE', 'contestant_type': 'SOLO'},
            'Solo · Highscore',
        ),
        (
            {
                'game_format': 'HIGHSCORE',
                'contestant_type': 'SOLO',
                'elimination_mode': 'NONE',
            },
            'Solo · Highscore',
        ),
        ({}, ''),
    ],
)
def test_editor_card_labels(ctx, values, expected):
    card = views._editor_card(values, None, SimpleNamespace())

    assert card['format_label'] == expected


def _config(**overrides):
    values = {
        'name': 'Cup',
        'category': 'MAIN',
        'contestant_type': 'SOLO',
        'game_format': 'ONE_V_ONE',
        'elimination_mode': 'DOUBLE_ELIMINATION',
    } | overrides
    return tournament_config_domain_service.normalize_config(
        tournament_config_domain_service.TournamentConfigInput(**values)
    )


def test_import_check_shows_information_fields_and_the_final_reset(ctx):
    config = _config(
        use_bracket_reset=False,
        details={
            'best_of': 3,
            'contact': 'Orga desk',
            'team_search': True,
            'seeding_method': 'MANUAL',
        },
    ).unwrap()

    rows = dict(views._import_summary_rows(config))

    assert rows['Grand-final reset'] == 'No'
    assert rows['Contact'] == 'Orga desk'
    assert 'Manual' in rows.values()
    assert '3' in rows.values()


@pytest.mark.parametrize(
    ('overrides', 'field'),
    [
        ({'max_players': 3}, 'max_players'),
        (
            {'contestant_type': 'TEAM', 'max_teams': 2},
            'max_teams',
        ),
    ],
)
def test_server_rejects_a_small_double_elimination(overrides, field):
    errors = _config(**overrides).unwrap_err()

    assert errors[field].msgid == (
        'Double elimination needs at least four contestants.'
    )


@pytest.mark.parametrize(
    'overrides',
    [
        {'max_players': 4},
        {'max_players': None},
        {'max_players': 3, 'elimination_mode': 'SINGLE_ELIMINATION'},
    ],
)
def test_server_accepts_other_maxima(overrides):
    assert _config(**overrides).is_ok()


@pytest.mark.parametrize(
    'maximum', [3, 4, None]
)
def test_list_simulation_is_served_below_the_de_minimum(maximum):
    tournament = SimpleNamespace(
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        contestant_type=ContestantType.SOLO,
        max_players=maximum,
        max_teams=None,
        use_bracket_reset=True,
        has_playoffs=False,
        playoff_group_count=None,
        playoff_qualifiers_per_group=None,
        playoff_qualifier_count=None,
        playoff_elimination_mode=None,
        group_size_max=None,
        advancement_count=None,
        start_time=None,
        details=TournamentDetails(),
    )
    config = build_simulation_config(tournament)

    # The script shows why no plan can be drawn; it needs the text.
    msgid = 'Double elimination needs at least four contestants.'
    assert msgid in config['strings']


def test_outline_icons_replace_the_filled_ones_in_the_list():
    sprite = (_STATIC / 'style/lan_tournament_icons.svg').read_text()
    for name in ('calendar', 'more', 'search'):
        assert f'<symbol id="{name}"' in sprite

    used = ''.join(
        (_TEMPLATES / name).read_text()
        for name in ('_list_pane.html', '_list_head.html', 'index.html')
    )
    for old in ('date', 'ellipsis-h', 'search'):
        assert f"render_icon('{old}')" not in used
    for name in ('calendar', 'more', 'search'):
        assert f"lt_icon('{name}')" in used


def test_preview_box_keeps_a_gap_to_the_playoffs():
    css = (_STATIC / 'style/lan_tournament_create_wizard.css').read_text()

    rule = re.search(r'\n\.lt-wiz-preview \{(.*?)\}', css, re.S).group(1)
    assert 'margin-bottom: 1rem;' in rule


def test_match_list_translates_the_contestant_prefix():
    source = (_TEMPLATES / 'matches_for_tournament.html').read_text()

    assert not re.search(r'^\s*(Team|Player):', source, re.M)


def test_short_tournament_button_stays_active_when_the_format_is_locked():
    script = (
        _STATIC / 'behavior/lan_tournament_create_wizard.js'
    ).read_text()

    assert 'quickButton.disabled' not in script
    assert "toast(t('Format locked'));" in script
