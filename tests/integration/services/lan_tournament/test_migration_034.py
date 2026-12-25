"""
tests.integration.services.lan_tournament.test_migration_034
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, UTC
import os
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from byceps.database import db
from byceps.services.lan_tournament import tournament_service
from byceps.services.lan_tournament.dbmodels.coin import DbCoinMovement
from byceps.services.lan_tournament.dbmodels.team_search import (
    DbTeamInvitation,
    DbTeamSearchPost,
)
from byceps.services.lan_tournament.dbmodels.waitlist_entry import (
    DbTournamentWaitlistEntry,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/migrations'
)
FORWARD = '034_add_team_waitlist_and_search.sql'
ROLLBACK = 'rollback_034.sql'
PARTY_ID = PartyID('lan-party-2024-migration-034')
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)

WAITLIST = 'lan_tournament_waitlist_entries'
POSTS = 'lan_tournament_team_search_posts'
INVITATIONS = 'lan_tournament_team_invitations'
MOVEMENTS = 'lan_tournament_coin_movements'
TABLES = (WAITLIST, POSTS, INVITATIONS, MOVEMENTS)
# The dbmodels of the tables that 034 touches.
DBMODELS = (
    DbTournamentWaitlistEntry,
    DbCoinMovement,
    DbTeamSearchPost,
    DbTeamInvitation,
)


def _apply(connection, filename):
    sql = '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip() not in {'BEGIN;', 'COMMIT;'}
    )
    connection.exec_driver_sql(sql)


def _snapshot(connection):
    """Describe columns, constraints and indexes of the touched tables."""
    queries = [
        (
            'SELECT column_name, data_type, is_nullable, column_default '
            'FROM information_schema.columns WHERE table_name = :table '
            'AND table_schema = current_schema() ORDER BY column_name'
        ),
        (
            'SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint '
            'WHERE conrelid = to_regclass(:table) ORDER BY conname'
        ),
        (
            'SELECT indexname, indexdef FROM pg_indexes '
            'WHERE tablename = :table '
            'AND schemaname = current_schema() ORDER BY indexname'
        ),
    ]
    return {
        table: [
            [tuple(r) for r in connection.execute(text(q), {'table': table})]
            for q in queries
        ]
        for table in TABLES
    }


def _build_schema_before_034(connection):
    """Rebuild the touched tables as 028 and 033 leave them.

    DDL is transactional: the caller's rollback restores the dbmodel schema.
    """
    for table in TABLES:
        connection.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
    _apply(connection, '028_add_waitlist.sql')
    _apply(connection, '033_add_coin_movements.sql')


def _execute(connection, statement, **params):
    """Return the violated constraint name, or `None` if the statement took."""
    savepoint = connection.begin_nested()
    try:
        connection.execute(text(statement), params)
    except IntegrityError as exc:
        savepoint.rollback()
        return exc.orig.diag.constraint_name
    savepoint.commit()
    return None


def _insert(connection, table, **values):
    columns = ', '.join(values)
    placeholders = ', '.join(f':{column}' for column in values)
    return _execute(
        connection,
        f'INSERT INTO {table} ({columns}) VALUES ({placeholders})',  # noqa: S608
        **values,
    )


def _insert_team(connection, tournament_id, captain_id):
    team_id = generate_uuid7()
    _insert(
        connection,
        'lan_tournament_teams',
        id=team_id,
        tournament_id=tournament_id,
        name=f'Team {team_id}',
        captain_user_id=captain_id,
        created_at=NOW,
    )
    return team_id


def _insert_entry(connection, tournament_id, user_id, **values):
    return _insert(
        connection,
        WAITLIST,
        id=generate_uuid7(),
        tournament_id=tournament_id,
        user_id=user_id,
        created_at=NOW,
        **values,
    )


def _insert_movement(connection, user_id, kind):
    return _insert(
        connection,
        MOVEMENTS,
        id=generate_uuid7(),
        party_id=PARTY_ID,
        user_id=user_id,
        participant_id=generate_uuid7(),
        tournament_id=generate_uuid7(),
        tournament_name='Cup',
        kind=kind,
        delta=1,
        occurred_at=NOW,
    )


def _column(connection, statement):
    return connection.execute(text(statement)).scalars().all()


@pytest.fixture
def connection(tournament_id):
    """Yield a connection whose DDL is undone afterwards.

    Requests the tournament first, so its deletion runs after the rollback has
    released the locks.
    """
    db.session.close()
    database = os.environ.get('POSTGRES_DB', 'byceps_test')
    assert db.engine.url.database == database
    assert database.startswith('byceps_test')
    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('migration034brand', 'Migration 034 Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Migration 034')


@pytest.fixture(scope='module')
def user(make_user):
    return make_user('Migration034User')


@pytest.fixture(scope='module')
def other_user(make_user):
    return make_user('Migration034Other')


@pytest.fixture
def tournament_id(party):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Migration 034 Tournament {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
    ).unwrap()
    yield tournament.id
    db.session.rollback()
    db.session.execute(
        text('DELETE FROM lan_tournaments WHERE id = :id'),
        {'id': tournament.id},
    )
    db.session.commit()


def test_apply_twice(connection, tournament_id, user, other_user):
    _build_schema_before_034(connection)
    before = _snapshot(connection)

    _apply(connection, FORWARD)
    first = _snapshot(connection)
    assert first != before
    assert all(all(first[table]) for table in TABLES)

    team_id = _insert_team(connection, tournament_id, user.id)

    def post(**values):
        return _insert(
            connection,
            POSTS,
            id=generate_uuid7(),
            tournament_id=tournament_id,
            note='note',
            created_at=NOW,
            **values,
        )

    def invite(status, closed_at):
        return _insert(
            connection,
            INVITATIONS,
            id=generate_uuid7(),
            tournament_id=tournament_id,
            team_id=team_id,
            user_id=other_user.id,
            invited_by=user.id,
            status=status,
            created_at=NOW,
            closed_at=closed_at,
        )

    one_subject = f'ck_{POSTS}_one_subject'
    assert post() == one_subject
    assert post(user_id=user.id, team_id=team_id) == one_subject
    assert post(user_id=user.id) is None
    assert post(user_id=user.id) == f'uq_{POSTS}_user'
    assert post(team_id=team_id) is None
    assert post(team_id=team_id) == f'uq_{POSTS}_team'

    closed_pair = f'ck_{INVITATIONS}_closed_pair'
    open_or_declined = f'uq_{INVITATIONS}_open_or_declined'
    assert invite('bogus', NOW) == f'ck_{INVITATIONS}_status'
    assert invite('open', NOW) == closed_pair
    assert invite('accepted', None) == closed_pair
    assert invite('declined', NOW) is None
    assert invite('open', None) == open_or_declined
    for status in ('accepted', 'withdrawn', 'expired'):
        assert invite(status, NOW) is None

    assert _insert_movement(connection, user.id, 'WAITLISTED') is None
    assert _insert_movement(connection, user.id, 'OTHER') == (
        f'ck_{MOVEMENTS}_kind'
    )

    _apply(connection, FORWARD)

    assert _snapshot(connection) == first
    assert len(_column(connection, f'SELECT id FROM {POSTS}')) == 2  # noqa: S608

    # Deleting the team takes its post and invitations with it.
    connection.execute(
        text('DELETE FROM lan_tournament_teams WHERE id = :id'), {'id': team_id}
    )
    assert len(_column(connection, f'SELECT id FROM {POSTS}')) == 1  # noqa: S608
    assert _column(connection, f'SELECT id FROM {INVITATIONS}') == []  # noqa: S608


def test_rollback_restores_schema(connection, tournament_id, user):
    _build_schema_before_034(connection)
    before = _snapshot(connection)
    _apply(connection, FORWARD)

    team_id = _insert_team(connection, tournament_id, user.id)
    assert (
        _insert_entry(
            connection,
            tournament_id,
            user.id,
            team_id=team_id,
            closed_at=NOW,
            close_reason='promoted',
        )
        is None
    )
    assert _insert_entry(connection, tournament_id, user.id) is None
    assert _insert_movement(connection, user.id, 'WAITLISTED') is None

    _apply(connection, ROLLBACK)

    assert _snapshot(connection) == before
    # The closed team entry is gone, the player's entry stays.
    assert len(_column(connection, f'SELECT id FROM {WAITLIST}')) == 1  # noqa: S608
    assert _column(connection, f'SELECT kind FROM {MOVEMENTS}') == ['LEFT']  # noqa: S608

    _apply(connection, ROLLBACK)
    assert _snapshot(connection) == before


def test_rollback_refuses_while_team_waits(connection, tournament_id, user):
    _build_schema_before_034(connection)
    _apply(connection, FORWARD)
    full = _snapshot(connection)
    team_id = _insert_team(connection, tournament_id, user.id)
    assert (
        _insert_entry(connection, tournament_id, user.id, team_id=team_id)
        is None
    )

    savepoint = connection.begin_nested()
    with pytest.raises(DBAPIError, match='a team is still on a waitlist'):
        _apply(connection, ROLLBACK)
    savepoint.rollback()

    assert _snapshot(connection) == full
    assert len(_column(connection, f'SELECT id FROM {WAITLIST}')) == 1  # noqa: S608


def _migrated_names(connection, table):
    """Return the names of the indexes, foreign keys and checks."""
    statement = text(
        'SELECT conname FROM pg_constraint '
        "WHERE conrelid = to_regclass(:table) AND contype IN ('f', 'c') "
        'UNION ALL '
        'SELECT c.relname FROM pg_index i '
        'JOIN pg_class c ON c.oid = i.indexrelid '
        'WHERE i.indrelid = to_regclass(:table) AND NOT i.indisprimary'
    )
    return sorted(connection.execute(statement, {'table': table}).scalars())


def _dbmodel_names(dbmodel):
    table = dbmodel.__table__
    constraints = table.foreign_key_constraints | {
        c for c in table.constraints if isinstance(c, CheckConstraint)
    }
    return sorted(str(item.name) for item in constraints | table.indexes)


def test_model_matches_migration_034(connection):
    _build_schema_before_034(connection)
    _apply(connection, FORWARD)

    for dbmodel in DBMODELS:
        table = dbmodel.__tablename__
        assert _dbmodel_names(dbmodel) == _migrated_names(connection, table)


def test_open_user_index_ignores_team_entries(
    connection, tournament_id, user, other_user
):
    _build_schema_before_034(connection)
    _apply(connection, FORWARD)
    first_team = _insert_team(connection, tournament_id, user.id)
    second_team = _insert_team(connection, tournament_id, other_user.id)

    def insert(**values):
        return _insert_entry(connection, tournament_id, user.id, **values)

    assert insert() is None
    assert insert() == f'uq_{WAITLIST}_open_user'
    assert insert(team_id=first_team) is None
    assert insert(team_id=second_team) is None
    assert insert(team_id=first_team) == f'uq_{WAITLIST}_open_team'
    assert (
        insert(team_id=first_team, closed_at=NOW, close_reason='left') is None
    )
    assert insert(team_id=generate_uuid7()) == f'fk_{WAITLIST}_team_id'
