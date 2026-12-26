"""
tests.integration.services.lan_tournament.test_admin_people_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The admin pages of the participants and teams of a tournament.
"""

# ruff: noqa: F811 -- the fixtures are imported

from datetime import datetime, UTC
import re
from uuid import uuid4

from babel import Locale
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_repository,
    tournament_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    admin,
    extra,
    users,
    world,
)


ADMIN = 'http://admin.acmecon.test/lan-tournaments'
EN = {'Accept-Language': 'en'}


@pytest.fixture(scope='module')
def party(make_party, brand):
    token = uuid4().hex[:8]
    return make_party(
        brand, PartyID(f'people-{token}'), f'People Pages {token}'
    )


@pytest.fixture(scope='module')
def people(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'People{i}x{token}') for i in range(6)]


def _admin_with(make_admin, permissions, name):
    user = make_admin(
        {'admin.access'} | permissions,
        screen_name=f'{name}{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def administrator(make_admin):
    return _admin_with(
        make_admin,
        {
            'lan_tournament.administrate',
            'lan_tournament.create',
            'lan_tournament.delete',
            'lan_tournament.update',
            'lan_tournament.view',
        },
        'PeopleAdmin',
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    return _admin_with(make_admin, {'lan_tournament.view'}, 'PeopleViewer')


@pytest.fixture(autouse=True)
def _session():
    yield
    db.session.rollback()


def _get(app, user, url):
    with http_client(app, user_id=user.id) as client:
        return client.get(url, headers=EN)


def _page(app, user, url):
    response = _get(app, user, url)
    assert response.status_code == 200, response.status_code
    return response.get_data(as_text=True)


def _post(app, user, url, **data):
    with http_client(app, user_id=user.id) as client:
        return client.post(url, data=data, headers=EN)


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def _tournament(party, **settings):
    result = tournament_service.create_tournament(
        party.id,
        f'People {uuid4().hex[:8]}',
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    return tournament


def _participant(tournament, user, team_id=None):
    participant = TournamentParticipant(
        id=TournamentParticipantID(generate_uuid7()),
        user_id=user.id,
        tournament_id=tournament.id,
        substitute_player=False,
        team_id=team_id,
        created_at=_now(),
    )
    tournament_repository.create_participant(participant)
    db.session.commit()
    return participant


def _team(tournament, name, captain, *members, tag=None):
    team = TournamentTeam(
        id=TournamentTeamID(generate_uuid7()),
        tournament_id=tournament.id,
        name=name,
        tag=tag,
        description=None,
        image_url=None,
        captain_user_id=captain.id,
        join_code=None,
        created_at=_now(),
    )
    tournament_repository.create_team(team)
    db.session.flush()
    for user in (captain, *members):
        _participant(tournament, user, team.id)
    return team


def _rows(html):
    """Return the text of each body row of the list table."""
    body = re.search(r'<tbody>(.*?)</tbody>', html, re.S).group(1)
    return [
        ' '.join(re.sub(r'<[^>]+>', ' ', row).split())
        for row in re.findall(r'<tr[^>]*>(.*?)</tr>', body, re.S)
    ]


def _tab_counts(html):
    return {
        label.strip(): int(count)
        for label, count in re.findall(
            r'>([^<>]+?) <span class="lt-admin-list__count">(\d+)</span>', html
        )
    }


def test_participants_page_uses_new_design(
    admin_app, party, people, administrator
):
    tournament = _tournament(
        party, contestant_type=ContestantType.SOLO, max_players=2
    )
    _participant(tournament, people[0])
    _participant(tournament, people[1])
    tournament_waitlist_repository.create_entry_flush(
        tournament.id, people[2].id, datetime.now(UTC)
    )
    db.session.commit()

    html = _page(
        admin_app,
        administrator,
        f'{ADMIN}/tournaments/{tournament.id}/participants',
    )

    assert 'lan_tournament_admin_list.css' in html
    assert 'lan_tournament_admin_list.js' in html
    assert 'class="lt-admin-list__table lt-admin-table"' in html
    assert 'itemlist' not in html
    assert 'Substitute' not in html
    assert 'data-list-people-search' in html
    assert _tab_counts(html) == {'Participants': 2}
    assert 'lt-admin-list__tab--current' in html
    pane = re.search(r'<aside [^>]*lt-admin-wait.*?</aside>', html, re.S)
    assert people[2].screen_name in pane.group(0)
    assert people[0].screen_name not in pane.group(0)
    assert [people[0].screen_name in r for r in _rows(html)] == [True, False]


def test_teams_page_lists_captain_and_players(
    admin_app, party, people, administrator
):
    tournament = _tournament(
        party,
        contestant_type=ContestantType.TEAM,
        max_players_in_team=2,
    )
    _team(tournament, 'Full team', people[0], people[1], people[2], tag='FULL')
    _team(tournament, 'Lone team', people[3])

    html = _page(
        admin_app, administrator, f'{ADMIN}/tournaments/{tournament.id}/teams'
    )

    rows = {row.split()[0]: row for row in _rows(html)}
    assert people[0].screen_name in rows['Full']
    assert people[1].screen_name not in rows['Full']
    assert 'FULL' in rows['Full']
    # Three members on a team of two places show as full.
    assert '2 / 2' in rows['Full']
    assert people[3].screen_name in rows['Lone']
    assert '1 / 2' in rows['Lone']
    assert 'Taking part' in rows['Lone']
    assert _tab_counts(html) == {'Participants': 4, 'Teams': 2}
    assert '2 of 2 teams' in html


def test_forms_and_permissions_unchanged(
    admin_app, party, people, administrator, viewer
):
    solo = _tournament(party, contestant_type=ContestantType.SOLO)
    participant = _participant(solo, people[0])
    entry = tournament_waitlist_repository.create_entry_flush(
        solo.id, people[1].id, datetime.now(UTC)
    )
    db.session.commit()
    teams = _tournament(party, contestant_type=ContestantType.TEAM)
    team = _team(teams, 'Some team', people[2])

    base = '/lan-tournaments/tournaments'
    participants_url = f'{ADMIN}/tournaments/{solo.id}/participants'
    html = _page(admin_app, administrator, participants_url)
    remove = f'{base}/{solo.id}/participants/{participant.id}/remove'
    assert f'action="{remove}"' in html
    assert f'id="remove-participant-{participant.id}"' in html
    assert "confirm('Remove participant?')" in html
    assert f'action="{base}/{solo.id}/participants/remove_without_tickets"' in (
        html
    )
    assert 'id="remove-without-tickets"' in html
    assert f'href="{base}/{solo.id}/participants/add"' in html
    assert f'action="{base}/{solo.id}/waitlist/{entry.id}/prioritize"' in html
    assert f'formaction="{base}/{solo.id}/waitlist/{entry.id}/remove"' in html
    assert re.search(r'<textarea[^>]*name="reason"', html)

    teams_url = f'{ADMIN}/tournaments/{teams.id}/teams'
    html = _page(admin_app, administrator, teams_url)
    delete = f'/lan-tournaments/teams/{team.id}/delete'
    assert f'action="{delete}"' in html
    assert f'id="delete-team-{team.id}"' in html
    assert "confirm('Delete team? Before the tournament starts, this also signs off its players.')" in html
    assert f'href="/lan-tournaments/teams/{team.id}/update"' in html
    assert f'href="/lan-tournaments/teams/{team.id}"' in html
    assert f'href="{base}/{teams.id}/teams/create"' in html

    assert _get(admin_app, viewer, participants_url).status_code == 200
    assert _get(admin_app, viewer, teams_url).status_code == 200
    for url in (
        f'http://admin.acmecon.test{remove}',
        f'{participants_url}/remove_without_tickets',
        f'{ADMIN}/tournaments/{solo.id}/waitlist/{entry.id}/remove',
        f'http://admin.acmecon.test{delete}',
    ):
        assert _post(admin_app, viewer, url).status_code == 403, url


@pytest.mark.parametrize('page', ['participants', 'teams'])
def test_coin_acknowledgement_still_shown(
    world, admin_app, administrator, page
):
    w = rb._ffa_world(world, teams=page == 'teams')
    url = f'{ADMIN}/tournaments/{w.tournament.id}/{page}'

    if page == 'participants':
        top = sorted(
            str(c.participant_id)
            for c in rb.tournament_match_service.get_contestants_for_match(
                w.lobbies[0].id
            )
        )[0]
        response = _post(admin_app, administrator, f'{url}/{top}/remove')
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        box, form = 'remove-participant', f'remove-participant-{top}'
    else:
        # A started tournament deletes no team, so there is no box.
        html = _page(admin_app, administrator, url)
        assert 'coin-ack-' not in html
        return

    assert f'id="coin-ack-{box}-title"' in html
    assert f'form="{form}' in html
    assert f'id="{form}' in html
    # The box belongs to its row: the search hides them together.
    assert 'data-list-person-extra' in html
