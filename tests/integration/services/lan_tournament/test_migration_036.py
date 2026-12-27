"""
tests.integration.services.lan_tournament.test_migration_036
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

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
FORWARD = '036_match_rulings.sql'
ROLLBACK = 'rollback_036.sql'
PARTY_ID = PartyID('lan-party-2024-migration-036')
NOW = datetime(2026, 12, 26, 12, 0)

RULINGS = 'lan_tournament_match_rulings'
DISQUALIFICATIONS = 'lan_tournament_disqualifications'
THRESHOLDS = 'lan_tournament_load_party_thresholds'
NEW_TABLES = (RULINGS, DISQUALIFICATIONS, THRESHOLDS)
MATCHES = 'lan_tournament_matches'
EMPTY = {
    **{table: [[], [], []] for table in NEW_TABLES},
    MATCHES: [],
}


def _apply(connection, filename):
    sql = '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip() not in {'BEGIN;', 'COMMIT;'}
    )
    connection.exec_driver_sql(sql)


def _rows(connection, query, **params):
    return [tuple(row) for row in connection.execute(text(query), params)]


def _snapshot(connection):
    """Describe all that 036 adds: three tables and one match column."""
    columns = (
        'SELECT column_name, data_type, is_nullable, column_default '
        'FROM information_schema.columns WHERE table_name = :table '
        'AND table_schema = current_schema()'
    )
    constraints = (
        'SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint '
        'WHERE conrelid = to_regclass(:table) ORDER BY conname'
    )
    indexes = (
        'SELECT indexname, indexdef FROM pg_indexes '
        'WHERE tablename = :table AND schemaname = current_schema() '
        'ORDER BY indexname'
    )
    snapshot = {
        table: [
            _rows(connection, f'{columns} ORDER BY column_name', table=table),
            _rows(connection, constraints, table=table),
            _rows(connection, indexes, table=table),
        ]
        for table in NEW_TABLES
    }
    snapshot[MATCHES] = _rows(
        connection,
        f"{columns} AND column_name = 'confirmed_at'",
        table=MATCHES,
    )
    return snapshot


def _strip(connection):
    """Bring the schema back to what it was before 036.

    DDL is transactional: the caller's rollback restores the dbmodel schema.
    """
    for table in NEW_TABLES:
        connection.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
    connection.exec_driver_sql(
        f'ALTER TABLE {MATCHES} DROP COLUMN IF EXISTS confirmed_at'
    )
    assert _snapshot(connection) == EMPTY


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


def _insert_match(connection, tournament_id):
    match_id = generate_uuid7()
    _insert(
        connection,
        MATCHES,
        id=match_id,
        tournament_id=tournament_id,
        created_at=NOW,
    )
    return match_id


def _insert_ruling(
    connection, tournament_id, match_id, user_id, kind, **values
):
    return _insert(
        connection,
        RULINGS,
        id=generate_uuid7(),
        tournament_id=tournament_id,
        match_id=match_id,
        kind=kind,
        subject_name='Subject',
        created_at=NOW,
        created_by=user_id,
        **values,
    )


def _insert_disqualification(connection, tournament_id, user_id, **values):
    return _insert(
        connection,
        DISQUALIFICATIONS,
        id=generate_uuid7(),
        tournament_id=tournament_id,
        user_id=user_id,
        public_text='Cheating',
        created_at=NOW,
        created_by=user_id,
        **values,
    )


def _insert_thresholds(connection, user_id, party_id, yellow, red):
    return _insert(
        connection,
        THRESHOLDS,
        party_id=party_id,
        yellow_count=yellow,
        red_count=red,
        updated_at=NOW,
        updated_by=user_id,
    )


def _count(connection, table):
    return connection.execute(
        text(f'SELECT count(*) FROM {table}')  # noqa: S608
    ).scalar_one()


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
    brand = make_brand('migration036brand', 'Migration 036 Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Migration 036')


@pytest.fixture(scope='module')
def user(make_user):
    return make_user('Migration036User')


@pytest.fixture
def tournament_id(party):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Migration 036 Tournament {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
    ).unwrap()
    yield tournament.id
    db.session.rollback()
    db.session.execute(
        text('DELETE FROM lan_tournaments WHERE id = :id'),
        {'id': tournament.id},
    )
    db.session.commit()


def test_migration_matches_dbmodels(connection):
    from_dbmodels = _snapshot(connection)
    assert all(all(from_dbmodels[table]) for table in NEW_TABLES)
    assert from_dbmodels[MATCHES]

    _strip(connection)
    _apply(connection, FORWARD)

    assert _snapshot(connection) == from_dbmodels
    # 'c' is ON DELETE CASCADE, 'a' is NO ACTION.
    delete_rules = dict(
        _rows(
            connection,
            'SELECT conname, confdeltype::text FROM pg_constraint '
            "WHERE contype = 'f' AND conrelid IN ("
            'to_regclass(:rulings), to_regclass(:disqualifications), '
            'to_regclass(:thresholds))',
            rulings=RULINGS,
            disqualifications=DISQUALIFICATIONS,
            thresholds=THRESHOLDS,
        )
    )
    assert delete_rules == {
        f'fk_{RULINGS}_tournament_id': 'c',
        f'fk_{RULINGS}_match_id': 'c',
        f'fk_{RULINGS}_created_by': 'a',
        f'fk_{DISQUALIFICATIONS}_tournament_id': 'c',
        f'fk_{DISQUALIFICATIONS}_user_id': 'a',
    }


def test_migration_is_idempotent(connection, tournament_id, user):
    _strip(connection)
    match_id = _insert_match(connection, tournament_id)

    _apply(connection, FORWARD)
    first = _snapshot(connection)

    # No backfill.
    confirmed_at = text(f'SELECT confirmed_at FROM {MATCHES} WHERE id = :id')  # noqa: S608
    assert connection.execute(confirmed_at, {'id': match_id}).one() == (None,)
    connection.execute(
        text(f'UPDATE {MATCHES} SET confirmed_at = :now WHERE id = :id'),  # noqa: S608
        {'now': NOW, 'id': match_id},
    )

    def ruling(kind, **values):
        return _insert_ruling(
            connection, tournament_id, match_id, user.id, kind, **values
        )

    assert ruling('bogus') == f'ck_{RULINGS}_kind'
    assert ruling('dispute') is None
    assert ruling('dispute') == f'uq_{RULINGS}_open_dispute'
    # An open dispute does not block a decision, but only one is active.
    assert ruling('defwin') is None
    for kind in ('random_defwin', 'disqualification'):
        assert ruling(kind) == f'uq_{RULINGS}_active_decision'
    resolution_check = f'ck_{RULINGS}_resolution'
    assert ruling('defwin', closed_at=NOW) == resolution_check
    assert ruling('defwin', resolution='upheld') == resolution_check
    assert ruling('defwin', closed_at=NOW, resolution='x') == resolution_check
    for resolution in ('upheld', 'corrected', 'withdrawn', 'superseded'):
        for kind in ('dispute', 'defwin'):
            assert ruling(kind, closed_at=NOW, resolution=resolution) is None

    active = f'uq_{DISQUALIFICATIONS}_active'

    def disqualify(**values):
        return _insert_disqualification(
            connection, tournament_id, user.id, match_id=match_id, **values
        )

    assert disqualify() is None
    assert disqualify() == active
    assert disqualify(lifted_at=NOW, lifted_by=user.id) is None

    def thresholds(party_id, yellow, red):
        return _insert_thresholds(connection, user.id, party_id, yellow, red)

    assert thresholds('a', 0, 5) == f'ck_{THRESHOLDS}_yellow_min'
    assert thresholds('a', 5, 5) == f'ck_{THRESHOLDS}_order'
    assert thresholds('a', 1, 101) == f'ck_{THRESHOLDS}_red_max'
    assert thresholds('a', 1, 2) is None
    assert thresholds('b', 99, 100) is None

    counts = {table: _count(connection, table) for table in NEW_TABLES}

    _apply(connection, FORWARD)

    assert _snapshot(connection) == first
    assert {table: _count(connection, table) for table in NEW_TABLES} == counts
    assert connection.execute(confirmed_at, {'id': match_id}).one() == (NOW,)

    # A deleted match takes its rulings along, not the disqualifications.
    connection.execute(
        text(f'DELETE FROM {MATCHES} WHERE id = :id'),  # noqa: S608
        {'id': match_id},
    )
    assert _count(connection, RULINGS) == 0
    assert _count(connection, DISQUALIFICATIONS) == 2

    connection.execute(
        text('DELETE FROM lan_tournaments WHERE id = :id'),
        {'id': tournament_id},
    )
    assert _count(connection, DISQUALIFICATIONS) == 0


def test_rollback_refuses_open_dispute(connection, tournament_id, user):
    _strip(connection)
    _apply(connection, FORWARD)
    migrated = _snapshot(connection)
    match_id = _insert_match(connection, tournament_id)
    for kind in ('dispute', 'defwin'):
        assert (
            _insert_ruling(connection, tournament_id, match_id, user.id, kind)
            is None
        )

    savepoint = connection.begin_nested()
    with pytest.raises(DBAPIError, match='an open dispute exists'):
        _apply(connection, ROLLBACK)
    savepoint.rollback()

    assert _snapshot(connection) == migrated
    assert _count(connection, RULINGS) == 2

    # An active decision and a closed dispute do not stop the rollback.
    connection.execute(
        text(
            f'UPDATE {RULINGS} SET closed_at = :now, '  # noqa: S608
            "resolution = 'withdrawn' WHERE kind = 'dispute'"
        ),
        {'now': NOW},
    )
    _apply(connection, ROLLBACK)
    assert _snapshot(connection) == EMPTY

    _apply(connection, ROLLBACK)
    assert _snapshot(connection) == EMPTY
