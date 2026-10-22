"""
tests.integration.services.lan_tournament.test_coin_concurrency
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Race the coin writers for the account rows on real PostgreSQL.

Every contender runs in its own thread with its own session and backend. The
holder is parked inside its open transaction at a seam of the real code path,
with its locks. The other contender is then observed in `pg_blocking_pids` as
blocked by the holder, on the row it has to wait for, before the holder is
released. A waiter that finishes without waiting fails the test, so does one
that waits for the wrong row. Every persisted fact is read back through a
connection of its own.

The tests commit real data from several connections. Each test builds a party
of its own and removes everything it committed; the world fixture checks that
nothing is left behind.
"""

from contextlib import contextmanager
import re
import threading
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import column, delete, event, func, select, table, text
from sqlalchemy.orm import Session

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_repository as coin_repository,
    tournament_coin_service as coins,
    tournament_match_service as matches,
    tournament_participant_service as participants,
    tournament_repository as repo,
    tournament_service as lifecycle,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.coin import (
    DbCoinAccount,
    DbCoinAdjustment,
    DbPartyCoinSettings,
)
from byceps.services.lan_tournament.dbmodels.dashboard import (
    DbMatchDashboardAnnotation,
    DbMatchDueEpisode,
    DbMatchEscalationAck,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_readiness import (
    DbMatchInvitation,
    DbMatchPairing,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.dbmodels.waitlist_entry import (
    DbTournamentWaitlistEntry,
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
from byceps.services.ticketing import ticket_creation_service

from tests.integration.services.lan_tournament.test_readiness_concurrency import (
    Race,
)


OPEN = TournamentStatus.REGISTRATION_OPEN
CLOSED = TournamentStatus.REGISTRATION_CLOSED

# The harness runs these in every transaction of a contender.
_HARNESS_STATEMENTS = ('SET LOCAL', 'SHOW ', 'SELECT pg_backend_pid')
_ACCOUNTS = 'lan_tournament_coin_accounts'


# -- contender bodies --


def _outcome(result):
    if result.is_err():
        return SimpleNamespace(ok=False, error=result.unwrap_err(), value=None)
    return SimpleNamespace(ok=True, error=None, value=result.unwrap())


def join(tournament_id, user_id):
    def call():
        return _outcome(participants.join_tournament(tournament_id, user_id))

    return call


def leave(tournament_id, participant_id):
    def call():
        return _outcome(
            participants.leave_tournament(tournament_id, participant_id)
        )

    return call


def adjust(world, user, delta, *, expected=0):
    def call():
        return _outcome(
            coins.adjust_user_coins(
                world.party.id,
                user.id,
                delta,
                expected_adjustment=expected,
                reason='Raced.',
                confirm_overbook=False,
                initiator=world.admin,
            )
        )

    return call


def unconfirm(world, match_id):
    def call():
        return _outcome(
            matches.unconfirm_match(
                match_id,
                world.admin.id,
                reason='Wrong result.',
                ack_coin_overbook=True,
                coin_overbook_reason='Fixed at the table.',
            )
        )

    return call


def enable(world, default_coins):
    def call():
        return _outcome(
            coins.set_party_coin_settings(
                world.party.id,
                enabled=True,
                default_coins=default_coins,
                expected_revision=0,
                confirm_overbook=False,
                initiator=world.admin,
            )
        )

    return call


def purge_ticketless(world, tournament):
    def call():
        return _outcome(
            participants.remove_participants_without_tickets(
                tournament.id, world.party.id, initiator_id=world.admin.id
            )
        )

    return call


# -- persisted facts, always read through a connection of their own --


def _active_rows(user, tournament_ids):
    """Return the active participations of the user in those tournaments."""
    with Session(db.engine) as session:
        return session.execute(
            select(
                DbTournamentParticipant.tournament_id,
                DbTournamentParticipant.coin_cost_bound,
                DbTournamentParticipant.coin_overbooked_at,
            ).where(
                DbTournamentParticipant.user_id == user.id,
                DbTournamentParticipant.tournament_id.in_(tournament_ids),
                DbTournamentParticipant.removed_at.is_(None),
            )
        ).all()


def _bound_by_user(tournament):
    with Session(db.engine) as session:
        return dict(
            session.execute(
                select(
                    DbTournamentParticipant.user_id,
                    DbTournamentParticipant.coin_cost_bound,
                ).where(
                    DbTournamentParticipant.tournament_id == tournament.id,
                    DbTournamentParticipant.removed_at.is_(None),
                )
            ).all()
        )


def _adjustment(world, user):
    with Session(db.engine) as session:
        return session.scalar(
            select(DbCoinAccount.adjustment).where(
                DbCoinAccount.party_id == world.party.id,
                DbCoinAccount.user_id == user.id,
            )
        )


def _deltas(world, user):
    with Session(db.engine) as session:
        return list(
            session.scalars(
                select(DbCoinAdjustment.delta)
                .where(
                    DbCoinAdjustment.party_id == world.party.id,
                    DbCoinAdjustment.user_id == user.id,
                )
                .order_by(DbCoinAdjustment.created_at, DbCoinAdjustment.id)
            )
        )


def _settings(world):
    with Session(db.engine) as session:
        row = session.scalar(
            select(DbPartyCoinSettings).where(
                DbPartyCoinSettings.party_id == world.party.id
            )
        )
        return None if row is None else (row.enabled, row.revision)


def _entries(tournament):
    with Session(db.engine) as session:
        return [
            SimpleNamespace(
                user_id=row.user_id,
                is_open=row.closed_at is None,
                reason=row.close_reason,
                skip_reason=row.last_skip_reason,
            )
            for row in session.scalars(
                select(DbTournamentWaitlistEntry).where(
                    DbTournamentWaitlistEntry.tournament_id == tournament.id
                )
            )
        ]


def _audit(tournament, event_type):
    with Session(db.engine) as session:
        return [
            row.data
            for row in session.scalars(
                select(DbTournamentLogEntry).where(
                    DbTournamentLogEntry.tournament_id == tournament.id,
                    DbTournamentLogEntry.event_type == event_type,
                )
            )
        ]


def _is_confirmed(match):
    with Session(db.engine) as session:
        return (
            session.scalar(
                select(DbTournamentMatch.confirmed_by).where(
                    DbTournamentMatch.id == match.id
                )
            )
            is not None
        )


def _free(world, user):
    db.session.rollback()
    return coins.get_balance(world.party.id, user.id).free


# -- what a waiter waits for --


def _wait_of(waiter, holder):
    """Return what the waiter's backend waits for, and who blocks it.

    `pg_stat_activity.query` is cut at 1 kB, so a long ORM statement is told
    by the tuple lock on its relation in `pg_locks`. The first waiter on a
    locked row holds that tuple lock while it waits for the holder.
    """
    with db.engine.connect().execution_options(
        isolation_level='AUTOCOMMIT'
    ) as connection:
        wait_event_type, query = connection.execute(
            text(
                'SELECT wait_event_type, query FROM pg_stat_activity'
                ' WHERE pid = :pid'
            ),
            {'pid': waiter.pid},
        ).one()
        blockers = connection.scalar(
            text('SELECT pg_blocking_pids(:pid)'), {'pid': waiter.pid}
        )
        relations = set(
            connection.scalars(
                text(
                    'SELECT c.relname FROM pg_locks l'
                    ' JOIN pg_class c ON c.oid = l.relation'
                    " WHERE l.pid = :pid AND l.locktype = 'tuple'"
                ),
                {'pid': waiter.pid},
            )
        )
    return SimpleNamespace(
        wait_event_type=wait_event_type,
        blocked_by_holder=holder.pid in blockers,
        tuple_relations=relations,
        query=query,
    )


def _assert_waits_for_the_account_row(wait):
    """The waiter sits in the `FOR UPDATE` of the account lock."""
    assert wait.wait_event_type == 'Lock', wait
    assert wait.blocked_by_holder, wait
    assert _ACCOUNTS in wait.tuple_relations, wait
    assert _ACCOUNTS in wait.query and 'FOR UPDATE' in wait.query, wait


def _assert_waits_for_the_tournament_row(wait):
    assert wait.wait_event_type == 'Lock', wait
    assert wait.blocked_by_holder, wait
    assert 'lan_tournaments' in wait.tuple_relations, wait


@contextmanager
def _recorded_statements():
    """Record what each contender thread sends to the database."""
    statements = {}

    def record(connection, cursor, statement, parameters, context, many):
        name = threading.current_thread().name
        statements.setdefault(name, []).append(statement)

    event.listen(db.engine, 'before_cursor_execute', record)
    try:
        yield statements
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)


def _lock_order(statements, label):
    """Return the contended tables in the order the contender locked them."""
    order = []
    for statement in statements[f'race-{label}']:
        if statement.startswith(_HARNESS_STATEMENTS):
            continue
        if 'FOR UPDATE' not in statement:
            continue
        table = re.search(r'\bFROM (\w+)', statement).group(1)
        if (
            table in ('lan_tournaments', 'lan_tournament_matches', _ACCOUNTS)
            and table not in order
        ):
            order.append(table)
    return order


# -- fixtures --


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'CoinRace{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'CoinRaceAdmin{uuid4().hex[:8]}')


def _purge(world):
    """Remove what the world and its threads committed outside any fixture."""
    db.session.rollback()
    for tournament_id in world.created:
        if repo.find_tournament(tournament_id) is not None:
            lifecycle.delete_tournament(tournament_id)
    for model in (
        DbTournamentLogEntry,
        DbMatchInvitation,
        DbMatchPairing,
        DbMatchDueEpisode,
        DbMatchEscalationAck,
        DbMatchDashboardAnnotation,
    ):
        db.session.execute(
            delete(model).where(model.tournament_id.in_(world.created))
        )
    for model in (DbCoinAdjustment, DbCoinAccount, DbPartyCoinSettings):
        db.session.execute(
            delete(model).where(model.party_id == world.party.id)
        )
    db.session.commit()


def _left_behind(world):
    """Count the rows of the world that are still there, in every table.

    The tables are found in the catalog, so a table added later is caught
    here instead of piling up in the database.
    """
    keys = {
        'tournament_id': [UUID(str(i)) for i in world.created],
        'party_id': [world.party.id],
    }
    left = {}
    with Session(db.engine) as session:
        for name, key in session.execute(
            text(
                'SELECT table_name, column_name FROM information_schema.columns'
                ' WHERE table_schema = current_schema()'
                " AND table_name LIKE 'lan\\_tournament%'"
                " AND column_name IN ('tournament_id', 'party_id')"
            )
        ).all():
            found = session.scalar(
                select(func.count())
                .select_from(table(name))
                .where(column(key).in_(keys[key]))
            )
            if found:
                left[name] = found
    return left


@pytest.fixture
def make_world(make_brand, make_party, make_ticket_category, users, admin):
    """Make a party of its own: coins are settings and accounts per party."""
    worlds = []

    def _make(*, ticketed=None):
        suffix = uuid4().hex[:8]
        brand = make_brand(f'coinrace{suffix}', f'Coin Race Brand {suffix}')
        party = make_party(
            brand,
            PartyID(f'lan-party-coin-race-{suffix}'),
            f'LAN Party Coin Race {suffix}',
        )
        category = make_ticket_category(party.id, f'Coin Race Entry {suffix}')
        for user in users if ticketed is None else ticketed:
            ticket_creation_service.create_ticket(category, user, user=user)
        world = SimpleNamespace(
            party=party, users=users, admin=admin, created=[]
        )
        worlds.append(world)
        return world

    yield _make
    for world in worlds:
        _purge(world)
        left = _left_behind(world)
        assert not left, f'the test left committed rows behind: {left}'


# -- worlds --


def _tournament(world, label, *, cost, status=OPEN, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    result = lifecycle.create_tournament(
        world.party.id,
        f'Coin Race {label} {uuid4().hex[:8]}',
        tournament_status=status,
        coin_cost=cost,
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    world.created.append(tournament.id)
    return tournament


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _enable(world, default_coins, *, accounts):
    """Turn coins on and open the accounts of those users.

    Committed accounts make a waiter queue on the row lock of the account;
    a missing one is created by the first locker, and the other waits for
    that insert instead.
    """
    _ok(
        coins.set_party_coin_settings(
            world.party.id,
            enabled=True,
            default_coins=default_coins,
            expected_revision=0,
            confirm_overbook=False,
            initiator=world.admin,
        )
    )
    coin_repository.lock_accounts_flush(
        world.party.id, [user.id for user in accounts]
    )
    db.session.commit()


# -- the named races --


def test_parallel_joins_two_tournaments_one_budget_one_wins(
    admin_app, make_world, monkeypatch
):
    w = make_world()
    user = w.users[0]
    _enable(w, 6, accounts=[user])
    a = _tournament(w, 'A', cost=6)
    b = _tournament(w, 'B', cost=6)
    tournaments = {'join-a': a, 'join-b': b}

    with Race(admin_app, monkeypatch) as race:
        seam = race.seam(coins, 'require_free_coins_flush')
        holder, waiter, blocked = race.simultaneous(
            seam,
            join(a.id, user.id),
            join(b.id, user.id),
            ('join-a', 'join-b'),
        )
        wait = _wait_of(waiter, holder) if blocked else None
        seam.release.set()
        won = race.join(holder)
        lost = race.join(waiter)
    assert blocked, 'the second join never waited for the first'
    _assert_waits_for_the_account_row(wait)

    assert won.ok, won.error
    assert not lost.ok
    assert lost.error == coins.COIN_INSUFFICIENT_ERROR
    [(tournament_id, bound, overbooked_at)] = _active_rows(user, [a.id, b.id])
    assert tournament_id == tournaments[holder.label].id
    assert bound == 6 and overbooked_at is None
    assert _free(w, user) == 0


@pytest.mark.parametrize('holder_label', ['adjust', 'join'])
def test_parallel_adjustment_and_join_serialize(
    admin_app, make_world, monkeypatch, holder_label
):
    w = make_world()
    user = w.users[0]
    _enable(w, 5, accounts=[user])
    a = _tournament(w, 'A', cost=5)
    adjusting = adjust(w, user, -2)
    joining = join(a.id, user.id)

    with Race(admin_app, monkeypatch) as race:
        if holder_label == 'adjust':
            seam = race.seam(
                coin_repository, 'lock_accounts_flush', only='adjust'
            )
            holder, waiter, blocked = race.hold_and_wait(
                seam, adjusting, joining, 'join'
            )
        else:
            seam = race.seam(coins, 'require_free_coins_flush', only='join')
            holder, waiter, blocked = race.hold_and_wait(
                seam, joining, adjusting, 'adjust'
            )
        wait = _wait_of(waiter, holder) if blocked else None
        seam.release.set()
        held = race.join(holder)
        waited = race.join(waiter)
    assert blocked, f'{waiter.label} never waited for {holder.label}'
    _assert_waits_for_the_account_row(wait)

    assert held.ok, held.error
    assert not waited.ok
    if holder_label == 'adjust':
        # The join waited for the commit and saw 3 coins, not 5.
        assert waited.error == coins.COIN_INSUFFICIENT_ERROR
        assert _active_rows(user, [a.id]) == []
        assert _adjustment(w, user) == -2
        assert _deltas(w, user) == [-2]
        assert _free(w, user) == 3
    else:
        # The adjustment waited for the commit and saw 5 coins held.
        assert waited.error == coins.COIN_OVERBOOK_ACK_REQUIRED_ERROR
        [(_, bound, _)] = _active_rows(user, [a.id])
        assert bound == 5
        assert _adjustment(w, user) == 0
        assert _deltas(w, user) == []
        assert _free(w, user) == 0


def _bracket_world(world, *, join_cost):
    """Run an eight-player bracket and let the loser of one match spend.

    Everybody owns 10 coins. The loser of the first match is out, so their
    5 coins are free; they hold 8 in another tournament and have 2 left.
    Returning them to the match binds 5 more and overbooks them.
    """
    bracket = _tournament(
        world,
        'Bracket',
        cost=5,
        status=CLOSED,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    for user in world.users:
        _ok(participants.admin_add_participant(bracket.id, user.id))
    _ok(matches.generate_single_elimination_bracket(bracket.id))
    _ok(
        lifecycle.change_status(
            bracket.id, TournamentStatus.ONGOING, world.admin.id
        )
    )
    match = next(
        m
        for m in repo.get_matches_for_tournament_ordered(bracket.id)
        if m.round == 0
    )
    first, second = (
        c.participant_id or c.team_id
        for c in matches.get_contestants_for_match(match.id)
    )
    _ok(
        matches.admin_set_and_confirm_match(
            match.id, world.admin.id, {first: 2, second: 1}
        )
    )
    owners = {
        str(p.id): next(u for u in world.users if u.id == p.user_id)
        for p in repo.get_participants_for_tournament(bracket.id)
    }
    victim = owners[str(second)]

    _enable(world, 10, accounts=world.users)
    elsewhere = _tournament(world, 'Elsewhere', cost=8, status=CLOSED)
    _ok(participants.admin_add_participant(elsewhere.id, victim.id))
    target = _tournament(world, 'Join', cost=join_cost)
    return SimpleNamespace(
        bracket=bracket, match=match, victim=victim, target=target
    )


@pytest.mark.parametrize('holder_label', ['unconfirm', 'join'])
def test_correction_and_join_no_deadlock(
    admin_app, make_world, monkeypatch, holder_label
):
    w = make_world()
    b = _bracket_world(w, join_cost=2)
    assert _free(w, b.victim) == 2
    correcting = unconfirm(w, b.match.id)
    joining = join(b.target.id, b.victim.id)

    with _recorded_statements() as statements:
        with Race(admin_app, monkeypatch) as race:
            if holder_label == 'unconfirm':
                seam = race.seam(coins, 'snapshot_free_flush', only='unconfirm')
                holder, waiter, blocked = race.hold_and_wait(
                    seam, correcting, joining, 'join'
                )
            else:
                seam = race.seam(coins, 'require_free_coins_flush', only='join')
                holder, waiter, blocked = race.hold_and_wait(
                    seam, joining, correcting, 'unconfirm'
                )
            wait = _wait_of(waiter, holder) if blocked else None
            seam.release.set()
            held = race.join(holder)
            waited = race.join(waiter)
    assert blocked, f'{waiter.label} never waited for {holder.label}'
    _assert_waits_for_the_account_row(wait)

    # Both finished, with no deadlock and no lock timeout, in the one order
    # every writer takes its locks: tournament, matches, accounts.
    assert held.ok, held.error
    assert _lock_order(statements, 'unconfirm') == [
        'lan_tournaments',
        'lan_tournament_matches',
        _ACCOUNTS,
    ]
    assert _lock_order(statements, 'join') == ['lan_tournaments', _ACCOUNTS]

    [entry] = _audit(b.bracket, 'participant-coin-overbooked')
    assert not _is_confirmed(b.match)
    [(_, _, marked_at)] = _active_rows(b.victim, [b.bracket.id])
    assert marked_at is not None
    joined = _active_rows(b.victim, [b.target.id])
    if holder_label == 'unconfirm':
        # The join waited for the commit and found the coins bound.
        assert not waited.ok
        assert waited.error == coins.COIN_INSUFFICIENT_ERROR
        assert joined == []
        assert (entry['free_before'], entry['free_after']) == (2, -3)
    else:
        # The correction waited for the commit and saw the join's coins.
        assert waited.ok, waited.error
        assert len(joined) == 1
        assert (entry['free_before'], entry['free_after']) == (0, -5)
    assert entry['user_id'] == str(b.victim.id)
    assert entry['trigger'] == 'unconfirm_match'
    assert _free(w, b.victim) == entry['free_after']


@pytest.mark.parametrize('holder_label', ['leave', 'join'])
def test_promotion_and_join_of_same_user_one_budget_one_wins(
    admin_app, make_world, monkeypatch, holder_label
):
    w = make_world()
    user, filler = w.users[0], w.users[1]
    _enable(w, 10, accounts=[user, filler])
    a = _tournament(w, 'A', cost=6, max_players=1)
    b = _tournament(w, 'B', cost=6)
    seated, _ = _ok(participants.join_tournament(a.id, filler.id))
    _ok(waitlist.join_waitlist(a.id, user.id))
    leaving = leave(a.id, seated.id)
    joining = join(b.id, user.id)

    with Race(admin_app, monkeypatch) as race:
        if holder_label == 'leave':
            seam = race.seam(coins, 'snapshot_free_flush', only='leave')
            holder, waiter, blocked = race.hold_and_wait(
                seam, leaving, joining, 'join'
            )
        else:
            seam = race.seam(coins, 'require_free_coins_flush', only='join')
            holder, waiter, blocked = race.hold_and_wait(
                seam, joining, leaving, 'leave'
            )
        wait = _wait_of(waiter, holder) if blocked else None
        seam.release.set()
        held = race.join(holder)
        waited = race.join(waiter)
    assert blocked, f'{waiter.label} never waited for {holder.label}'
    _assert_waits_for_the_account_row(wait)

    # One budget, two claims on it: whoever locked the account first wins.
    assert held.ok, held.error
    in_a = _active_rows(user, [a.id])
    in_b = _active_rows(user, [b.id])
    [entry] = _entries(a)
    assert len(in_a) + len(in_b) == 1
    assert _free(w, user) == 4
    if holder_label == 'leave':
        assert not waited.ok
        assert waited.error == coins.COIN_INSUFFICIENT_ERROR
        assert len(in_a) == 1 and in_a[0].coin_cost_bound == 6
        assert not entry.is_open and entry.reason == 'promoted'
    else:
        assert waited.ok, waited.error
        assert len(in_b) == 1 and in_b[0].coin_cost_bound == 6
        assert entry.is_open
        assert entry.skip_reason == waitlist.SKIP_NO_COINS
        assert _bound_by_user(a) == {}


@pytest.mark.parametrize('holder_label', ['purge', 'enable'])
@pytest.mark.parametrize('contended', ['first', 'second'])
def test_enable_coins_and_ticket_purge_no_deadlock(
    admin_app, make_world, monkeypatch, users, contended, holder_label
):
    kept = users[:2]
    w = make_world(ticketed=kept)
    first = _tournament(w, 'First', cost=5)
    second = _tournament(w, 'Second', cost=3)
    ticketless = {first.id: users[2:4], second.id: users[4:6]}
    for tournament in (first, second):
        for user in [*kept, *ticketless[tournament.id]]:
            _ok(participants.admin_add_participant(tournament.id, user.id))
    purged, untouched = (
        (first, second) if contended == 'first' else (second, first)
    )
    enabling = enable(w, 10)
    purging = purge_ticketless(w, purged)

    with Race(admin_app, monkeypatch) as race:
        if holder_label == 'purge':
            seam = race.seam(repo, 'get_participants_for_update', only='purge')
            holder, waiter, blocked = race.hold_and_wait(
                seam, purging, enabling, 'enable'
            )
        else:
            seam = race.seam(
                repo, 'rebind_live_participations_flush', only='enable'
            )
            holder, waiter, blocked = race.hold_and_wait(
                seam, enabling, purging, 'purge'
            )
        wait = _wait_of(waiter, holder) if blocked else None
        seam.release.set()
        held = race.join(holder)
        waited = race.join(waiter)
    assert blocked, f'{waiter.label} never waited for {holder.label}'
    # The settings writer takes the tournament rows first, so it holds none
    # of the participant rows the purge locks; no order of the two can cycle.
    _assert_waits_for_the_tournament_row(wait)

    assert held.ok, held.error
    assert waited.ok, waited.error
    purge_result = held if holder_label == 'purge' else waited
    assert purge_result.value == len(ticketless[purged.id])
    assert _settings(w) == (True, 1)
    assert _bound_by_user(purged) == {
        user.id: purged.coin_cost for user in kept
    }
    assert _bound_by_user(untouched) == {
        user.id: untouched.coin_cost
        for user in [*kept, *ticketless[untouched.id]]
    }
