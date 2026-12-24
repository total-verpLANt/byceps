"""
tests.integration.services.lan_tournament.test_migration_031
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
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_draft import (
    DbTournamentDraft,
)
from byceps.services.lan_tournament.dbmodels.tournament_template import (
    DbTournamentTemplate,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/migrations'
)
FORWARD = '031_add_tournament_editor.sql'
ROLLBACK = 'rollback_031.sql'
PARTY_ID = PartyID('lan-party-2024-migration-031')
BRAND_ID = 'migration031brand'
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

TEMPLATES = 'lan_tournament_templates'
DRAFTS = 'lan_tournament_drafts'
TOURNAMENTS = 'lan_tournaments'
NEW_MODELS = {TEMPLATES: DbTournamentTemplate, DRAFTS: DbTournamentDraft}
TABLES = (TEMPLATES, DRAFTS, TOURNAMENTS)
DETAILS_CHECK = 'ck_lan_tournaments_details_object'
EMPTY = {
    table: {'columns': [], 'constraints': [], 'indexes': []} for table in TABLES
}


def _apply(connection, filename):
    sql = '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip().upper() not in {'BEGIN;', 'COMMIT;'}
    )
    connection.exec_driver_sql(sql)


def _assert_isolated_test_database():
    database = os.environ.get('POSTGRES_DB', 'byceps_test')
    assert db.engine.url.database == database
    assert database.startswith('byceps_test')


def _schema(connection, table):
    """Describe the table, for `lan_tournaments` only what 031 adds."""
    queries = {
        'columns': (
            'SELECT column_name, data_type, is_nullable, column_default '
            'FROM information_schema.columns '
            'WHERE table_schema = current_schema() AND table_name = :table '
            'ORDER BY column_name'
        ),
        'constraints': (
            'SELECT conname, contype, pg_get_constraintdef(oid) '
            'FROM pg_constraint WHERE conrelid = to_regclass(:table) '
            'ORDER BY conname'
        ),
        'indexes': (
            'SELECT indexname, indexdef FROM pg_indexes '
            'WHERE schemaname = current_schema() AND tablename = :table '
            'ORDER BY indexname'
        ),
    }
    schema = {
        key: [
            tuple(row)
            for row in connection.execute(text(query), {'table': table})
        ]
        for key, query in queries.items()
    }
    if table == TOURNAMENTS:
        schema = {
            'columns': [r for r in schema['columns'] if r[0] == 'details'],
            'constraints': [
                r for r in schema['constraints'] if r[0] == DETAILS_CHECK
            ],
            'indexes': [],
        }
    return schema


def _snapshot(connection):
    return {table: _schema(connection, table) for table in TABLES}


def _strip(connection):
    """Bring the schema back to what it was before 031.

    DDL is transactional: the caller's rollback restores the dbmodel schema.
    """
    for table in NEW_MODELS:
        connection.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
    connection.exec_driver_sql(
        f'ALTER TABLE {TOURNAMENTS} '
        f'DROP CONSTRAINT IF EXISTS {DETAILS_CHECK}, '
        'DROP COLUMN IF EXISTS details'
    )
    assert _snapshot(connection) == EMPTY


def _violated(connection, statement, **params):
    """Return the violated constraint name, or `None` if the statement took."""
    savepoint = connection.begin_nested()
    try:
        connection.execute(text(statement), params)
    except IntegrityError as exc:
        savepoint.rollback()
        return exc.orig.diag.constraint_name
    savepoint.commit()
    return None


def _set_details(connection, tournament_id, value):
    return _violated(
        connection,
        'UPDATE lan_tournaments SET details = CAST(:value AS jsonb) '
        'WHERE id = :id',
        value=value,
        id=tournament_id,
    )


def _insert_template(connection, user_id, form_values='{"name": "a"}'):
    return _violated(
        connection,
        f'INSERT INTO {TEMPLATES} (id, brand_id, name, form_values, '  # noqa: S608
        'created_at, creator_id) VALUES (:id, :brand_id, :name, '
        'CAST(:form_values AS jsonb), :at, :user_id)',
        id=generate_uuid7(),
        brand_id=BRAND_ID,
        name='Template',
        form_values=form_values,
        at=NOW,
        user_id=user_id,
    )


def _insert_draft(
    connection, user_id, kind='TOURNAMENT', form_values='{"name": "a"}'
):
    return _violated(
        connection,
        f'INSERT INTO {DRAFTS} (id, party_id, kind, title, form_values, '  # noqa: S608
        'step, created_at, creator_id, updated_at, updated_by_id) '
        'VALUES (:id, :party_id, :kind, :title, '
        'CAST(:form_values AS jsonb), 1, :at, :user_id, :at, :user_id)',
        id=generate_uuid7(),
        party_id=PARTY_ID,
        kind=kind,
        title='Draft',
        form_values=form_values,
        at=NOW,
        user_id=user_id,
    )


def _rows(connection):
    return [
        connection.execute(
            text(f'SELECT to_jsonb(t) FROM {table} t ORDER BY t.id')  # noqa: S608
        )
        .scalars()
        .all()
        for table in (*NEW_MODELS, TOURNAMENTS)
    ]


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand(BRAND_ID, 'Migration 031 Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Migration 031')


@pytest.fixture(scope='module')
def user(make_user):
    return make_user('Migration031User')


@pytest.fixture
def tournament_id(party):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Migration 031 Tournament {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
    ).unwrap()
    yield tournament.id
    db.session.rollback()
    db.session.execute(
        text('DELETE FROM lan_tournaments WHERE id = :id'),
        {'id': tournament.id},
    )
    db.session.commit()


def test_migration_031_matches_dbmodels():
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            # `lan_tournaments` was built from the dbmodel by `create_all`.
            orm = {TOURNAMENTS: _schema(connection, TOURNAMENTS)}
            for table, model in NEW_MODELS.items():
                connection.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
                model.__table__.create(connection)
                orm[table] = _schema(connection, table)

            _strip(connection)
            _apply(connection, FORWARD)

            for table in TABLES:
                assert _schema(connection, table) == orm[table], table
                assert orm[table]['columns'], table
                assert orm[table]['constraints'], table
        finally:
            transaction.rollback()


def test_migration_031_is_idempotent(tournament_id, user):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            _apply(connection, FORWARD)
            first = _snapshot(connection)

            assert _set_details(connection, tournament_id, '{"a": 1}') is None
            assert _insert_template(connection, user.id) is None
            assert _insert_draft(connection, user.id) is None
            rows = _rows(connection)

            _apply(connection, FORWARD)

            assert _snapshot(connection) == first
            assert _rows(connection) == rows
        finally:
            transaction.rollback()


def test_rollback_031_removes_all_objects(tournament_id, user):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            _apply(connection, FORWARD)
            full = _snapshot(connection)
            assert _set_details(connection, tournament_id, '{"a": 1}') is None
            assert _insert_template(connection, user.id) is None
            assert _insert_draft(connection, user.id) is None

            _apply(connection, ROLLBACK)
            assert _snapshot(connection) == EMPTY
            for table in NEW_MODELS:
                assert (
                    connection.execute(
                        text('SELECT to_regclass(:table)'), {'table': table}
                    ).scalar_one()
                    is None
                )

            # A second run is a no-op, and 031 applies again afterwards.
            _apply(connection, ROLLBACK)
            _apply(connection, FORWARD)
            assert _snapshot(connection) == full
        finally:
            transaction.rollback()


def test_migration_031_checks_refuse_bad_values(tournament_id, user):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            _apply(connection, FORWARD)

            for value in ('[]', 'null', '"x"'):
                assert (
                    _set_details(connection, tournament_id, value)
                    == DETAILS_CHECK
                )
                assert _insert_template(connection, user.id, value) == (
                    f'ck_{TEMPLATES}_form_values'
                )
                assert _insert_draft(
                    connection, user.id, form_values=value
                ) == (f'ck_{DRAFTS}_form_values')
            assert _set_details(connection, tournament_id, None) is None
            assert _insert_draft(connection, user.id, kind='TEMPLATE') is None
            assert _insert_draft(connection, user.id, kind='OTHER') == (
                f'ck_{DRAFTS}_kind'
            )
        finally:
            transaction.rollback()


def test_dbmodel_stores_missing_details_as_sql_null(party):
    db_tournament = DbTournament(
        generate_uuid7(),
        PARTY_ID,
        f'Migration 031 Tournament {generate_uuid7()}',
        datetime(2026, 12, 24, 12, 0),
        details=None,
    )
    db.session.add(db_tournament)
    try:
        db.session.flush()
        assert db.session.execute(
            text('SELECT details IS NULL FROM lan_tournaments WHERE id = :id'),
            {'id': db_tournament.id},
        ).scalar_one()
    finally:
        db.session.rollback()
