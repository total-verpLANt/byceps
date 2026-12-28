"""
tests.integration.services.lan_tournament.test_migration_038
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/migrations'
)
FORWARD = '038_projector_screens.sql'
ROLLBACK = 'rollback_038.sql'
NOW = datetime(2026, 12, 28, 12, 0)

TABLE = 'lan_tournament_projector_screens'
EMPTY = [[], [], []]


def _apply(connection, filename):
    sql = '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip() not in {'BEGIN;', 'COMMIT;'}
    )
    connection.exec_driver_sql(sql)


def _rows(connection, query):
    return [
        tuple(row) for row in connection.execute(text(query), {'table': TABLE})
    ]


def _snapshot(connection):
    """Describe the columns, constraints and indexes of the table."""
    return [
        _rows(
            connection,
            'SELECT column_name, data_type, is_nullable, column_default '
            'FROM information_schema.columns WHERE table_name = :table '
            'AND table_schema = current_schema() ORDER BY column_name',
        ),
        _rows(
            connection,
            'SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint '
            'WHERE conrelid = to_regclass(:table) ORDER BY conname',
        ),
        _rows(
            connection,
            'SELECT indexname, indexdef FROM pg_indexes '
            'WHERE tablename = :table AND schemaname = current_schema() '
            'ORDER BY indexname',
        ),
    ]


def _strip(connection):
    """Bring the schema back to what it was before 038.

    DDL is transactional: the caller's rollback restores the dbmodel schema.
    """
    connection.exec_driver_sql(f'DROP TABLE IF EXISTS {TABLE}')
    assert _snapshot(connection) == EMPTY


def _insert(connection, **overrides):
    """Return the violated constraint name, or `None` if the row took."""
    values = {
        'id': generate_uuid7(),
        'party_id': 'party-a',
        'slug': f'slug-{generate_uuid7()}',
        'name': f'Screen {generate_uuid7().hex[-12:]}',
        'mode': 'show',
        'views': '["now"]',
        'seconds_per_view': 15,
        'created_at': NOW,
        'updated_at': NOW,
        'updated_by': generate_uuid7(),
    } | overrides
    columns = ', '.join(values)
    placeholders = ', '.join(f':{column}' for column in values)
    savepoint = connection.begin_nested()
    try:
        connection.execute(
            text(f'INSERT INTO {TABLE} ({columns}) VALUES ({placeholders})'),  # noqa: S608
            values,
        )
    except IntegrityError as exc:
        savepoint.rollback()
        return exc.orig.diag.constraint_name
    savepoint.commit()
    return None


def _all_rows(connection):
    return _rows(connection, f'SELECT * FROM {TABLE} ORDER BY id')  # noqa: S608


@pytest.fixture
def connection():
    """Yield a connection whose DDL is undone afterwards."""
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


def test_forward_matches_the_dbmodel(connection):
    from_dbmodel = _snapshot(connection)
    assert all(from_dbmodel)

    _strip(connection)
    _apply(connection, FORWARD)

    assert _snapshot(connection) == from_dbmodel


def test_forward_twice_changes_nothing(connection):
    _strip(connection)
    _apply(connection, FORWARD)
    assert _insert(connection) is None
    snapshot = _snapshot(connection)
    rows = _all_rows(connection)

    _apply(connection, FORWARD)

    assert _snapshot(connection) == snapshot
    assert _all_rows(connection) == rows


def test_rollback_removes_the_table(connection):
    _strip(connection)
    _apply(connection, FORWARD)
    assert _insert(connection) is None

    _apply(connection, ROLLBACK)
    assert _snapshot(connection) == EMPTY

    _apply(connection, ROLLBACK)
    assert _snapshot(connection) == EMPTY


def test_checks_refuse_bad_rows(connection):
    _strip(connection)
    _apply(connection, FORWARD)

    def refused(**values):
        return _insert(connection, **values)

    for mode in ('show', 'matches', 'bracket'):
        assert refused(mode=mode) is None
    assert refused(mode='other') == f'ck_{TABLE}_mode'
    for seconds in (5, 120):
        assert refused(seconds_per_view=seconds) is None
    for seconds in (4, 121):
        assert refused(seconds_per_view=seconds) == f'ck_{TABLE}_seconds'
    for name in ('x', 'y' * 40):
        assert refused(name=name) is None
    for name in ('', 'z' * 41):
        assert refused(name=name) == f'ck_{TABLE}_name'
    assert refused(revision=0) == f'ck_{TABLE}_revision'

    assert refused(slug='halle', name='Halle') is None
    assert refused(slug='halle') == f'uq_{TABLE}_slug'
    assert refused(name='hALLE') == f'uq_{TABLE}_name'
    assert refused(party_id='party-b', slug='halle', name='Halle') is None
