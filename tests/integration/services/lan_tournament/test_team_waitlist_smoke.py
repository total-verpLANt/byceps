"""
tests.integration.services.lan_tournament.test_team_waitlist_smoke
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The whole flow of waiting teams against the real database: real
services, real notification handlers, coins on.
"""

from collections import Counter
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    notification_handlers,
    signals,
    tournament_coin_service as coins,
    tournament_log_service,
    tournament_notification_service as notif,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_seeding_service,
    tournament_service,
    tournament_team_search_service as search,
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
from byceps.services.party.models import PartyID
from byceps.services.snippet import snippet_service
from byceps.services.snippet.models import SnippetScope
from byceps.services.ticketing import ticket_creation_service
from byceps.services.user import user_service

from tests.integration.services.lan_tournament.test_readiness_concurrency import (
    Race,
)
from tests.integration.services.lan_tournament.test_waitlist_concurrency import (
    _assert_waits_for_the_tournament_row,
    _wait_of,
)


COST = 3
COINS = 10


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'TeamSmokeAdmin{uuid4().hex[:8]}')


@pytest.fixture(scope='module')
def mail_brand(make_brand, make_email_config, admin):
    """A brand with an email config, the default snippets and a footer."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'teamsmoke{suffix}', f'Team Smoke Brand {suffix}')
    make_email_config(
        brand.id,
        sender_address=f'{brand.id}@team-smoke.test',
        sender_name='Team Smoke',
    )
    notif.create_match_ready_email_snippets(brand, admin)
    scope = SnippetScope.for_brand(brand.id)
    for language_code in ('en', 'de'):
        snippet_service.create_snippet(
            scope, 'email_footer', language_code, admin, 'FOOTER'
        )
    return brand


@pytest.fixture
def sent(monkeypatch):
    """Capture the messages that the real handlers would enqueue."""
    messages = []
    monkeypatch.setattr(notif.email_service, 'enqueue_message', messages.append)
    # Idempotent: the app has usually connected them already.
    notification_handlers.enable_match_notifications()
    return messages


@pytest.fixture
def make_world(mail_brand, make_party, make_user, make_ticket_category, admin):
    """Build a team tournament with coins and open registration."""
    created = []

    def _make(*, max_teams=2, max_players_in_team=3, **details):
        suffix = uuid4().hex[:8]
        party = make_party(
            mail_brand,
            PartyID(f'lan-party-teamsmoke-{suffix}'),
            f'LAN Party Team Smoke {suffix}',
        )
        category = make_ticket_category(party.id, 'Team Smoke Entry')

        def user():
            u = make_user()
            ticket_creation_service.create_ticket(category, u, user=u)
            return u

        result = tournament_service.create_tournament(
            party.id,
            f'Team Smoke {suffix}',
            contestant_type=ContestantType.TEAM,
            min_players_in_team=1,
            max_players_in_team=max_players_in_team,
            max_teams=max_teams,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            details=TournamentDetails(**details),
        )
        assert result.is_ok(), result.unwrap_err()
        tournament_id = result.unwrap()[0].id
        created.append(tournament_id)
        db.session.execute(
            update(DbTournament)
            .where(DbTournament.id == tournament_id)
            .values(coin_cost=COST)
        )
        db.session.commit()

        assert coins.set_party_coin_settings(
            party.id,
            enabled=True,
            default_coins=COINS,
            expected_revision=0,
            confirm_overbook=False,
            initiator=admin,
        ).is_ok()

        return SimpleNamespace(
            party=party, tournament_id=tournament_id, user=user
        )

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


# -- actions of players, through the public services --


def _register(world, user):
    result = participants.join_tournament(world.tournament_id, user.id)
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()[0]


def _create_team(world, name, captain):
    """Create a team as a player and return it."""
    result = teams.create_team(
        world.tournament_id,
        name,
        captain.id,
        tag=uuid4().hex[:4].upper(),
        by_player=True,
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()[0]


def _new_team(world, name, *, size=1):
    """Register `size` new players and put them in a new team."""
    users = [world.user() for _ in range(size)]
    for user in users:
        _register(world, user)
    team = _create_team(world, name, users[0])
    for user in users[1:]:
        joined = teams.join_team_by_user(team.id, user.id)
        assert joined.is_ok(), joined.unwrap_err()
    return SimpleNamespace(id=team.id, name=name, users=users)


def _leave(world, user):
    """Let the player leave their team."""
    return teams.leave_team(_participant(world, user).id)


# -- facts --


def _participant(world, user):
    return tournament_repository.find_participant_by_user(
        world.tournament_id, user.id
    )


def _regular(world):
    return {
        t.id
        for t in tournament_repository.get_teams_for_tournament(
            world.tournament_id
        )
    }


def _waiting(world):
    return tournament_waitlist_repository.get_waiting_team_ids(
        world.tournament_id
    )


def _free(world, team):
    return [coins.get_balance(world.party.id, u.id).free for u in team.users]


def _bound(team):
    rows = tournament_repository.get_participants_for_team(team.id)
    return [m.coin_cost_bound for m in rows]


def _logs(world, event_type):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            world.tournament_id
        )
        if e.event_type == event_type
    ]


def _mails(sent, *users):
    """Return the messages addressed to any of the users."""
    addresses = {user_service.find_email_address(u.id) for u in users}
    return [m for m in sent if addresses.intersection(m.recipients)]


@contextmanager
def _record(signal):
    events = []

    def receive(sender, *, event):
        events.append(event)

    signal.connect(receive)
    try:
        yield events
    finally:
        signal.disconnect(receive)


def _adjust(world, user, delta, expected, admin):
    result = coins.adjust_user_coins(
        world.party.id,
        user.id,
        delta,
        expected_adjustment=expected,
        reason='smoke',
        confirm_overbook=False,
        initiator=admin,
    )
    assert result.is_ok(), result.unwrap_err()


# -- the whole flow --


def test_full_tournament_queue_leave_and_promotions(make_world, sent, admin):
    world = make_world()
    alpha = _new_team(world, 'Alpha')
    bravo = _new_team(world, 'Bravo')
    charlie = _new_team(world, 'Charlie', size=2)
    delta = _new_team(world, 'Delta')

    assert _regular(world) == {alpha.id, bravo.id}
    assert _waiting(world) == {charlie.id, delta.id}
    # Coins are free while a team waits.
    assert _free(world, charlie) == [COINS, COINS]
    assert _free(world, delta) == [COINS]
    assert _free(world, alpha) == [COINS - COST]

    broke = charlie.users[1]
    _adjust(world, broke, -(COINS - 1), 0, admin)
    sent.clear()

    with _record(signals.team_promotion_skipped) as skipped:
        left = _leave(world, alpha.users[0])

    assert left.is_ok(), left.unwrap_err()
    assert _regular(world) == {bravo.id, delta.id}
    assert _waiting(world) == {charlie.id}
    assert _free(world, delta) == [COINS - COST]
    assert _free(world, charlie) == [COINS, 1]
    assert [e.team_id for e in skipped] == [charlie.id]
    assert len(_mails(sent, *delta.users)) == 1
    skip_mails = _mails(sent, *charlie.users)
    assert len(skip_mails) == 2
    for mail in skip_mails:
        text = mail.subject + mail.body
        assert broke.screen_name not in text
    [logged] = _logs(world, 'team-promotion-skipped')
    assert str(broke.id) not in repr(logged.data)

    # Enough coins again, but no free place yet.
    _adjust(world, broke, COINS - 1, -(COINS - 1), admin)
    assert _waiting(world) == {charlie.id}
    sent.clear()

    assert _leave(world, bravo.users[0]).is_ok()

    assert _regular(world) == {delta.id, charlie.id}
    assert _waiting(world) == set()
    assert _bound(charlie) == [COST, COST]
    assert _free(world, charlie) == [COINS - COST] * 2
    assert len(_mails(sent, *charlie.users)) == 2
    assert [e.data['team_id'] for e in _logs(world, 'team-promoted')] == [
        str(delta.id),
        str(charlie.id),
    ]


def test_switches_off(make_world, admin):
    # No waitlist: a full tournament refuses the team, nobody is signed up.
    world = make_world(
        max_teams=1, waitlist_enabled=False, individual_signup=False
    )
    single = world.user()
    refused = participants.join_tournament(world.tournament_id, single.id)
    assert refused.unwrap_err() == (
        'Sign up with a team: create one or join one.'
    )
    first = world.user()
    _create_team(world, 'Alpha', first)
    assert _participant(world, first).coin_cost_bound == COST

    late = world.user()
    result = teams.create_team(
        world.tournament_id, 'Bravo', late.id, tag='BRA', by_player=True
    )
    assert result.unwrap_err() == 'Maximum number of teams reached.'
    assert _participant(world, late) is None
    assert coins.get_balance(world.party.id, late.id).free == COINS

    # No automatic: a free place stays with the queue until an orga acts.
    world = make_world(max_teams=1, waitlist_auto_promote=False)
    alpha = _new_team(world, 'Alpha')
    bravo = _new_team(world, 'Bravo')

    assert _leave(world, alpha.users[0]).is_ok()

    assert _regular(world) == set()
    assert _waiting(world) == {bravo.id}
    charlie = _new_team(world, 'Charlie')
    assert _waiting(world) == {bravo.id, charlie.id}
    entry = tournament_waitlist_repository.find_open_entry_by_team(bravo.id)

    promoted = waitlist.admin_promote_entry(
        world.tournament_id, entry.id, reason=None, initiator=admin
    )

    assert promoted.unwrap().close_reason == WaitlistCloseReason.PROMOTED
    assert _regular(world) == {bravo.id}
    assert _waiting(world) == {charlie.id}
    assert _bound(bravo) == [COST]


def test_invitation_into_a_full_team_joins_as_substitute(make_world, sent):
    world = make_world(
        max_players_in_team=2, max_substitutes=1, team_search=True
    )
    alpha = _new_team(world, 'Alpha', size=2)
    captain = alpha.users[0]
    player = world.user()
    _register(world, player)
    assert search.set_player_post(world.tournament_id, player.id, 'Hi').is_ok()
    sent.clear()

    invited = search.invite(alpha.id, captain.id, player.id)

    assert invited.is_ok(), invited.unwrap_err()
    assert len(_mails(sent, player)) == 1
    accepted = search.accept(
        invited.unwrap().id, player.id, party_id=world.party.id
    )

    assert accepted.is_ok(), accepted.unwrap_err()
    joined = _participant(world, player)
    assert joined.team_id == alpha.id
    assert joined.substitute_player
    assert [_participant(world, u).substitute_player for u in alpha.users] == [
        False,
        False,
    ]
    assert joined.coin_cost_bound == COST
    assert len(_mails(sent, captain)) == 1


# -- races, start and cancel --


def _call(user_participant_id):
    def call():
        result = teams.leave_team(user_participant_id)
        return result.unwrap_err() if result.is_err() else None

    return call


def test_two_leaves_promote_two_teams_once(
    admin_app, monkeypatch, make_world, sent
):
    world = make_world()
    alpha, bravo, charlie, delta = (
        _new_team(world, name)
        for name in ('Alpha', 'Bravo', 'Charlie', 'Delta')
    )
    leavers = [_participant(world, t.users[0]).id for t in (alpha, bravo)]
    sent.clear()
    # The contenders run on their own connections.
    db.session.commit()

    with _record(signals.team_promoted) as events:
        with Race(admin_app, monkeypatch) as race:
            seam = race.seam(waitlist, 'promote_after_free_slot_flush')
            holder, waiter, blocked = race.simultaneous(
                seam,
                _call(leavers[0]),
                _call(leavers[1]),
                ('leave-first', 'leave-second'),
            )
            wait = _wait_of(waiter, holder) if blocked else None
            seam.release.set()
            errors = [race.join(holder), race.join(waiter)]

    assert blocked, 'the second leave never waited for the first'
    _assert_waits_for_the_tournament_row(wait)
    assert errors == [None, None]
    db.session.rollback()
    assert _regular(world) == {charlie.id, delta.id}
    assert _waiting(world) == set()
    once = {charlie.id: 1, delta.id: 1}
    assert Counter(e.team_id for e in events) == once
    assert Counter(
        e.data['team_id'] for e in _logs(world, 'team-promoted')
    ) == {str(team_id): 1 for team_id in once}
    for team in (charlie, delta):
        assert _bound(team) == [COST]
        assert len(_mails(sent, *team.users)) == 1


def test_start_with_waiting_teams_seeds_regular_teams_only(make_world, admin):
    world = make_world()
    alpha = _new_team(world, 'Alpha')
    bravo = _new_team(world, 'Bravo')
    charlie = _new_team(world, 'Charlie', size=2)
    delta = _new_team(world, 'Delta')
    closed = tournament_service.change_status(
        world.tournament_id, TournamentStatus.REGISTRATION_CLOSED
    )
    assert closed.is_ok(), closed.unwrap_err()
    assert _waiting(world) == {charlie.id, delta.id}

    board = tournament_seeding_service.get_board(world.tournament_id).unwrap()
    seeded = {str(alpha.id), str(bravo.id)}
    assert set(board.state.roster) == seeded
    generated = tournament_seeding_service.generate_from_seeding(
        world.tournament_id,
        expected_version=board.version,
        initiator_id=admin.id,
    )
    assert generated.is_ok(), generated.unwrap_err()
    contestants = tournament_repository.get_contestants_for_tournament(
        world.tournament_id
    )
    assert {
        str(c.team_id) for match in contestants.values() for c in match
    } == seeded

    started = tournament_service.start_tournament(world.tournament_id)

    assert started.is_ok(), started.unwrap_err()
    assert _regular(world) == {alpha.id, bravo.id}
    assert _waiting(world) == set()
    for team in (charlie, delta):
        assert tournament_repository.find_team(team.id) is None
        assert [_participant(world, u) for u in team.users] == [None] * len(
            team.users
        )
        assert _free(world, team) == [COINS] * len(team.users)
    assert _free(world, alpha) == [COINS - COST]
    assert len(_logs(world, 'team-waitlist-expired')) == 2


def test_status_cancel_ends_queue(make_world):
    world = make_world()
    alpha = _new_team(world, 'Alpha')
    bravo = _new_team(world, 'Bravo')
    charlie = _new_team(world, 'Charlie', size=2)

    cancelled = tournament_service.change_status(
        world.tournament_id, TournamentStatus.CANCELLED
    )

    assert cancelled.is_ok(), cancelled.unwrap_err()
    assert _waiting(world) == set()
    assert (
        tournament_waitlist_repository.count_open_entries(world.tournament_id)
        == 0
    )
    assert tournament_repository.find_team(charlie.id) is None
    assert [_participant(world, u) for u in charlie.users] == [None, None]
    assert _regular(world) == {alpha.id, bravo.id}
    [expired] = _logs(world, 'team-waitlist-expired')
    assert expired.data['team_name'] == 'Charlie'
    for team in (alpha, bravo, charlie):
        assert _free(world, team) == [COINS] * len(team.users)
    # A later pass has nothing left to promote.
    assert (
        waitlist.promote_pending(world.tournament_id, initiator_id=None)
        == waitlist.PromotionOutcome()
    )
