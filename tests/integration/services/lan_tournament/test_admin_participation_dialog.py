"""
tests.integration.services.lan_tournament.test_admin_participation_dialog
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The "Manage participation" dialog of the tournament list.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from html import unescape
import re
from threading import Barrier, Thread
from uuid import uuid4

from babel import Locale
import flask_babel
import pytest
from sqlalchemy import delete, func, select, update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_service,
    tournament_elimination_service,
    tournament_participant_service,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.dbmodels.scheduled_action import (
    DbScheduledAction,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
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
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from tests.helpers import log_in_user


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'

_ADMIN = {
    'admin.access',
    'lan_tournament.view',
    'lan_tournament.administrate',
    'lan_tournament.delete',
}


@dataclass(frozen=True)
class Actors:
    brand: object
    admin: object
    client: object
    viewer: object
    nobody: object
    no_delete: object
    users: list


@pytest.fixture(scope='module')
def actors(make_brand, make_admin, make_client, admin_app, make_user):
    brand = make_brand('partdlgbrand', 'Participation Dialog Brand')

    def actor(permissions, label):
        user = make_admin(
            permissions,
            screen_name=f'{label}{uuid4().hex[:6]}',
            locale=Locale('en'),
        )
        log_in_user(user.id)
        return user, make_client(admin_app, user_id=user.id)

    admin, client = actor(_ADMIN, 'DlgAdmin')
    _, viewer = actor({'admin.access', 'lan_tournament.view'}, 'DlgViewer')
    _, nobody = actor({'admin.access'}, 'DlgNobody')
    _, no_delete = actor(_ADMIN - {'lan_tournament.delete'}, 'DlgKeeper')
    token = uuid4().hex[:6]
    users = [make_user(f'Dlg{i}x{token}') for i in range(8)]
    return Actors(brand, admin, client, viewer, nobody, no_delete, users)


@pytest.fixture(autouse=True)
def reset_locale(admin_app):
    """Leave no cached locale in the pushed app context."""
    yield
    flask_babel.refresh()


@pytest.fixture
def party(actors, make_party):
    suffix = uuid4().hex[:8]
    return make_party(
        actors.brand,
        PartyID(f'lan-party-partdlg-{suffix}'),
        f'Participation Dialog {suffix}',
    )


def _make(party, *, team=False, status=None, name=None, **kwargs):
    if team:
        kwargs.setdefault('max_players_in_team', 3)
        kwargs.setdefault('max_teams', 8)
    else:
        kwargs.setdefault('max_players', 8)
    tournament, _ = tournament_service.create_tournament(
        party.id,
        name or f'Dialog {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        tournament_status=status or TournamentStatus.REGISTRATION_OPEN,
        **kwargs,
    ).unwrap()
    return tournament


def _enable_coins(actors, party, default):
    tournament_coin_service.set_party_coin_settings(
        party.id,
        enabled=True,
        default_coins=default,
        expected_revision=0,
        confirm_overbook=False,
        initiator=actors.admin,
    ).unwrap()


def _state(tournament):
    db.session.rollback()
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    teams = tournament_team_service.get_teams_for_tournament(tournament.id)
    logs = db.session.scalar(
        select(func.count())
        .select_from(DbTournamentLogEntry)
        .filter_by(tournament_id=tournament.id)
    )
    return (
        sorted((str(p.user_id), str(p.team_id)) for p in participants),
        sorted(t.name for t in teams),
        logs,
    )


def _url(tournament, tail='participation'):
    return f'{BASE_URL}/tournaments/{tournament.id}/{tail}'


def _fragment(client, tournament):
    response = client.get(_url(tournament))
    assert response.status_code == 200, response.status_code
    return response.get_data(as_text=True)


def _add_solo(client, tournament, screen_name, **extra):
    return client.post(
        _url(tournament, 'participants/add'),
        data={
            'return_to': 'participation',
            'screen_name': screen_name,
            **extra,
        },
    )


def _add_team(client, tournament, members, name, **extra):
    return client.post(
        _url(tournament, 'participation/teams'),
        data={'members': members, 'name': name, **extra},
    )


def _assert_back(response, tournament):
    assert response.status_code == 302, response.status_code
    location = response.headers['Location']
    assert f'/for_party/{tournament.party_id}?' in location, location
    assert f'selected={tournament.id}' in location
    assert 'participation=1' in location


def _messages(client):
    with client.session_transaction() as session:
        return ' '.join(
            message['text'] for _, message in session.pop('_flashes', [])
        )


def test_fragment_permissions_and_read_only_view(actors, party):
    tournament = _make(party)
    user = actors.users[0]
    tournament_participant_service.admin_add_participant(
        tournament.id, user.id, initiator=actors.admin
    ).unwrap()

    full = _fragment(actors.client, tournament)
    assert user.screen_name in full
    assert 'name="screen_name"' in full
    assert '/remove"' in full

    limited = _fragment(actors.viewer, tournament)
    assert user.screen_name in limited
    assert '<form action' not in limited
    assert 'name="screen_name"' not in limited
    assert '/remove"' not in limited

    assert actors.nobody.get(_url(tournament)).status_code == 403


@pytest.mark.parametrize('tournament_id', ['nonsense', str(uuid4())])
def test_fragment_of_unknown_tournament_is_404(actors, tournament_id):
    url = f'{BASE_URL}/tournaments/{tournament_id}/participation'
    assert actors.client.get(url).status_code == 404


def test_writes_need_administrate(actors, party):
    tournament = _make(party, team=True)
    before = _state(tournament)

    assert (
        _add_team(
            actors.viewer, tournament, actors.users[0].screen_name, 'No Right'
        ).status_code
        == 403
    )
    assert (
        _add_solo(
            actors.viewer, tournament, actors.users[0].screen_name
        ).status_code
        == 403
    )
    assert _state(tournament) == before


def test_solo_add_returns_to_the_dialog(actors, party):
    tournament = _make(party)
    user = actors.users[0]

    response = _add_solo(actors.client, tournament, user.screen_name)

    _assert_back(response, tournament)
    assert 'has been added' in _messages(actors.client)
    assert [p[0] for p in _state(tournament)[0]] == [str(user.id)]


@pytest.mark.parametrize('screen_name', ['NoSuchPersonAtAll', ''])
def test_refused_solo_add_stores_nothing(actors, party, screen_name):
    tournament = _make(party)
    before = _state(tournament)

    response = _add_solo(actors.client, tournament, screen_name)

    _assert_back(response, tournament)
    assert _state(tournament) == before


def test_solo_add_to_a_full_tournament_is_refused(actors, party):
    tournament = _make(party, max_players=1)
    _add_solo(actors.client, tournament, actors.users[0].screen_name)
    before = _state(tournament)

    response = _add_solo(actors.client, tournament, actors.users[1].screen_name)

    _assert_back(response, tournament)
    assert _state(tournament) == before


def test_team_add_registers_members_and_logs(actors, party):
    tournament = _make(party, team=True)
    first, second, third = actors.users[:3]
    tournament_participant_service.admin_add_participant(
        tournament.id, second.id, initiator=actors.admin
    ).unwrap()

    response = _add_team(
        actors.client,
        tournament,
        f' {first.screen_name}, {second.screen_name},{third.screen_name}, ',
        'Die Drei',
    )

    _assert_back(response, tournament)
    participants, teams, logs = _state(tournament)
    assert teams == ['Die Drei']
    assert logs == 1
    team = tournament_team_service.get_teams_for_tournament(tournament.id)[0]
    assert team.captain_user_id == first.id
    assert sorted(participants) == sorted(
        (str(u.id), str(team.id)) for u in (first, second, third)
    )
    fragment = _fragment(actors.client, tournament)
    assert (
        f'{first.screen_name}, {second.screen_name}, {third.screen_name}'
        in fragment
    )


@pytest.mark.parametrize(
    'case',
    [
        'unknown',
        'duplicate',
        'too_many',
        'on_a_team',
        'name_taken',
        'empty_members',
        'empty_name',
        'team_limit',
        'player_limit',
        'closed_status',
    ],
)
def test_refused_team_add_stores_nothing(actors, party, case):
    status = TournamentStatus.ONGOING if case == 'closed_status' else None
    kwargs = {}
    if case == 'team_limit':
        kwargs['max_teams'] = 1
    if case == 'player_limit':
        kwargs['max_players'] = 2
    tournament = _make(party, team=True, status=status, **kwargs)
    a, b, c, d, e = actors.users[:5]
    if case != 'closed_status':
        _add_team(actors.client, tournament, e.screen_name, 'Taken')
        assert _state(tournament)[1] == ['Taken']
    _messages(actors.client)
    before = _state(tournament)
    name = 'Fresh'
    members = [a, b]
    text = None
    if case == 'unknown':
        text = f'{a.screen_name}, NoSuchPersonAtAll'
    elif case == 'duplicate':
        members = [a, a]
    elif case == 'too_many':
        members = [a, b, c, d]
    elif case == 'on_a_team':
        members = [a, e]
    elif case == 'name_taken':
        name = 'taken'
    elif case == 'empty_members':
        text = ' , '
    elif case == 'empty_name':
        name = '  '

    response = _add_team(
        actors.client,
        tournament,
        text or ', '.join(u.screen_name for u in members),
        name,
    )

    _assert_back(response, tournament)
    assert 'Could not add team' in _messages(actors.client)
    assert _state(tournament) == before


def test_team_add_in_a_solo_tournament_is_refused(actors, party):
    tournament = _make(party)
    before = _state(tournament)

    _add_team(actors.client, tournament, actors.users[0].screen_name, 'Solo')

    assert _state(tournament) == before


def test_coin_overbooking_leads_to_the_add_page_and_stores_nothing(
    actors, party
):
    tournament = _make(party, team=True, coin_cost=6)
    _enable_coins(actors, party, 4)
    a, b = actors.users[:2]
    before = _state(tournament)

    members = f'{a.screen_name}, {b.screen_name}'
    forged = _add_team(
        actors.client,
        tournament,
        members,
        'Broke',
        ack_coin_overbook='y',
        coin_overbook_reason='forged',
    )
    assert forged.status_code == 200
    assert _state(tournament) == before

    response = _add_team(actors.client, tournament, members, 'Broke')

    assert response.status_code == 200
    html = unescape(response.get_data(as_text=True))
    assert 'ack_coin_overbook' in html
    assert re.search(f'value="{a.screen_name}"', html)
    assert 'checked' not in html[html.index('ack_coin_overbook') :][:200]
    assert 'Broke' in html
    assert _state(tournament) == before


def test_coin_refusal_of_solo_add_shows_the_add_page(actors, party):
    tournament = _make(party, coin_cost=6)
    _enable_coins(actors, party, 4)
    before = _state(tournament)

    response = _add_solo(actors.client, tournament, actors.users[0].screen_name)

    assert response.status_code == 200
    assert 'ack_coin_overbook' in response.get_data(as_text=True)
    assert _state(tournament) == before


def test_coins_of_members_are_shown(actors, party):
    tournament = _make(party, team=True, coin_cost=3)
    _enable_coins(actors, party, 10)
    a, b = actors.users[:2]
    _add_team(
        actors.client, tournament, f'{a.screen_name}, {b.screen_name}', 'Rich'
    )

    fragment = re.sub(r'\s+', ' ', _fragment(actors.client, tournament))

    assert '3 Coins bound per person' in fragment
    assert 'Per person' in fragment


@pytest.mark.parametrize(
    ('status', 'tags'),
    [
        (TournamentStatus.ONGOING, 1),
        (TournamentStatus.PAUSED, 1),
        (TournamentStatus.COMPLETED, 0),
    ],
)
def test_only_a_knocked_out_entry_has_the_tag(
    actors, party, monkeypatch, status, tags
):
    tournament = _make(party)
    out, still_in = [
        tournament_participant_service.admin_add_participant(
            tournament.id, user.id, initiator=actors.admin
        ).unwrap()[0]
        for user in actors.users[:2]
    ]
    states = tournament_elimination_service.get_out_states(tournament.id)
    assert set(states) == {str(out.id), str(still_in.id)}
    monkeypatch.setattr(
        tournament_elimination_service,
        'get_out_states',
        lambda _: states | {str(out.id): OutReason.BRACKET_LOSS},
    )
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status=status.name)
    )
    db.session.commit()

    rows = _fragment(actors.client, tournament).split('data-list-entry=')[1:]

    tagged = [row for row in rows if 'lt-admin-list__out' in row]
    assert len(rows) == 2
    assert len(tagged) == tags
    assert all(str(out.id) in row for row in tagged)


def test_remove_solo_entry_returns_to_the_dialog(actors, party):
    tournament = _make(party)
    user = actors.users[0]
    participant, _ = tournament_participant_service.admin_add_participant(
        tournament.id, user.id, initiator=actors.admin
    ).unwrap()

    response = actors.client.post(
        _url(tournament, f'participants/{participant.id}/remove'),
        data={'return_to': 'participation'},
    )

    _assert_back(response, tournament)
    assert _state(tournament)[0] == []


def test_remove_refuses_a_participant_of_another_tournament(actors, party):
    mine = _make(party)
    other = _make(party)
    participant, _ = tournament_participant_service.admin_add_participant(
        other.id, actors.users[0].id, initiator=actors.admin
    ).unwrap()
    before = _state(mine), _state(other)

    response = actors.client.post(
        _url(mine, f'participants/{participant.id}/remove'),
        data={'return_to': 'participation'},
    )

    _assert_back(response, mine)
    assert (_state(mine), _state(other)) == before


def test_remove_team_entry(actors, party):
    tournament = _make(party, team=True)
    _add_team(actors.client, tournament, actors.users[0].screen_name, 'Gone')
    team = tournament_team_service.get_teams_for_tournament(tournament.id)[0]
    url = f'{BASE_URL}/teams/{team.id}/delete'
    before = _state(tournament)

    foreign = _make(party, team=True)
    data = {'return_to': 'participation', 'tournament_id': str(foreign.id)}
    assert actors.client.post(url, data=data).status_code == 404
    assert (
        actors.client.post(url, data={'return_to': 'participation'}).status_code
        == 404
    )
    data['tournament_id'] = str(tournament.id)
    assert actors.viewer.post(url, data=data).status_code == 403
    assert actors.no_delete.post(url, data=data).status_code == 403
    assert _state(tournament) == before

    assert f'/teams/{team.id}/delete' not in _fragment(
        actors.no_delete, tournament
    )
    response = actors.client.post(url, data=data)

    _assert_back(response, tournament)
    assert _state(tournament)[1] == []


def test_waitlist_is_shown_in_queue_order(actors, party):
    tournament = _make(party, max_players=1)
    first, second = actors.users[2], actors.users[1]
    for minute, user in ((1, first), (2, second)):
        tournament_waitlist_repository.create_entry_flush(
            tournament.id, user.id, datetime(2026, 1, 1, 12, minute, tzinfo=UTC)
        )
    db.session.commit()

    fragment = _fragment(actors.client, tournament)

    assert 'Waitlist (2)' in fragment
    listed = fragment[fragment.index('lt-admin-list__waitlist') :]
    assert listed.index(first.screen_name) < listed.index(second.screen_name)


def test_names_are_escaped(actors, party):
    tournament = _make(party, team=True, name=f'<b>t{uuid4().hex[:6]}</b>')
    _add_team(
        actors.client,
        tournament,
        actors.users[0].screen_name,
        '"><img src=x onerror=1>',
    )

    fragment = _fragment(actors.client, tournament)

    assert '<img' not in fragment
    assert '<b>t' not in fragment
    assert '&lt;img src=x onerror=1&gt;' in fragment


def test_list_page_does_not_load_the_entries(actors, party):
    tournament = _make(party)
    tournament_participant_service.admin_add_participant(
        tournament.id, actors.users[0].id, initiator=actors.admin
    ).unwrap()

    pane = actors.client.get(_url(tournament, 'pane')).get_data(as_text=True)

    assert f'data-list-participation="{tournament.id}"' in pane
    assert (
        f'data-fragment-url="/lan-tournaments/tournaments/{tournament.id}/participation"'
        in pane
    )
    assert actors.users[0].screen_name not in pane


@pytest.mark.parametrize('team', [False, True])
def test_parallel_adds_for_the_last_place(actors, party, admin_app, team):
    tournament = _make(
        party, team=team, **({'max_teams': 1} if team else {'max_players': 1})
    )
    users = actors.users[:2]
    barrier = Barrier(2)
    results = []

    def add(user):
        with admin_app.app_context():
            barrier.wait(timeout=30)
            try:
                if team:
                    result = (
                        tournament_team_service.admin_create_team_with_members(
                            tournament.id,
                            f'Race {user.screen_name}',
                            [user.id],
                            initiator=actors.admin,
                        )
                    )
                else:
                    result = (
                        tournament_participant_service.admin_add_participant(
                            tournament.id, user.id, initiator=actors.admin
                        )
                    )
                results.append(result.is_ok())
            finally:
                db.session.remove()

    db.session.commit()
    threads = [Thread(target=add, args=(user,)) for user in users]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert sorted(results) == [False, True]
    participants, teams, _ = _state(tournament)
    assert len(participants) == 1
    assert len(teams) == (1 if team else 0)


# check-in


def _checkin_tournament(party, *, team=False, status=None, **kwargs):
    kwargs.setdefault(
        'details', TournamentDetails(checkin_mode=CheckinMode.EVERYONE)
    )
    return _make(party, team=team, status=status, **kwargs)


def _join(actors, tournament, user):
    participant, _ = tournament_participant_service.admin_add_participant(
        tournament.id, user.id, initiator=actors.admin
    ).unwrap()
    return participant


def _checked_in(tournament):
    db.session.rollback()
    return {
        str(p.id)
        for p in (
            tournament_participant_service.get_participants_for_tournament(
                tournament.id
            )
        )
        if p.checked_in_at is not None
    }


def _check_in(client, tournament, participants, checked_in=True, **extra):
    data = {
        'return_to': 'participation',
        'participant_id': [str(p.id) for p in participants],
        **extra,
    }
    if checked_in:
        data['checked_in'] = '1'
    return client.post(_url(tournament, 'check-in'), data=data)


def _set_status(tournament, status):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status=status.name)
    )
    db.session.commit()


def _count_line(html):
    pattern = r'data-list-check-in-(?:count|line)>.*?<b>(.*?)</b>'
    found = re.search(pattern, html, re.S)
    return found.group(1) if found else None


def test_dialog_shows_the_count(actors, party):
    tournament = _checkin_tournament(party)
    first = _join(actors, tournament, actors.users[0])
    _join(actors, tournament, actors.users[1])

    fragment = _fragment(actors.client, tournament)
    assert _count_line(fragment) == '0 of 2'
    assert (
        fragment.count('data-list-check-in ')
        + fragment.count('data-list-check-in>')
        == 2
    )
    assert f': {actors.users[0].screen_name}</span>' in fragment

    _assert_back(_check_in(actors.client, tournament, [first]), tournament)

    fragment = _fragment(actors.client, tournament)
    assert _count_line(fragment) == '1 of 2'
    assert len(re.findall(r'data-list-check-in checked', fragment)) == 1
    pane = actors.client.get(_url(tournament, 'pane')).get_data(as_text=True)
    assert _count_line(pane) == '1 of 2'

    _check_in(actors.client, tournament, [first], checked_in=False)
    assert _checked_in(tournament) == set()


def test_admin_route_needs_administrate(actors, party):
    tournament = _checkin_tournament(party)
    participant = _join(actors, tournament, actors.users[0])
    before = _state(tournament)

    for client in actors.viewer, actors.nobody:
        response = _check_in(client, tournament, [participant])
        assert response.status_code == 403

    assert _checked_in(tournament) == set()
    assert _state(tournament) == before
    fragment = _fragment(actors.viewer, tournament)
    assert 'data-list-check-in-count' in fragment
    assert 'data-list-check-in>' not in fragment
    assert '<form action' not in fragment
    assert 'Not checked in' in fragment


def test_check_in_refuses_a_participant_of_another_tournament(actors, party):
    mine = _checkin_tournament(party)
    other = _checkin_tournament(party)
    own = _join(actors, mine, actors.users[0])
    foreign = _join(actors, other, actors.users[1])

    response = _check_in(actors.client, mine, [own, foreign])

    _assert_back(response, mine)
    assert 'Participant does not belong' in _messages(actors.client)
    assert _checked_in(mine) == _checked_in(other) == set()


@pytest.mark.parametrize(
    'data',
    [
        {'participant_id': 'nonsense', 'checked_in': '1'},
        {'participant_id': str(uuid4()), 'checked_in': 'yes'},
        {'checked_in': '1'},
    ],
)
def test_check_in_with_bad_input_is_400(actors, party, data):
    tournament = _checkin_tournament(party)
    _join(actors, tournament, actors.users[0])

    response = actors.client.post(_url(tournament, 'check-in'), data=data)

    assert response.status_code == 400
    assert _checked_in(tournament) == set()


def test_check_in_of_unknown_tournament_is_404(actors):
    url = f'{BASE_URL}/tournaments/{uuid4()}/check-in'
    data = {'participant_id': str(uuid4())}
    assert actors.client.post(url, data=data).status_code == 404


def test_check_in_without_dialog_goes_to_participants_page(actors, party):
    tournament = _checkin_tournament(party)
    participant = _join(actors, tournament, actors.users[0])

    response = _check_in(
        actors.client,
        tournament,
        [participant],
        return_to='https://evil.example/',
    )

    assert response.status_code == 302
    assert response.headers['Location'].endswith(
        f'/tournaments/{tournament.id}/participants'
    )
    assert _checked_in(tournament) == {str(participant.id)}

    page = actors.client.get(response.headers['Location'])
    html = page.get_data(as_text=True)
    assert 'column-check-in' in html
    assert (
        f'aria-label="Undo check-in of {actors.users[0].screen_name}"' in html
    )
    assert 'Not checked in' not in html


def test_team_entry_checks_in_all_members(actors, party):
    tournament = _checkin_tournament(party, team=True, min_players_in_team=2)
    a, b, c = actors.users[:3]
    _add_team(
        actors.client,
        tournament,
        f'{a.screen_name}, {b.screen_name}, {c.screen_name}',
        'Trio',
    )
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    everyone = {str(p.id) for p in participants}

    _check_in(actors.client, tournament, participants[:1])
    fragment = _fragment(actors.client, tournament)
    assert _count_line(fragment) == '0 of 1'
    assert '1 of 3 players' in fragment
    assert all(f'value="{i}"' in fragment for i in everyone)
    assert 'data-list-check-in checked' not in fragment

    _check_in(actors.client, tournament, participants[:2])
    fragment = _fragment(actors.client, tournament)
    assert _count_line(fragment) == '1 of 1'
    assert '2 of 3 players' in fragment
    assert 'data-list-check-in checked' in fragment
    pane = actors.client.get(_url(tournament, 'pane')).get_data(as_text=True)
    assert _count_line(pane) == '1 of 1'

    _check_in(actors.client, tournament, participants)
    assert _checked_in(tournament) == everyone
    assert 'of 3 players' not in _fragment(actors.client, tournament)


@pytest.mark.parametrize(
    'status',
    [TournamentStatus.ONGOING, TournamentStatus.COMPLETED],
)
def test_check_in_is_read_only_after_the_start(actors, party, status):
    tournament = _checkin_tournament(party)
    participant = _join(actors, tournament, actors.users[0])
    _set_status(tournament, status)

    fragment = _fragment(actors.client, tournament)
    assert _count_line(fragment) == '0 of 1'
    assert 'data-list-check-in>' not in fragment
    assert 'Not checked in' in fragment
    page = actors.client.get(_url(tournament, 'participants')).get_data(
        as_text=True
    )
    assert 'column-check-in' in page
    assert f'/tournaments/{tournament.id}/check-in' not in page

    _check_in(actors.client, tournament, [participant])
    assert 'Could not save the check-in' in _messages(actors.client)
    assert _checked_in(tournament) == set()


def test_without_check_in_nothing_new_is_shown(actors, party):
    tournament = _make(party)
    _join(actors, tournament, actors.users[0])

    fragment = _fragment(actors.client, tournament)
    pane = actors.client.get(_url(tournament, 'pane')).get_data(as_text=True)
    page = actors.client.get(_url(tournament, 'participants')).get_data(
        as_text=True
    )
    view = actors.client.get(_url(tournament, '')[:-1]).get_data(as_text=True)

    markers = (
        'data-list-check-in',
        'column-check-in',
        f'/tournaments/{tournament.id}/check-in',
        'checked in',
        'data-scheduled-actions',
    )
    for html in fragment, pane, page, view:
        assert [m for m in markers if m in html] == []


def test_view_lists_planned_actions(actors, party):
    opens_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=30)
    tournament = _make(
        party,
        status=TournamentStatus.DRAFT,
        details=TournamentDetails(registration_opens_at=opens_at),
    )

    html = actors.client.get(_url(tournament, '')[:-1]).get_data(as_text=True)

    assert 'data-scheduled-actions' in html
    assert 'Open registration' in html
    assert 'The tournament is then published and opened.' in html
    assert 'overdue' not in html
    assert 'data-unplanned-actions' not in html


def test_view_says_that_times_are_not_planned(actors, party):
    opens_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=30)
    tournament = _make(
        party,
        status=TournamentStatus.DRAFT,
        details=TournamentDetails(registration_opens_at=opens_at),
    )
    # The state of a tournament that was saved before the actions existed.
    db.session.execute(
        delete(DbScheduledAction).filter_by(tournament_id=tournament.id)
    )
    db.session.commit()

    html = actors.client.get(_url(tournament, '')[:-1]).get_data(as_text=True)

    assert 'data-unplanned-actions' in html
    assert 'Open registration.' in html
    # This admin may not edit, so there is no link to the editor.
    assert f'/tournaments/{tournament.id}/update' not in html


def test_check_in_names_are_escaped(actors, party):
    tournament = _checkin_tournament(party, team=True)
    _add_team(
        actors.client,
        tournament,
        actors.users[0].screen_name,
        '"><img src=x onerror=1>',
    )

    assert '<img' not in _fragment(actors.client, tournament)


@pytest.mark.parametrize('cost', [1, 2])
def test_coins_use_the_singular_for_one(actors, party, cost):
    tournament = _make(party, coin_cost=cost)
    _enable_coins(actors, party, 5)
    _add_solo(actors.client, tournament, actors.users[0].screen_name)

    fragment = _fragment(actors.client, tournament)

    noun = 'Coin' if cost == 1 else 'Coins'
    assert f'<b>{cost} {noun}</b>' in fragment
    assert f'{cost} {noun} bound per person' in fragment
    pane = actors.client.get(
        f'{BASE_URL}/for_party/{party.id}?selected={tournament.id}'
    ).get_data(as_text=True)
    # The side pane and the participant preview.
    assert pane.count(f'<dd>{cost} {noun}</dd>') == 2


@pytest.mark.parametrize('auto', [True, False])
def test_waitlist_entry_can_move_up_from_the_dialog(
    actors, party, make_ticket_category, auto
):
    tournament = _make(
        party,
        max_players=1,
        details=TournamentDetails(
            waitlist_enabled=True, waitlist_auto_promote=auto
        ),
    )
    holder, waiting = actors.users[:2]
    ticket_creation_service.create_ticket(
        make_ticket_category(party.id, 'Dialog Entry'), waiting, user=waiting
    )
    _add_solo(actors.client, tournament, holder.screen_name)
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, waiting.id, datetime.now(UTC)
    )
    db.session.commit()
    url = _url(tournament, f'waitlist/{entry.id}/promote')

    assert url.removeprefix('http://admin.acmecon.test') not in _fragment(
        actors.client, tournament
    )

    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(max_players=2)
    )
    db.session.commit()
    path = url.removeprefix('http://admin.acmecon.test')
    assert f'action="{path}"' in _fragment(actors.client, tournament)
    assert path not in _fragment(actors.viewer, tournament)

    response = actors.client.post(url, data={'return_to': 'participation'})

    _assert_back(response, tournament)
    assert 'moved up from the waitlist' in _messages(actors.client)
    assert str(waiting.id) in [p[0] for p in _state(tournament)[0]]
    assert path not in _fragment(actors.client, tournament)


def _flat(html):
    return re.sub(r'\s+', ' ', unescape(html))


def _line(fragment, attribute):
    found = re.search(rf'{attribute}>.*?<b>(.*?)</b>', fragment)
    return found and found.group(1)


def test_dialog_counts_persons_and_complete_line_ups(actors, party):
    tournament = _checkin_tournament(
        party,
        team=True,
        min_players_in_team=2,
        max_players_in_team=2,
        details=TournamentDetails(
            checkin_mode=CheckinMode.EVERYONE, max_substitutes=1
        ),
    )
    a, b, c, d = actors.users[:4]
    _add_team(
        actors.client,
        tournament,
        f'{a.screen_name}, {b.screen_name}, {c.screen_name}',
        'North',
    )
    _add_team(actors.client, tournament, d.screen_name, 'South')

    fragment = _flat(_fragment(actors.client, tournament))

    assert _line(fragment, 'data-list-check-in-count') == '0 of 2'
    assert _line(fragment, 'data-list-persons-count') == '0 of 4'
    assert _line(fragment, 'data-list-line-up-count') == '1 of 2'


def test_dialog_explains_the_team_name_and_the_captain(actors, party):
    tournament = _make(party, team=True, max_players_in_team=2)

    fragment = _flat(_fragment(actors.client, tournament))

    assert re.search(
        r'<label [^>]*for="lt-admin-list-team-name">Team name</label>', fragment
    )
    assert 'The first name becomes captain.' in fragment
    assert 'Names beyond the 2 active places become substitutes.' in fragment
    assert 'data-list-full' not in fragment


@pytest.mark.parametrize('team', [False, True])
def test_dialog_says_that_a_full_tournament_takes_no_more(actors, party, team):
    limit = {'max_teams': 1} if team else {'max_players': 1}
    tournament = _make(party, team=team, **limit)
    name = actors.users[0].screen_name
    if team:
        _add_team(actors.client, tournament, name, 'Only')
    else:
        _add_solo(actors.client, tournament, name)

    fragment = _flat(_fragment(actors.client, tournament))

    assert 'The tournament is full.' in fragment


def test_free_tournament_has_no_line_about_zero_coins(actors, party):
    tournament = _make(party, coin_cost=0)
    _enable_coins(actors, party, 5)
    _add_solo(actors.client, tournament, actors.users[0].screen_name)

    assert 'bound per person' not in _fragment(actors.client, tournament)


def test_free_tournament_still_shows_bound_coins(actors, party):
    tournament = _make(party, coin_cost=3)
    _enable_coins(actors, party, 5)
    _add_solo(actors.client, tournament, actors.users[0].screen_name)
    db.session.execute(
        update(DbTournament).filter_by(id=tournament.id).values(coin_cost=0)
    )
    db.session.commit()

    fragment = _fragment(actors.client, tournament)

    assert '3 Coins bound per person' in fragment


@pytest.mark.parametrize(
    ('team', 'sizes', 'expected'),
    [
        (True, (2, 2), '2v2'),
        (True, (2, 5), 'Team against team · 2–5 active players per team'),
        (True, (None, None), 'Team against team'),
        (False, (None, None), '1v1'),
    ],
)
def test_detail_page_names_the_format_by_team_size(
    actors, party, team, sizes, expected
):
    kwargs = {
        'game_format': GameFormat.ONE_V_ONE,
        'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
    }
    if team:
        kwargs['min_players_in_team'], kwargs['max_players_in_team'] = sizes
    tournament = _make(party, team=team, **kwargs)

    response = actors.client.get(f'{BASE_URL}/tournaments/{tournament.id}')

    assert response.status_code == 200
    page = _flat(response.get_data(as_text=True))
    assert f'· {expected} · Single knockout' in page
    contestants = 'Teams' if team else 'Solo'
    assert (
        f'>Format</div> <div class="data-value">{contestants} · {expected}'
        ' · Single knockout</div>'
    ) in page
    if team:
        assert '1v1' not in page


@pytest.mark.parametrize(('locale', 'suffixed'), [('en', False), ('de', True)])
def test_pane_adds_oclock_to_24_hour_times_only(
    actors, party, make_admin, make_client, admin_app, locale, suffixed
):
    user = make_admin(
        _ADMIN,
        screen_name=f'DlgClock{uuid4().hex[:6]}',
        locale=Locale(locale),
    )
    log_in_user(user.id)
    client = make_client(admin_app, user_id=user.id)
    tournament = _make(party, start_time=datetime(2030, 3, 2, 12, 0))
    flask_babel.refresh()

    response = client.get(
        f'{BASE_URL}/for_party/{party.id}?selected={tournament.id}'
    )

    page = _flat(response.get_data(as_text=True))
    starts = re.search(r'Saturday, .{0,30}?</dd>|Samstag, .{0,30}?</dd>', page)
    assert starts, page[:500]
    if suffixed:
        # "Uhr" needs the compiled catalogue, else the msgid shows.
        assert re.search(r'00 (Uhr|o’clock)</dd>$', starts.group(0))
    else:
        assert re.search(r'00.PM</dd>$', starts.group(0))


def test_create_team_form_names_the_captain_precondition(
    actors, party, make_admin, make_client, admin_app
):
    user = make_admin(
        _ADMIN | {'lan_tournament.create'},
        screen_name=f'DlgMaker{uuid4().hex[:6]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    client = make_client(admin_app, user_id=user.id)
    tournament = _make(party, team=True)

    response = client.get(
        f'{BASE_URL}/tournaments/{tournament.id}/teams/create'
    )

    assert response.status_code == 200
    page = _flat(response.get_data(as_text=True))
    note = page.index('The captain must already be a participant')
    assert note < page.index('name="captain"')
