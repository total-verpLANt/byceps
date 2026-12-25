"""
tests.integration.services.lan_tournament.test_migration_033
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, UTC
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.lan_tournament.dbmodels.coin import DbCoinMovement
from byceps.services.lan_tournament.models.coin import CoinMovementKind
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/migrations'
)
TABLE = DbCoinMovement.__tablename__


def _apply(connection, filename):
    sql = '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip() not in {'BEGIN;', 'COMMIT;'}
    )
    connection.exec_driver_sql(sql)


def _schema(connection):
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
    return [
        [tuple(r) for r in connection.execute(text(q), {'table': TABLE})]
        for q in queries
    ]


@pytest.fixture
def connection():
    """Yield a connection whose DDL is undone afterwards."""
    db.session.close()
    assert db.engine.url.database.startswith('byceps_test')
    with db.engine.connect() as connection:
        transaction = connection.begin()
        yield connection
        transaction.rollback()


def test_033_matches_the_dbmodel_and_can_be_repeated(connection):
    expected = _schema(connection)
    assert all(expected)

    _apply(connection, 'rollback_033.sql')
    assert _schema(connection) == [[], [], []]
    _apply(connection, 'rollback_033.sql')

    _apply(connection, '033_add_coin_movements.sql')
    created = _schema(connection)
    _apply(connection, '033_add_coin_movements.sql')
    assert _schema(connection) == created

    # The dbmodel also has the kind that 034 adds.
    _apply(connection, '034_add_team_waitlist_and_search.sql')
    assert _schema(connection) == expected


def test_033_checks_kind_and_delta(connection, make_user):
    user = make_user()

    def violated(kind, delta):
        savepoint = connection.begin_nested()
        try:
            connection.execute(
                DbCoinMovement.__table__.insert().values(
                    id=generate_uuid7(),
                    party_id='party',
                    user_id=user.id,
                    participant_id=generate_uuid7(),
                    tournament_id=generate_uuid7(),
                    tournament_name='Cup',
                    kind=kind,
                    delta=delta,
                    occurred_at=datetime.now(UTC),
                )
            )
        except IntegrityError as error:
            return error.orig.diag.constraint_name
        finally:
            savepoint.rollback()

    for kind in CoinMovementKind:
        assert violated(kind.name, 1) is None
    assert violated('OTHER', 1) == 'ck_lan_tournament_coin_movements_kind'
    assert violated('LEFT', 0) == 'ck_lan_tournament_coin_movements_delta'
