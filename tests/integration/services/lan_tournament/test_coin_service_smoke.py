"""
tests.integration.services.lan_tournament.test_coin_service_smoke
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Run the coin service against the real database.
"""

from datetime import datetime, UTC
import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_repository,
    tournament_coin_service as coins,
    tournament_log_service,
    tournament_match_service,
    tournament_repository,
    tournament_service,
    tournament_substitute_repository,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionSource,
    SubstitutionStatus,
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
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'CoinSmoke{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'CoinSmokeAdmin{uuid4().hex[:8]}')


@pytest.fixture
def world(make_brand, make_party, users, admin):
    """Make a party of its own: coins are settings and accounts per party."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'coin{suffix}', f'Coin Smoke Brand {suffix}')
    party = make_party(
        brand, PartyID(f'lan-party-coin-{suffix}'), f'LAN Party Coin {suffix}'
    )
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


@pytest.fixture
def promotions(monkeypatch, world):
    """Record the promotion calls and what was committed when they ran."""
    recorded = SimpleNamespace(calls=[], fail_for=set())

    def spy(tournament_id, *, initiator_id):
        recorded.calls.append(
            (tournament_id, initiator_id, _committed(world.party.id))
        )
        if tournament_id in recorded.fail_for:
            raise RuntimeError('promotion failed')

    monkeypatch.setattr(tournament_waitlist_service, 'promote_pending', spy)
    return recorded


@pytest.fixture
def order(monkeypatch):
    """Record the tournament locks, the rebind and the settings write."""
    events = []

    def wrap(module, name, label):
        original = getattr(module, name)

        def spy(*args, **kwargs):
            events.append((label, args[0] if label == 'lock' else None))
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, spy)

    wrap(tournament_repository, 'lock_tournament_for_update', 'lock')
    wrap(tournament_repository, 'rebind_live_participations_flush', 'rebind')
    wrap(tournament_coin_repository, 'set_settings_flush', 'settings')
    return events


def _committed(party_id):
    """Read the settings revision and the history size: committed rows only."""
    with db.engine.connect() as connection:
        revision = connection.execute(
            text(
                'SELECT revision FROM lan_tournament_party_coin_settings'
                ' WHERE party_id = :p'
            ),
            {'p': party_id},
        ).scalar()
        adjustments = connection.execute(
            text(
                'SELECT count(*) FROM lan_tournament_coin_adjustments'
                ' WHERE party_id = :p'
            ),
            {'p': party_id},
        ).scalar_one()
    return revision, adjustments


def _tournament(world, label, *, cost=0, status=None, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    settings.setdefault('game_format', GameFormat.ONE_V_ONE)
    settings.setdefault('elimination_mode', EliminationMode.SINGLE_ELIMINATION)
    result = tournament_service.create_tournament(
        world.party.id,
        f'Coin {label} {uuid4().hex[:8]}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    world.created.append(tournament.id)
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(coin_cost=cost)
    )
    db.session.commit()
    if status is not None:
        _set_status(tournament.id, status)
    return tournament_repository.get_tournament(tournament.id, fresh=True)


def _set_status(tournament_id, status):
    db.session.get(DbTournament, tournament_id).tournament_status = status.name
    db.session.commit()


def _join(tournament, user, snapshot, *, team_id=None):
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


def _snapshot(participant):
    return db.session.scalar(
        select(DbTournamentParticipant.coin_cost_bound).where(
            DbTournamentParticipant.id == participant.id
        )
    )


def _set(world, *, enabled=True, default_coins=10, revision=0, confirm=False):
    return coins.set_party_coin_settings(
        world.party.id,
        enabled=enabled,
        default_coins=default_coins,
        expected_revision=revision,
        confirm_overbook=confirm,
        initiator=world.admin,
    )


def _adjust(world, user, delta, *, expected=0, reason='granted', confirm=False):
    return coins.adjust_user_coins(
        world.party.id,
        user.id,
        delta,
        expected_adjustment=expected,
        reason=reason,
        confirm_overbook=confirm,
        initiator=world.admin,
    )


def _overbook_entries(tournament):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if e.event_type == 'participant-coin-overbooked'
    ]


def _unlocked(sql, **params):
    """Tell if a connection of its own can lock the row right now."""
    with db.engine.connect() as connection:
        try:
            connection.execute(text(f'{sql} FOR UPDATE NOWAIT'), params)
        except DBAPIError:
            return False
    return True


def _free(world, user):
    return coins.get_balance(world.party.id, user.id).free


def test_balances_derive_from_default_adjustment_and_live_holds(world):
    alice, bob, carol, dave = world.users[:4]
    a = _tournament(world, 'A', cost=4)
    b = _tournament(world, 'B', cost=2)
    free_cup = _tournament(world, 'Free')
    paused = _tournament(
        world, 'Paused', cost=1, status=TournamentStatus.PAUSED
    )
    done = _tournament(world, 'Done', cost=5, status=TournamentStatus.COMPLETED)
    called_off = _tournament(
        world, 'Off', cost=5, status=TournamentStatus.CANCELLED
    )
    for tournament, user, snapshot in [
        (a, alice, 4),
        (b, alice, 2),
        (free_cup, alice, 0),
        (paused, alice, 1),
        (done, alice, 5),
        (called_off, alice, 5),
        (a, bob, 4),
    ]:
        _join(tournament, user, snapshot)
    assert _set(world, default_coins=10).is_ok()
    assert _adjust(world, alice, 3).is_ok()
    assert _adjust(world, dave, 1).is_ok()

    balance = coins.get_balance(world.party.id, alice.id)

    # Completed and cancelled tournaments hold nothing; paused ones do.
    assert (balance.user_id, balance.total, balance.bound, balance.free) == (
        alice.id,
        13,
        7,
        6,
    )
    assert {(x.tournament_name, x.cost) for x in balance.bindings} == {
        (a.name, 4),
        (b.name, 2),
        (free_cup.name, 0),
        (paused.name, 1),
    }
    balances = coins.get_balances(world.party.id, [alice.id, bob.id, carol.id])
    assert {u: (x.total, x.bound, x.free) for u, x in balances.items()} == {
        alice.id: (13, 7, 6),
        bob.id: (10, 4, 6),
        carol.id: (10, 0, 10),
    }
    # Everybody who holds coins or has an account; carol has neither.
    assert set(coins.get_balances(world.party.id)) == {
        alice.id,
        bob.id,
        dave.id,
    }
    # Blueprints hand over string IDs: the result is keyed by what was passed.
    by_string = coins.get_balances(world.party.id, [str(alice.id)])
    assert by_string[str(alice.id)].free == 6


def test_bind_check_refuses_below_the_cost_and_accepts_the_exact_amount(
    world, account_locks
):
    alice, bob = world.users[:2]
    held = _tournament(world, 'Held', cost=3)
    assert _set(world, default_coins=10).is_ok()
    _join(held, alice, 3)
    _join(held, bob, 12)
    dear = _tournament(world, 'Dear', cost=8)
    exact = _tournament(world, 'Exact', cost=7)
    free_cup = _tournament(world, 'Free')

    refused = coins.require_free_coins_flush(dear, alice.id)
    db.session.rollback()
    accepted = coins.require_free_coins_flush(exact, alice.id)
    db.session.rollback()

    assert refused.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
    assert accepted.unwrap() == 7

    # A free tournament needs no lock and no check, even when over budget.
    account_locks.clear()
    assert _free(world, bob) == -2
    assert coins.require_free_coins_flush(free_cup, bob.id).unwrap() == 0
    assert account_locks == []
    assert (
        coins.require_free_coins_flush(dear, bob.id).unwrap_err()
        == coins.COIN_INSUFFICIENT_ERROR
    )
    assert len(account_locks) == 1
    db.session.rollback()


def test_coins_are_released_by_elimination_and_by_the_end_of_the_tournament(
    world, admin
):
    users = world.users
    tournament = _tournament(world, 'SE', cost=4, max_players=8)
    for user in users:
        _join(tournament, user, 4)
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    started = tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, admin.id
    )
    assert started.is_ok(), started.unwrap_err()
    assert _set(world, default_coins=10).is_ok()
    by_id = {u.id: u for u in users}
    owner = {
        str(p.id): by_id[p.user_id]
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }
    assert {_free(world, u) for u in users} == {6}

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

    # A first-round loser has no way back: the coins are free again.
    results = [play(m) for m in quarters]
    losers = {loser for _, loser in results}
    assert {u: _free(world, u) for u in users} == {
        u: 10 if u in losers else 6 for u in users
    }

    # A semifinal loser still plays for third place and keeps holding.
    semi_losers = {play(m)[1] for m in semis}
    assert {_free(world, u) for u in semi_losers} == {6}
    third, fourth = play(p3)
    assert (_free(world, third), _free(world, fourth)) == (6, 10)

    play(final)
    tournament = tournament_repository.get_tournament(tournament.id, fresh=True)
    assert tournament.tournament_status is TournamentStatus.COMPLETED
    assert {_free(world, u) for u in users} == {10}


def test_substitution_frees_the_outgoing_and_binds_the_substitute(world):
    captain, original, substitute = (
        world.users[0],
        world.users[1],
        world.users[5],
    )
    tournament = _tournament(
        world,
        'Team',
        cost=6,
        contestant_type=ContestantType.TEAM,
        max_players_in_team=3,
        status=TournamentStatus.ONGOING,
    )
    team = TournamentTeam(
        id=TournamentTeamID(generate_uuid7()),
        tournament_id=tournament.id,
        name=f'Team {uuid4().hex[:8]}',
        tag=None,
        description=None,
        image_url=None,
        captain_user_id=captain.id,
        join_code=None,
        created_at=datetime.now(UTC),
    )
    tournament_repository.create_team(team)
    db.session.commit()
    _join(tournament, captain, 0, team_id=team.id)
    original_row = _join(tournament, original, 0, team_id=team.id)
    substitute_row = _join(tournament, substitute, 0, team_id=team.id)
    substitution = tournament_substitute_repository.create_substitution_flush(
        tournament_id=tournament.id,
        team_id=team.id,
        outgoing_participant_id=original_row.id,
        outgoing_user_id=original.id,
        outgoing_was_captain=False,
        candidate_user_id=substitute.id,
        source=SubstitutionSource.REQUEST,
        requested_by=captain.id,
        requested_at=datetime.now(UTC),
    )
    assert tournament_substitute_repository.transition_status_flush(
        substitution.id,
        expected=SubstitutionStatus.REQUESTED,
        new=SubstitutionStatus.ACTIVE,
        substitute_participant_id=substitute_row.id,
    )
    tournament_repository.soft_delete_participants_by_ids(
        {original_row.id}, datetime.now(UTC)
    )
    db.session.commit()

    # Enabling during the substitution leaves the removed original out.
    assert _set(world, default_coins=10).is_ok()

    assert _snapshot(original_row) == 0
    assert coins.get_balance(world.party.id, original.id).bound == 0
    assert coins.get_balance(world.party.id, substitute.id).bound == 6
    assert coins.get_balance(world.party.id, captain.id).bound == 6


def test_settings_are_revision_guarded_and_range_checked(world, caplog):
    with caplog.at_level(logging.INFO, logger=coins.__name__):
        first = _set(world, default_coins=10)
    assert first.is_ok(), first.unwrap_err()
    assert f'Coin settings of party {world.party.id!r}' in caplog.text
    stored = tournament_coin_repository.find_settings(world.party.id)
    assert (stored.revision, stored.updated_by) == (1, world.admin.id)
    assert (first.unwrap().revision, first.unwrap().updated_by) == (
        1,
        world.admin.id,
    )

    stale = _set(world, default_coins=99, revision=0)
    assert stale.unwrap_err() == coins.COIN_SETTINGS_STALE_ERROR
    unchanged = tournament_coin_repository.find_settings(world.party.id)
    assert (unchanged.revision, unchanged.default_coins) == (1, 10)

    second = _set(world, default_coins=12, revision=1)
    assert second.unwrap().revision == 2
    for value in (10_001, -1, 1.5, True):
        refused = _set(world, default_coins=value, revision=2)
        assert refused.unwrap_err() == coins.COIN_DEFAULT_RANGE_ERROR
    assert (
        tournament_coin_repository.find_settings(world.party.id).revision == 2
    )

    assert coins.is_enabled(world.party.id)
    assert _set(world, enabled=False, default_coins=12, revision=2).is_ok()
    assert not coins.is_enabled(world.party.id)


def test_enabling_rebinds_and_asks_before_putting_users_over_budget(
    world, order
):
    alice, bob, carol, dave = world.users[:4]
    tournament = _tournament(world, 'Cost6', cost=6)
    zero = _tournament(world, 'Zero')
    done = _tournament(world, 'Done', cost=6, status=TournamentStatus.COMPLETED)
    # Joined while coins were off: the snapshots are not the cost.
    alice_row = _join(tournament, alice, 0)
    bob_row = _join(tournament, bob, 0)
    _join(zero, dave, 0)
    _join(done, carol, 6)
    assert _adjust(world, alice, 4).is_ok()
    # Dave holds nothing and owns less than nothing: nobody is put over.
    assert _adjust(world, dave, -9).is_ok()
    kwargs = {'enabled': True, 'default_coins': 4}

    # Alice owns 8 and would hold 6; Bob owns 4 and would hold 6.
    assert coins.preview_overbooked_count(world.party.id, **kwargs) == 1
    refused = _set(world, default_coins=4)
    assert refused.unwrap_err() == coins.COIN_ENABLE_CONFIRM_REQUIRED_ERROR
    assert tournament_coin_repository.find_settings(world.party.id) is None
    assert (_snapshot(alice_row), _snapshot(bob_row)) == (0, 0)
    # The refusal rolled back: the tournament locks are gone.
    assert _unlocked(
        'SELECT 1 FROM lan_tournaments WHERE id = :id', id=tournament.id
    )

    order.clear()
    enabled = _set(world, default_coins=4, confirm=True)
    assert enabled.is_ok(), enabled.unwrap_err()
    # Every running tournament of the party, lowest ID first, then the
    # snapshot and the settings; the finished one is left alone.
    assert order == [
        *(('lock', i) for i in sorted([tournament.id, zero.id], key=str)),
        ('rebind', None),
        ('settings', None),
    ]
    assert (_snapshot(alice_row), _snapshot(bob_row)) == (6, 6)
    assert (_free(world, alice), _free(world, bob)) == (2, -2)
    assert [b.user_id for b in coins.get_conflicts(world.party.id)] == [bob.id]
    assert coins.has_conflicts(tournament) == (bob.id,)

    # Lowering to 2 drops Bob further below zero; Alice is left at 0.
    assert (
        coins.preview_overbooked_count(
            world.party.id, enabled=True, default_coins=2
        )
        == 1
    )
    lowered = _set(world, default_coins=2, revision=1)
    assert lowered.unwrap_err() == coins.COIN_ENABLE_CONFIRM_REQUIRED_ERROR
    assert _set(world, default_coins=2, revision=1, confirm=True).is_ok()

    # Raising it asks for nothing and snapshots nothing again.
    db.session.execute(
        update(DbTournamentParticipant)
        .where(DbTournamentParticipant.id == alice_row.id)
        .values(coin_cost_bound=1)
    )
    db.session.commit()
    order.clear()
    assert _set(world, default_coins=9, revision=2).is_ok()
    assert ('rebind', None) not in order
    assert _snapshot(alice_row) == 1
    assert (
        coins.preview_overbooked_count(
            world.party.id, enabled=True, default_coins=9
        )
        == 0
    )


def test_an_adjustment_applies_once_and_is_range_checked(world, monkeypatch):
    alice, holder = world.users[:2]
    held = _tournament(world, 'Held', cost=8)
    assert _set(world, default_coins=10).is_ok()
    _join(held, holder, 8)

    first = _adjust(world, alice, 5, reason='  bonus  ')
    assert first.is_ok(), first.unwrap_err()
    assert first.unwrap().total == 15
    again = _adjust(world, alice, 5)
    assert again.unwrap_err() == coins.COIN_ADJUSTMENT_STALE_ERROR
    history = tournament_coin_repository.get_adjustments(world.party.id)
    assert [(h.delta, h.reason, h.initiator_id) for h in history] == [
        (5, 'bonus', world.admin.id)
    ]
    assert coins.get_balance(world.party.id, alice.id).total == 15

    blank = _adjust(world, alice, 1, expected=5, reason='   ')
    assert blank.unwrap_err() == coins.COIN_REASON_REQUIRED_ERROR
    for delta in (0, 9_996, -10_006, 1.5, True):
        refused = _adjust(world, alice, delta, expected=5)
        assert refused.unwrap_err() == coins.COIN_ADJUSTMENT_RANGE_ERROR, delta
    assert _adjust(world, alice, 9_995, expected=5).is_ok()
    over = _adjust(world, alice, 1, expected=10_000)
    assert over.unwrap_err() == coins.COIN_ADJUSTMENT_RANGE_ERROR
    assert len(tournament_coin_repository.get_adjustments(world.party.id)) == 2

    # Taking coins away from a user who holds them overbooks that user.
    assert _adjust(world, holder, 1).is_ok()
    refused = _adjust(world, holder, -4, expected=1)
    assert refused.unwrap_err() == coins.COIN_OVERBOOK_ACK_REQUIRED_ERROR
    assert coins.get_balance(world.party.id, holder.id).free == 3
    # The refusal rolled back: the account lock is gone.
    assert _unlocked(
        'SELECT 1 FROM lan_tournament_coin_accounts'
        ' WHERE party_id = :p AND user_id = :u',
        p=world.party.id,
        u=holder.id,
    )
    confirmed = _adjust(world, holder, -4, expected=1, confirm=True)
    assert confirmed.unwrap().free == -1
    # A user who holds nothing is never overbooked.
    assert _adjust(world, world.users[2], -11).unwrap().free == -1

    # The CHECK of the account is the backstop behind the range test.
    def violate(party_id, user_id, delta, **kwargs):
        with db.session.begin_nested():
            db.session.execute(
                text(
                    'UPDATE lan_tournament_coin_accounts SET adjustment = 20000'
                    ' WHERE party_id = :p AND user_id = :u'
                ),
                {'p': party_id, 'u': user_id},
            )

    monkeypatch.setattr(
        tournament_coin_repository, 'add_adjustment_flush', violate
    )
    backstop = _adjust(world, alice, -1, expected=10_000)
    assert backstop.unwrap_err() == coins.COIN_ADJUSTMENT_RANGE_ERROR
    monkeypatch.undo()
    assert coins.get_balance(world.party.id, alice.id).total == 10_010


def test_overbook_gate_flags_only_users_whose_free_coins_dropped_below_zero(
    world, account_locks
):
    fell, fine, was_below = world.users[:3]
    tournament = _tournament(world, 'Gate', cost=5)
    elsewhere = _tournament(world, 'Elsewhere', cost=1)
    assert _set(world, default_coins=6).is_ok()
    rows = {
        fell: _join(tournament, fell, 0),
        fine: _join(tournament, fine, 0),
        was_below: _join(tournament, was_below, 9),
    }
    other_row = _join(elsewhere, fell, 1)
    users = [fell.id, fine.id, was_below.id]

    before = coins.snapshot_free_flush(world.party.id, users)
    assert before == {fell.id: 5, fine.id: 6, was_below.id: -3}
    assert len(account_locks) == 1
    for user, snapshot in ((fell, 7), (fine, 2)):
        db.session.execute(
            update(DbTournamentParticipant)
            .where(DbTournamentParticipant.id == rows[user].id)
            .values(coin_cost_bound=snapshot)
        )
    db.session.flush()

    def gate(**kwargs):
        return coins.require_overbook_ack_flush(
            tournament,
            before,
            **{'initiator_id': world.admin.id, 'reason': 'needed', **kwargs},
        )

    assert (
        gate(acknowledged=False).unwrap_err()
        == coins.COIN_OVERBOOK_ACK_REQUIRED_ERROR
    )
    # The gate locks its users again before it reads their holdings.
    assert [tuple(u) for _, u in account_locks[1:]] == [tuple(before)]
    assert (
        gate(acknowledged=True, initiator_id=None).unwrap_err()
        == coins.COIN_OVERBOOK_ACK_REQUIRED_ERROR
    )
    for reason in (None, '', '   '):
        assert (
            gate(acknowledged=True, reason=reason).unwrap_err()
            == coins.COIN_REASON_REQUIRED_ERROR
        )
    assert _overbook_entries(tournament) == []

    marked = gate(
        acknowledged=True,
        reason='  final reinstated  ',
        trigger='correct_match_result',
    )
    assert marked.unwrap() == (fell.id,)
    # The gate stages: nothing it wrote is committed yet.
    with db.engine.connect() as connection:
        committed = connection.execute(
            text(
                'SELECT count(*) FROM lan_tournament_participants'
                ' WHERE tournament_id = :t AND coin_overbooked_at IS NOT NULL'
            ),
            {'t': tournament.id},
        ).scalar_one()
    assert committed == 0
    db.session.commit()

    by_user = {
        p.user_id: p
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }
    assert by_user[fell.id].coin_overbooked_by == world.admin.id
    assert by_user[fell.id].coin_overbooked_at is not None
    assert by_user[fell.id].coin_overbook_reason == 'final reinstated'
    for user in (fine, was_below):
        assert by_user[user.id].coin_overbooked_at is None
        assert by_user[user.id].coin_overbook_reason is None
    # The participation in the other tournament is not marked.
    assert [
        p.coin_overbooked_at
        for p in tournament_repository.get_participants_for_tournament(
            elsewhere.id
        )
    ] == [None]
    assert other_row.id != rows[fell].id
    entries = _overbook_entries(tournament)
    assert [(e.event_type, e.initiator_id) for e in entries] == [
        ('participant-coin-overbooked', world.admin.id)
    ]
    assert entries[0].data == {
        'participant_id': str(rows[fell].id),
        'user_id': str(fell.id),
        'free_before': 5,
        'free_after': -2,
        'trigger': 'correct_match_result',
        'reason': 'final reinstated',
    }


def test_a_disabled_party_never_touches_an_account(world, account_locks):
    alice = world.users[0]
    tournament = _tournament(world, 'Off', cost=5)
    _join(tournament, alice, 5)

    def check():
        assert not coins.is_enabled(world.party.id)
        assert (
            coins.require_free_coins_flush(tournament, alice.id).unwrap() == 5
        )
        assert coins.snapshot_free_flush(world.party.id, [alice.id]) == {}
        gate = coins.require_overbook_ack_flush(
            tournament,
            {alice.id: 3},
            acknowledged=False,
            initiator_id=None,
            reason=None,
        )
        assert gate.unwrap() == ()
        assert coins.has_conflicts(tournament) == ()
        assert coins.get_conflicts(world.party.id) == []
        assert (
            coins.preview_overbooked_count(
                world.party.id, enabled=False, default_coins=0
            )
            == 0
        )

    # No settings row at all, then an explicit "off".
    check()
    assert _set(world, enabled=False, default_coins=3).is_ok()
    check()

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


def test_coin_commits_promote_the_waiting_users_afterwards(world, promotions):
    alice, bob, carol = world.users[:3]
    open_cup = _tournament(
        world, 'Open', status=TournamentStatus.REGISTRATION_OPEN
    )
    closed_cup = _tournament(world, 'Closed')
    running = _tournament(world, 'Running', status=TournamentStatus.ONGOING)
    _tournament(world, 'Quiet', status=TournamentStatus.REGISTRATION_OPEN)
    for tournament, user in (
        (open_cup, alice),
        (closed_cup, bob),
        (running, carol),
    ):
        tournament_waitlist_repository.create_entry_flush(
            tournament.id, user.id, datetime.now(UTC)
        )
    db.session.commit()
    expected = sorted(str(t.id) for t in (open_cup, closed_cup))

    def promoted():
        return sorted(str(call[0]) for call in promotions.calls)

    # Only tournaments that fill slots and have open entries, after the commit.
    assert _set(world, default_coins=10).is_ok()
    assert promoted() == expected
    assert {call[1] for call in promotions.calls} == {world.admin.id}
    assert {call[2] for call in promotions.calls} == {(1, 0)}

    promotions.calls.clear()
    assert _adjust(world, alice, 2).is_ok()
    assert promoted() == expected
    assert {call[2] for call in promotions.calls} == {(1, 1)}

    # A refused change promotes nobody; a failing promotion fails nothing.
    promotions.calls.clear()
    assert _set(world, default_coins=1, revision=0).is_err()
    assert _adjust(world, alice, 2, expected=0).is_err()
    assert _adjust(world, alice, 2, expected=2, reason=' ').is_err()
    assert promotions.calls == []

    promotions.fail_for = {open_cup.id, closed_cup.id}
    assert _adjust(world, alice, 1, expected=2).is_ok()
    assert promoted() == expected
    assert coins.get_balance(world.party.id, alice.id).total == 13
