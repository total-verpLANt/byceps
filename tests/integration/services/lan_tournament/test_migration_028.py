"""
tests.integration.services.lan_tournament.test_migration_028
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, UTC
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.lan_tournament import tournament_service
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/migrations'
)
FORWARD = '028_add_waitlist.sql'
ROLLBACK = 'rollback_028.sql'
FORWARD_034 = '034_add_team_waitlist_and_search.sql'
PARTY_ID = PartyID('lan-party-2024-migration-028')

TABLE = 'lan_tournament_waitlist_entries'
CONSTRAINTS = {
    f'{TABLE}_pkey',
    f'fk_{TABLE}_tournament_id',
    f'fk_{TABLE}_user_id',
    f'fk_{TABLE}_closed_by',
    f'fk_{TABLE}_prioritized_by',
    f'ck_{TABLE}_close_reason',
    f'ck_{TABLE}_closed_pair',
    f'ck_{TABLE}_prioritized_pair',
    f'ck_{TABLE}_skip_pair',
}
INDEXES = {
    f'{TABLE}_pkey',
    f'uq_{TABLE}_open_user',
    f'ix_{TABLE}_open',
}
# What 034 adds to the table; the dbmodel has both migrations.
CONSTRAINTS_034 = {f'fk_{TABLE}_team_id'}
INDEXES_034 = {f'uq_{TABLE}_open_team'}
COLUMN_COUNT = 11
NO_SCHEMA = {'columns': [], 'constraints': [], 'indexes': []}

CLOSED = {'closed_at': datetime(2026, 10, 20, tzinfo=UTC)}
PRIORITIZED_AT = {'prioritized_at': datetime(2026, 10, 20, tzinfo=UTC)}
SKIPPED_AT = {'last_skipped_at': datetime(2026, 10, 20, tzinfo=UTC)}


def _sql(filename):
    return '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip().upper() not in {'BEGIN;', 'COMMIT;'}
    )


def _assert_isolated_test_database():
    database = os.environ.get('POSTGRES_DB', 'byceps_test')
    assert db.engine.url.database == database
    assert database.startswith('byceps_test')


def _drop_table(connection):
    """Remove the table the dbmodel schema may have built."""
    connection.exec_driver_sql(f'DROP TABLE IF EXISTS {TABLE}')


def _schema(connection):
    """Describe the table, its constraints and its indexes as PostgreSQL does."""
    columns = connection.execute(
        text(
            'SELECT column_name, data_type, is_nullable, column_default '
            'FROM information_schema.columns '
            'WHERE table_schema = current_schema() AND table_name = :table '
            'ORDER BY column_name'
        ),
        {'table': TABLE},
    ).all()
    constraints = connection.execute(
        text(
            'SELECT conname, contype, pg_get_constraintdef(oid) '
            'FROM pg_constraint WHERE conrelid = to_regclass(:table) '
            'ORDER BY conname'
        ),
        {'table': TABLE},
    ).all()
    indexes = connection.execute(
        text(
            'SELECT indexname, indexdef FROM pg_indexes '
            'WHERE schemaname = current_schema() AND tablename = :table '
            'ORDER BY indexname'
        ),
        {'table': TABLE},
    ).all()
    return {
        'columns': [tuple(row) for row in columns],
        'constraints': [tuple(row) for row in constraints],
        'indexes': [tuple(row) for row in indexes],
    }


def _insert(connection, tournament_id, user_id, **overrides):
    """Return the violated constraint name, or `None` if the row took it."""
    values = {
        'id': generate_uuid7(),
        'tournament_id': tournament_id,
        'user_id': user_id,
        'created_at': datetime.now(UTC),
        **overrides,
    }
    columns = ', '.join(values)
    placeholders = ', '.join(f':{column}' for column in values)
    savepoint = connection.begin_nested()
    try:
        connection.execute(
            text(
                f'INSERT INTO {TABLE} ({columns}) VALUES ({placeholders})'  # noqa: S608
            ),
            values,
        )
    except IntegrityError as exc:
        savepoint.rollback()
        # psycopg keeps `constraint_name` on `.diag`, not on `orig`.
        return exc.orig.diag.constraint_name
    savepoint.commit()
    return None


def _count(connection):
    statement = text(f'SELECT COUNT(*) FROM {TABLE}')  # noqa: S608
    return connection.execute(statement).scalar_one()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('migration028brand', 'Migration 028 Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Migration 028')


@pytest.fixture(scope='module')
def waiting_user(make_user):
    return make_user('Migration028Waiter')


@pytest.fixture(scope='module')
def other_user(make_user):
    return make_user('Migration028Other')


@pytest.fixture
def tournament_id(party):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Migration 028 Tournament {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
    ).unwrap()
    yield tournament.id
    db.session.rollback()
    db.session.execute(
        text('DELETE FROM lan_tournaments WHERE id = :id'),
        {'id': tournament.id},
    )
    db.session.commit()


def test_migration_028_applies_twice_idempotently(tournament_id, waiting_user):
    db.session.close()
    _assert_isolated_test_database()

    # DDL is transactional: the rollback restores the dbmodel schema.
    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _drop_table(connection)
            assert _schema(connection) == NO_SCHEMA

            connection.exec_driver_sql(_sql(FORWARD))
            first = _schema(connection)
            assert {name for name, *_ in first['constraints']} == CONSTRAINTS
            assert {name for name, _ in first['indexes']} == INDEXES
            assert len(first['columns']) == COLUMN_COUNT

            assert _insert(connection, tournament_id, waiting_user.id) is None
            connection.exec_driver_sql(_sql(FORWARD))

            assert _schema(connection) == first
            assert _count(connection) == 1
        finally:
            transaction.rollback()


def test_migration_028_constraint_names_match_dbmodel():
    from byceps.services.lan_tournament.dbmodels.waitlist_entry import (
        DbTournamentWaitlistEntry,
    )

    table = DbTournamentWaitlistEntry.__table__
    assert table.name == TABLE

    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _drop_table(connection)
            table.create(connection)
            orm = _schema(connection)

            _drop_table(connection)
            connection.exec_driver_sql(_sql(FORWARD))
            connection.exec_driver_sql(_sql(FORWARD_034))
            migration = _schema(connection)

            declared_constraints = {c.name for c in table.constraints if c.name}
            declared_indexes = {index.name for index in table.indexes}
            assert declared_constraints <= {
                name for name, *_ in migration['constraints']
            }
            assert declared_indexes <= {
                name for name, _ in migration['indexes']
            }
            pkey = {f'{TABLE}_pkey'}
            assert (
                declared_constraints == (CONSTRAINTS | CONSTRAINTS_034) - pkey
            )
            assert declared_indexes == (INDEXES | INDEXES_034) - pkey

            # Names, definitions, column types and nullability, side by side.
            assert migration == orm
        finally:
            transaction.rollback()


def test_migration_028_rollback_drops_objects():
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _drop_table(connection)
            connection.exec_driver_sql(_sql(FORWARD))
            assert _schema(connection) != NO_SCHEMA

            connection.exec_driver_sql(_sql(ROLLBACK))
            assert _schema(connection) == NO_SCHEMA
            assert (
                connection.execute(
                    text('SELECT to_regclass(:table)'), {'table': TABLE}
                ).scalar_one()
                is None
            )

            # Referenced tables stay, and a second run is a no-op.
            connection.exec_driver_sql(_sql(ROLLBACK))
            for kept in ('lan_tournaments', 'users'):
                assert (
                    connection.execute(
                        text('SELECT to_regclass(:table)'), {'table': kept}
                    ).scalar_one()
                    is not None
                )
        finally:
            transaction.rollback()


def test_migration_028_enforces_pairs_and_one_open_entry_per_user(
    tournament_id, waiting_user, other_user
):
    db.session.close()
    _assert_isolated_test_database()

    user, other = waiting_user.id, other_user.id

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _drop_table(connection)
            connection.exec_driver_sql(_sql(FORWARD))

            def insert(user_id=user, **overrides):
                return _insert(connection, tournament_id, user_id, **overrides)

            def insert_closed(user_id=user, **overrides):
                values = {**CLOSED, 'close_reason': 'left', **overrides}
                return insert(user_id, **values)

            # One open entry per user and tournament, history unlimited.
            assert insert() is None
            assert insert() == f'uq_{TABLE}_open_user'
            assert insert(other) is None
            for reason in ('promoted', 'left', 'removed', 'joined', 'expired'):
                assert insert_closed(close_reason=reason) is None
            assert insert_closed(close_reason='bogus') == (
                f'ck_{TABLE}_close_reason'
            )
            connection.execute(
                text(
                    f'UPDATE {TABLE} SET closed_at = :at, '  # noqa: S608
                    "close_reason = 'left' WHERE tournament_id = :tournament "
                    'AND user_id = :user AND closed_at IS NULL'
                ),
                {
                    'at': CLOSED['closed_at'],
                    'tournament': tournament_id,
                    'user': user,
                },
            )
            assert insert() is None
            assert insert() == f'uq_{TABLE}_open_user'

            # Each optional column pair is both NULL or both set.
            assert insert_closed(closed_at=None) == f'ck_{TABLE}_closed_pair'
            assert insert(close_reason='left') == f'ck_{TABLE}_closed_pair'
            assert (
                insert_closed(**PRIORITIZED_AT)
                == f'ck_{TABLE}_prioritized_pair'
            )
            assert (
                insert_closed(prioritized_by=other)
                == f'ck_{TABLE}_prioritized_pair'
            )
            assert insert_closed(prioritized_by=other, **PRIORITIZED_AT) is None
            assert insert_closed(**SKIPPED_AT) == f'ck_{TABLE}_skip_pair'
            assert (
                insert_closed(last_skip_reason='no_ticket')
                == f'ck_{TABLE}_skip_pair'
            )
            assert (
                insert_closed(last_skip_reason='no_ticket', **SKIPPED_AT)
                is None
            )

            # Every reference is a named foreign key.
            unknown = generate_uuid7()
            assert insert_closed(unknown) == f'fk_{TABLE}_user_id'
            assert (
                _insert(
                    connection, unknown, user, **CLOSED, close_reason='left'
                )
                == f'fk_{TABLE}_tournament_id'
            )
            assert insert_closed(closed_by=unknown) == f'fk_{TABLE}_closed_by'
            assert (
                insert_closed(prioritized_by=unknown, **PRIORITIZED_AT)
                == f'fk_{TABLE}_prioritized_by'
            )
        finally:
            transaction.rollback()
