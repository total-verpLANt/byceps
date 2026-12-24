"""
tests.integration.services.lan_tournament.test_editor_audit_fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# The imported fixtures are used as test parameters.
# ruff: noqa: F811

from datetime import datetime

import pytest

from byceps.services.lan_tournament import tournament_service
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat

from tests.helpers import log_in_user

from tests.integration.services.lan_tournament.test_edit_wizard_http import (  # noqa: F401
    _flashes,
    _form,
    _form_url,
    _name,
    _save,
    _set_row,
    _solo,
    _stored,
    _update_url,
    BASE_URL,
    client,
    data_dir,
    edit_brand,
    foreign_party,
    party,
    sibling_party,
)


DE_MESSAGE = 'Double elimination needs at least four contestants.'
_PERMISSIONS = {
    'admin.access',
    'lan_tournament.administrate',
    'lan_tournament.create',
    'lan_tournament.update',
    'lan_tournament.view',
}


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(_PERMISSIONS)
    log_in_user(user.id)
    return user


def _double(party, maximum=16):
    tournament, _ = tournament_service.create_tournament(
        party.id,
        _name('Audit double'),
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        max_players=16,
    ).unwrap()
    if maximum != 16:
        _set_row(tournament.id, max_players=maximum)
    return tournament


def _update(tournament, **changes):
    stored = tournament_service.get_tournament(tournament.id)
    values = {
        'name': stored.name,
        'category': stored.category,
        'game': stored.game,
        'description': stored.description,
        'image_url': stored.image_url,
        'ruleset': stored.ruleset,
        'start_time': stored.start_time,
        'min_players': stored.min_players,
        'max_players': stored.max_players,
        'min_teams': stored.min_teams,
        'max_teams': stored.max_teams,
        'min_players_in_team': stored.min_players_in_team,
        'max_players_in_team': stored.max_players_in_team,
        'contestant_type': stored.contestant_type,
        'game_format': stored.game_format,
        'elimination_mode': stored.elimination_mode,
        'score_ordering': stored.score_ordering,
        'point_table': stored.point_table,
        'advancement_count': stored.advancement_count,
        'group_size_min': stored.group_size_min,
        'group_size_max': stored.group_size_max,
    } | changes
    return tournament_service.update_tournament(tournament.id, **values)


@pytest.mark.parametrize(
    'changes',
    [
        {'game_format': GameFormat.HIGHSCORE, 'elimination_mode': None},
        {'elimination_mode': EliminationMode.DOUBLE_ELIMINATION},
        {'max_players': 8},
    ],
)
def test_completed_tournament_keeps_its_structure(party, changes):
    tournament = _solo(party, _name('Audit done'), status='COMPLETED')

    assert _update(tournament, **changes).is_err()


def test_completed_tournament_keeps_cosmetic_edits(party):
    tournament = _solo(party, _name('Audit cosmetic'), status='COMPLETED')

    assert _update(tournament, description='New', ruleset='Fair').is_ok()


def test_cancelled_tournament_stays_editable(party):
    tournament = _solo(party, _name('Audit cancelled'), status='CANCELLED')

    assert _update(tournament, max_players=8).is_ok()


def test_completed_edit_page_locks_and_saves_the_text(client, party):
    tournament = _solo(party, _name('Audit page'), status='COMPLETED')

    html = client.get(_form_url(tournament.id)).get_data(as_text=True)
    assert 'data-wiz-lock-banner' in html

    response = _save(
        client,
        tournament.id,
        data={'description': 'After the final', 'image_id': ''},
    )

    assert response.status_code == 302
    stored = _stored(tournament.id)
    assert stored.description == 'After the final'
    assert stored.max_players == 16


def test_service_refuses_a_small_double_elimination(party):
    result = tournament_service.create_tournament(
        party.id,
        _name('Audit small'),
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        max_players=3,
    )

    assert result.unwrap_err() == DE_MESSAGE
    assert _update(_double(party), max_players=3).unwrap_err() == DE_MESSAGE


def test_stored_small_double_elimination_saves_unchanged(client, party):
    tournament = _double(party, maximum=3)
    form = _form(
        tournament.name,
        elimination_mode='DOUBLE_ELIMINATION',
        min_players='',
        max_players='3',
        description='Still open',
    )

    assert client.get(_form_url(tournament.id)).status_code == 200
    response = _save(client, tournament.id, data=form)

    assert response.status_code == 302
    assert _stored(tournament.id).description == 'Still open'


def test_edit_refuses_to_shrink_a_double_elimination(client, party):
    tournament = _double(party)
    form = _form(
        tournament.name,
        elimination_mode='DOUBLE_ELIMINATION',
        min_players='',
        max_players='3',
    )

    response = _save(
        client,
        tournament.id,
        data=form,
        headers={'Accept-Language': 'en'},
    )

    assert response.status_code == 200
    assert DE_MESSAGE in response.get_data(as_text=True)
    assert _stored(tournament.id).max_players == 16


def test_status_message_names_the_status_in_words(client, party):
    tournament = _solo(party, _name('Audit status'), status='REGISTRATION_OPEN')

    client.post(
        f'{BASE_URL}/tournaments/{tournament.id}/close_registration',
        headers={'Accept-Language': 'en'},
    )

    assert '"Registration closed"' in _flashes(client)


def test_pane_dates_a_start_outside_the_party(client, party):
    tournament = _solo(party, _name('Audit pane'))
    _set_row(tournament.id, start_time=datetime(1999, 3, 20, 9, 0))

    html = client.get(
        f'{BASE_URL}/tournaments/{tournament.id}/pane',
        headers={'Accept-Language': 'en'},
    ).get_data(as_text=True)

    starts = html[html.index('<dd>') :]
    assert '1999' in starts[: starts.index('</dd>')]
