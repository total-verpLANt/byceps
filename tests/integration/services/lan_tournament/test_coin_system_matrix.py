"""
tests.integration.services.lan_tournament.test_coin_system_matrix
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Run the seven coin scenarios of the PRD matrix end to end.
"""

from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_coin_service as coins,
    tournament_elimination_service,
    tournament_log_service,
    tournament_match_service,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_service,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistCloseReason,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


OPEN = TournamentStatus.REGISTRATION_OPEN
CLOSED = TournamentStatus.REGISTRATION_CLOSED


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'CoinMatrix{i}x{token}') for i in range(10)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'CoinMatrixAdmin{uuid4().hex[:8]}')


@pytest.fixture
def world(make_brand, make_party, make_ticket_category, users, admin):
    """Make a party of its own: coins are settings and accounts per party."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'cmx{suffix}', f'Coin Matrix Brand {suffix}')
    party = make_party(
        brand, PartyID(f'lan-party-cmx-{suffix}'), f'LAN Party Matrix {suffix}'
    )
    category = make_ticket_category(party.id, f'Matrix Entry {suffix}')
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    created = []
    yield SimpleNamespace(
        party=party, users=users, admin=admin, created=created
    )
    db.session.rollback()
    for tournament_id in created:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def skips():
    """Record the `waitlist_promotion_skipped` events."""
    recorded = []

    def receiver(sender, event):
        recorded.append(event)

    signals.waitlist_promotion_skipped.connect(receiver, weak=False)
    yield recorded
    signals.waitlist_promotion_skipped.disconnect(receiver)


def _tournament(world, label, *, cost=0, status=OPEN, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    result = tournament_service.create_tournament(
        world.party.id,
        f'Matrix {label} {uuid4().hex[:8]}',
        tournament_status=status,
        coin_cost=cost,
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    world.created.append(tournament.id)
    assert tournament.coin_cost == cost
    return tournament


def _enable(world, default_coins=10):
    result = coins.set_party_coin_settings(
        world.party.id,
        enabled=True,
        default_coins=default_coins,
        expected_revision=0,
        confirm_overbook=False,
        initiator=world.admin,
    )
    assert result.is_ok(), result.unwrap_err()


def _adjust(world, user, delta, *, expected=0, confirm=False):
    result = coins.adjust_user_coins(
        world.party.id,
        user.id,
        delta,
        expected_adjustment=expected,
        reason='matrix',
        confirm_overbook=confirm,
        initiator=world.admin,
    )
    assert result.is_ok(), result.unwrap_err()


def _balance(world, user):
    """Return what the user owns, holds and has left, as a tuple."""
    balance = coins.get_balance(world.party.id, user.id)
    return balance.total, balance.bound, balance.free


def _free(world, user):
    return coins.get_balance(world.party.id, user.id).free


def _join(tournament, user):
    result = participants.join_tournament(tournament.id, user.id)
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()[0]


def _committed_row(tournament, user):
    """Read the active row of a user as committed, on its own connection."""
    with db.engine.connect() as connection:
        return connection.execute(
            text(
                'SELECT coin_cost_bound, coin_overbooked_at,'
                ' coin_overbooked_by, coin_overbook_reason'
                ' FROM lan_tournament_participants'
                ' WHERE tournament_id = :t AND user_id = :u'
                ' AND removed_at IS NULL'
            ),
            {'t': tournament.id, 'u': user.id},
        ).first()


def _committed_entry(entry):
    """Read a waitlist entry as committed, on a connection of its own."""
    with db.engine.connect() as connection:
        return connection.execute(
            text(
                'SELECT close_reason, last_skip_reason'
                ' FROM lan_tournament_waitlist_entries WHERE id = :id'
            ),
            {'id': entry.id},
        ).one()


def _unlocked(world, user):
    """Tell if a connection of its own can lock the account right now."""
    with db.engine.connect() as connection:
        try:
            connection.execute(
                text(
                    'SELECT 1 FROM lan_tournament_coin_accounts'
                    ' WHERE party_id = :p AND user_id = :u'
                    ' FOR UPDATE NOWAIT'
                ),
                {'p': world.party.id, 'u': user.id},
            )
        except DBAPIError:
            return False
    return True


def _audit(tournament, event_type):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if e.event_type == event_type
    ]


def _team_world(world, *, cost=6):
    """Make a running team tournament: two teams, one match between them."""
    u = world.users
    _enable(world, 10)
    tournament = _tournament(
        world,
        'Team',
        cost=cost,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players_in_team=3,
    )
    teams = []
    for captain, *members in (u[0:3], u[3:5]):
        added = participants.admin_add_participant(tournament.id, captain.id)
        assert added.is_ok(), added.unwrap_err()
        created = team_service.create_team(
            tournament.id, f'Team {generate_uuid7()}', captain.id
        )
        assert created.is_ok(), created.unwrap_err()
        team, _ = created.unwrap()
        for member in members:
            added = participants.admin_add_participant(
                tournament.id, member.id, team_id=team.id
            )
            assert added.is_ok(), added.unwrap_err()
        teams.append(team)
    db.session.get(
        DbTournament, tournament.id
    ).tournament_status = TournamentStatus.ONGOING.name
    now = datetime.now(UTC).replace(tzinfo=None)
    match = DbTournamentMatch(
        generate_uuid7(), tournament.id, now, match_order=0, round=0
    )
    db.session.add(match)
    db.session.flush()
    for team in teams:
        db.session.add(
            DbTournamentMatchToContestant(
                generate_uuid7(), match.id, now, team_id=team.id
            )
        )
    db.session.commit()
    return SimpleNamespace(t=tournament, team=teams[0], u=u)


def _members(team):
    return {m.user_id for m in team_service.get_team_members(team.id)}


def test_join_with_enough_coins(world):
    alice, bob = world.users[:2]
    _enable(world, 10)
    dear = _tournament(world, 'Dear', cost=6)
    exact = _tournament(world, 'Exact', cost=4)
    topped_up = _tournament(world, 'ToppedUp', cost=12)

    participant = _join(dear, alice)

    # The cost is bound: snapshotted on the row and held on the balance.
    assert participant.coin_cost_bound == 6
    assert _committed_row(dear, alice).coin_cost_bound == 6
    balance = coins.get_balance(world.party.id, alice.id)
    assert (balance.total, balance.bound, balance.free) == (10, 6, 4)
    assert [(b.tournament_id, b.cost) for b in balance.bindings] == [
        (dear.id, 6)
    ]

    # What is left is enough when it equals the cost.
    _join(exact, alice)
    assert _committed_row(exact, alice).coin_cost_bound == 4
    assert _balance(world, alice) == (10, 10, 0)

    # An adjustment counts toward what the user owns.
    _adjust(world, bob, 2)
    _join(topped_up, bob)
    assert _committed_row(topped_up, bob).coin_cost_bound == 12
    assert _balance(world, bob) == (12, 12, 0)


def test_join_with_too_few_coins_refused(world):
    alice = world.users[0]
    _enable(world, 10)
    spent = _tournament(world, 'Spent', cost=6)
    target = _tournament(world, 'Target', cost=6)
    _join(spent, alice)
    assert _free(world, alice) == 4

    refused = participants.join_tournament(target.id, alice.id)

    assert refused.is_err()
    assert refused.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
    # Nothing is bound, and the refusal rolled back the account lock.
    assert _committed_row(target, alice) is None
    balance = coins.get_balance(world.party.id, alice.id)
    assert (balance.total, balance.bound, balance.free) == (10, 6, 4)
    assert [b.tournament_id for b in balance.bindings] == [spent.id]
    assert _unlocked(world, alice)

    # One coin short is still short; exactly enough goes through.
    _adjust(world, alice, 1)
    assert (
        participants.join_tournament(target.id, alice.id).unwrap_err()
        == coins.COIN_INSUFFICIENT_ERROR
    )
    assert _committed_row(target, alice) is None
    _adjust(world, alice, 1, expected=1)
    _join(target, alice)
    assert _committed_row(target, alice).coin_cost_bound == 6
    assert _balance(world, alice) == (12, 12, 0)


def test_zero_coin_tournament_always_joinable(world):
    broke, holder = world.users[:2]
    _enable(world, 10)
    held = _tournament(world, 'Held', cost=6)
    free_cup = _tournament(world, 'FreeCup', cost=0)
    dear = _tournament(world, 'Dear', cost=1)
    # `broke` owns less than nothing and holds nothing.
    _adjust(world, broke, -15)
    # `holder` holds six coins and then loses eight of the ten they owned.
    _join(held, holder)
    _adjust(world, holder, -8, confirm=True)
    assert (_free(world, broke), _free(world, holder)) == (-5, -4)

    for user in (broke, holder):
        participant = _join(free_cup, user)
        assert participant.coin_cost_bound == 0
        assert _committed_row(free_cup, user).coin_cost_bound == 0

    # The free tournament bound nothing, and a paid one stays out of reach.
    assert (_free(world, broke), _free(world, holder)) == (-5, -4)
    for user in (broke, holder):
        refused = participants.join_tournament(dear.id, user.id)
        assert refused.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
        assert _committed_row(dear, user) is None


def test_coins_released_after_elimination(world):
    admin = world.admin
    users = world.users[:8]
    _enable(world, 10)
    tournament = _tournament(
        world,
        'SE',
        cost=6,
        max_players=8,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    elsewhere = _tournament(world, 'Elsewhere', cost=6)
    for user in users:
        _join(tournament, user)
    closed = tournament_service.change_status(tournament.id, CLOSED, admin.id)
    assert closed.is_ok(), closed.unwrap_err()
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    started = tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, admin.id
    )
    assert started.is_ok(), started.unwrap_err()
    by_id = {u.id: u for u in users}
    owner = {
        str(p.id): by_id[p.user_id]
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }
    assert {_free(world, u) for u in users} == {4}

    matches = tournament_repository.get_matches_for_tournament_ordered(
        tournament.id
    )
    quarters = [m for m in matches if m.round == 0]
    semis = [m for m in matches if m.round == 1]
    p3 = next(m for m in matches if m.bracket is Bracket.THIRD_PLACE)
    final = next(
        m
        for m in matches
        if m.round == p3.round and m.bracket is not Bracket.THIRD_PLACE
    )

    def play(match):
        sides = tournament_match_service.get_contestants_for_match(match.id)
        first, second = (c.participant_id for c in sides)
        confirmed = tournament_match_service.admin_set_and_confirm_match(
            match.id, admin.id, {first: 2, second: 1}
        )
        assert confirmed.is_ok(), confirmed.unwrap_err()
        return owner[str(first)], owner[str(second)]

    # While the bracket is open the first loser cannot afford another cup.
    first_sides = tournament_match_service.get_contestants_for_match(
        quarters[0].id
    )
    loser_to_be = owner[str(first_sides[1].participant_id)]
    assert (
        participants.join_tournament(elsewhere.id, loser_to_be.id).unwrap_err()
        == coins.COIN_INSUFFICIENT_ERROR
    )

    # A first-round loser has no way back: the coins are free again.
    results = [play(m) for m in quarters]
    winners = {first for first, _ in results}
    losers = {second for _, second in results}
    assert loser_to_be in losers
    assert {u: _free(world, u) for u in users} == {
        u: 10 if u in losers else 4 for u in users
    }
    running = tournament_repository.get_tournament(tournament.id, fresh=True)
    assert running.tournament_status is TournamentStatus.ONGOING

    # They fund another join; a winner still cannot.
    joined = _join(elsewhere, loser_to_be)
    assert joined.coin_cost_bound == 6
    assert _free(world, loser_to_be) == 4
    a_winner = results[0][0]
    assert (
        participants.join_tournament(elsewhere.id, a_winner.id).unwrap_err()
        == coins.COIN_INSUFFICIENT_ERROR
    )

    # Nobody is out after the semifinals: the losers play for third place.
    semi_results = [play(m) for m in semis]
    assert {_free(world, u) for u in winners} == {4}
    third, fourth = play(p3)
    assert (_free(world, third), _free(world, fourth)) == (4, 10)

    # The finalists stay bound until the tournament is over.
    finalists = {first for first, _ in semi_results}
    assert {_free(world, u) for u in finalists} == {4}
    play(final)
    tournament = tournament_repository.get_tournament(tournament.id, fresh=True)
    assert tournament.tournament_status is TournamentStatus.COMPLETED
    assert {u: _free(world, u) for u in users} == {
        u: 4 if u == loser_to_be else 10 for u in users
    }


def test_coins_of_three_players_stay_bound_until_the_last_game(world):
    admin = world.admin
    users = world.users[:3]
    _enable(world, 10)
    tournament = _tournament(
        world,
        'SE of three',
        cost=6,
        max_players=8,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    for user in users:
        _join(tournament, user)
    tournament_service.change_status(tournament.id, CLOSED, admin.id).unwrap()
    tournament_match_service.generate_single_elimination_bracket(
        tournament.id, initiator_id=admin.id
    ).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, admin.id
    ).unwrap()

    free = []
    for _ in range(3):
        match = next(
            m
            for m in tournament_repository.get_matches_for_tournament_ordered(
                tournament.id
            )
            if m.confirmed_by is None
            and len(tournament_match_service.get_contestants_for_match(m.id))
            == 2
        )
        first, second = (
            c.participant_id
            for c in tournament_match_service.get_contestants_for_match(
                match.id
            )
        )
        tournament_match_service.admin_set_and_confirm_match(
            match.id, admin.id, {first: 2, second: 1}
        ).unwrap()
        free.append({_free(world, u) for u in users})

    assert free == [{4}, {4}, {10}]


def test_substitute_binds_own_coins_original_gets_theirs_back(world):
    w = _team_world(world)
    captain, original, member, candidate = (
        w.u[0],
        w.u[1],
        w.u[2],
        w.u[5],
    )
    elsewhere = _tournament(world, 'Elsewhere', cost=6)
    assert [_free(world, u) for u in (captain, original, candidate)] == [
        4,
        4,
        10,
    ]

    row = tournament_repository.find_participant_by_user(w.t.id, original.id)
    requested = substitutes.request_substitute(
        w.t.id,
        outgoing_participant_id=row.id,
        candidate_user_id=candidate.id,
        note=None,
        requester=captain,
    )
    assert requested.is_ok(), requested.unwrap_err()
    substitution = requested.unwrap()
    accepted = substitutes.accept_substitution(
        w.t.id, substitution.id, candidate=candidate
    )
    assert accepted.is_ok(), accepted.unwrap_err()
    assert _balance(world, candidate) == (10, 0, 10)

    approved = substitutes.approve_substitution(
        w.t.id, substitution.id, reviewer=world.admin, reason=None
    )

    assert approved.is_ok(), approved.unwrap_err()
    assert approved.unwrap().status is SubstitutionStatus.ACTIVE
    assert _members(w.team) == {captain.id, member.id, candidate.id}
    # The substitute binds their own coins ...
    assert _committed_row(w.t, candidate).coin_cost_bound == 6
    assert _balance(world, candidate) == (10, 6, 4)
    # ... and the original can use theirs elsewhere.
    assert _balance(world, original) == (10, 0, 10)
    assert coins.get_balance(world.party.id, original.id).bindings == ()
    _join(elsewhere, original)

    def give_back():
        return substitutes.return_original(
            w.t.id, substitution.id, initiator=world.admin, reason='back'
        )

    # Then the coins are missing for the return, and nothing changes.
    assert (
        give_back().unwrap_err() == substitutes.SUBSTITUTE_ORIGINAL_COINS_ERROR
    )
    assert _members(w.team) == {captain.id, member.id, candidate.id}
    assert _balance(world, original) == (10, 6, 4)
    assert _balance(world, candidate) == (10, 6, 4)

    # Returning the original takes the substitute out: their coins are free.
    left = participants.leave_tournament(
        elsewhere.id,
        tournament_repository.find_participant_by_user(
            elsewhere.id, original.id
        ).id,
    )
    assert left.is_ok(), left.unwrap_err()
    returned = give_back()
    assert returned.is_ok(), returned.unwrap_err()
    assert _members(w.team) == {captain.id, original.id, member.id}
    assert _balance(world, candidate) == (10, 0, 10)
    assert coins.get_balance(world.party.id, candidate.id).bindings == ()
    assert _balance(world, original) == (10, 6, 4)
    assert _committed_row(w.t, original).coin_cost_bound == 6
    # The freed coins fund another join.
    _join(elsewhere, candidate)
    assert _free(world, candidate) == 4


def test_return_to_a_team_that_is_out_costs_nothing(world):
    w = _team_world(world)
    original, candidate = w.u[1], w.u[5]
    row = tournament_repository.find_participant_by_user(w.t.id, original.id)
    substitution = substitutes.admin_insert_substitute(
        w.t.id,
        outgoing_participant_id=row.id,
        candidate_user_id=candidate.id,
        initiator=world.admin,
        reason='ill',
    ).unwrap()
    substitutes.accept_substitution(
        w.t.id, substitution.id, candidate=candidate
    ).unwrap()
    _join(_tournament(world, 'Elsewhere', cost=6), original)

    out = {w.t.id: {str(w.team.id): OutReason.BRACKET_LOSS}}
    with patch.object(
        tournament_elimination_service,
        'get_out_states_for_tournaments',
        return_value=out,
    ):
        returned = substitutes.return_original(
            w.t.id, substitution.id, initiator=world.admin, reason='back'
        )
        assert returned.is_ok(), returned.unwrap_err()
        assert _balance(world, original) == (10, 6, 4)


def test_admin_coin_conflict_requires_ack_and_marks(world):
    admin = world.admin
    alice, carol = world.users[0], world.users[2]
    _enable(world, 10)
    held = _tournament(world, 'Held', cost=6)
    target = _tournament(world, 'Target', cost=6)
    _join(held, alice)
    assert _free(world, alice) == 4

    def add(user, **kwargs):
        return participants.admin_add_participant(
            target.id, user.id, initiator=admin, **kwargs
        )

    # The add would put alice below zero: it needs an acknowledgement.
    refused = add(alice)
    assert refused.unwrap_err() == coins.COIN_OVERBOOK_ACK_REQUIRED_ERROR
    assert _committed_row(target, alice) is None
    assert _unlocked(world, alice)
    assert _audit(target, 'participant-coin-overbooked') == []

    # An acknowledgement needs a reason.
    blank = add(alice, ack_coin_overbook=True, coin_overbook_reason='   ')
    assert blank.unwrap_err() == coins.COIN_REASON_REQUIRED_ERROR
    assert _committed_row(target, alice) is None
    assert _unlocked(world, alice)
    assert _audit(target, 'participant-coin-overbooked') == []
    assert _free(world, alice) == 4

    added = add(
        alice, ack_coin_overbook=True, coin_overbook_reason='  one more  '
    )

    assert added.is_ok(), added.unwrap_err()
    row = _committed_row(target, alice)
    assert row.coin_cost_bound == 6
    assert row.coin_overbooked_at is not None
    assert row.coin_overbooked_by == admin.id
    assert row.coin_overbook_reason == 'one more'
    [entry] = _audit(target, 'participant-coin-overbooked')
    assert entry.initiator_id == admin.id
    assert entry.data == {
        'participant_id': str(
            tournament_repository.find_participant_by_user(
                target.id, alice.id
            ).id
        ),
        'user_id': str(alice.id),
        'free_before': 4,
        'free_after': -2,
        'trigger': 'admin_add_participant',
        'reason': 'one more',
    }
    # The user holds coins they do not own: a conflict the admin can see.
    assert _free(world, alice) == -2
    assert [b.user_id for b in coins.get_conflicts(world.party.id)] == [
        alice.id
    ]

    # Nobody else is asked or marked when the add overbooks nobody.
    fine = add(carol)
    assert fine.is_ok(), fine.unwrap_err()
    assert _committed_row(target, carol).coin_overbooked_at is None
    assert len(_audit(target, 'participant-coin-overbooked')) == 1


def test_waitlist_head_with_too_few_coins_skipped(world, skips):
    poor, rich, third, filler1, filler2 = world.users[:5]
    _enable(world, 10)
    spent = _tournament(world, 'Spent', cost=6)
    cup = _tournament(world, 'Cup', cost=6, max_players=2)
    _join(spent, poor)
    assert _free(world, poor) == 4
    leaving = _join(cup, filler1)
    filler2_row = _join(cup, filler2)
    queued = []
    for user in (poor, rich, third):
        result = waitlist.join_waitlist(cup.id, user.id)
        assert result.is_ok(), result.unwrap_err()
        queued.append(result.unwrap()[0])
    head, second, last = queued

    left = participants.leave_tournament(cup.id, leaving.id)
    assert left.is_ok(), left.unwrap_err()

    # The head cannot afford the cup: skipped, but still queued.
    assert _committed_entry(head) == (None, waitlist.SKIP_NO_COINS)
    assert waitlist.SKIP_NO_COINS == coins.COIN_INSUFFICIENT_ERROR
    assert _committed_row(cup, poor) is None
    assert _free(world, poor) == 4
    assert [(e.entry_id, e.reason) for e in skips] == [
        (head.id, waitlist.SKIP_NO_COINS)
    ]
    [skipped] = _audit(cup, 'participant-promotion-skipped')
    assert skipped.data['reason'] == waitlist.SKIP_NO_COINS
    assert skipped.data['user_id'] == str(poor.id)
    # The next entry takes the slot and binds the cost.
    assert _committed_entry(second) == (
        WaitlistCloseReason.PROMOTED.value,
        None,
    )
    assert _committed_row(cup, rich).coin_cost_bound == 6
    assert _free(world, rich) == 4
    assert _committed_entry(last) == (None, None)
    assert _committed_row(cup, third) is None

    # The head keeps their place: with enough coins the next slot is theirs.
    _adjust(world, poor, 2)
    assert _free(world, poor) == 6
    left = participants.leave_tournament(cup.id, filler2_row.id)
    assert left.is_ok(), left.unwrap_err()
    assert _committed_entry(head)[0] == WaitlistCloseReason.PROMOTED.value
    assert _committed_row(cup, poor).coin_cost_bound == 6
    assert _free(world, poor) == 0
    assert _committed_entry(last) == (None, None)
    assert len(skips) == 1
