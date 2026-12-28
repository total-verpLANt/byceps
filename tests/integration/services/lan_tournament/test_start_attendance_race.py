"""
tests.integration.services.lan_tournament.test_start_attendance_race
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The start checks who is at the event after it has taken the lock.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_orga_service,
    tournament_participant_service,
    tournament_repository,
    tournament_seeding_service as svc,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament.test_start_check_routes import (
    _bind_site,
    _fingerprint,
    _start_entries,
    _status,
    _ticket,
    ADMIN,
    Client,
    german,  # noqa: F401
    german_translations,  # noqa: F401
    NEW_TEXTS,
    SITES,
)


PARTY_ID = PartyID('lan-party-attendance-race')

S = TournamentStatus


@pytest.fixture(autouse=True)
def _clean_session(admin_app):
    yield
    db.session.rollback()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('attendanceracebrand', 'Attendance Race Brand')
    return make_party(brand, PARTY_ID, 'LAN Party Attendance Race')


@pytest.fixture(scope='module')
def category(make_ticket_category, party):
    return make_ticket_category(party.id, 'Attendance Race Entry')


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'}
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def orga(make_user):
    user = make_user(f'RaceOrga{uuid4().hex[:8]}')
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def site_app(database, make_site_app, party):
    site_id, server_name = SITES['generic']
    binding = _bind_site(site_id, f'race-{server_name}', party)
    site = next(binding)
    yield (
        make_site_app(site.server_name, site.id),
        f'http://{site.server_name}/lan-tournaments',
    )
    next(binding, None)


@pytest.fixture
def make_race(party, category, make_user, orga):
    created = []

    def _make(absent_count):
        token = uuid4().hex[:6]
        players = [make_user(f'Race{i}x{token}') for i in range(3)]
        late = make_user(f'Late{token}')
        for i, user in enumerate(players):
            _ticket(category, user, on_site=i >= absent_count)
        _ticket(category, late, on_site=False)
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID,
            f'Attendance Race {token}',
            contestant_type=ContestantType.TEAM,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=S.REGISTRATION_OPEN,
            max_teams=8,
            min_players_in_team=1,
            max_players_in_team=4,
        ).unwrap()
        created.append(tournament)
        teams = []
        for i, user in enumerate(players):
            tournament_participant_service.admin_add_participant(
                tournament.id, user.id
            ).unwrap()
            team, _ = tournament_team_service.create_team(
                tournament.id, f'Race Team {i} {token}', user.id
            ).unwrap()
            teams.append(team)
        tournament_service.change_status(
            tournament.id, S.REGISTRATION_CLOSED
        ).unwrap()
        tournament_orga_service.assign_orga(
            tournament.id, orga.id, orga.id
        ).unwrap()
        board = svc.get_board(tournament.id).unwrap()
        svc.generate_from_seeding(
            tournament.id, expected_version=board.version, initiator_id=orga.id
        ).unwrap()
        return SimpleNamespace(
            tournament=tournament,
            team=teams[1],
            late=late,
            absent=players[:absent_count],
        )

    yield _make
    db.session.rollback()
    for tournament in created:
        if tournament_repository.find_tournament(tournament.id) is not None:
            tournament_service.delete_tournament(tournament.id)


def _confirmation(tournament):
    data = {'generated_code': svc.peek_generated_code(tournament.id)}
    fingerprint = _fingerprint(tournament)
    data['missing_fingerprint'] = fingerprint
    data['confirm_missing_players'] = '1'
    return data


@pytest.mark.parametrize('absent_count', [0, 1])
@pytest.mark.parametrize('name', ['admin', 'site'])
def test_a_member_added_before_the_lock_stops_the_start(
    name, absent_count, make_race, admin_app, admin, orga, site_app, monkeypatch
):
    race = make_race(absent_count)
    tournament = race.tournament
    if name == 'admin':
        client = Client(admin_app, ADMIN, admin)
        start = f'/tournaments/{tournament.id}/start'
    else:
        app, url = site_app
        client = Client(app, url, orga)
        start = f'/orga/tournaments/{tournament.id}/start'
    if absent_count:
        data = _confirmation(tournament)
    else:
        data = {'generated_code': svc.peek_generated_code(tournament.id)}
    real = tournament_service.change_status

    def add_then_change(*args, **kwargs):
        tournament_participant_service.admin_add_participant(
            tournament.id, race.late.id
        ).unwrap()
        tournament_team_service.admin_add_member(
            race.team.id, race.late.id
        ).unwrap()
        return real(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(tournament_service, 'change_status', add_then_change)
        client.post(start, data)

    ((_, text),) = client.flashes
    assert NEW_TEXTS['changed' if absent_count else 'no_ack'] in text
    assert _status(tournament) is S.REGISTRATION_CLOSED
    assert _start_entries(tournament) == []

    client.post(start, _confirmation(tournament))

    assert _status(tournament) is S.ONGOING
    (entry,) = _start_entries(tournament)
    expected = [*race.absent, race.late]
    assert entry.data['missing_count'] == len(expected)
    assert sorted(entry.data['missing_user_ids']) == sorted(
        str(u.id) for u in expected
    )
