"""
tests.integration.services.lan_tournament.test_migration_039
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from byceps.database import db
from byceps.services.lan_tournament.dbmodels import DbTmt2Session
from byceps.services.lan_tournament.models.tmt2 import (
    OPEN_STATES,
    SimAnswer,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2State,
)
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/migrations'
)
FORWARD = '039_add_tmt2_match_automation.sql'
ROLLBACK = 'rollback_039.sql'
NOW = datetime(2026, 12, 30, 12, 0)

PREFIX = 'lan_tournament_tmt2_'
SETTINGS = f'{PREFIX}party_settings'
SESSIONS = f'{PREFIX}sessions'
TABLES = (
    SETTINGS,
    f'{PREFIX}health',
    SESSIONS,
    f'{PREFIX}events',
    f'{PREFIX}sim_matches',
)
OPEN_INDEX = f'uq_{SESSIONS}_open'


def _apply(connection, filename):
    sql = '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip() not in {'BEGIN;', 'COMMIT;'}
    )
    connection.exec_driver_sql(sql)


def _rows(connection, query, table):
    return [
        tuple(row) for row in connection.execute(text(query), {'table': table})
    ]


def _describe(connection, table):
    """Describe the columns, constraints and indexes of a table."""
    return [
        _rows(
            connection,
            'SELECT column_name, data_type, is_nullable, column_default '
            'FROM information_schema.columns WHERE table_name = :table '
            'AND table_schema = current_schema() ORDER BY column_name',
            table,
        ),
        _rows(
            connection,
            'SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint '
            'WHERE conrelid = to_regclass(:table) ORDER BY conname',
            table,
        ),
        _rows(
            connection,
            'SELECT indexname, indexdef FROM pg_indexes '
            'WHERE tablename = :table AND schemaname = current_schema() '
            'ORDER BY indexname',
            table,
        ),
    ]


def _snapshot(connection):
    return {table: _describe(connection, table) for table in TABLES}


EMPTY = {table: [[], [], []] for table in TABLES}


def _strip(connection):
    """Bring the schema back to what it was before 039.

    DDL is transactional: the caller's rollback restores the dbmodel schema.
    """
    for table in TABLES:
        connection.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
    assert _snapshot(connection) == EMPTY


def _insert(connection, table, values):
    """Return the violated constraint name, or `None` if the row took."""
    columns = ', '.join(values)
    placeholders = ', '.join(f':{column}' for column in values)
    savepoint = connection.begin_nested()
    try:
        connection.execute(
            text(f'INSERT INTO {table} ({columns}) VALUES ({placeholders})'),  # noqa: S608
            values,
        )
    except IntegrityError as exc:
        savepoint.rollback()
        return exc.orig.diag.constraint_name
    savepoint.commit()
    return None


def _insert_session(connection, **overrides):
    values = {
        'id': generate_uuid7(),
        'party_id': 'party-a',
        'tournament_id': generate_uuid7(),
        'match_id': generate_uuid7(),
        'pairing_generation': 1,
        'contestant_a_id': generate_uuid7(),
        'contestant_b_id': generate_uuid7(),
        'mode': 'TMT2',
        'state': 'VETO',
        'best_of': 1,
        'map_pool': '["de_nuke"]',
        'start_side': 'a',
        'created_at': NOW,
        'updated_at': NOW,
    } | overrides
    return _insert(connection, SESSIONS, values)


def _insert_settings(connection, **overrides):
    values = {
        'party_id': f'party-{generate_uuid7()}',
        'mode': 'SIMULATOR',
        'bot_user_id': generate_uuid7(),
        'updated_at': NOW,
        'updated_by': generate_uuid7(),
    } | overrides
    return _insert(connection, SETTINGS, values)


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


@pytest.fixture
def migrated(connection):
    """Yield a connection with the schema as the migration builds it."""
    _strip(connection)
    _apply(connection, FORWARD)
    return connection


def test_migration_equals_dbmodels(connection):
    from_dbmodels = _snapshot(connection)
    assert all(all(description) for description in from_dbmodels.values())

    _strip(connection)
    _apply(connection, FORWARD)

    assert _snapshot(connection) == from_dbmodels


def test_migration_is_idempotent(migrated):
    assert _insert_session(migrated) is None
    snapshot = _snapshot(migrated)
    count = text(f'SELECT count(*) FROM {SESSIONS}')  # noqa: S608
    assert migrated.scalar(count) == 1

    _apply(migrated, FORWARD)

    assert _snapshot(migrated) == snapshot
    assert migrated.scalar(count) == 1


def test_rollback_removes_the_tables(migrated):
    assert _insert_session(migrated) is None

    _apply(migrated, ROLLBACK)
    assert _snapshot(migrated) == EMPTY

    _apply(migrated, ROLLBACK)
    assert _snapshot(migrated) == EMPTY


def test_second_open_session_is_refused(migrated):
    match_id = generate_uuid7()
    assert _insert_session(migrated, match_id=match_id) is None

    for state in sorted(OPEN_STATES):
        values = {
            'match_id': match_id,
            'state': state,
            'tmt_match_id': 'tmt',
            'server_ip': '10.0.0.1',
            'server_port': 27015,
        }
        assert _insert_session(migrated, **values) == OPEN_INDEX, state

    for _ in range(2):
        assert (
            _insert_session(migrated, match_id=match_id, state='CLOSED') is None
        )


def test_orm_session_takes_its_defaults(migrated):
    session_id = generate_uuid7()
    session = DbTmt2Session(
        session_id,
        'party-a',
        generate_uuid7(),
        generate_uuid7(),
        1,
        generate_uuid7(),
        generate_uuid7(),
        Tmt2Mode.SIMULATOR,
        Tmt2State.VETO,
        3,
        ['de_nuke', 'de_inferno'],
        'a',
        NOW,
    )
    with Session(bind=migrated) as orm_session:
        orm_session.add(session)
        orm_session.flush()

    columns = 'revision, attempts, release_pending, steps, maps, updated_at'
    query = f'SELECT {columns} FROM {SESSIONS} WHERE id = :id'  # noqa: S608
    row = migrated.execute(text(query), {'id': session_id}).one()
    assert tuple(row) == (1, 0, False, [], [], NOW)


def test_checks_of_the_sessions(migrated):
    def refused(**values):
        return _insert_session(migrated, **values)

    server = {
        'tmt_match_id': 'tmt',
        'server_ip': '10.0.0.1',
        'server_port': 27015,
    }
    for state in Tmt2State:
        assert refused(state=state, **server) is None, state
    assert refused(state='OTHER') == f'ck_{SESSIONS}_state'

    for problem in Tmt2Problem:
        assert refused(problem=problem) is None, problem
    assert refused(problem='OTHER') == f'ck_{SESSIONS}_problem'

    for port in (1, 65535):
        assert refused(server_port=port) is None
    for port in (0, 65536):
        assert refused(server_port=port) == f'ck_{SESSIONS}_port'

    for state in ('ASSIGNED', 'LIVE'):
        assert refused(state=state, **server) is None
        for column in server:
            values = server | {column: None}
            assert refused(state=state, **values) == f'ck_{SESSIONS}_assigned'


def test_checks_of_the_settings(migrated):
    def refused(**values):
        return _insert_settings(migrated, **values)

    connection_check = f'ck_{SETTINGS}_connection'
    url = 'http://tmt2.example:8080'

    assert refused() is None
    assert refused(mode='TMT2', base_url=url, access_token='x') is None
    assert refused(mode='TMT2') == connection_check
    assert refused(mode='TMT2', base_url=url) == connection_check
    assert refused(mode='TMT2', access_token='x') == connection_check
    assert refused(mode='OTHER') == f'ck_{SETTINGS}_mode'

    for answer in SimAnswer:
        assert refused(sim_answer=answer) is None, answer
    assert refused(sim_answer='OTHER') == f'ck_{SETTINGS}_sim_answer'

    for count in (0, 32):
        assert refused(sim_server_count=count) is None
    for count in (-1, 33):
        assert (
            refused(sim_server_count=count) == f'ck_{SETTINGS}_sim_server_count'
        )
