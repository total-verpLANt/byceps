"""
tests.integration.services.lan_tournament.test_coin_reinstatement
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A contestant who is back in binds their coins again, and the settings,
the start and the substitutes meet the coin budget at their edges. Every
overbooking needs an acknowledgement with a reason; a party without
coins sees none of it.
"""

from dataclasses import replace
from datetime import datetime, UTC
import inspect
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError

from byceps.database import db
from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as view_helpers,
    tournament_coin_repository,
    tournament_coin_service as coins,
    tournament_elimination_service,
    tournament_log_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_restart_service,
    tournament_seeding_service,
    tournament_service,
    tournament_substitute_repository,
    tournament_substitute_service,
    tournament_team_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_match import (
    CorrectionCase,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


OPEN = TournamentStatus.REGISTRATION_OPEN
CLOSED = TournamentStatus.REGISTRATION_CLOSED
ONGOING = TournamentStatus.ONGOING
COMPLETED = TournamentStatus.COMPLETED
NOT_OUT = OutReason.NOT_OUT
COST = 5
ELSEWHERE_COST = 8
# Every user owns 10 coins. Spent in another tournament, 2 are left; the
# cost of this one binds 5 more and leaves -3.
TOTAL = 10
FREE_BEFORE = 2
FREE_AFTER = -3
REFUSED = coins.COIN_OVERBOOK_ACK_REQUIRED_ERROR
OVERBOOKED = 'participant-coin-overbooked'


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'CoinReinstate{i}x{token}') for i in range(14)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'CoinReinstateAdmin{uuid4().hex[:8]}')


@pytest.fixture
def world(make_brand, make_party, make_ticket_category, users, admin):
    """Make a party of its own: coins are settings and accounts per party."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'reinstate{suffix}', f'Coin Reinstate Brand {suffix}')
    party = make_party(
        brand,
        PartyID(f'lan-party-reinstate-{suffix}'),
        f'LAN Party Coin Reinstatement {suffix}',
    )
    category = make_ticket_category(party.id, f'Reinstate Entry {suffix}')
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
def account_locks(monkeypatch):
    """Record every call that locks coin accounts."""
    calls = []
    original = tournament_coin_repository.lock_accounts_flush

    def spy(party_id, user_ids):
        calls.append((party_id, tuple(user_ids)))
        return original(party_id, user_ids)

    monkeypatch.setattr(tournament_coin_repository, 'lock_accounts_flush', spy)
    return calls


# -------------------------------------------------------------------- #
# helpers


def _tournament(world, label, *, cost=COST, status=CLOSED, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    result = tournament_service.create_tournament(
        world.party.id,
        f'Reinstate {label} {uuid4().hex[:8]}',
        tournament_status=status,
        coin_cost=cost,
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    world.created.append(tournament.id)
    return tournament_repository.get_tournament(tournament.id, fresh=True)


def _set_status(tournament, status):
    db.session.get(DbTournament, tournament.id).tournament_status = status.name
    db.session.commit()


def _set_cost(tournament, cost):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(coin_cost=cost)
    )
    db.session.commit()


def _join(tournament, user, snapshot=0, team_id=None):
    participant = TournamentParticipant(
        id=TournamentParticipantID(generate_uuid7()),
        user_id=user.id,
        tournament_id=tournament.id,
        substitute_player=False,
        team_id=team_id,
        created_at=datetime.now(UTC),
        coin_cost_bound=snapshot,
    )
    tournament_repository.create_participant(participant)
    db.session.commit()
    return participant


def _start(world, tournament, **kwargs):
    started = tournament_service.change_status(
        tournament.id, ONGOING, world.admin.id, **kwargs
    )
    assert started.is_ok(), started.unwrap_err()


def _settings(world, *, enabled=True, default=TOTAL, revision=0, confirm=False):
    return coins.set_party_coin_settings(
        world.party.id,
        enabled=enabled,
        default_coins=default,
        expected_revision=revision,
        confirm_overbook=confirm,
        initiator=world.admin,
    )


def _enable(world, *, confirm=False):
    """Turn coins on: every user owns 10.

    The account rows are created too, so that a lock probe of a second
    connection finds them.
    """
    enabled = _settings(world, confirm=confirm)
    assert enabled.is_ok(), enabled.unwrap_err()
    tournament_coin_repository.lock_accounts_flush(
        world.party.id, [user.id for user in world.users]
    )
    db.session.commit()


def _adjust(world, user, delta, *, expected=0, confirm=True):
    adjusted = coins.adjust_user_coins(
        world.party.id,
        user.id,
        delta,
        expected_adjustment=expected,
        reason='bar tab',
        confirm_overbook=confirm,
        initiator=world.admin,
    )
    assert adjusted.is_ok(), adjusted.unwrap_err()


def _spend_elsewhere(world, user):
    """Let the user bind coins in another tournament of the party."""
    elsewhere = _tournament(world, 'Elsewhere', cost=ELSEWHERE_COST)
    _join(elsewhere, user, ELSEWHERE_COST)


def _free(world, user):
    return coins.get_balance(world.party.id, user.id).free


def _out_states(tournament):
    return tournament_elimination_service.get_out_states(tournament.id)


def _out(tournament):
    """Return the contestants that are out, with their reasons."""
    return {
        cid: reason
        for cid, reason in _out_states(tournament).items()
        if reason is not NOT_OUT
    }


def _entries(tournament, event_type):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if e.event_type == event_type
    ]


def _overbook_entries(tournament):
    return _entries(tournament, OVERBOOKED)


def _participant(tournament, user):
    """Return the row of the user, a removed one included."""
    (row,) = [
        p
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id, include_removed=True
        )
        if p.user_id == user.id
    ]
    return row


def _find_participant(tournament, user):
    rows = [
        p
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id, include_removed=True
        )
        if p.user_id == user.id
    ]
    return rows[0] if rows else None


def _marked(tournament):
    """Return the users that are marked as administratively overbooked."""
    return {
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id, include_removed=True
        )
        if p.coin_overbooked_at is not None
    }


def _snapshot(tournament, user):
    return _participant(tournament, user).coin_cost_bound


def _account_unlocked(world, user):
    """Tell if a connection of its own can lock the user's account row."""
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


def _tournament_unlocked(tournament):
    with db.engine.connect() as connection:
        try:
            connection.execute(
                text(
                    'SELECT 1 FROM lan_tournaments WHERE id = :t'
                    ' FOR UPDATE NOWAIT'
                ),
                {'t': tournament.id},
            )
        except DBAPIError:
            return False
    return True


def _committed(tournament):
    """Read status, matches and teams through a connection of its own."""
    with db.engine.connect() as connection:
        params = {'t': tournament.id}
        return (
            connection.execute(
                text(
                    'SELECT tournament_status FROM lan_tournaments'
                    ' WHERE id = :t'
                ),
                params,
            ).scalar_one(),
            connection.execute(
                text(
                    'SELECT count(*) FROM lan_tournament_matches'
                    ' WHERE tournament_id = :t'
                ),
                params,
            ).scalar_one(),
            connection.execute(
                text(
                    'SELECT count(*) FROM lan_tournament_teams'
                    ' WHERE tournament_id = :t AND removed_at IS NULL'
                ),
                params,
            ).scalar_one(),
        )


def _owners(world, tournament):
    by_id = {u.id: u for u in world.users}
    return {
        str(p.id): by_id[p.user_id]
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }


def _play_1v1(match, admin):
    """Confirm the match for its first side; return winner and loser."""
    sides = tournament_match_service.get_contestants_for_match(match.id)
    first, second = (c.participant_id or c.team_id for c in sides)
    confirmed = tournament_match_service.admin_set_and_confirm_match(
        match.id, admin.id, {first: 2, second: 1}
    )
    assert confirmed.is_ok(), confirmed.unwrap_err()
    return first, second


def _matches(tournament):
    return tournament_repository.get_matches_for_tournament_ordered(
        tournament.id
    )


def _round_zero(tournament):
    return [m for m in _matches(tournament) if m.round == 0]


def _scores(match):
    return {
        c.participant_id or c.team_id: c.score
        for c in tournament_match_service.get_contestants_for_match(match.id)
    }


def _confirmed(match):
    return tournament_repository.get_match(match.id).confirmed_by is not None


def _check_gate(
    world, tournament, victims, act, *, trigger, unchanged, changed
):
    """Run the path three times: refused, refused for a reason, done.

    `act(**kwargs)` calls the path; every victim spent coins elsewhere
    and is overbooked by it. After a refusal nothing is changed, nothing
    is marked and the locks are released. The acknowledgement marks the
    victims and audits each of them. Return the result of the last call.
    """
    refused = act()
    assert refused.is_err()
    assert refused.unwrap_err() == REFUSED
    unchanged()
    assert _marked(tournament) == set()
    assert _overbook_entries(tournament) == []
    assert all(_account_unlocked(world, v) for v in victims)

    for reason in (None, '   '):
        blank = act(ack_coin_overbook=True, coin_overbook_reason=reason)
        assert blank.is_err()
        assert blank.unwrap_err() == coins.COIN_REASON_REQUIRED_ERROR
        unchanged()
        assert _marked(tournament) == set()
        assert _overbook_entries(tournament) == []
        assert all(_account_unlocked(world, v) for v in victims)

    done = act(
        ack_coin_overbook=True, coin_overbook_reason='  Fixed at the table.  '
    )
    assert done.is_ok(), done.unwrap_err()
    changed()
    assert _marked(tournament) == {v.id for v in victims}
    entries = {e.data['user_id']: e for e in _overbook_entries(tournament)}
    assert len(entries) == len(victims)
    for victim in victims:
        row = _participant(tournament, victim)
        assert row.coin_overbooked_by == world.admin.id
        assert row.coin_overbook_reason == 'Fixed at the table.'
        entry = entries[str(victim.id)]
        assert entry.initiator_id == world.admin.id
        assert entry.data == {
            'participant_id': str(row.id),
            'user_id': str(victim.id),
            'free_before': FREE_BEFORE,
            'free_after': FREE_AFTER,
            'trigger': trigger,
            'reason': 'Fixed at the table.',
        }
        assert _free(world, victim) == FREE_AFTER
    return done


# -------------------------------------------------------------------- #
# a correction that reinstates a player


def _se_started(world, label='SE'):
    """Start a bracket of eight players."""
    tournament = _tournament(
        world,
        label,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    for user in world.users[:8]:
        _join(tournament, user)
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(world, tournament)
    return tournament


def _shown_acknowledgement(match):
    """Return what the correction page asks the admin to acknowledge."""
    case, affected = tournament_match_service.classify_result_correction(
        match.id
    ).unwrap()
    return tournament_match_service.acknowledgement_match_ids(
        case, tournament_match_service.get_matches_by_ids(affected)
    )


def test_correction_reinstating_player_requires_ack(world):
    admin = world.admin
    tournament = _se_started(world)
    owners = _owners(world, tournament)
    first = _round_zero(tournament)[0]
    (second,) = [
        m
        for m in _round_zero(tournament)
        if m.id != first.id and m.next_match_id == first.next_match_id
    ]
    semi = tournament_repository.get_match(first.next_match_id)
    winner, loser = _play_1v1(first, admin)
    _play_1v1(second, admin)
    _play_1v1(semi, admin)
    victim = owners[str(loser)]
    _enable(world)
    _spend_elsewhere(world, victim)
    shown = _shown_acknowledgement(first)
    assert shown == [semi.id]
    semi_sides = set(_scores(semi))
    assert winner in semi_sides
    assert loser not in semi_sides
    assert _free(world, victim) == FREE_BEFORE

    def unchanged():
        assert _scores(first) == {winner: 2, loser: 1}
        assert _confirmed(semi)
        assert set(_scores(semi)) == semi_sides
        assert str(loser) in _out(tournament)
        assert _entries(tournament, 'match-result-corrected') == []
        assert _entries(tournament, 'match-result-retracted') == []
        assert _free(world, victim) == FREE_BEFORE

    def correct(**kwargs):
        return tournament_match_service.correct_match_result(
            first.id,
            admin.id,
            reason='Sides swapped.',
            corrected_scores={winner: 1, loser: 2},
            **kwargs,
        )

    # The acknowledgement of the downstream matches is not the coins'.
    bracket_only = correct(ack_critical=True, acknowledged_match_ids=shown)
    assert bracket_only.unwrap_err() == REFUSED
    unchanged()

    # And the coins' is not the bracket's: the correction asks for both.
    coins_only = correct(
        ack_coin_overbook=True, coin_overbook_reason='Fixed at the table.'
    )
    assert coins_only.is_err()
    assert 'explicit acknowledgement' in coins_only.unwrap_err()
    unchanged()
    assert _marked(tournament) == set()
    assert _overbook_entries(tournament) == []

    # The refusal comes after the retraction, the re-entry and the cascade
    # of the confirmed semifinal: all of it is rolled back.
    done = _check_gate(
        world,
        tournament,
        [victim],
        lambda **kw: correct(
            ack_critical=True, acknowledged_match_ids=shown, **kw
        ),
        trigger='correct_match_result',
        unchanged=unchanged,
        changed=lambda: None,
    )

    case, applied = done.unwrap()
    assert (case, applied) == (CorrectionCase.CONFIRMED_DOWNSTREAM, True)
    assert _scores(first) == {winner: 1, loser: 2}
    assert not _confirmed(semi)
    assert set(_scores(semi)) == {loser, *(semi_sides - {winner})}
    assert _out(tournament)[str(winner)] is OutReason.BRACKET_LOSS
    assert str(loser) not in _out(tournament)
    (log,) = _entries(tournament, 'match-result-corrected')
    assert log.data['case'] == CorrectionCase.CONFIRMED_DOWNSTREAM.value
    # The player the correction puts out frees their coins; nobody else
    # is marked.
    assert _free(world, owners[str(winner)]) == TOTAL


# -------------------------------------------------------------------- #
# reopening a completed tournament


def _play_all(world, tournament):
    """Play a bracket of eight to its end.

    Return the winner and the runner-up, and the winner and the loser of
    the match for third place.
    """
    matches = _matches(tournament)
    p3 = next(m for m in matches if m.bracket is Bracket.THIRD_PLACE)
    final = next(
        m
        for m in matches
        if m.round == p3.round and m.bracket is not Bracket.THIRD_PLACE
    )
    for match in matches:
        if match.round < p3.round:
            _play_1v1(match, world.admin)
    third = _play_1v1(p3, world.admin)
    winner = _play_1v1(final, world.admin)
    return final, winner, third


def _status(tournament):
    return tournament_repository.get_tournament(
        tournament.id, fresh=True
    ).tournament_status


@pytest.mark.parametrize('how', ['unconfirm_match', 'reopen'])
def test_unconfirm_reopen_completed_rebinds(world, how):
    admin = world.admin
    tournament = _se_started(world)
    owners = _owners(world, tournament)
    _enable(world)
    final, (winner, runner_up), (third, fourth) = _play_all(world, tournament)
    assert _status(tournament) is COMPLETED
    # A completed tournament holds nothing.
    assert {_free(world, u) for u in world.users[:8]} == {TOTAL}
    victim = owners[str(winner)]
    _spend_elsewhere(world, victim)
    free = {u.id: TOTAL for u in world.users[:8]}
    free[victim.id] = FREE_BEFORE

    def winner_of(tournament):
        return tournament_repository.get_tournament(
            tournament.id, fresh=True
        ).winner_participant_id

    assert str(winner_of(tournament)) == str(winner)

    def unchanged():
        assert _status(tournament) is COMPLETED
        assert str(winner_of(tournament)) == str(winner)
        assert _confirmed(final)
        assert {u.id: _free(world, u) for u in world.users[:8]} == free

    def changed():
        assert _status(tournament) is ONGOING
        assert winner_of(tournament) is None
        # The winner and the third place hold their coins again.
        assert _free(world, owners[str(third)]) == TOTAL - COST

    if how == 'unconfirm_match':

        def act(**kwargs):
            return tournament_match_service.unconfirm_match(
                final.id, admin.id, reason='Wrong result.', **kwargs
            )
    else:

        def act(**kwargs):
            return tournament_service.change_status(
                tournament.id,
                ONGOING,
                admin.id,
                allow_completed_reopen=True,
                **kwargs,
            )

    _check_gate(
        world,
        tournament,
        [victim],
        act,
        trigger=how,
        unchanged=unchanged,
        changed=changed,
    )

    # The final stays confirmed on a plain reopen, so the runner-up is
    # out; unconfirmed, both finalists are back in and bind again.
    runner_up_free = TOTAL if how == 'reopen' else TOTAL - COST
    assert _free(world, owners[str(runner_up)]) == runner_up_free
    assert _free(world, owners[str(fourth)]) == TOTAL
    assert _confirmed(final) == (how == 'reopen')


# -------------------------------------------------------------------- #
# un-releasing the playoffs


def _play_groups(tournament, admin):
    """Play every group match; the lower ID always wins."""
    matches = tournament_repository.get_matches_for_tournament(tournament.id)
    sides = tournament_repository.get_contestants_for_tournament(tournament.id)
    members: dict[int, list] = {}
    for match in matches:
        members.setdefault(match.group_order, []).extend(
            c.participant_id for c in sides[match.id]
        )
    for match in matches:
        group_top = min(members[match.group_order], key=str)
        ids = [c.participant_id for c in sides[match.id]]
        low, high = sorted(ids, key=str)
        margin = 10 if match.group_order == 0 and low == group_top else 1
        confirmed = tournament_match_service.admin_set_and_confirm_match(
            match.id, admin.id, {low: margin, high: 0}
        )
        assert confirmed.is_ok(), confirmed.unwrap_err()


def _released_playoffs(world):
    """Release the playoffs of two groups; four contestants are left out."""
    admin = world.admin
    tournament = _tournament(
        world,
        'Playoffs',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    for user in world.users[:8]:
        _join(tournament, user)
    generated = tournament_match_service.generate_round_robin_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(world, tournament)
    _play_groups(tournament, admin)
    board = tournament_seeding_service.ensure_playoff_draft(
        tournament.id
    ).unwrap()
    released = tournament_qualification_service.release_playoffs(
        tournament.id, expected_version=board.version, initiator_id=admin.id
    )
    assert released.is_ok(), released.unwrap_err()
    return tournament


def _phase_two(tournament):
    return [
        m
        for m in tournament_repository.get_matches_for_tournament(tournament.id)
        if m.phase == 2
    ]


def test_unrelease_playoffs_rebinds_non_qualifiers(world):
    admin = world.admin
    tournament = _released_playoffs(world)
    left_out = _out(tournament)
    assert len(left_out) == 4
    assert set(left_out.values()) == {OutReason.NOT_QUALIFIED}
    owners = _owners(world, tournament)
    out_users = [owners[cid] for cid in sorted(left_out)]
    qualifiers = [u for u in world.users[:8] if u not in out_users]
    _enable(world)
    # Two of the four spend the freed coins elsewhere, two do not.
    victims, bystanders = out_users[:2], out_users[2:]
    for user in victims:
        _spend_elsewhere(world, user)

    def balances():
        return {u.id: _free(world, u) for u in world.users[:8]}

    before = balances()
    assert {before[u.id] for u in qualifiers} == {TOTAL - COST}
    assert {before[u.id] for u in bystanders} == {TOTAL}
    assert {before[u.id] for u in victims} == {FREE_BEFORE}

    def unchanged():
        released = tournament_repository.get_tournament(
            tournament.id, fresh=True
        )
        assert released.playoff_released_at is not None
        assert _phase_two(tournament)
        assert _out(tournament) == left_out
        assert balances() == before

    def changed():
        unreleased = tournament_repository.get_tournament(
            tournament.id, fresh=True
        )
        assert unreleased.playoff_released_at is None
        assert not _phase_two(tournament)
        assert _out(tournament) == {}

    _check_gate(
        world,
        tournament,
        victims,
        lambda **kw: tournament_qualification_service.unrelease_playoffs(
            tournament.id,
            reason='The seeding was wrong.',
            initiator_id=admin.id,
            **kw,
        ),
        trigger='unrelease_playoffs',
        unchanged=unchanged,
        changed=changed,
    )

    # Everybody who was out is back and binds the cost; only the users
    # who cannot pay for it are marked.
    after = balances()
    assert {after[u.id] for u in bystanders} == {TOTAL - COST}
    assert {after[u.id] for u in qualifiers} == {TOTAL - COST}
    assert {after[u.id] for u in victims} == {FREE_AFTER}
    assert _marked(tournament) == {u.id for u in victims}


# -------------------------------------------------------------------- #
# the start with a coin conflict


def _closed_bracket(world, label, users):
    """Generate a bracket for the users; nothing is bound before coins."""
    tournament = _tournament(
        world,
        label,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    for user in users:
        _join(tournament, user)
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    return tournament


def test_start_requires_ack_with_conflicts(world):
    admin = world.admin
    tournament = _closed_bracket(world, 'Start', world.users[:4])
    calm = _closed_bracket(world, 'Calm', world.users[4:8])
    _enable(world)
    # Taking coins away from a user who holds them puts the user in
    # conflict: 3 owned, 5 bound.
    conflicted = world.users[0]
    _adjust(world, conflicted, -7)
    assert _free(world, conflicted) == -2
    assert [b.user_id for b in coins.get_conflicts(world.party.id)] == [
        conflicted.id
    ]

    gate = view_helpers.start_gate(tournament)
    assert (gate.state, gate.coin_conflicts) == (
        'confirm',
        (conflicted.screen_name,),
    )
    calm_gate = view_helpers.start_gate(calm)
    assert (calm_gate.state, calm_gate.coin_conflicts) == ('open', ())

    before = _committed(tournament)
    assert before[0] == 'REGISTRATION_CLOSED'
    for kwargs in (
        {},
        # The acknowledgement of an overbooking is another one.
        {'ack_coin_overbook': True, 'coin_overbook_reason': 'Fixed.'},
    ):
        refused = tournament_service.change_status(
            tournament.id, ONGOING, admin.id, **kwargs
        )
        assert refused.is_err()
        assert (
            refused.unwrap_err() == coins.COIN_CONFLICT_START_ACK_REQUIRED_ERROR
        )
        assert _committed(tournament) == before
        assert _tournament_unlocked(tournament)

    # A conflict in another tournament does not hold this one back.
    assert tournament_service.change_status(calm.id, ONGOING, admin.id).is_ok()

    started = tournament_service.change_status(
        tournament.id, ONGOING, admin.id, ack_coin_conflicts=True
    )
    assert started.is_ok(), started.unwrap_err()
    assert _status(tournament) is ONGOING
    # A start marks nobody: the conflict stays on the books.
    assert _marked(tournament) == set()
    assert _overbook_entries(tournament) == []
    assert _free(world, conflicted) == -2
    assert (
        view_helpers.start_gate(
            tournament_repository.get_tournament(tournament.id, fresh=True)
        ).coin_conflicts
        == ()
    )


# -------------------------------------------------------------------- #
# the settings: late enabling and lowering


def test_enable_late_rebinds_and_flags(world):
    a, b, c, removed = world.users[:4]
    closed = _tournament(world, 'Closed', cost=5)
    running = _tournament(world, 'Running', cost=3)
    _set_status(running, ONGOING)
    done = _tournament(world, 'Done', cost=5)
    _set_status(done, COMPLETED)
    # Everybody joined while coins were off: the snapshots are 0.
    _join(closed, a)
    _join(closed, b)
    _join(running, b)
    _join(done, c)
    gone = _join(closed, removed)
    tournament_repository.soft_delete_participants_by_ids(
        {gone.id}, datetime.now(UTC)
    )
    db.session.commit()

    def snapshots():
        return {
            'closed a': _snapshot(closed, a),
            'closed b': _snapshot(closed, b),
            'running b': _snapshot(running, b),
            'done c': _snapshot(done, c),
            'closed removed': _snapshot(closed, removed),
        }

    assert set(snapshots().values()) == {0}

    # Seven coins each: B would hold 5 + 3 = 8 of them.
    assert (
        coins.preview_overbooked_count(
            world.party.id, enabled=True, default_coins=7
        )
        == 1
    )
    refused = _settings(world, default=7)
    assert refused.unwrap_err() == coins.COIN_ENABLE_CONFIRM_REQUIRED_ERROR
    assert not coins.is_enabled(world.party.id)
    assert tournament_coin_repository.find_settings(world.party.id) is None
    assert set(snapshots().values()) == {0}
    assert _tournament_unlocked(closed)
    assert _tournament_unlocked(running)

    enabled = _settings(world, default=7, confirm=True)
    assert enabled.is_ok(), enabled.unwrap_err()
    assert enabled.unwrap().revision == 1
    # Every live participation binds the cost of its tournament now; a
    # finished tournament and a removed row are left alone.
    assert snapshots() == {
        'closed a': 5,
        'closed b': 5,
        'running b': 3,
        'done c': 0,
        'closed removed': 0,
    }
    assert [_free(world, u) for u in (a, b, c, removed)] == [2, -1, 7, 7]

    # The users who hold more than they own are flagged, not marked.
    assert [x.user_id for x in coins.get_conflicts(world.party.id)] == [b.id]
    fresh = {
        t: tournament_repository.get_tournament(t.id, fresh=True)
        for t in (closed, running, done)
    }
    assert coins.has_conflicts(fresh[closed]) == (b.id,)
    assert coins.has_conflicts(fresh[running]) == (b.id,)
    assert coins.has_conflicts(fresh[done]) == ()
    gate = view_helpers.start_gate(fresh[closed])
    assert (gate.state, gate.coin_conflicts) == ('confirm', (b.screen_name,))
    assert _marked(closed) == _marked(running) == set()
    assert _overbook_entries(closed) == _overbook_entries(running) == []


def test_lower_default_requires_confirm(world):
    a, b, c = world.users[:3]
    first = _tournament(world, 'First', cost=6)
    second = _tournament(world, 'Second', cost=8)
    assert _settings(world, default=10).is_ok()
    _join(first, a, 6)
    _join(second, b, 8)
    # The prices are edited later: the snapshots are what counts.
    _set_cost(first, 1)
    _set_cost(second, 1)
    tournament_coin_repository.lock_accounts_flush(
        world.party.id, [a.id, b.id, c.id]
    )
    db.session.commit()
    # C spent every coin on the bar tab but holds none in a tournament:
    # a lowering overbooks nobody who holds nothing.
    free_cup = _tournament(world, 'Free', cost=0)
    _join(free_cup, c, 0)
    _adjust(world, c, -TOTAL)
    assert _free(world, c) == 0

    def settings():
        stored = tournament_coin_repository.find_settings(world.party.id)
        return stored.revision, stored.default_coins

    def snapshots():
        return _snapshot(first, a), _snapshot(second, b)

    def count(default):
        return coins.preview_overbooked_count(
            world.party.id, enabled=True, default_coins=default
        )

    # Nobody drops below zero with 9: the lowering asks for nothing.
    assert count(9) == 0
    assert _settings(world, default=9, revision=1).is_ok()
    assert settings() == (2, 9)

    # With 7 B holds 8.
    assert count(7) == 1
    refused = _settings(world, default=7, revision=2)
    assert refused.unwrap_err() == coins.COIN_ENABLE_CONFIRM_REQUIRED_ERROR
    assert settings() == (2, 9)
    assert _tournament_unlocked(first)
    assert _tournament_unlocked(second)
    # A form that is stale is refused as such, before it can ask to confirm.
    for confirm in (True, False):
        stale = _settings(world, default=7, revision=1, confirm=confirm)
        assert stale.unwrap_err() == coins.COIN_SETTINGS_STALE_ERROR
        assert settings() == (2, 9)

    lowered = _settings(world, default=7, revision=2, confirm=True)
    assert lowered.is_ok(), lowered.unwrap_err()
    assert settings() == (3, 7)
    assert snapshots() == (6, 8)
    assert [x.user_id for x in coins.get_conflicts(world.party.id)] == [b.id]

    # B is below zero already, and the next lowering drops them further.
    assert count(6) == 1
    again = _settings(world, default=6, revision=3)
    assert again.unwrap_err() == coins.COIN_ENABLE_CONFIRM_REQUIRED_ERROR
    assert settings() == (3, 7)

    # Raising it asks for nothing, and puts B back in budget.
    assert count(12) == 0
    assert _settings(world, default=12, revision=3).is_ok()
    assert settings() == (4, 12)
    assert snapshots() == (6, 8)
    assert coins.get_conflicts(world.party.id) == []
    assert _marked(first) == _marked(second) == set()
    assert _overbook_entries(first) == _overbook_entries(second) == []


# -------------------------------------------------------------------- #
# the cost of a tournament is a snapshot


def test_cost_edit_does_not_reprice_existing(world, account_locks):
    a, b, c, d, e, f = world.users[:6]
    tournament = _tournament(world, 'Priced', cost=4, status=OPEN)
    assert _settings(world).is_ok()
    _spend_elsewhere_for(world, c, 6)
    _spend_elsewhere_for(world, e, 6)
    for user in (a, b, c):
        joined = tournament_participant_service.join_tournament(
            tournament.id, user.id
        )
        assert joined.is_ok(), joined.unwrap_err()
    assert [_snapshot(tournament, u) for u in (a, b, c)] == [4, 4, 4]
    # C owns 10, holds 6 elsewhere and 4 here: nothing is left.
    assert [_free(world, u) for u in (a, c)] == [TOTAL - 4, 0]

    def edit(cost):
        updated = tournament_service.update_tournament(
            tournament.id,
            name=tournament.name,
            contestant_type=ContestantType.SOLO,
            coin_cost=cost,
        )
        assert updated.is_ok(), updated.unwrap_err()
        assert updated.unwrap().coin_cost == cost

    edit(9)
    # The sign-ups keep what they were asked for, and the dearer price
    # puts nobody over budget.
    assert [_snapshot(tournament, u) for u in (a, b, c)] == [4, 4, 4]
    assert [_free(world, u) for u in (a, c)] == [TOTAL - 4, 0]
    assert coins.get_conflicts(world.party.id) == []
    assert (
        coins.has_conflicts(
            tournament_repository.get_tournament(tournament.id, fresh=True)
        )
        == ()
    )
    assert _overbook_entries(tournament) == []

    # The new price is for the next sign-ups.
    joined = tournament_participant_service.join_tournament(tournament.id, d.id)
    assert joined.is_ok(), joined.unwrap_err()
    assert _snapshot(tournament, d) == 9
    assert _free(world, d) == TOTAL - 9
    refused = tournament_participant_service.join_tournament(
        tournament.id, e.id
    )
    assert refused.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
    assert _find_participant(tournament, e) is None

    # A free price binds nothing and takes no lock.
    edit(0)
    account_locks.clear()
    free = tournament_participant_service.join_tournament(tournament.id, f.id)
    assert free.is_ok(), free.unwrap_err()
    assert _snapshot(tournament, f) == 0
    assert account_locks == []
    assert [_snapshot(tournament, u) for u in (a, b, c, d)] == [4, 4, 4, 9]
    assert [_free(world, u) for u in (a, c, d, f)] == [TOTAL - 4, 0, 1, TOTAL]


def _spend_elsewhere_for(world, user, cost):
    elsewhere = _tournament(world, 'Elsewhere', cost=cost)
    _join(elsewhere, user, cost)


# -------------------------------------------------------------------- #
# the restart of a running team tournament


def _team_bracket(world, *, teams, size, teamless=()):
    """Make teams of `size` users and generate their bracket.

    The `teamless` users are registered without a team.
    """
    tournament = _tournament(
        world,
        'Teams',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    rows = [_join(tournament, user) for user in world.users[: teams * size]]
    made = []
    for i in range(teams):
        team, _ = tournament_team_service.create_team(
            tournament.id,
            f'ReinstateTeam{uuid4().hex[:8]}',
            world.users[i * size].id,
        ).unwrap()
        for member in rows[i * size + 1 : (i + 1) * size]:
            tournament_repository.update_participant(
                replace(member, team_id=team.id)
            )
        made.append(team)
    for user in teamless:
        _join(tournament, user)
    db.session.commit()
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    return tournament, made


def _restart(world, tournament, captain, **kwargs):
    return tournament_restart_service.create_team_with_restart(
        tournament.id,
        f'Late team {uuid4().hex[:8]}',
        captain.id,
        reason='A late team',
        confirm_restart=True,
        initiator_id=world.admin.id,
        **kwargs,
    )


def _check_restart_gate(world, tournament, victim, newcomer, teams):
    """Run the restart refused, refused for a reason and done.

    The victim is a registered user the restart binds again, so it needs
    the acknowledgement: no team, no captain and no match is changed
    until then.
    """
    before = _committed(tournament)
    assert before == ('ONGOING', before[1], teams)
    assert before[1] > 0
    free_before = {u.id: _free(world, u) for u in world.users}
    assert free_before[victim.id] == FREE_BEFORE

    def unchanged():
        assert _committed(tournament) == before
        assert _find_participant(tournament, newcomer) is None
        assert {u.id: _free(world, u) for u in world.users} == free_before
        assert _tournament_unlocked(tournament)

    def changed():
        # The team is made, the bracket is gone, the captain registered.
        assert _committed(tournament) == ('REGISTRATION_CLOSED', 0, teams + 1)
        assert _snapshot(tournament, newcomer) == COST
        assert _free(world, newcomer) == TOTAL - COST
        assert not _out(tournament)

    _check_gate(
        world,
        tournament,
        [victim],
        lambda **kw: _restart(world, tournament, newcomer, **kw),
        trigger='create_team_with_restart',
        unchanged=unchanged,
        changed=changed,
    )


def test_restart_rebinds_eliminated_players_requires_ack(world):
    tournament, teams = _team_bracket(world, teams=8, size=1)
    _start(world, tournament)
    winner, loser = _play_1v1(_round_zero(tournament)[0], world.admin)
    by_team = {t.id: u for t, u in zip(teams, world.users[:8], strict=True)}
    victim = by_team[loser]
    _enable(world)
    # The eliminated team's player spends the coins the loss freed.
    assert _free(world, victim) == TOTAL
    _spend_elsewhere(world, victim)
    assert _free(world, by_team[winner]) == TOTAL - COST

    _check_restart_gate(world, tournament, victim, world.users[8], 8)
    assert _find_participant(tournament, victim).coin_overbooked_at is not None


def test_teamless_released_at_start_rebound_on_restart(world):
    teamless = world.users[8]
    tournament, _ = _team_bracket(world, teams=4, size=2, teamless=[teamless])
    _enable(world)
    # Before the start the participant holds the cost like everybody;
    # the start puts the roster together and they are not on it.
    assert _free(world, teamless) == TOTAL - COST
    _start(world, tournament)
    assert _free(world, teamless) == TOTAL
    assert _free(world, world.users[0]) == TOTAL - COST
    _spend_elsewhere(world, teamless)

    # The restart puts the tournament back to the registration, where
    # the participant holds the cost again.
    _check_restart_gate(world, tournament, teamless, world.users[9], 4)
    assert _participant(tournament, teamless).team_id is None


# -------------------------------------------------------------------- #
# substitutes


def _roster(world, *, cost=COST, rosters=((0, 1, 2), (3, 4))):
    """Register teams by their user indexes; the first is the captain."""
    tournament = _tournament(
        world,
        'Substitutes',
        cost=cost,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players_in_team=3,
    )
    teams = []
    for group in rosters:
        captain, *members = (world.users[i] for i in group)
        added = tournament_participant_service.admin_add_participant(
            tournament.id, captain.id
        )
        assert added.is_ok(), added.unwrap_err()
        created = tournament_team_service.create_team(
            tournament.id, f'ReinstateTeam{uuid4().hex[:8]}', captain.id
        )
        assert created.is_ok(), created.unwrap_err()
        team, _ = created.unwrap()
        for member in members:
            added = tournament_participant_service.admin_add_participant(
                tournament.id, member.id, team_id=team.id
            )
            assert added.is_ok(), added.unwrap_err()
        teams.append(team)
    return SimpleNamespace(
        tournament=tournament, teams=teams, captain=world.users[rosters[0][0]]
    )


def _launch(world, w, **kwargs):
    """Generate the bracket and start the tournament."""
    generated = tournament_match_service.generate_single_elimination_bracket(
        w.tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(world, w.tournament, **kwargs)


def _members(team):
    return {
        m.user_id for m in tournament_team_service.get_team_members(team.id)
    }


def _request(w, outgoing, candidate):
    row = tournament_repository.find_participant_by_user(
        w.tournament.id, outgoing.id
    )
    result = tournament_substitute_service.request_substitute(
        w.tournament.id,
        outgoing_participant_id=row.id,
        candidate_user_id=candidate.id,
        note=None,
        requester=w.captain,
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _offer(world, w, outgoing, candidate):
    row = tournament_repository.find_participant_by_user(
        w.tournament.id, outgoing.id
    )
    result = tournament_substitute_service.admin_insert_substitute(
        w.tournament.id,
        outgoing_participant_id=row.id,
        candidate_user_id=candidate.id,
        initiator=world.admin,
        reason='By decree.',
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _accept(w, substitution, candidate):
    return tournament_substitute_service.accept_substitution(
        w.tournament.id, substitution.id, candidate=candidate
    )


def _approve(world, w, substitution):
    return tournament_substitute_service.approve_substitution(
        w.tournament.id, substitution.id, reviewer=world.admin, reason=None
    )


def _return(world, w, substitution):
    return tournament_substitute_service.return_original(
        w.tournament.id, substitution.id, initiator=world.admin, reason='Back.'
    )


def _substitution_status(w, substitution):
    return tournament_substitute_repository.find_substitution(
        w.tournament.id, substitution.id
    ).status


def test_substitute_activation_with_too_few_coins_refused(world):
    _enable(world)
    w = _roster(world)
    _launch(world, w)
    team = w.teams[0]
    original, other, poor, offered = (world.users[i] for i in (1, 2, 5, 6))
    for user in (poor, offered):
        _spend_elsewhere(world, user)
    members = _members(team)

    def assert_refused(substitution, status, event, outgoing, candidate):
        assert _substitution_status(w, substitution) is status
        assert _members(team) == members
        assert _find_participant(w.tournament, candidate) is None
        assert _participant(w.tournament, outgoing).removed_at is None
        assert _account_unlocked(world, candidate)
        assert _entries(w.tournament, event) == []

    # A request: the candidate's acceptance only sends it to the review,
    # the approval needs the candidate's own free coins.
    requested = _request(w, original, poor)
    accepted = _accept(w, requested, poor)
    assert accepted.is_ok(), accepted.unwrap_err()
    refused = _approve(world, w, requested)
    assert refused.is_err()
    assert refused.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
    assert_refused(
        requested,
        SubstitutionStatus.ACCEPTED,
        'participant-substitute-approved',
        original,
        poor,
    )

    # An offer of the admin takes effect at the candidate's acceptance.
    offer = _offer(world, w, other, offered)
    refused = _accept(w, offer, offered)
    assert refused.is_err()
    assert refused.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
    assert_refused(
        offer,
        SubstitutionStatus.REQUESTED,
        'participant-substitute-inserted',
        other,
        offered,
    )

    # There is no way to override it: neither step takes a coin flag.
    for step in (
        tournament_substitute_service.accept_substitution,
        tournament_substitute_service.approve_substitution,
    ):
        parameters = inspect.signature(step).parameters
        assert not [
            name
            for name in parameters
            if any(part in name for part in ('ack', 'coin', 'overbook'))
        ], step.__name__
    assert _marked(w.tournament) == set()

    # An admin who wants it grants the coins, and the grant is audited.
    # One coin short is still short; exactly enough goes through.
    _adjust(world, poor, 2)
    assert _free(world, poor) == COST - 1
    short = _approve(world, w, requested)
    assert short.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
    _adjust(world, poor, 1, expected=2)
    approved = _approve(world, w, requested)
    assert approved.is_ok(), approved.unwrap_err()
    assert _substitution_status(w, requested) is SubstitutionStatus.ACTIVE
    assert _snapshot(w.tournament, poor) == COST
    assert _free(world, poor) == 0
    # The original has their coins back while the substitute plays.
    assert coins.get_balance(world.party.id, original.id).bound == 0
    assert _marked(w.tournament) == set()


def _substituted_world(world):
    """Swap the second member of the first team for a free user.

    Coins are off, so is the price: nobody has bound anything yet.
    """
    w = _roster(world, cost=0)
    _launch(world, w)
    original, spare, candidate = world.users[1], world.users[2], world.users[5]
    removed = tournament_participant_service.admin_remove_participant(
        w.tournament.id,
        _participant(w.tournament, spare).id,
        initiator=world.admin,
    )
    assert removed.is_ok(), removed.unwrap_err()
    substitution = _request(w, original, candidate)
    assert _accept(w, substitution, candidate).is_ok()
    approved = _approve(world, w, substitution)
    assert approved.is_ok(), approved.unwrap_err()
    return (
        w,
        substitution,
        SimpleNamespace(original=original, spare=spare, candidate=candidate),
    )


def test_enable_during_substitution_leaves_the_original_out(world):
    w, substitution, who = _substituted_world(world)
    tournament = w.tournament
    # The price is set when the coins start, and the original spent
    # coins elsewhere before.
    _set_cost(tournament, COST)
    elsewhere = _tournament(world, 'Elsewhere', cost=ELSEWHERE_COST)
    _join(elsewhere, who.original, ELSEWHERE_COST)
    original_row = _participant(tournament, who.original)
    assert original_row.removed_at is not None
    assert _substitution_status(w, substitution) is SubstitutionStatus.ACTIVE

    def snapshots():
        return [
            _snapshot(tournament, u)
            for u in (w.captain, who.original, who.spare, who.candidate)
        ]

    assert snapshots() == [0, 0, 0, 0]

    # The substituted original counts with the coins spent elsewhere only.
    enabled = _settings(world)
    assert enabled.is_ok(), enabled.unwrap_err()
    assert snapshots() == [COST, 0, 0, COST]
    balance = coins.get_balance(world.party.id, who.original.id)
    assert balance.bound == ELSEWHERE_COST
    assert coins.get_balance(world.party.id, who.candidate.id).bound == COST
    assert coins.get_balance(world.party.id, who.spare.id).bound == 0
    assert coins.get_conflicts(world.party.id) == []

    # The return needs the coins, at the cost of today.
    refused = _return(world, w, substitution)
    assert refused.unwrap_err() == (
        tournament_substitute_service.SUBSTITUTE_ORIGINAL_COINS_ERROR
    )
    assert _substitution_status(w, substitution) is SubstitutionStatus.ACTIVE
    _adjust(world, who.original, COST + ELSEWHERE_COST - TOTAL)
    returned = _return(world, w, substitution)
    assert returned.is_ok(), returned.unwrap_err()
    assert _participant(tournament, who.original).removed_at is None
    assert snapshots() == [COST, COST, 0, COST]
    assert coins.get_balance(world.party.id, who.original.id).bound == (
        COST + ELSEWHERE_COST
    )
    assert coins.get_balance(world.party.id, who.candidate.id).bound == 0
    assert _marked(tournament) == set()


@pytest.mark.parametrize('how', ['readd', 'return_original'])
def test_reactivation_clears_stale_overbook_marker(world, how):
    admin = world.admin
    _enable(world)
    w = _roster(world, rosters=((0, 1), (3, 4)))
    tournament, team = w.tournament, w.teams[0]
    victim = world.users[5]
    _spend_elsewhere(world, victim)

    def add(**kwargs):
        return tournament_participant_service.admin_add_participant(
            tournament.id,
            victim.id,
            team_id=team.id,
            initiator=admin,
            **kwargs,
        )

    def remove():
        removed = tournament_participant_service.admin_remove_participant(
            tournament.id, _participant(tournament, victim).id, initiator=admin
        )
        assert removed.is_ok(), removed.unwrap_err()

    def marker():
        row = _participant(tournament, victim)
        return (
            row.coin_overbooked_at,
            row.coin_overbooked_by,
            row.coin_overbook_reason,
        )

    # The team takes the user in over their budget, with a reason.
    assert add().unwrap_err() == REFUSED
    added = add(ack_coin_overbook=True, coin_overbook_reason='  First  ')
    assert added.is_ok(), added.unwrap_err()
    first_at, by, reason = marker()
    assert first_at is not None
    assert (by, reason) == (admin.id, 'First')
    assert len(_overbook_entries(tournament)) == 1
    # The overbooked user is in conflict, which the start has to confirm.
    _launch(world, w, ack_coin_conflicts=True)

    if how == 'return_original':
        candidate = world.users[6]
        substitution = _request(w, victim, candidate)
        assert _accept(w, substitution, candidate).is_ok()
        approved = _approve(world, w, substitution)
        assert approved.is_ok(), approved.unwrap_err()
        assert _participant(tournament, victim).removed_at is not None
        assert _free(world, victim) == FREE_BEFORE

        # The old overbooking does not cover the return.
        refused = _return(world, w, substitution)
        assert refused.unwrap_err() == (
            tournament_substitute_service.SUBSTITUTE_ORIGINAL_COINS_ERROR
        )
        _adjust(world, victim, COST - FREE_BEFORE)
        returned = _return(world, w, substitution)
        assert returned.is_ok(), returned.unwrap_err()
        assert _participant(tournament, victim).removed_at is None
        assert marker() == (None, None, None)
        assert _snapshot(tournament, victim) == COST
        assert _marked(tournament) == set()
        assert len(_overbook_entries(tournament)) == 1
        return

    remove()
    removed_row = _participant(tournament, victim)
    # Removed, the user holds nothing, but the old marker is still there.
    assert removed_row.removed_at is not None
    assert marker() == (first_at, admin.id, 'First')
    assert _free(world, victim) == FREE_BEFORE

    # They get the coins and come back: no overbooking, no stale marker.
    _adjust(world, victim, COST - FREE_BEFORE)
    again = add()
    assert again.is_ok(), again.unwrap_err()
    assert _participant(tournament, victim).removed_at is None
    assert marker() == (None, None, None)
    assert _snapshot(tournament, victim) == COST
    assert _marked(tournament) == set()
    assert len(_overbook_entries(tournament)) == 1

    # The next overbooking is marked afresh.
    remove()
    _adjust(world, victim, FREE_BEFORE - COST, expected=COST - FREE_BEFORE)
    assert add().unwrap_err() == REFUSED
    assert marker() == (None, None, None)
    second = add(ack_coin_overbook=True, coin_overbook_reason='Second')
    assert second.is_ok(), second.unwrap_err()
    second_at, by, reason = marker()
    assert (by, reason) == (admin.id, 'Second')
    assert second_at > first_at
    assert sorted(e.data['reason'] for e in _overbook_entries(tournament)) == [
        'First',
        'Second',
    ]


# -------------------------------------------------------------------- #
# the acknowledgement


def _check_admin_add(world):
    admin = world.admin
    tournament = _tournament(world, 'Add', status=OPEN)
    _enable(world)
    victim, fine = world.users[:2]
    _spend_elsewhere(world, victim)

    def add(user, **kwargs):
        return tournament_participant_service.admin_add_participant(
            tournament.id, user.id, **kwargs
        )

    # Without a person there is nobody to acknowledge.
    anonymous = add(
        victim,
        ack_coin_overbook=True,
        coin_overbook_reason='Fixed at the table.',
    )
    assert anonymous.unwrap_err() == REFUSED
    assert _find_participant(tournament, victim) is None

    def unchanged():
        assert _find_participant(tournament, victim) is None
        assert _free(world, victim) == FREE_BEFORE

    def changed():
        row = _participant(tournament, victim)
        assert row.removed_at is None
        assert row.coin_cost_bound == COST

    _check_gate(
        world,
        tournament,
        [victim],
        lambda **kw: add(victim, initiator=admin, **kw),
        trigger='admin_add_participant',
        unchanged=unchanged,
        changed=changed,
    )

    # Somebody who can pay needs neither the box nor a reason, and
    # nothing is marked or audited, even with the box ticked.
    paid = add(fine, initiator=admin, ack_coin_overbook=True)
    assert paid.is_ok(), paid.unwrap_err()
    assert _snapshot(tournament, fine) == COST
    assert _marked(tournament) == {victim.id}
    assert len(_overbook_entries(tournament)) == 1


def _check_two_victims(world):
    tournament = _se_started(world)
    owners = _owners(world, tournament)
    _enable(world)
    final, (winner, runner_up), (third, _) = _play_all(world, tournament)
    victims = [owners[str(winner)], owners[str(runner_up)]]
    for victim in victims:
        _spend_elsewhere(world, victim)

    def unchanged():
        assert _status(tournament) is COMPLETED
        assert _confirmed(final)

    def changed():
        assert _status(tournament) is ONGOING
        assert not _confirmed(final)

    # The third place binds the cost again too, but can pay it.
    _check_gate(
        world,
        tournament,
        victims,
        lambda **kw: tournament_match_service.unconfirm_match(
            final.id, world.admin.id, reason='Wrong result.', **kw
        ),
        trigger='unconfirm_match',
        unchanged=unchanged,
        changed=changed,
    )
    assert _free(world, owners[str(third)]) == TOTAL - COST
    assert owners[str(third)].id not in _marked(tournament)


@pytest.mark.parametrize('how', ['admin_add', 'two_victims'])
def test_overbook_ack_requires_reason_and_logs_payload(world, how):
    {'admin_add': _check_admin_add, 'two_victims': _check_two_victims}[how](
        world
    )


# -------------------------------------------------------------------- #
# a party without coins


def _all_overbook_entries(world):
    return [
        entry
        for tournament_id in world.created
        for entry in tournament_log_service.get_entries_for_tournament(
            tournament_id
        )
        if entry.event_type == OVERBOOKED
    ]


@pytest.mark.parametrize('mode', ['no_settings', 'switched_off'])
def test_disabled_system_no_coin_err_and_no_ui(world, account_locks, mode):
    admin = world.admin
    users = world.users
    if mode == 'switched_off':
        # Nobody owns a coin: were the coins on, every priced step of
        # this test would be refused.
        assert _settings(world, enabled=False, default=0).is_ok()
    assert not coins.is_enabled(world.party.id)

    # Join and admin add bind the cost and ask for nothing.
    priced = _tournament(world, 'Priced', status=OPEN)
    joined = tournament_participant_service.join_tournament(
        priced.id, users[0].id
    )
    assert joined.is_ok(), joined.unwrap_err()
    added = tournament_participant_service.admin_add_participant(
        priced.id, users[1].id, initiator=admin, ack_coin_overbook=True
    )
    assert added.is_ok(), added.unwrap_err()
    assert [_snapshot(priced, u) for u in users[:2]] == [COST, COST]

    # The waitlist promotes without a coin check.
    cup = _tournament(world, 'Cup', status=OPEN, max_players=1)
    first, _ = tournament_participant_service.join_tournament(
        cup.id, users[2].id
    ).unwrap()
    waiting = tournament_waitlist_service.join_waitlist(cup.id, users[3].id)
    assert waiting.is_ok(), waiting.unwrap_err()
    left = tournament_participant_service.leave_tournament(cup.id, first.id)
    assert left.is_ok(), left.unwrap_err()
    assert _snapshot(cup, users[3]) == COST
    assert (
        tournament_waitlist_repository.find_open_entry_by_user(
            cup.id, users[3].id
        )
        is None
    )

    # A substitute needs no free coins.
    w = _roster(world, rosters=((4, 5, 6), (7, 8)))
    _launch(world, w)
    substitution = _request(w, users[5], users[9])
    assert _accept(w, substitution, users[9]).is_ok()
    approved = _approve(world, w, substitution)
    assert approved.is_ok(), approved.unwrap_err()
    assert _snapshot(w.tournament, users[9]) == COST

    # Nothing is flagged, so the start and the reopening are plain.
    bracket = _closed_bracket(world, 'Start', users[10:14])
    gate = view_helpers.start_gate(bracket)
    assert (gate.state, gate.coin_conflicts) == ('open', ())
    assert coins.has_conflicts(bracket) == ()
    _start(world, bracket)
    _play_all(world, bracket)
    assert _status(bracket) is COMPLETED
    reopened = tournament_service.change_status(
        bracket.id, ONGOING, admin.id, allow_completed_reopen=True
    )
    assert reopened.is_ok(), reopened.unwrap_err()

    # The restart needs no acknowledgement for a roster that is not bound.
    tournament, _ = _team_bracket(world, teams=4, size=2)
    _start(world, tournament)
    restarted = _restart(world, tournament, users[8])
    assert restarted.is_ok(), restarted.unwrap_err()
    assert _committed(tournament)[0] == 'REGISTRATION_CLOSED'

    # Not one account was locked or made, and nothing is overbooked.
    assert account_locks == []
    with db.engine.connect() as connection:
        accounts = connection.execute(
            text(
                'SELECT count(*) FROM lan_tournament_coin_accounts'
                ' WHERE party_id = :p'
            ),
            {'p': world.party.id},
        ).scalar_one()
    assert accounts == 0
    assert _all_overbook_entries(world) == []
    assert coins.get_conflicts(world.party.id) == []
    assert not coins.is_enabled(world.party.id)
