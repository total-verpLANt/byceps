"""
tests.integration.services.lan_tournament.test_signup_with_team
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Sign-up in one step, by creating or joining a team.
"""

# Imported fixtures are also parameter names.
# ruff: noqa: F811

from contextlib import contextmanager
from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_coin_service as coins,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_service,
    tournament_substitute_repository,
    tournament_team_service as teams,
    tournament_waitlist_repository,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistCloseReason,
)
from byceps.services.lan_tournament.tournament_checkin_service import (
    NOT_ON_SITE_ERROR,
)
from byceps.services.lan_tournament.tournament_participant_service import (
    SUBSTITUTED_OUT_ERROR,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from tests.integration.services.lan_tournament.test_substitute_routes import (
    coins as party_coins,  # noqa: F401
)
from tests.integration.services.lan_tournament.test_waitlist_routes import (
    _get,
    _post,
    administrator,  # noqa: F401
    any_site_app,  # noqa: F401
    gv_app,  # noqa: F401
    gv_site,  # noqa: F401
    make_player,  # noqa: F401
    SITE,
    ticket_category,  # noqa: F401
    tv36_app,  # noqa: F401
    tv36_site,  # noqa: F401
)


COST = 3
SIGN_UP_ERROR = 'Sign up with a team: create one or join one.'


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'TeamSignupAdmin{uuid4().hex[:8]}')


@pytest.fixture
def make_world(make_brand, make_party, make_user, make_ticket_category, admin):
    """Build a party with coins and an open team tournament."""
    created = []

    def _make(
        *,
        individual_signup=False,
        max_teams=4,
        team_size=4,
        max_players=None,
        waitlist=True,
        auto=True,
    ):
        suffix = uuid4().hex[:8]
        brand = make_brand(f'teamsignup{suffix}', f'Team Signup Brand {suffix}')
        party = make_party(
            brand,
            PartyID(f'lan-party-teamsignup-{suffix}'),
            f'LAN Party Team Signup {suffix}',
        )
        category = make_ticket_category(party.id, 'Team Signup Entry')

        def user(name, *, ticket=True):
            u = make_user(f'{name}{uuid4().hex[:8]}')
            if ticket:
                ticket_creation_service.create_ticket(category, u, user=u)
            return u

        result = tournament_service.create_tournament(
            party.id,
            f'Team Signup {suffix}',
            contestant_type=ContestantType.TEAM,
            min_players_in_team=1,
            max_players_in_team=team_size,
            max_teams=max_teams,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            max_players=max_players,
            details=TournamentDetails(
                individual_signup=individual_signup,
                waitlist_enabled=waitlist,
                waitlist_auto_promote=auto,
            ),
        )
        assert result.is_ok(), result.unwrap_err()
        tournament_id = result.unwrap()[0].id
        db.session.execute(
            update(DbTournament)
            .where(DbTournament.id == tournament_id)
            .values(coin_cost=COST)
        )
        db.session.commit()
        assert coins.set_party_coin_settings(
            party.id,
            enabled=True,
            default_coins=10,
            expected_revision=0,
            confirm_overbook=False,
            initiator=admin,
        ).is_ok()

        created.append(tournament_id)

        return SimpleNamespace(
            party=party, tournament_id=tournament_id, user=user
        )

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


@contextmanager
def _capture(signal):
    events = []

    def _receiver(sender, *, event):
        events.append(event)

    signal.connect(_receiver)
    try:
        yield events
    finally:
        signal.disconnect(_receiver)


def _create(world, user, *, join_code=None):
    return teams.create_team(
        world.tournament_id,
        f'Team {uuid4().hex[:8]}',
        user.id,
        join_code=join_code,
        by_player=True,
    )


def _participant(world, user):
    db.session.rollback()
    return tournament_repository.find_participant_by_user(
        world.tournament_id, user.id
    )


def _set_cost(world, cost):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == world.tournament_id)
        .values(coin_cost=cost)
    )
    db.session.commit()


def test_single_signup_refused_when_off(make_world):
    world = make_world()
    user = world.user('solo')

    result = participants.join_tournament(world.tournament_id, user.id)

    assert result.unwrap_err() == SIGN_UP_ERROR
    assert _participant(world, user) is None


def test_create_team_registers_captain(make_world):
    world = make_world(max_teams=1)
    captain = world.user('captain')
    assert teams.check_team_creation(
        tournament_repository.get_tournament(world.tournament_id), captain.id
    ).is_ok()

    with _capture(signals.participant_joined) as joined:
        result = _create(world, captain)

    team = result.unwrap()[0]
    participant = _participant(world, captain)
    assert participant.team_id == team.id
    assert participant.coin_cost_bound == COST
    assert [e.participant_id for e in joined] == [participant.id]

    # A full tournament takes a waiting team, which costs nothing yet.
    _set_cost(world, 11)
    second = world.user('second')
    waiting = _create(world, second).unwrap()[0]
    assert tournament_waitlist_repository.get_waiting_team_ids(
        world.tournament_id
    ) == {waiting.id}
    assert _participant(world, second).coin_cost_bound == 0

    # Joining the waiting team needs no coins either.
    mate = world.user('mate')
    assert teams.join_team_by_user(waiting.id, mate.id).is_ok()
    assert _participant(world, mate).coin_cost_bound == 0


def test_join_team_registers_player(make_world):
    world = make_world(team_size=3)
    captain = world.user('captain')
    team = _create(world, captain, join_code='sesame').unwrap()[0]
    player = world.user('player')

    wrong = teams.join_team_by_user(team.id, player.id, 'wrong')
    assert wrong.unwrap_err() == 'Invalid join code.'
    assert _participant(world, player) is None

    with (
        _capture(signals.participant_joined) as joined,
        _capture(signals.team_member_joined) as members,
    ):
        result = teams.join_team_by_user(team.id, player.id, 'sesame')

    assert result.is_ok(), result.unwrap_err()
    participant = _participant(world, player)
    assert participant.team_id == team.id
    assert participant.coin_cost_bound == COST
    assert [e.participant_id for e in joined] == [participant.id]
    assert [e.participant_id for e in members] == [participant.id]

    again = teams.join_team_by_user(team.id, player.id, 'sesame')
    assert again.unwrap_err() == 'Participant is already on a team.'

    # A ticketless user cannot sign up through a team.
    stranger = world.user('stranger', ticket=False)
    refused = teams.join_team_by_user(team.id, stranger.id, 'sesame')
    assert refused.unwrap_err() == (
        'You must have a valid ticket for this party to join.'
    )
    assert _participant(world, stranger) is None
    assert _create(world, stranger).is_err()
    assert _participant(world, stranger) is None


def test_too_few_coins_registers_nobody(make_world):
    world = make_world()
    captain = world.user('captain')
    team = _create(world, captain).unwrap()[0]
    _set_cost(world, 11)
    player = world.user('player')
    founder = world.user('founder')

    assert teams.join_team_by_user(team.id, player.id).is_err()
    assert _create(world, founder).is_err()

    assert _participant(world, player) is None
    assert _participant(world, founder) is None
    assert (
        len(tournament_repository.get_teams_for_tournament(world.tournament_id))
        == 1
    )


def test_on_signs_up_in_one_step(make_world):
    world = make_world(individual_signup=True)
    captain = world.user('captain')

    team = _create(world, captain).unwrap()[0]
    participant = _participant(world, captain)
    assert participant.team_id == team.id
    assert participant.coin_cost_bound == COST

    player = world.user('player')
    result = teams.join_team_by_user(team.id, player.id)
    assert result.is_ok(), result.unwrap_err()
    participant = _participant(world, player)
    assert participant.team_id == team.id
    assert participant.coin_cost_bound == COST


def test_on_keeps_the_single_signup(make_world):
    world = make_world(individual_signup=True)
    player = world.user('player')

    assert participants.join_tournament(world.tournament_id, player.id).is_ok()
    assert _participant(world, player).team_id is None


def test_orga_join_refuses_an_unregistered_user(make_world):
    world = make_world(individual_signup=True)
    team = _create(world, world.user('captain')).unwrap()[0]
    player = world.user('player')

    result = teams._join_team_flush(
        tournament_repository.get_tournament(world.tournament_id),
        team,
        player.id,
        join_code=None,
        by_player=False,
    )

    assert result.unwrap_err() == 'You must join the tournament first.'
    assert _participant(world, player) is None


def _check(world, user):
    db.session.rollback()
    return teams.check_team_creation(
        tournament_repository.get_tournament(world.tournament_id), user.id
    )


def _team_count(world):
    db.session.rollback()
    return len(
        tournament_repository.get_teams_for_tournament(world.tournament_id)
    )


def _participant_count(world):
    db.session.rollback()
    return tournament_repository.get_participant_count(world.tournament_id)


def _bound_coins(world, user):
    db.session.rollback()
    return coins.get_balance(world.party.id, user.id).bound


def _fill_places(world):
    """Set `max_players` so that no place is free."""
    if not _participant_count(world):
        first = world.user('first')
        joined = participants.join_tournament(world.tournament_id, first.id)
        assert joined.is_ok()
    _set_max_players(world, _participant_count(world))


def _queue_player(world):
    """Fill all places and put one more player on the waitlist."""
    _fill_places(world)
    queued = world.user('queued')
    assert waitlist.join_waitlist(world.tournament_id, queued.id).is_ok()
    return queued


def _set_max_players(world, max_players):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == world.tournament_id)
        .values(max_players=max_players)
    )
    db.session.commit()


def _refuse_no_ticket(world, monkeypatch):
    return world.user('captain', ticket=False)


def _refuse_closed(world, monkeypatch):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == world.tournament_id)
        .values(tournament_status=TournamentStatus.REGISTRATION_CLOSED.name)
    )
    db.session.commit()
    return world.user('captain')


def _refuse_onsite(world, monkeypatch):
    db_tournament = db.session.get(DbTournament, world.tournament_id)
    db_tournament.details = db_tournament.details | {'onsite_only': True}
    db.session.commit()
    return world.user('captain')


def _refuse_substituted_out(world, monkeypatch):
    user = world.user('captain')
    joined = participants.join_tournament(world.tournament_id, user.id)
    participant_id = joined.unwrap()[0].id
    tournament_repository.soft_delete_participants_by_ids(
        {participant_id}, datetime.now(UTC)
    )
    db.session.commit()
    monkeypatch.setattr(
        tournament_substitute_repository,
        'get_active_outgoing_participant_ids',
        lambda tournament_ids: {participant_id},
    )
    return user


def _refuse_coins(world, monkeypatch):
    _set_cost(world, 11)
    return world.user('captain')


def _refuse_full(world, monkeypatch):
    _fill_places(world)
    return world.user('captain')


def _refuse_reserved_place(world, monkeypatch):
    _queue_player(world)
    # A place is free, but it stays with the queue.
    _set_max_players(world, _participant_count(world) + 2)
    return world.user('captain')


# fmt: off
@pytest.mark.parametrize(
    ('arrange', 'message'),
    [
        (_refuse_no_ticket,       'You must have a valid ticket for this party to join.'),
        (_refuse_closed,          'Registration is not open.'),
        (_refuse_onsite,          NOT_ON_SITE_ERROR),
        (_refuse_substituted_out, SUBSTITUTED_OUT_ERROR),
        (_refuse_coins,           'Not enough free coins.'),
        (_refuse_full,            'Tournament is full.'),
        (_refuse_reserved_place,  'Tournament is full.'),
    ],
)
# fmt: on
def test_refused_captain_leaves_nothing_behind(
    make_world, monkeypatch, arrange, message
):
    world = make_world(individual_signup=True, auto=False)
    captain = arrange(world, monkeypatch)
    before = _participant_count(world)

    with (
        _capture(signals.participant_joined) as joined,
        _capture(signals.team_created) as created,
    ):
        result = _create(world, captain)

    assert result.unwrap_err() == message
    assert _check(world, captain).unwrap_err() == message
    assert _participant(world, captain) is None
    assert _participant_count(world) == before
    assert _team_count(world) == 0
    assert _bound_coins(world, captain) == 0
    assert joined == created == []


def _wrong_code(world, monkeypatch):
    return world.user('player')


# fmt: off
@pytest.mark.parametrize(
    ('arrange', 'code', 'message'),
    [
        (_wrong_code,             'wrong',  'Invalid join code.'),
        (_wrong_code,             None,     'Join code required.'),
        (_refuse_no_ticket,       'sesame', 'You must have a valid ticket for this party to join.'),
        (_refuse_closed,          'sesame', 'Registration is not open for this tournament.'),
        (_refuse_onsite,          'sesame', NOT_ON_SITE_ERROR),
        (_refuse_substituted_out, 'sesame', SUBSTITUTED_OUT_ERROR),
        (_refuse_coins,           'sesame', 'Not enough free coins.'),
        (_refuse_full,            'sesame', 'Tournament is full.'),
        (_refuse_reserved_place,  'sesame', 'Tournament is full.'),
    ],
)
# fmt: on
def test_refused_joiner_leaves_nothing_behind(
    make_world, monkeypatch, arrange, code, message
):
    world = make_world(individual_signup=True, auto=False)
    team = _create(
        world, world.user('founder'), join_code='sesame'
    ).unwrap()[0]
    player = arrange(world, monkeypatch)
    before = _participant_count(world)

    with (
        _capture(signals.participant_joined) as joined,
        _capture(signals.team_member_joined) as members,
    ):
        result = teams.join_team_by_user(team.id, player.id, code)

    assert result.unwrap_err() == message
    assert _participant(world, player) is None
    assert _participant_count(world) == before
    assert _bound_coins(world, player) == 0
    assert joined == members == []


def test_full_team_registers_nobody(make_world):
    world = make_world(individual_signup=True, team_size=1)
    team = _create(world, world.user('founder')).unwrap()[0]
    player = world.user('player')

    result = teams.join_team_by_user(team.id, player.id)

    assert result.unwrap_err() == 'Team is full.'
    assert _participant(world, player) is None
    assert _bound_coins(world, player) == 0


def test_join_signals_are_sent_once_and_after_the_commit(make_world):
    world = make_world(individual_signup=True)
    team = _create(world, world.user('founder')).unwrap()[0]
    player = world.user('player')
    seen = []

    def _record(name):
        def _receiver(sender, *, event):
            seen.append((name, _participant(world, player) is not None))

        return _receiver

    joined, member = _record('joined'), _record('member')
    signals.participant_joined.connect(joined)
    signals.team_member_joined.connect(member)
    try:
        assert teams.join_team_by_user(team.id, player.id).is_ok()
    finally:
        signals.participant_joined.disconnect(joined)
        signals.team_member_joined.disconnect(member)

    assert seen == [('joined', True), ('member', True)]


def test_joiner_cannot_overtake_the_queue(make_world):
    world = make_world(individual_signup=True)
    team = _create(world, world.user('founder')).unwrap()[0]
    queued = _queue_player(world)
    # One place, freed by a plain column write: the queue takes it first.
    _set_max_players(world, _participant_count(world) + 1)
    player = world.user('player')

    result = teams.join_team_by_user(team.id, player.id)

    assert result.unwrap_err() == 'Tournament is full.'
    assert _participant(world, player) is None
    assert _participant(world, queued) is not None


def test_promoted_joiner_goes_on_as_registered(make_world):
    world = make_world(individual_signup=True, max_players=1)
    team = _create(world, world.user('founder')).unwrap()[0]
    player = _queue_player(world)
    # The promotion takes the last place; the join needs none.
    _set_max_players(world, 2)

    with _capture(signals.participant_joined) as joined:
        result = teams.join_team_by_user(team.id, player.id)

    assert result.is_ok(), result.unwrap_err()
    participant = _participant(world, player)
    assert participant.team_id == team.id
    assert participant.coin_cost_bound == COST
    assert [e.participant_id for e in joined] == [participant.id]
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        world.tournament_id, player.id
    )
    assert closed.close_reason == WaitlistCloseReason.PROMOTED


def test_reserved_place_refusal_matches_join_tournament(make_world):
    world = make_world(individual_signup=True, max_players=1, auto=False)
    _queue_player(world)
    _set_max_players(world, 3)
    captain = world.user('captain')

    solo = participants.join_tournament(world.tournament_id, captain.id)

    assert solo.unwrap_err() == _create(world, captain).unwrap_err()


def test_signals_are_sent_once_and_after_the_commit(make_world):
    world = make_world(individual_signup=True)
    captain = world.user('captain')
    seen = []

    def _record(name):
        def _receiver(sender, *, event):
            # A rollback here would undo an uncommitted sign-up.
            seen.append((name, _participant(world, captain) is not None))

        return _receiver

    joined, created = _record('joined'), _record('created')
    signals.participant_joined.connect(joined)
    signals.team_created.connect(created)
    try:
        assert _create(world, captain).is_ok()
    finally:
        signals.participant_joined.disconnect(joined)
        signals.team_created.disconnect(created)

    assert seen == [('joined', True), ('created', True)]


def test_registered_captain_is_not_announced_again(make_world):
    world = make_world(individual_signup=True)
    captain = world.user('captain')
    assert participants.join_tournament(world.tournament_id, captain.id).is_ok()
    participant_id = _participant(world, captain).id
    assert _check(world, captain).is_ok()

    with _capture(signals.participant_joined) as joined:
        team = _create(world, captain).unwrap()[0]

    assert _participant(world, captain).id == participant_id
    assert _participant(world, captain).team_id == team.id
    assert joined == []


def test_promoted_captain_goes_on_as_registered(make_world):
    world = make_world(individual_signup=True, max_players=1)
    captain = _queue_player(world)
    # A plain column write: the promotion runs inside `create_team`.
    _set_max_players(world, 3)

    with _capture(signals.participant_joined) as joined:
        result = _create(world, captain)

    assert result.is_ok(), result.unwrap_err()
    participant = _participant(world, captain)
    assert participant.team_id == result.unwrap()[0].id
    assert [e.participant_id for e in joined] == [participant.id]


def test_own_waitlist_entry_is_closed(make_world, monkeypatch):
    world = make_world(individual_signup=True, max_players=1)
    captain = _queue_player(world)
    _set_max_players(world, 3)
    monkeypatch.setattr(waitlist, 'promote_pending', lambda *a, **kw: None)

    assert _create(world, captain).is_ok()

    db.session.rollback()
    assert (
        tournament_waitlist_repository.find_open_entry_by_user(
            world.tournament_id, captain.id
        )
        is None
    )
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        world.tournament_id, captain.id
    )
    assert closed.close_reason == WaitlistCloseReason.JOINED


def test_orga_creation_still_needs_a_registered_captain(make_world):
    world = make_world(individual_signup=True)
    captain = world.user('captain')

    result = teams.create_team(
        world.tournament_id, f'Team {uuid4().hex[:8]}', captain.id
    )

    assert result.unwrap_err() == (
        'The team captain must be a registered participant in this tournament.'
    )
    assert _participant(world, captain) is None
    assert _team_count(world) == 0


def test_player_who_left_a_team_is_not_signed_up_again(make_world):
    world = make_world()
    first = _create(world, world.user('captain')).unwrap()[0]
    second = _create(world, world.user('other')).unwrap()[0]
    player = world.user('player')
    assert teams.join_team_by_user(first.id, player.id).is_ok()
    participant_id = _participant(world, player).id
    # Any new coin check would fail from here on.
    _set_cost(world, 11)

    def _assert_without_team():
        participant = _participant(world, player)
        assert participant.id == participant_id
        assert participant.team_id is None
        assert participant.coin_cost_bound == COST

    with _capture(signals.participant_joined) as joined:
        assert teams.leave_team(participant_id).is_ok()
        _assert_without_team()

        result = teams.join_team_by_user(second.id, player.id)
        assert result.is_ok(), result.unwrap_err()
        assert _participant(world, player).team_id == second.id

        assert teams.leave_team(participant_id).is_ok()
        _assert_without_team()

        founded = _create(world, player)
        assert founded.is_ok(), founded.unwrap_err()

    participant = _participant(world, player)
    assert participant.id == participant_id
    assert participant.team_id == founded.unwrap()[0].id
    assert participant.coin_cost_bound == COST
    assert joined == []


@pytest.fixture
def site_tournament(party):
    """Build an open team tournament with coins on the party of the sites."""
    created = []

    def _make(*, individual_signup, max_teams=4):
        result = tournament_service.create_tournament(
            party.id,
            f'Team Signup Pages {uuid4().hex[:8]}',
            contestant_type=ContestantType.TEAM,
            min_players_in_team=1,
            max_players_in_team=3,
            max_teams=max_teams,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            details=TournamentDetails(
                individual_signup=individual_signup,
                waitlist_enabled=True,
                waitlist_auto_promote=True,
            ),
        )
        assert result.is_ok(), result.unwrap_err()
        tournament_id = result.unwrap()[0].id
        created.append(tournament_id)
        world = SimpleNamespace(party=party, tournament_id=tournament_id)
        _set_cost(world, COST)
        return world

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


def test_queued_player_keeps_the_waitlist_block(
    any_site_app, site_tournament, make_player, party_coins
):
    app = any_site_app
    party_coins(10)
    world = site_tournament(individual_signup=True, max_teams=1)
    captain, solo, queued, outsider = (make_player() for _ in range(4))
    assert _create(world, captain).is_ok()
    assert participants.join_tournament(world.tournament_id, solo.id).is_ok()
    _set_max_players(world, 2)
    assert waitlist.join_waitlist(world.tournament_id, queued.id).is_ok()
    # The free place cannot go to the queued player, who now lacks coins.
    _set_cost(world, 11)
    solo_participant = _participant(world, solo)
    left = participants.leave_tournament(
        world.tournament_id, solo_participant.id
    )
    assert left.is_ok(), left.unwrap_err()
    assert _participant(world, queued) is None

    view_url = f'{SITE}/{world.tournament_id}'
    leave_url = f'{view_url}/waitlist/leave'
    note = 'The waitlist skips you until enough coins are free.'
    will_wait = 'Your team will be put on the waitlist.'

    page = _get(app, view_url, queued)

    assert f'action="{leave_url}"' in page
    assert '#1</span>' in page
    assert page.count(note) == 1

    # Without a place, the page still says once that a team would wait.
    page = _get(app, view_url, outsider)
    assert leave_url not in page
    assert page.count(will_wait) == 1

    response, _ = _post(app, queued, leave_url)

    assert response.status_code == 302
    db.session.rollback()
    assert (
        tournament_waitlist_repository.find_open_entry_by_user(
            world.tournament_id, queued.id
        )
        is None
    )


@pytest.mark.parametrize('individual_signup', [True, False])
def test_team_list_says_why_no_team_can_be_founded(
    any_site_app, site_tournament, make_player, party_coins, individual_signup
):
    app = any_site_app
    world = site_tournament(individual_signup=individual_signup)
    player = make_player()
    ticketless = make_player(ticket=False)
    teams_url = f'{SITE}/{world.tournament_id}/teams'
    link = f'href="{teams_url}/create"'
    reason = 'Not enough free coins.'

    party_coins(2)
    page = _get(app, teams_url, player)
    assert link not in page
    assert page.count(reason) == 1
    for user in (ticketless, None):
        assert reason not in _get(app, teams_url, user)

    party_coins(3)
    page = _get(app, teams_url, player)
    assert link in page
    assert reason not in page
