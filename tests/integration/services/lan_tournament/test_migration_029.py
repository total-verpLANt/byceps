"""
tests.integration.services.lan_tournament.test_migration_029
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
FORWARD = '029_add_substitutions.sql'
ROLLBACK = 'rollback_029.sql'
PARTY_ID = PartyID('lan-party-2024-migration-029')

TABLE = 'lan_tournament_substitutions'
CONSTRAINTS = {
    f'{TABLE}_pkey',
    f'fk_{TABLE}_tournament_id',
    f'fk_{TABLE}_outgoing_user_id',
    f'fk_{TABLE}_candidate_user_id',
    f'fk_{TABLE}_requested_by',
    f'fk_{TABLE}_reviewed_by',
    f'fk_{TABLE}_returned_by',
    f'ck_{TABLE}_status',
    f'ck_{TABLE}_source',
}
INDEXES = {
    f'{TABLE}_pkey',
    f'uq_{TABLE}_open_slot',
    f'ix_{TABLE}_tournament_id',
    f'ix_{TABLE}_team_id',
    f'ix_{TABLE}_candidate_user_id',
}
COLUMN_COUNT = 22
NO_SCHEMA = {'columns': [], 'constraints': [], 'indexes': []}

OPEN_STATUSES = ('requested', 'accepted', 'active')
CLOSED_STATUSES = ('declined', 'rejected', 'returned', 'cancelled')
SOURCES = ('request', 'admin_direct')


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


def _insert(connection, tournament_id, outgoing, candidate, **overrides):
    """Return the violated constraint name, or `None` if the row took it."""
    values = {
        'id': generate_uuid7(),
        'tournament_id': tournament_id,
        'team_id': generate_uuid7(),
        'outgoing_participant_id': generate_uuid7(),
        'outgoing_user_id': outgoing,
        'candidate_user_id': candidate,
        'status': 'requested',
        'source': 'request',
        'requested_by': outgoing,
        'requested_at': datetime.now(UTC),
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
        # psycopg keeps `constraint_name` on `.diag`, not on `orig`. A NOT
        # NULL violation has none: name the column, so it never reads as
        # an accepted row.
        diag = exc.orig.diag
        return diag.constraint_name or f'not-null:{diag.column_name}'
    savepoint.commit()
    return None


def _count(connection):
    statement = text(f'SELECT COUNT(*) FROM {TABLE}')  # noqa: S608
    return connection.execute(statement).scalar_one()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('migration029brand', 'Migration 029 Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Migration 029')


@pytest.fixture(scope='module')
def outgoing_user(make_user):
    return make_user('Migration029Outgoing')


@pytest.fixture(scope='module')
def candidate_user(make_user):
    return make_user('Migration029Candidate')


@pytest.fixture
def tournament_id(party):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Migration 029 Tournament {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
    ).unwrap()
    yield tournament.id
    db.session.rollback()
    db.session.execute(
        text('DELETE FROM lan_tournaments WHERE id = :id'),
        {'id': tournament.id},
    )
    db.session.commit()


def test_migration_029_applies_twice_idempotently(
    tournament_id, outgoing_user, candidate_user
):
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

            assert (
                _insert(
                    connection,
                    tournament_id,
                    outgoing_user.id,
                    candidate_user.id,
                )
                is None
            )
            connection.exec_driver_sql(_sql(FORWARD))

            assert _schema(connection) == first
            assert _count(connection) == 1
        finally:
            transaction.rollback()


def test_migration_029_constraint_names_match_dbmodel():
    from byceps.services.lan_tournament.dbmodels.substitution import (
        DbTournamentSubstitution,
    )

    table = DbTournamentSubstitution.__table__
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
            migration = _schema(connection)

            declared_constraints = {c.name for c in table.constraints if c.name}
            declared_indexes = {index.name for index in table.indexes}
            assert declared_constraints <= {
                name for name, *_ in migration['constraints']
            }
            assert declared_indexes <= {
                name for name, _ in migration['indexes']
            }
            assert declared_constraints == CONSTRAINTS - {f'{TABLE}_pkey'}
            assert declared_indexes == INDEXES - {f'{TABLE}_pkey'}

            # Names, definitions, column types and nullability, side by side.
            assert migration == orm
        finally:
            transaction.rollback()


def test_migration_029_rollback_drops_objects():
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


def test_migration_029_enforces_checks_foreign_keys_and_one_open_slot(
    tournament_id, outgoing_user, candidate_user
):
    db.session.close()
    _assert_isolated_test_database()

    outgoing, candidate = outgoing_user.id, candidate_user.id

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _drop_table(connection)
            connection.exec_driver_sql(_sql(FORWARD))

            def insert(**overrides):
                return _insert(
                    connection, tournament_id, outgoing, candidate, **overrides
                )

            # Status and source take exactly the specified values.
            for status in OPEN_STATUSES + CLOSED_STATUSES:
                assert insert(status=status) is None
            assert insert(status='bogus') == f'ck_{TABLE}_status'
            assert insert(status='ACTIVE') == f'ck_{TABLE}_status'
            for source in SOURCES:
                assert insert(source=source) is None
            assert insert(source='bogus') == f'ck_{TABLE}_source'

            # One open substitution per outgoing participant, history
            # unlimited.
            participant = generate_uuid7()
            assert insert(outgoing_participant_id=participant) is None
            for status in OPEN_STATUSES:
                assert (
                    insert(outgoing_participant_id=participant, status=status)
                    == f'uq_{TABLE}_open_slot'
                )
            for status in CLOSED_STATUSES * 2:
                assert (
                    insert(outgoing_participant_id=participant, status=status)
                    is None
                )
            assert insert() is None

            # Closing the open row frees the slot, and a new one takes it.
            def close(status):
                connection.execute(
                    text(
                        f'UPDATE {TABLE} SET status = :status '  # noqa: S608
                        'WHERE outgoing_participant_id = :participant '
                        "AND status IN ('requested', 'accepted', 'active')"
                    ),
                    {'status': status, 'participant': participant},
                )

            close('declined')
            assert (
                insert(outgoing_participant_id=participant, status='accepted')
                is None
            )
            assert (
                insert(outgoing_participant_id=participant, status='active')
                == f'uq_{TABLE}_open_slot'
            )
            close('returned')
            assert (
                insert(outgoing_participant_id=participant, status='active')
                is None
            )

            # Every reference is a named foreign key.
            unknown = generate_uuid7()
            assert (
                _insert(connection, unknown, outgoing, candidate)
                == f'fk_{TABLE}_tournament_id'
            )
            assert (
                insert(outgoing_user_id=unknown)
                == f'fk_{TABLE}_outgoing_user_id'
            )
            assert (
                insert(candidate_user_id=unknown)
                == f'fk_{TABLE}_candidate_user_id'
            )
            assert insert(requested_by=unknown) == f'fk_{TABLE}_requested_by'
            assert insert(reviewed_by=unknown) == f'fk_{TABLE}_reviewed_by'
            assert insert(returned_by=unknown) == f'fk_{TABLE}_returned_by'
            assert insert(reviewed_by=candidate, returned_by=outgoing) is None
        finally:
            transaction.rollback()


def test_migration_029_keeps_ids_free_and_defaults_the_captain_flag(
    tournament_id, outgoing_user, candidate_user
):
    db.session.close()
    _assert_isolated_test_database()

    outgoing, candidate = outgoing_user.id, candidate_user.id

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _drop_table(connection)
            connection.exec_driver_sql(_sql(FORWARD))

            def flag(row_id):
                statement = text(
                    'SELECT outgoing_was_captain '  # noqa: S608
                    f'FROM {TABLE} WHERE id = :id'
                )
                return connection.execute(
                    statement, {'id': row_id}
                ).scalar_one()

            # The ids of rows that may be hard-deleted later carry no FK.
            row_id = generate_uuid7()
            assert (
                _insert(
                    connection,
                    tournament_id,
                    outgoing,
                    candidate,
                    id=row_id,
                    team_id=generate_uuid7(),
                    outgoing_participant_id=generate_uuid7(),
                    candidate_previous_team_id=generate_uuid7(),
                    substitute_participant_id=generate_uuid7(),
                )
                is None
            )
            assert flag(row_id) is False

            row_id = generate_uuid7()
            assert (
                _insert(
                    connection,
                    tournament_id,
                    outgoing,
                    candidate,
                    id=row_id,
                    outgoing_was_captain=True,
                )
                is None
            )
            assert flag(row_id) is True
        finally:
            transaction.rollback()
