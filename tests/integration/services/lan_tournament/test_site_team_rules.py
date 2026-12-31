"""
tests.integration.services.lan_tournament.test_site_team_rules
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Teams on the site: the captain's hand-over before the start, names that
cannot be told apart or read, refused team forms, deleted accounts and
the coin recorder.
"""

# Imported fixtures are also parameter names.
# ruff: noqa: F811

from contextlib import contextmanager
from threading import Event, Timer
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_history_service as coin_history,
    tournament_coin_repository as coin_repo,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_team_service as teams,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.user import user_service

from tests.integration.services.lan_tournament.test_coin_recorder_hook import (
    _movements,
    _participant,
    _set_status,
    _team_of_two,
    CLOSED,
)
from tests.integration.services.lan_tournament.test_coin_routes import (
    _client,
    _enable,
    _get,
    _post,
    _tournament,
    any_site_app,  # noqa: F401
    EN,
    extra,  # noqa: F401
    generic_app,  # noqa: F401
    generic_site,  # noqa: F401
    gv_app,  # noqa: F401
    gv_site,  # noqa: F401
    initiator,  # noqa: F401
    SITE,
    site_apps,  # noqa: F401
    tv36_app,  # noqa: F401
    tv36_site,  # noqa: F401
    users,  # noqa: F401
    with_ticket,  # noqa: F401
    world,  # noqa: F401
)


PAUSED = TournamentStatus.PAUSED

EMPTY_NAME = 'The team name must not be empty.'
NAME_TAKEN = 'A team with this name already exists in this tournament.'

# The generic and gv sites render German.
GERMAN = {
    NAME_TAKEN: 'Ein Team mit diesem Namen existiert bereits',
    EMPTY_NAME: 'Der Teamname darf nicht leer sein.',
    'Deleted user': 'Gelöschter Benutzer',
}

INVISIBLE = ['\ufe0f', '\u3164', '\u2800', '\u034f', '\u200b', '\U000e0100']
EMPTY_NAMES = ['', '   ', '\u2800', '\u3164\ufe0f', ' \u200b ']


def _says(body, english):
    return english in body or GERMAN[english] in body


def _urls(tournament, team):
    base = f'{SITE}/{tournament.id}/teams/{team.id}'
    return (
        f'{SITE}/teams/{team.id}',
        f'{base}/transfer_captain',
        f'{base}/remove_member',
        f'{base}/update',
    )


def _team(team):
    db.session.rollback()
    return tournament_repository.get_team(team.id)


@pytest.mark.usefixtures('with_ticket')
def test_captain_hands_over_and_leaves_after_registration_closed(
    world, any_site_app
):
    app = any_site_app
    tournament, team, member = _team_of_two(world)
    captain = world.users[0]
    _set_status(tournament, CLOSED)
    view_url, transfer_url, remove_url, update_url = _urls(tournament, team)

    page = _get(app, view_url, captain)

    assert f'action="{transfer_url}"' in page
    # Roster and profile stay as closed as before.
    assert f'action="{remove_url}"' not in page
    assert f'href="{update_url}"' not in page
    assert (
        _client(app, captain)
        .post(remove_url, data={'user_id': str(member.id)})
        .status_code
        == 403
    )
    assert _client(app, captain).get(update_url).status_code == 403

    response, flashes = _post(
        app, captain, transfer_url, new_captain_id=str(member.id)
    )

    assert response.status_code == 302
    assert [category for category, _ in flashes] == ['success']
    assert _team(team).captain_user_id == member.id

    response, _ = _post(app, captain, f'{view_url}/leave')

    assert response.status_code == 302
    assert _participant(tournament, captain) is None


@pytest.mark.usefixtures('with_ticket')
@pytest.mark.parametrize('status', [PAUSED, TournamentStatus.COMPLETED])
def test_captain_cannot_hand_over_after_the_start(world, generic_app, status):
    tournament, team, member = _team_of_two(world)
    captain = world.users[0]
    _set_status(tournament, status)
    view_url, transfer_url, _, _ = _urls(tournament, team)

    assert f'action="{transfer_url}"' not in _get(
        generic_app, view_url, captain
    )
    response = _client(generic_app, captain).post(
        transfer_url, data={'new_captain_id': str(member.id)}
    )

    assert response.status_code == 403
    assert _team(team).captain_user_id == captain.id


def _team_tournament(world):
    tournament = _tournament(
        world,
        'Names',
        cost=0,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=4,
        max_teams=8,
        max_players=None,
    )
    return tournament


def _create(world, tournament, index, name):
    return teams.create_team(
        tournament.id, name, world.users[index].id, by_player=True
    )


def _rename(team, name, description=None):
    return teams.update_team(
        team.id,
        name=name,
        tag=team.tag,
        description=description,
        image_url=None,
        join_code=None,
    )


@pytest.mark.usefixtures('with_ticket')
@pytest.mark.parametrize('char', INVISIBLE)
def test_invisible_character_gives_no_second_name(world, char):
    tournament = _team_tournament(world)
    _create(world, tournament, 0, 'Alpha').unwrap()
    other, _ = _create(world, tournament, 1, 'Other').unwrap()
    lookalike = f'Al{char}pha'

    created = _create(world, tournament, 2, lookalike)
    renamed = _rename(other, lookalike)

    assert created.is_err() and created.unwrap_err() == NAME_TAKEN
    assert renamed.is_err() and renamed.unwrap_err() == NAME_TAKEN


@pytest.mark.usefixtures('with_ticket')
@pytest.mark.parametrize('name', EMPTY_NAMES)
def test_empty_name_is_refused(world, name):
    tournament = _team_tournament(world)
    team, _ = _create(world, tournament, 0, 'Alpha').unwrap()

    created = _create(world, tournament, 1, name)
    renamed = _rename(team, name)

    assert created.is_err() and created.unwrap_err() == EMPTY_NAME
    assert renamed.is_err() and renamed.unwrap_err() == EMPTY_NAME
    assert _team(team).name == 'Alpha'


@pytest.mark.usefixtures('with_ticket')
def test_stored_empty_name_does_not_block_other_fields(world):
    tournament = _team_tournament(world)
    team, _ = _create(world, tournament, 0, 'Alpha').unwrap()
    db_team = db.session.get(tournament_repository.DbTournamentTeam, team.id)
    db_team.name = ''
    db.session.commit()

    result = _rename(_team(team), '', description='still editable')

    assert result.is_ok(), result.unwrap_err()


def _form(name):
    return {
        'name': name,
        'tag': 'KEEPTAG',
        'description': 'A long text to keep',
        'join_code': 'keep-this-code',
    }


def _assert_form_kept(response, reason):
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert _says(body, reason)
    for value in ('KEEPTAG', 'A long text to keep', 'keep-this-code'):
        assert value in body


@pytest.mark.usefixtures('with_ticket')
def test_refused_new_team_keeps_the_input(world, any_site_app):
    app = any_site_app
    tournament = _team_tournament(world)
    _create(world, tournament, 0, 'Alpha').unwrap()
    url = f'{SITE}/{tournament.id}/teams/create'

    response, _ = _post(app, world.users[1], url, **_form('ALPHA'))

    _assert_form_kept(response, NAME_TAKEN)
    assert 'value="ALPHA"' in response.get_data(as_text=True)


@pytest.mark.usefixtures('with_ticket')
@pytest.mark.parametrize(
    ('name', 'reason'), [('ALPHA', NAME_TAKEN), ('   ', EMPTY_NAME)]
)
def test_refused_team_update_keeps_the_input(world, any_site_app, name, reason):
    app = any_site_app
    tournament = _team_tournament(world)
    _create(world, tournament, 0, 'Alpha').unwrap()
    other, _ = _create(world, tournament, 1, 'Other').unwrap()
    *_, update_url = _urls(tournament, other)

    response, _ = _post(app, world.users[1], update_url, **_form(name))

    _assert_form_kept(response, reason)
    assert _team(other).name == 'Other'


@pytest.mark.usefixtures('with_ticket')
def test_deleted_member_is_not_shown_as_none(world, any_site_app, make_user):
    app = any_site_app
    tournament, team, _ = _team_of_two(world)
    gone = make_user(f'TeamRulesGone{uuid4().hex[:8]}')
    assert teams.join_team_by_user(team.id, gone.id).is_ok()
    db_user = db.session.get(user_service.DbUser, gone.id)
    db_user.screen_name = None
    db_user.deleted = True
    db.session.commit()
    captain = world.users[0]
    view_url = f'{SITE}/teams/{team.id}'

    for status in [CLOSED, TournamentStatus.REGISTRATION_OPEN]:
        _set_status(tournament, status)
        page = _get(app, view_url, captain)

        assert _says(page, 'Deleted user')
        assert '>None<' not in page
        assert not any(line.strip() == 'None' for line in page.splitlines())


@contextmanager
def _settings_locked(party_id, *, seconds):
    """Hold the recorder lock elsewhere; a timer lets waiters go."""
    released = Event()
    connection = db.engine.connect()
    transaction = connection.begin()
    table = coin_repo.DbPartyCoinSettings
    connection.execute(
        select(table.party_id)
        .where(table.party_id == party_id)
        .with_for_update()
    )

    def release():
        released.set()
        transaction.rollback()

    timer = Timer(seconds, release)
    timer.start()
    try:
        yield released
    finally:
        timer.cancel()
        timer.join()
        if not released.is_set():
            transaction.rollback()
        connection.close()


@pytest.mark.usefixtures('with_ticket')
def test_site_post_does_not_wait_for_a_running_recorder(world, generic_app):
    _enable(world)
    tournament = _tournament(world, 'Busy', cost=4)
    client = _client(generic_app, world.users[0])

    with _settings_locked(world.party.id, seconds=5) as released:
        response = client.post(f'{SITE}/{tournament.id}/join', headers=EN)
        waited = released.is_set()

    assert response.status_code == 302
    assert not waited
    assert _movements(world.party.id) == []

    # A later run records what this one left out.
    coin_history.record_party(world.party.id)

    assert [b.cost for b in _movements(world.party.id)] == [4]


@pytest.mark.usefixtures('with_ticket')
@pytest.mark.parametrize(
    'record',
    [
        lambda party_id: coin_history.record_all(),
        coin_history.record_movements,
    ],
    ids=['record_all', 'record_movements'],
)
def test_other_recorders_wait_for_the_lock(world, record):
    _enable(world)
    tournament = _tournament(world, 'Wait', cost=4)
    assert participants.join_tournament(
        tournament.id, world.users[0].id
    ).is_ok()

    with _settings_locked(world.party.id, seconds=1) as released:
        record(world.party.id)
        waited = released.is_set()

    assert waited
    assert [b.cost for b in _movements(world.party.id)] == [4]


@pytest.mark.usefixtures('with_ticket')
def test_refused_post_runs_no_recorder(world, generic_app):
    _enable(world)

    with patch.object(
        coin_repo, 'lock_settings', wraps=coin_repo.lock_settings
    ) as lock:
        response = _client(generic_app, world.users[0]).post(
            f'{SITE}/not-an-id/join'
        )

    assert response.status_code == 404
    assert lock.call_count == 0
