"""
tests.integration.services.lan_tournament.test_migration_030
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, UTC
import importlib
import os
from pathlib import Path
from typing import Any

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
FORWARD = '030_add_coin_system.sql'
ROLLBACK = 'rollback_030.sql'
PARTY_ID = PartyID('lan-party-2024-migration-030')

SETTINGS = 'lan_tournament_party_coin_settings'
ACCOUNTS = 'lan_tournament_coin_accounts'
ADJUSTMENTS = 'lan_tournament_coin_adjustments'
TOURNAMENTS = 'lan_tournaments'
PARTICIPANTS = 'lan_tournament_participants'
NEW_TABLES = (SETTINGS, ACCOUNTS, ADJUSTMENTS)
ALTERED_TABLES = (TOURNAMENTS, PARTICIPANTS)
TABLES = NEW_TABLES + ALTERED_TABLES

TIMESTAMPTZ = 'timestamp with time zone'
ADJUSTMENTS_INDEX = 'ix_lan_tournament_coin_adjustments_party_user'
NOW = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)

# What 030 creates, as PostgreSQL reports it (plan section 10): per table the
# columns `(name, type, nullable, default)`, the constraints
# `name: (type, definition)` and the index names. The two altered tables
# list only what 030 adds to them.
SPEC: dict[str, dict[str, Any]] = {
    SETTINGS: {
        'columns': [
            ('default_coins', 'integer', 'NO', '0'),
            ('enabled', 'boolean', 'NO', 'false'),
            ('party_id', 'text', 'NO', None),
            ('revision', 'integer', 'NO', '0'),
            ('updated_at', TIMESTAMPTZ, 'NO', None),
            ('updated_by', 'uuid', 'YES', None),
        ],
        'constraints': {
            f'{SETTINGS}_pkey': ('p', 'PRIMARY KEY (party_id)'),
            f'fk_{SETTINGS}_updated_by': (
                'f',
                'FOREIGN KEY (updated_by) REFERENCES users(id)',
            ),
            f'ck_{SETTINGS}_default_coins': (
                'c',
                'CHECK (((default_coins >= 0) AND (default_coins <= 10000)))',
            ),
        },
        'indexes': {f'{SETTINGS}_pkey'},
    },
    ACCOUNTS: {
        'columns': [
            ('adjustment', 'integer', 'NO', '0'),
            ('party_id', 'text', 'NO', None),
            ('user_id', 'uuid', 'NO', None),
        ],
        'constraints': {
            f'pk_{ACCOUNTS}': ('p', 'PRIMARY KEY (party_id, user_id)'),
            f'fk_{ACCOUNTS}_user_id': (
                'f',
                'FOREIGN KEY (user_id) REFERENCES users(id)',
            ),
            f'ck_{ACCOUNTS}_adjustment': (
                'c',
                (
                    "CHECK (((adjustment >= '-10000'::integer)"
                    ' AND (adjustment <= 10000)))'
                ),
            ),
        },
        'indexes': {f'pk_{ACCOUNTS}'},
    },
    ADJUSTMENTS: {
        'columns': [
            ('created_at', TIMESTAMPTZ, 'NO', None),
            ('delta', 'integer', 'NO', None),
            ('id', 'uuid', 'NO', None),
            ('initiator_id', 'uuid', 'NO', None),
            ('party_id', 'text', 'NO', None),
            ('reason', 'text', 'NO', None),
            ('user_id', 'uuid', 'NO', None),
        ],
        'constraints': {
            f'{ADJUSTMENTS}_pkey': ('p', 'PRIMARY KEY (id)'),
            f'fk_{ADJUSTMENTS}_user_id': (
                'f',
                'FOREIGN KEY (user_id) REFERENCES users(id)',
            ),
            f'fk_{ADJUSTMENTS}_initiator_id': (
                'f',
                'FOREIGN KEY (initiator_id) REFERENCES users(id)',
            ),
            f'ck_{ADJUSTMENTS}_delta': ('c', 'CHECK ((delta <> 0))'),
        },
        'indexes': {f'{ADJUSTMENTS}_pkey', ADJUSTMENTS_INDEX},
    },
    TOURNAMENTS: {
        'columns': [('coin_cost', 'integer', 'NO', '0')],
        'constraints': {
            'ck_lan_tournaments_coin_cost_range': (
                'c',
                'CHECK (((coin_cost >= 0) AND (coin_cost <= 10000)))',
            ),
        },
        'indexes': set(),
    },
    PARTICIPANTS: {
        'columns': [
            ('coin_cost_bound', 'integer', 'NO', '0'),
            ('coin_overbook_reason', 'text', 'YES', None),
            ('coin_overbooked_at', TIMESTAMPTZ, 'YES', None),
            ('coin_overbooked_by', 'uuid', 'YES', None),
        ],
        'constraints': {
            'fk_lan_tournament_participants_coin_overbooked_by': (
                'f',
                'FOREIGN KEY (coin_overbooked_by) REFERENCES users(id)',
            ),
            'ck_lan_tournament_participants_coin_cost_bound': (
                'c',
                'CHECK ((coin_cost_bound >= 0))',
            ),
        },
        'indexes': set(),
    },
}
COIN_COLUMNS = {
    table: {name for name, *_ in SPEC[table]['columns']}
    for table in ALTERED_TABLES
}
DBMODELS = {
    TOURNAMENTS: ('tournament', 'DbTournament'),
    PARTICIPANTS: ('participant', 'DbTournamentParticipant'),
    SETTINGS: ('coin', 'DbPartyCoinSettings'),
    ACCOUNTS: ('coin', 'DbCoinAccount'),
    ADJUSTMENTS: ('coin', 'DbCoinAdjustment'),
}

NO_SCHEMA: dict[str, list[Any]] = {
    'columns': [],
    'constraints': [],
    'indexes': [],
}
EMPTY = {table: NO_SCHEMA for table in TABLES}

# One piece of 030 missing from a fully applied schema, to be put back.
PARTLY_APPLIED = {
    'settings-table': f'DROP TABLE {SETTINGS}',
    'accounts-table': f'DROP TABLE {ACCOUNTS}',
    'adjustments-table': f'DROP TABLE {ADJUSTMENTS}',
    'adjustments-index': f'DROP INDEX {ADJUSTMENTS_INDEX}',
    'coin-cost-column': f'ALTER TABLE {TOURNAMENTS} DROP COLUMN coin_cost',
    'coin-cost-check': (
        f'ALTER TABLE {TOURNAMENTS} '
        'DROP CONSTRAINT ck_lan_tournaments_coin_cost_range'
    ),
    'bound-column': f'ALTER TABLE {PARTICIPANTS} DROP COLUMN coin_cost_bound',
    'overbooked-at-column': (
        f'ALTER TABLE {PARTICIPANTS} DROP COLUMN coin_overbooked_at'
    ),
    'overbooked-by-column': (
        f'ALTER TABLE {PARTICIPANTS} DROP COLUMN coin_overbooked_by'
    ),
    'overbook-reason-column': (
        f'ALTER TABLE {PARTICIPANTS} DROP COLUMN coin_overbook_reason'
    ),
    'bound-check': (
        f'ALTER TABLE {PARTICIPANTS} '
        'DROP CONSTRAINT ck_lan_tournament_participants_coin_cost_bound'
    ),
    'overbooked-by-fk': (
        f'ALTER TABLE {PARTICIPANTS} '
        'DROP CONSTRAINT fk_lan_tournament_participants_coin_overbooked_by'
    ),
}


def _sql(filename):
    return '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip().upper() not in {'BEGIN;', 'COMMIT;'}
    )


def _apply(connection, filename):
    connection.exec_driver_sql(_sql(filename))


def _assert_isolated_test_database():
    database = os.environ.get('POSTGRES_DB', 'byceps_test')
    assert db.engine.url.database == database
    assert database.startswith('byceps_test')


def _schema(connection, table):
    """Describe the table, its constraints and its indexes as PostgreSQL does.

    For an altered table, only what 030 adds.
    """
    columns = connection.execute(
        text(
            'SELECT column_name, data_type, is_nullable, column_default '
            'FROM information_schema.columns '
            'WHERE table_schema = current_schema() AND table_name = :table '
            'ORDER BY column_name'
        ),
        {'table': table},
    ).all()
    constraints = connection.execute(
        text(
            'SELECT conname, contype, pg_get_constraintdef(oid) '
            'FROM pg_constraint WHERE conrelid = to_regclass(:table) '
            'ORDER BY conname'
        ),
        {'table': table},
    ).all()
    indexes = connection.execute(
        text(
            'SELECT indexname, indexdef FROM pg_indexes '
            'WHERE schemaname = current_schema() AND tablename = :table '
            'ORDER BY indexname'
        ),
        {'table': table},
    ).all()
    schema = {
        'columns': [tuple(row) for row in columns],
        'constraints': [tuple(row) for row in constraints],
        'indexes': [tuple(row) for row in indexes],
    }
    if table in ALTERED_TABLES:
        schema = {
            'columns': [
                row
                for row in schema['columns']
                if row[0] in COIN_COLUMNS[table]
            ],
            'constraints': [
                row
                for row in schema['constraints']
                if row[0] in SPEC[table]['constraints']
            ],
            'indexes': [],
        }
    return schema


def _snapshot(connection):
    return {table: _schema(connection, table) for table in TABLES}


def _strip(connection):
    """Bring the schema back to what it was before 030.

    DDL is transactional: the caller's rollback restores the dbmodel schema.
    """
    for table in NEW_TABLES:
        connection.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
    connection.exec_driver_sql(
        f'ALTER TABLE {TOURNAMENTS} '
        'DROP CONSTRAINT IF EXISTS ck_lan_tournaments_coin_cost_range, '
        'DROP COLUMN IF EXISTS coin_cost'
    )
    connection.exec_driver_sql(
        f'ALTER TABLE {PARTICIPANTS} '
        'DROP CONSTRAINT IF EXISTS '
        'ck_lan_tournament_participants_coin_cost_bound, '
        'DROP CONSTRAINT IF EXISTS '
        'fk_lan_tournament_participants_coin_overbooked_by, '
        'DROP COLUMN IF EXISTS coin_cost_bound, '
        'DROP COLUMN IF EXISTS coin_overbooked_at, '
        'DROP COLUMN IF EXISTS coin_overbooked_by, '
        'DROP COLUMN IF EXISTS coin_overbook_reason'
    )
    assert _snapshot(connection) == EMPTY


def _run(connection, statement, **params):
    """Return the violated constraint name, or `None` if the statement took."""
    savepoint = connection.begin_nested()
    try:
        connection.execute(text(statement), params)
    except IntegrityError as exc:
        savepoint.rollback()
        # psycopg keeps `constraint_name` on `.diag`, not on `orig`. A NOT
        # NULL violation has none: name the column, so it never reads as
        # an accepted row.
        diag = exc.orig.diag
        return diag.constraint_name or f'not-null:{diag.column_name}'
    savepoint.commit()
    return None


def _insert(connection, table, **values):
    columns = ', '.join(values)
    placeholders = ', '.join(f':{column}' for column in values)
    return _run(
        connection,
        f'INSERT INTO {table} ({columns}) VALUES ({placeholders})',  # noqa: S608
        **values,
    )


def _set_value(connection, table, row_id, column, value):
    return _run(
        connection,
        f'UPDATE {table} SET {column} = :value WHERE id = :id',  # noqa: S608
        value=value,
        id=row_id,
    )


def _party():
    return f'coin-party-{generate_uuid7()}'


def _scalar(connection, statement, **params):
    return connection.execute(text(statement), params).scalar_one()


def _row(connection, table, row_id):
    return _scalar(
        connection,
        f'SELECT to_jsonb(t) FROM {table} t WHERE id = :id',  # noqa: S608
        id=row_id,
    )


def _rows(connection, table):
    statement = text(
        f'SELECT to_jsonb(t) FROM {table} t ORDER BY to_jsonb(t)::text'  # noqa: S608
    )
    return connection.execute(statement).scalars().all()


def _data(connection, tournament_id, participant_id):
    return {
        TOURNAMENTS: _row(connection, TOURNAMENTS, tournament_id),
        PARTICIPANTS: _row(connection, PARTICIPANTS, participant_id),
        **{table: _rows(connection, table) for table in NEW_TABLES},
    }


def _add_participant(connection, tournament_id, user_id):
    """Add a participant the way the application did before 030."""
    participant_id = generate_uuid7()
    connection.execute(
        text(
            'INSERT INTO lan_tournament_participants '
            '(id, user_id, tournament_id, substitute_player, created_at) '
            'VALUES (:id, :user_id, :tournament_id, FALSE, :created_at)'
        ),
        {
            'id': participant_id,
            'user_id': user_id,
            'tournament_id': tournament_id,
            'created_at': datetime(2026, 10, 21, 12, 0),
        },
    )
    return participant_id


def _seed_coin_data(connection, tournament_id, participant_id, user, other):
    """Write a non-default value into every coin column and table."""
    connection.execute(
        text('UPDATE lan_tournaments SET coin_cost = 250 WHERE id = :id'),
        {'id': tournament_id},
    )
    connection.execute(
        text(
            'UPDATE lan_tournament_participants SET coin_cost_bound = 100, '
            'coin_overbooked_at = :at, coin_overbooked_by = :by, '
            "coin_overbook_reason = 'seeded' WHERE id = :id"
        ),
        {'id': participant_id, 'at': NOW, 'by': other},
    )
    party = _party()
    assert (
        _insert(
            connection,
            SETTINGS,
            party_id=party,
            enabled=True,
            default_coins=300,
            revision=4,
            updated_at=NOW,
            updated_by=other,
        )
        is None
    )
    assert (
        _insert(
            connection, ACCOUNTS, party_id=party, user_id=user, adjustment=7
        )
        is None
    )
    assert (
        _insert(
            connection,
            ADJUSTMENTS,
            id=generate_uuid7(),
            party_id=party,
            user_id=user,
            delta=7,
            reason='seeded',
            initiator_id=other,
            created_at=NOW,
        )
        is None
    )


def _dbmodel_table(table):
    """Return the dbmodel table of `table`."""
    module_name, class_name = DBMODELS[table]
    module = importlib.import_module(
        f'byceps.services.lan_tournament.dbmodels.{module_name}'
    )
    model_table = getattr(module, class_name).__table__
    assert model_table.name == table
    return model_table


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('migration030brand', 'Migration 030 Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Migration 030')


@pytest.fixture(scope='module')
def participant_user(make_user):
    return make_user('Migration030Participant')


@pytest.fixture(scope='module')
def other_user(make_user):
    return make_user('Migration030Other')


@pytest.fixture
def tournament_id(party):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Migration 030 Tournament {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
    ).unwrap()
    yield tournament.id
    db.session.rollback()
    db.session.execute(
        text('DELETE FROM lan_tournaments WHERE id = :id'),
        {'id': tournament.id},
    )
    db.session.commit()


def test_migration_030_applies_twice_idempotently(
    tournament_id, participant_user, other_user
):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            participant_id = _add_participant(
                connection, tournament_id, participant_user.id
            )
            tournament_before = _row(connection, TOURNAMENTS, tournament_id)
            participant_before = _row(connection, PARTICIPANTS, participant_id)

            _apply(connection, FORWARD)
            first = _snapshot(connection)
            for table in TABLES:
                assert first[table] != NO_SCHEMA, table

            # Existing rows keep their data and take the defaults.
            assert _row(connection, TOURNAMENTS, tournament_id) == {
                **tournament_before,
                'coin_cost': 0,
            }
            assert _row(connection, PARTICIPANTS, participant_id) == {
                **participant_before,
                'coin_cost_bound': 0,
                'coin_overbooked_at': None,
                'coin_overbooked_by': None,
                'coin_overbook_reason': None,
            }

            # A second run neither resets a value nor drops a row.
            _seed_coin_data(
                connection,
                tournament_id,
                participant_id,
                participant_user.id,
                other_user.id,
            )
            data = _data(connection, tournament_id, participant_id)
            assert data[TOURNAMENTS]['coin_cost'] == 250
            assert data[PARTICIPANTS]['coin_cost_bound'] == 100
            assert all(len(data[table]) == 1 for table in NEW_TABLES)

            _apply(connection, FORWARD)

            assert _snapshot(connection) == first
            assert _data(connection, tournament_id, participant_id) == data
        finally:
            transaction.rollback()


@pytest.mark.parametrize('piece', PARTLY_APPLIED)
def test_migration_030_completes_a_partly_applied_schema(
    piece, tournament_id, participant_user, other_user
):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            participant_id = _add_participant(
                connection, tournament_id, participant_user.id
            )
            _apply(connection, FORWARD)
            full = _snapshot(connection)

            connection.exec_driver_sql(PARTLY_APPLIED[piece])
            assert _snapshot(connection) != full

            _apply(connection, FORWARD)
            assert _snapshot(connection) == full
            assert _row(connection, PARTICIPANTS, participant_id)
        finally:
            transaction.rollback()


def test_migration_030_guards_are_scoped_to_their_table():
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            # Same-named constraints on other tables must not suppress ours.
            connection.exec_driver_sql(
                'CREATE TABLE coin_constraint_decoy_tournament ('
                'coin_cost INTEGER CONSTRAINT ck_lan_tournaments_coin_cost_range '
                'CHECK (coin_cost >= 0))'
            )
            connection.exec_driver_sql(
                'CREATE TABLE coin_constraint_decoy_participant ('
                'coin_cost_bound INTEGER CONSTRAINT '
                'ck_lan_tournament_participants_coin_cost_bound '
                'CHECK (coin_cost_bound >= 0), '
                'coin_overbooked_by UUID CONSTRAINT '
                'fk_lan_tournament_participants_coin_overbooked_by '
                'REFERENCES users (id))'
            )

            _apply(connection, FORWARD)

            for table in ALTERED_TABLES:
                assert {
                    name
                    for name, *_ in _schema(connection, table)['constraints']
                } == set(SPEC[table]['constraints'])
        finally:
            transaction.rollback()


def test_migration_030_matches_the_plan_spec():
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            _apply(connection, FORWARD)

            for table in TABLES:
                schema = _schema(connection, table)
                spec = SPEC[table]
                assert sorted(schema['columns']) == sorted(spec['columns']), (
                    table
                )
                assert {
                    name: (contype, definition)
                    for name, contype, definition in schema['constraints']
                } == spec['constraints'], table
                assert {name for name, _ in schema['indexes']} == spec[
                    'indexes'
                ], table

            # The accounts' primary key is named, the others' is not.
            (index,) = (
                definition
                for name, definition in _schema(connection, ADJUSTMENTS)[
                    'indexes'
                ]
                if name == ADJUSTMENTS_INDEX
            )
            assert index.endswith('USING btree (party_id, user_id)')
            assert 'UNIQUE' not in index
        finally:
            transaction.rollback()


@pytest.mark.parametrize('table', TABLES)
def test_migration_030_matches_dbmodel(table):
    model_table = _dbmodel_table(table)

    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            if table in ALTERED_TABLES:
                # The database was built from the dbmodels (`create_all`).
                orm = _schema(connection, table)
                assert {name for name, *_ in orm['columns']} == (
                    COIN_COLUMNS[table] & set(model_table.columns.keys())
                ), 'the test database was not built from the dbmodels'
            else:
                connection.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
                model_table.create(connection)
                orm = _schema(connection, table)

            _strip(connection)
            _apply(connection, FORWARD)
            migration = _schema(connection, table)

            expected = set(SPEC[table]['constraints'])
            declared_constraints = {
                c.name for c in model_table.constraints if c.name
            }
            declared_columns = set(model_table.columns.keys())
            if table in ALTERED_TABLES:
                assert declared_columns >= COIN_COLUMNS[table]
                assert declared_constraints >= expected
            else:
                assert declared_columns == {
                    name for name, *_ in SPEC[table]['columns']
                }
                assert declared_constraints == {
                    name for name in expected if not name.endswith('_pkey')
                }
                assert {index.name for index in model_table.indexes} == {
                    name
                    for name in SPEC[table]['indexes']
                    if not name.endswith('_pkey') and name != f'pk_{ACCOUNTS}'
                }

            # Names, definitions, column types, defaults and nullability,
            # side by side.
            assert migration == orm
        finally:
            transaction.rollback()


def test_migration_030_rollback_drops_objects(
    tournament_id, participant_user, other_user
):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            participant_id = _add_participant(
                connection, tournament_id, participant_user.id
            )
            tournament_before = _row(connection, TOURNAMENTS, tournament_id)
            participant_before = _row(connection, PARTICIPANTS, participant_id)

            _apply(connection, FORWARD)
            full = _snapshot(connection)
            _seed_coin_data(
                connection,
                tournament_id,
                participant_id,
                participant_user.id,
                other_user.id,
            )

            _apply(connection, ROLLBACK)
            assert _snapshot(connection) == EMPTY
            for table in NEW_TABLES:
                assert (
                    _scalar(
                        connection, 'SELECT to_regclass(:table)', table=table
                    )
                    is None
                )

            # The tournaments and participants stay, as they were.
            assert _row(connection, TOURNAMENTS, tournament_id) == (
                tournament_before
            )
            assert _row(connection, PARTICIPANTS, participant_id) == (
                participant_before
            )
            for kept in ('users', 'parties'):
                assert (
                    _scalar(
                        connection, 'SELECT to_regclass(:table)', table=kept
                    )
                    is not None
                )

            # A second run is a no-op, and 030 applies again afterwards.
            _apply(connection, ROLLBACK)
            assert _snapshot(connection) == EMPTY
            _apply(connection, FORWARD)
            assert _snapshot(connection) == full
        finally:
            transaction.rollback()


@pytest.mark.parametrize('filename', [FORWARD, ROLLBACK])
def test_migration_030_scripts_are_transactional_with_a_lock_timeout(filename):
    statements = [
        line.strip()
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip() and not line.startswith('--')
    ]
    assert statements[:2] == ['BEGIN;', "SET LOCAL lock_timeout = '5s';"]
    assert statements[-1] == 'COMMIT;'

    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            assert _scalar(connection, 'SHOW lock_timeout') == '0'
            _apply(connection, filename)
            # The ALTERs lock hot tables: a blocked script must fail fast.
            assert _scalar(connection, 'SHOW lock_timeout') == '5s'
        finally:
            transaction.rollback()


def test_migration_030_rollback_completes_a_partly_applied_schema():
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            _apply(connection, FORWARD)
            for table in (SETTINGS, ADJUSTMENTS):
                connection.exec_driver_sql(f'DROP TABLE {table}')
            connection.exec_driver_sql(
                f'ALTER TABLE {PARTICIPANTS} DROP COLUMN coin_overbooked_by, '
                'DROP COLUMN coin_cost_bound'
            )

            _apply(connection, ROLLBACK)
            assert _snapshot(connection) == EMPTY
        finally:
            transaction.rollback()


def test_migration_030_enforces_checks_foreign_keys_and_defaults(
    tournament_id, participant_user, other_user
):
    db.session.close()
    _assert_isolated_test_database()

    user, other, unknown = participant_user.id, other_user.id, generate_uuid7()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            participant_id = _add_participant(connection, tournament_id, user)
            _apply(connection, FORWARD)

            def settings(**overrides):
                return _insert(
                    connection,
                    SETTINGS,
                    **{'party_id': _party(), 'updated_at': NOW, **overrides},
                )

            def account(**overrides):
                return _insert(
                    connection,
                    ACCOUNTS,
                    **{'party_id': _party(), 'user_id': user, **overrides},
                )

            def adjustment(**overrides):
                return _insert(
                    connection,
                    ADJUSTMENTS,
                    **{
                        'id': generate_uuid7(),
                        'party_id': _party(),
                        'user_id': user,
                        'delta': 5,
                        'reason': 'a reason',
                        'initiator_id': other,
                        'created_at': NOW,
                        **overrides,
                    },
                )

            # Settings: bounded default coins, defaults, one row per party.
            for coins in (0, 1, 10000):
                assert settings(default_coins=coins) is None
            for coins in (-1, 10001):
                assert (
                    settings(default_coins=coins)
                    == f'ck_{SETTINGS}_default_coins'
                )
            party = _party()
            assert settings(party_id=party) is None
            assert settings(party_id=party) == f'{SETTINGS}_pkey'
            defaults = text(
                'SELECT enabled, default_coins, revision, updated_by, updated_at '  # noqa: S608
                f'FROM {SETTINGS} WHERE party_id = :party'
            )
            assert connection.execute(defaults, {'party': party}).one() == (
                False,
                0,
                0,
                None,
                NOW,
            )
            assert settings(updated_by=other) is None
            assert settings(updated_by=unknown) == f'fk_{SETTINGS}_updated_by'
            for column in (
                'enabled',
                'default_coins',
                'revision',
                'updated_at',
            ):
                assert settings(**{column: None}) == f'not-null:{column}'
            assert _insert(connection, SETTINGS, party_id=_party()) == (
                'not-null:updated_at'
            )

            # Accounts: bounded adjustment, one row per party and user.
            for value in (-10000, -1, 0, 1, 10000):
                assert account(adjustment=value) is None
            for value in (-10001, 10001):
                assert account(adjustment=value) == f'ck_{ACCOUNTS}_adjustment'
            party = _party()
            assert account(party_id=party) is None
            assert account(party_id=party) == f'pk_{ACCOUNTS}'
            assert account(party_id=party, user_id=other) is None
            assert account(party_id=party, user_id=unknown) == (
                f'fk_{ACCOUNTS}_user_id'
            )
            assert account(adjustment=None) == 'not-null:adjustment'
            assert (
                connection.execute(
                    text(
                        f'SELECT adjustment FROM {ACCOUNTS} '  # noqa: S608
                        'WHERE party_id = :party AND user_id = :user'
                    ),
                    {'party': party, 'user': other},
                ).scalar_one()
                == 0
            )

            # Adjustments: never 0, no upper bound (the account is bounded,
            # not its history), a plain index, no FK on the party.
            for delta in (-20000, -1, 1, 20000):
                assert adjustment(delta=delta) is None
            assert adjustment(delta=0) == f'ck_{ADJUSTMENTS}_delta'
            party = _party()
            assert adjustment(party_id=party) is None
            assert adjustment(party_id=party) is None
            row_id = generate_uuid7()
            assert adjustment(id=row_id) is None
            assert adjustment(id=row_id) == f'{ADJUSTMENTS}_pkey'
            assert adjustment(user_id=unknown) == f'fk_{ADJUSTMENTS}_user_id'
            assert adjustment(initiator_id=unknown) == (
                f'fk_{ADJUSTMENTS}_initiator_id'
            )
            for column in (
                'delta',
                'reason',
                'user_id',
                'initiator_id',
                'created_at',
                'party_id',
            ):
                assert adjustment(**{column: None}) == f'not-null:{column}'

            # No FK on `party_id`: any text is taken.
            assert settings(party_id='no-such-party') is None
            assert account(party_id='no-such-party') is None
            assert adjustment(party_id='no-such-party') is None

            # Tournaments: bounded cost, default 0.
            for cost in (0, 1, 10000):
                assert (
                    _set_value(
                        connection,
                        TOURNAMENTS,
                        tournament_id,
                        'coin_cost',
                        cost,
                    )
                    is None
                )
            for cost in (-1, 10001):
                assert (
                    _set_value(
                        connection,
                        TOURNAMENTS,
                        tournament_id,
                        'coin_cost',
                        cost,
                    )
                    == 'ck_lan_tournaments_coin_cost_range'
                )
            assert (
                _set_value(
                    connection, TOURNAMENTS, tournament_id, 'coin_cost', None
                )
                == 'not-null:coin_cost'
            )
            created = generate_uuid7()
            assert (
                _insert(
                    connection,
                    TOURNAMENTS,
                    id=created,
                    party_id=PARTY_ID,
                    name='Defaults',
                    created_at=datetime(2026, 10, 21, 12, 0),
                )
                is None
            )
            assert _row(connection, TOURNAMENTS, created)['coin_cost'] == 0

            # Participants: non-negative bound, named overbook FK.
            def bound(value):
                return _set_value(
                    connection,
                    PARTICIPANTS,
                    participant_id,
                    'coin_cost_bound',
                    value,
                )

            for value in (0, 1, 50000):
                assert bound(value) is None
            assert bound(-1) == (
                'ck_lan_tournament_participants_coin_cost_bound'
            )
            assert bound(None) == 'not-null:coin_cost_bound'
            fk = 'fk_lan_tournament_participants_coin_overbooked_by'
            assert (
                _set_value(
                    connection,
                    PARTICIPANTS,
                    participant_id,
                    'coin_overbooked_by',
                    unknown,
                )
                == fk
            )
            for value in (other, None):
                assert (
                    _set_value(
                        connection,
                        PARTICIPANTS,
                        participant_id,
                        'coin_overbooked_by',
                        value,
                    )
                    is None
                )
            assert (
                _set_value(
                    connection,
                    PARTICIPANTS,
                    participant_id,
                    'coin_overbooked_at',
                    NOW,
                )
                is None
            )
            assert (
                _set_value(
                    connection,
                    PARTICIPANTS,
                    participant_id,
                    'coin_overbook_reason',
                    'a reason',
                )
                is None
            )
        finally:
            transaction.rollback()


def test_migration_030_keeps_aware_datetimes(
    tournament_id, participant_user, other_user
):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            participant_id = _add_participant(
                connection, tournament_id, participant_user.id
            )
            _apply(connection, FORWARD)
            # A session time zone that is not UTC must not move the instant.
            connection.exec_driver_sql("SET LOCAL TIME ZONE 'Asia/Tokyo'")

            party = _party()
            adjustment_id = generate_uuid7()
            assert (
                _insert(
                    connection,
                    SETTINGS,
                    party_id=party,
                    updated_at=NOW,
                )
                is None
            )
            assert (
                _insert(
                    connection,
                    ADJUSTMENTS,
                    id=adjustment_id,
                    party_id=party,
                    user_id=participant_user.id,
                    delta=1,
                    reason='tz',
                    initiator_id=other_user.id,
                    created_at=NOW,
                )
                is None
            )
            assert (
                _set_value(
                    connection,
                    PARTICIPANTS,
                    participant_id,
                    'coin_overbooked_at',
                    NOW,
                )
                is None
            )

            read = {
                'updated_at': _scalar(
                    connection,
                    f'SELECT updated_at FROM {SETTINGS} WHERE party_id = :id',  # noqa: S608
                    id=party,
                ),
                'created_at': _scalar(
                    connection,
                    f'SELECT created_at FROM {ADJUSTMENTS} WHERE id = :id',  # noqa: S608
                    id=adjustment_id,
                ),
                'coin_overbooked_at': _scalar(
                    connection,
                    f'SELECT coin_overbooked_at FROM {PARTICIPANTS} '  # noqa: S608
                    'WHERE id = :id',
                    id=participant_id,
                ),
            }
            for column, value in read.items():
                assert value.tzinfo is not None, column
                assert value == NOW, column
        finally:
            transaction.rollback()
