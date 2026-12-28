"""
tests.integration.services.lan_tournament.test_team_waitlist_admin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The waitlist of teams on the admin pages.
"""

from dataclasses import replace
from datetime import datetime, UTC
import re
from types import SimpleNamespace
from uuid import uuid4

from babel import Locale
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_history_service as history,
    tournament_coin_service as coins,
    tournament_elimination_service,
    tournament_repository,
    tournament_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    TournamentDetails,
)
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
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user


BASE = 'http://admin.acmecon.test/lan-tournaments'
PATH = '/lan-tournaments/tournaments'
EN = {'Accept-Language': 'en'}
COST = 3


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
            'lan_tournament.delete',
            'lan_tournament.view',
        },
        'WaitAdmin',
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    return _admin_with(make_admin, {'lan_tournament.view'}, 'WaitViewer')


@pytest.fixture
def world(make_brand, make_party, make_user, make_ticket_category):
    suffix = uuid4().hex[:8]
    brand = make_brand(f'waitadmin{suffix}', f'Wait Admin Brand {suffix}')
    party = make_party(
        brand,
        PartyID(f'lan-party-waitadmin-{suffix}'),
        f'LAN Party Wait Admin {suffix}',
    )
    category = make_ticket_category(party.id, 'Wait Admin Entry')

    def user(name):
        u = make_user(f'{name}{uuid4().hex[:8]}')
        ticket_creation_service.create_ticket(category, u, user=u)
        return u

    created = []

    yield SimpleNamespace(party=party, user=user, created=created)

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


def _tournament(world, *, team=True, auto=False, **settings):
    if team:
        settings.setdefault('max_teams', 1)
        settings.setdefault('min_players_in_team', 1)
        settings.setdefault('max_players_in_team', 2)
    else:
        settings.setdefault('max_players', 1)
    result = tournament_service.create_tournament(
        world.party.id,
        f'Waiting {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        details=TournamentDetails(
            waitlist_auto_promote=auto,
            **settings.pop('details', {}),
        ),
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    world.created.append(tournament.id)
    return tournament


def _participant(tournament, user, team_id=None, coin_cost_bound=0):
    participant = TournamentParticipant(
        id=TournamentParticipantID(generate_uuid7()),
        user_id=user.id,
        tournament_id=tournament.id,
        substitute_player=False,
        team_id=team_id,
        created_at=datetime.now(UTC),
        coin_cost_bound=coin_cost_bound,
    )
    tournament_repository.create_participant(participant)
    db.session.commit()
    return participant


def _team(tournament, name, captain, *members, coin_cost_bound=0):
    team = TournamentTeam(
        id=TournamentTeamID(generate_uuid7()),
        tournament_id=tournament.id,
        name=name,
        tag=None,
        description=None,
        image_url=None,
        captain_user_id=captain.id,
        join_code=None,
        created_at=datetime.now(UTC),
    )
    tournament_repository.create_team(team)
    db.session.commit()
    for user in (captain, *members):
        _participant(tournament, user, team.id, coin_cost_bound)
    return team


def _queue(tournament, user_id, team_id=None):
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, user_id, datetime.now(UTC), team_id=team_id
    )
    db.session.commit()
    return entry


def _full_with_waiting_team(world, **kwargs):
    """Return a tournament with one team in and one team waiting."""
    tournament = _tournament(world, **kwargs)
    captain, mate = world.user('Cap'), world.user('Mate')
    inside = _team(tournament, 'Inside Team', world.user('Inside'))
    waiting = _team(tournament, 'Night Shift', captain, mate)
    entry = _queue(tournament, captain.id, waiting.id)
    return SimpleNamespace(
        tournament=tournament,
        inside=inside,
        waiting=waiting,
        entry=entry,
        captain=captain,
        mate=mate,
    )


def _free_a_place(tournament, max_teams=2):
    fresh = tournament_repository.get_tournament(tournament.id, fresh=True)
    tournament_repository.update_tournament(replace(fresh, max_teams=max_teams))
    db.session.commit()


def _get(app, user, url):
    with http_client(app, user_id=user.id) as client:
        return client.get(url, headers=EN)


def _page(app, user, url):
    response = _get(app, user, url)
    assert response.status_code == 200, response.status_code
    return response.get_data(as_text=True)


def _post(app, user, url, **data):
    with http_client(app, user_id=user.id) as client:
        response = client.post(url, data=data, headers=EN)
        with client.session_transaction() as session:
            messages = ' '.join(
                message['text'] for _, message in session.pop('_flashes', [])
            )
    return response, messages


def _action(tournament, entry, action):
    return f'{BASE}/tournaments/{tournament.id}/waitlist/{entry.id}/{action}'


def _is_waiting(tournament, team):
    db.session.rollback()
    return team.id in tournament_waitlist_repository.get_waiting_team_ids(
        tournament.id
    )


def _text(html):
    return ' '.join(re.sub(r'<[^>]+>', ' ', html).split())


def _pane(html):
    return re.search(r'<aside.*?</aside>', html, re.S).group(0)


def _table_row(html, name):
    body = re.search(r'<tbody>(.*?)</tbody>', html, re.S).group(1)
    return next(
        row
        for row in re.findall(r'<tr[^>]*>(.*?)</tr>', body, re.S)
        if name in row
    )


def test_team_entry_shows_team_name(admin_app, world, administrator):
    w = _full_with_waiting_team(
        world, details={'checkin_mode': CheckinMode.EVERYONE}
    )
    url = f'{BASE}/tournaments/{w.tournament.id}'

    html = _page(admin_app, administrator, f'{url}/participants')

    pane = _pane(html)
    assert 'Night Shift' in pane
    assert f'2 players · Captain {w.captain.screen_name}' in _text(pane)
    assert 'Occupied places 1 / 1 teams' in _text(pane)
    assert 'Automatic promotion Off' in _text(pane)
    # The members keep their team name and get no check-in button.
    waiting_row = _table_row(html, w.mate.screen_name)
    assert 'Night Shift' in waiting_row
    assert 'Check in ' not in waiting_row
    assert 'Check in ' in _table_row(html, 'Inside Team')

    teams = _page(admin_app, administrator, f'{url}/teams')
    assert 'Waitlist #1' in _table_row(teams, 'Night Shift')
    assert 'Taking part' in _table_row(teams, 'Inside Team')
    assert teams.index('Inside Team') < teams.index('Night Shift')
    assert '1 team taking part, 1 on the waitlist' in teams
    assert re.search(r'Teams <span class="lt-admin-list__count">2<', teams)


def test_promote_button_only_with_free_place(admin_app, world, administrator):
    w = _full_with_waiting_team(world)
    url = f'{BASE}/tournaments/{w.tournament.id}/participants'
    promote = f'{PATH}/{w.tournament.id}/waitlist/{w.entry.id}/promote'

    html = _page(admin_app, administrator, url)
    assert promote not in html
    assert 'stays reserved' not in html
    # The other actions stay.
    assert f'/waitlist/{w.entry.id}/prioritize' in html

    _free_a_place(w.tournament)
    html = _page(admin_app, administrator, url)
    assert f'formaction="{promote}" formnovalidate' in html
    assert 'One place is free and stays reserved for the waitlist.' in html

    _free_a_place(w.tournament, max_teams=4)
    html = _page(admin_app, administrator, url)
    assert '3 places are free and stay reserved for the waitlist.' in html


def test_promote_needs_permission(admin_app, world, administrator, viewer):
    w = _full_with_waiting_team(world)
    other = _full_with_waiting_team(world)
    _free_a_place(w.tournament)

    response, _ = _post(
        admin_app, viewer, _action(w.tournament, w.entry, 'promote')
    )
    assert response.status_code == 403

    url = _action(w.tournament, other.entry, 'promote')
    response, _ = _post(admin_app, administrator, url)
    assert response.status_code == 404

    url = _action(w.tournament, w.entry, 'promote')
    assert _get(admin_app, administrator, url).status_code == 405

    assert _is_waiting(w.tournament, w.waiting)
    assert _is_waiting(other.tournament, other.waiting)


def test_promote_without_reason(admin_app, world, administrator):
    w = _full_with_waiting_team(world)
    url = _action(w.tournament, w.entry, 'promote')

    response, messages = _post(admin_app, administrator, url)
    assert response.status_code == 302
    assert 'No place is free.' in messages
    assert _is_waiting(w.tournament, w.waiting)

    _free_a_place(w.tournament)
    response, messages = _post(admin_app, administrator, url)

    assert response.status_code == 302
    assert 'The entry has moved up from the waitlist.' in messages
    assert not _is_waiting(w.tournament, w.waiting)


@pytest.mark.parametrize('action', ['prioritize', 'remove'])
def test_prioritize_still_needs_reason(admin_app, world, administrator, action):
    w = _full_with_waiting_team(world)
    url = _action(w.tournament, w.entry, action)

    response, messages = _post(admin_app, administrator, url, reason='  ')

    assert response.status_code == 302
    assert 'A reason is required.' in messages
    assert _is_waiting(w.tournament, w.waiting)
    entry = tournament_waitlist_repository.find_open_entry(
        w.tournament.id, w.entry.id
    )
    assert entry.prioritized_at is None


def test_list_counts_teams(admin_app, world, administrator):
    _full_with_waiting_team(world)
    unlimited = _tournament(world, max_teams=None)
    _team(unlimited, 'Only Team', world.user('Only'), world.user('Other'))
    url = f'{BASE}/for_party/{world.party.id}'

    cells = re.findall(
        r'<td class="lt-admin-list__registrations">(.*?)</td>',
        _page(admin_app, administrator, url),
        re.S,
    )

    assert sorted(map(_text, cells)) == ['1 / 1 Teams', '1 / ∞ Teams']


def test_dialog_lists_waiting_teams_and_not_as_out(
    admin_app, world, administrator, monkeypatch
):
    w = _full_with_waiting_team(world)
    db.session.execute(
        db.text(
            'UPDATE lan_tournaments SET tournament_status = :status'
            ' WHERE id = :id'
        ),
        {'status': TournamentStatus.ONGOING.name, 'id': w.tournament.id},
    )
    db.session.commit()
    # A waiting reason must never read as knocked out.
    monkeypatch.setattr(
        tournament_elimination_service,
        'get_out_states',
        lambda _: {str(w.inside.id): OutReason.WAITING},
    )

    html = _page(
        admin_app,
        administrator,
        f'{BASE}/tournaments/{w.tournament.id}/participation',
    )

    waitlist = re.search(
        r'<ol class="lt-admin-list__waitlist">(.*?)</ol>', html, re.S
    ).group(1)
    assert _text(waitlist) == 'Night Shift'
    assert 'Waitlist (1)' in html
    assert 'Inside Team' in html
    assert 'Knocked out' not in html


def test_coin_history_labels_waitlisted(admin_app, world, administrator):
    tournament = _tournament(world, coin_cost=COST)
    assert coins.set_party_coin_settings(
        world.party.id,
        enabled=True,
        default_coins=10,
        expected_revision=0,
        confirm_overbook=False,
        initiator=administrator,
    ).is_ok()
    captain = world.user('Cap')
    team = _team(tournament, 'Spenders', captain, coin_cost_bound=COST)
    history.record_movements(world.party.id)
    _queue(tournament, captain.id, team.id)
    history.record_movements(world.party.id)

    html = _page(
        admin_app, administrator, f'{BASE}/for_party/{world.party.id}/coins'
    )

    assert 'Returned: on the waitlist' in html


@pytest.mark.parametrize(('size', 'shown'), [(2, '2 / 2'), (None, '3')])
def test_tournament_page_counts_active_players_only(
    admin_app, world, administrator, size, shown
):
    tournament = _tournament(world, max_players_in_team=size)
    captain, mate, bench = (world.user(n) for n in ('Cap', 'Mate', 'Bench'))
    _team(tournament, 'Deep Bench', captain, mate, bench)

    html = _page(
        admin_app, administrator, f'{BASE}/tournaments/{tournament.id}'
    )

    table = html[html.index('Registered teams') :]
    table = table[: table.index('</table>')]
    assert '<th>Players</th>' in table
    cells = re.findall(r'<td>(.*?)</td>', _table_row(table, 'Deep Bench'))
    assert cells[-1] == shown
