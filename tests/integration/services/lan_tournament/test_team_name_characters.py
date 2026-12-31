"""
tests.integration.services.lan_tournament.test_team_name_characters
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Team names and tags are single lines without control characters.
"""

# Imported fixtures are also parameter names.
# ruff: noqa: F811

import dataclasses
from html import unescape

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_repository,
    tournament_restart_service,
    tournament_team_service as teams,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.test_free_text_nul_routes import (  # noqa: E501
    ADMIN_URL,
    BASE_URL,
    make_tournament,  # noqa: F401
    player,  # noqa: F401
)
from tests.integration.services.lan_tournament.test_free_text_nul_routes import (  # noqa: E501
    _join,
    _team_tournament,
)


ERROR = 'Name and tag must not contain line breaks or control characters.'
# The message is German where the catalogue is compiled.
SHOWN = (ERROR, 'Name und Kürzel dürfen keine Zeilenumbrüche')

BAD = ['A\nB', 'A\r\nB', 'A\tB', 'A\u2028B', 'A\u2029B', 'A\u202eB', 'A\x85B']
# Umlauts, an emoji and a zero width joiner sequence.
GOOD = 'Überflieger 🚀 👨\u200d👩\u200d👧'


@pytest.fixture(scope='module')
def team_admin(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.create',
            'lan_tournament.update',
            'lan_tournament.view',
        }
    )
    log_in_user(user.id)
    return user


@pytest.fixture
def tournament(make_tournament, player):
    return _team_tournament(make_tournament, player)


def _teams(tournament_id):
    db.session.rollback()
    return teams.get_teams_for_tournament(tournament_id)


def _state(tournament_id):
    return [(t.name, t.tag, t.description) for t in _teams(tournament_id)]


def _make_team(tournament, player, name='Original'):
    team, _ = teams.create_team(
        tournament.id, name, player.id, tag='ORG'
    ).unwrap()
    return team


def _update(team, **kwargs):
    values = {
        'name': team.name,
        'tag': team.tag,
        'description': team.description,
        'image_url': team.image_url,
        'join_code': team.join_code,
    }
    return teams.update_team(team.id, **(values | kwargs))


@pytest.mark.parametrize('field', ['name', 'tag'])
@pytest.mark.parametrize('value', BAD)
@pytest.mark.parametrize('by_player', [False, True])
def test_create_refuses(tournament, player, field, value, by_player):
    values = {'name': 'Fine', 'tag': 'OK'} | {field: value}

    result = teams.create_team(
        tournament.id,
        values['name'],
        player.id,
        tag=values['tag'],
        by_player=by_player,
    )

    assert result.unwrap_err() == ERROR
    assert _teams(tournament.id) == []


def test_admin_create_with_members_refuses(tournament, team_admin, make_user):
    result = teams.admin_create_team_with_members(
        tournament.id,
        'A\u202eB',
        [make_user().id],
        initiator=team_admin,
    )

    assert result.unwrap_err() == ERROR
    assert _teams(tournament.id) == []


def test_restart_create_refuses(make_tournament, player, team_admin):
    tournament = make_tournament(
        contestant_type=ContestantType.TEAM,
        max_teams=8,
        min_players_in_team=1,
        max_players_in_team=5,
        tournament_status=TournamentStatus.ONGOING,
    )
    _join(tournament, player)

    result = tournament_restart_service.create_team_with_restart(
        tournament.id,
        'A\nB',
        player.id,
        reason='late',
        confirm_restart=True,
        initiator_id=team_admin.id,
    )

    assert result.unwrap_err() == ERROR
    assert _teams(tournament.id) == []


@pytest.mark.parametrize('field', ['name', 'tag'])
@pytest.mark.parametrize('value', BAD)
def test_update_refuses(tournament, player, field, value):
    team = _make_team(tournament, player)
    before = _state(tournament.id)

    result = _update(team, **{field: value})

    assert result.unwrap_err() == ERROR
    assert _state(tournament.id) == before


def test_legitimate_names_work(tournament, player):
    team = _make_team(tournament, player, GOOD)

    result = _update(team, name=f'{GOOD} 2', tag='ÄÖ')

    assert result.is_ok(), result.unwrap_err()
    assert _state(tournament.id) == [(f'{GOOD} 2', 'ÄÖ', None)]


def test_old_bad_name_does_not_block_other_fields(tournament, player):
    team = _make_team(tournament, player)
    tournament_repository.update_team(
        dataclasses.replace(team, name='Old\u202eName', tag='O\tG')
    )
    old = _teams(tournament.id)[0]

    result = _update(old, description='New')

    assert result.is_ok(), result.unwrap_err()
    assert _state(tournament.id) == [('Old\u202eName', 'O\tG', 'New')]
    assert _update(old, name='Other\u202eName').unwrap_err() == ERROR


def _request(app, user, url, **data):
    """Post and return the response with every message the user gets."""
    with http_client(app, user_id=user.id) as client:
        response = client.post(url, data=data)
        with client.session_transaction() as session:
            flashes = session.get('_flashes', [])
    body = response.get_data(as_text=True)
    return response, unescape(body) + ' '.join(
        str(f['text']) for _, f in flashes
    )


@pytest.mark.parametrize('field', ['name', 'tag'])
def test_site_create_shows_the_refusal(site_app, tournament, player, field):
    url = f'{BASE_URL}/{tournament.id}/teams/create'
    data = {'name': 'Fine', 'tag': 'OK'} | {field: 'A\u2028B'}

    response, messages = _request(site_app, player, url, **data)

    assert response.status_code == 200
    assert any(text in messages for text in SHOWN)
    assert _teams(tournament.id) == []


def test_site_create_trims_surrounding_breaks(site_app, tournament, player):
    url = f'{BASE_URL}/{tournament.id}/teams/create'

    response, _ = _request(
        site_app, player, url, name=f'\t{GOOD}\r\n', tag='OK '
    )

    assert response.status_code == 302
    assert _state(tournament.id) == [(GOOD, 'OK', None)]


def test_site_update_shows_the_refusal(site_app, tournament, player):
    team = _make_team(tournament, player)
    url = f'{BASE_URL}/{tournament.id}/teams/{team.id}/update'

    response, messages = _request(site_app, player, url, name='A\nB', tag='ORG')

    assert response.status_code == 200
    assert any(text in messages for text in SHOWN)
    assert _state(tournament.id) == [('Original', 'ORG', None)]


def test_admin_create_shows_the_refusal(
    admin_app, tournament, player, team_admin
):
    url = f'{ADMIN_URL}/tournaments/{tournament.id}/teams'

    response, messages = _request(
        admin_app,
        team_admin,
        url,
        captain=player.screen_name,
        name='A\u202eB',
    )

    assert response.status_code == 200
    assert any(text in messages for text in SHOWN)
    assert _teams(tournament.id) == []


def test_admin_update_shows_the_refusal(
    admin_app, tournament, player, team_admin
):
    team = _make_team(tournament, player)
    url = f'{ADMIN_URL}/teams/{team.id}'

    response, messages = _request(
        admin_app, team_admin, url, name='Fine', tag='A\tB'
    )

    assert response.status_code == 200
    assert any(text in messages for text in SHOWN)
    assert _state(tournament.id) == [('Original', 'ORG', None)]
