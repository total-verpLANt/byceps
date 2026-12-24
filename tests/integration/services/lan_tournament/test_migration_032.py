"""
tests.integration.services.lan_tournament.test_migration_032
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta, UTC
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.dbmodels.scheduled_action import (
    DbScheduledAction,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.scheduled_action import (
    ScheduledActionKind,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/migrations'
)
FORWARD = '032_add_schedule_and_checkin.sql'
ROLLBACK = 'rollback_032.sql'
PARTY_ID = PartyID('lan-party-2024-migration-032')
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

ACTIONS = 'lan_tournament_scheduled_actions'
PARTICIPANTS = 'lan_tournament_participants'
TABLES = (ACTIONS, PARTICIPANTS)
COLUMNS = ('checked_in_at', 'checked_in_by')
CHECK_IN_FK = 'fk_lan_tournament_participants_checked_in_by'
CHECK_IN_CHECK = 'ck_lan_tournament_participants_checked_in'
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
    """Describe the table, for the participants only what 032 adds."""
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
    if table == PARTICIPANTS:
        schema = {
            'columns': [r for r in schema['columns'] if r[0] in COLUMNS],
            'constraints': [
                r
                for r in schema['constraints']
                if r[0] in {CHECK_IN_FK, CHECK_IN_CHECK}
            ],
            'indexes': [],
        }
    return schema


def _snapshot(connection):
    return {table: _schema(connection, table) for table in TABLES}


def _strip(connection):
    """Bring the schema back to what it was before 032.

    DDL is transactional: the caller's rollback restores the dbmodel schema.
    """
    connection.exec_driver_sql(f'DROP TABLE IF EXISTS {ACTIONS}')
    connection.exec_driver_sql(
        f'ALTER TABLE {PARTICIPANTS} '
        f'DROP CONSTRAINT IF EXISTS {CHECK_IN_CHECK}, '
        f'DROP CONSTRAINT IF EXISTS {CHECK_IN_FK}, '
        'DROP COLUMN IF EXISTS checked_in_at, '
        'DROP COLUMN IF EXISTS checked_in_by'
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


def _insert_action(
    connection, tournament_id, *, kind='OPEN_REGISTRATION', done=None, out=None
):
    return _violated(
        connection,
        f'INSERT INTO {ACTIONS} (id, tournament_id, kind, due_at, done_at, '  # noqa: S608
        'outcome) VALUES (:id, :tournament_id, :kind, :due_at, :done, :out)',
        id=generate_uuid7(),
        tournament_id=tournament_id,
        kind=kind,
        due_at=NOW,
        done=done,
        out=out,
    )


def _set_check_in(connection, participant_id, at, by):
    return _violated(
        connection,
        f'UPDATE {PARTICIPANTS} SET checked_in_at = :at, '  # noqa: S608
        'checked_in_by = :by WHERE id = :id',
        at=at,
        by=by,
        id=participant_id,
    )


def _add_participant(tournament_id, user_id):
    participant = TournamentParticipant(
        id=TournamentParticipantID(generate_uuid7()),
        user_id=user_id,
        tournament_id=tournament_id,
        substitute_player=False,
        team_id=None,
        created_at=datetime(2026, 12, 24, 12, 0),
    )
    tournament_repository.create_participant(participant)
    db.session.commit()
    return participant.id


def _delete_tournament(tournament_id):
    db.session.rollback()
    if tournament_repository.find_tournament(tournament_id) is not None:
        tournament_service.delete_tournament(tournament_id)


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('migration032brand', 'Migration 032 Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Migration 032')


@pytest.fixture(scope='module')
def user(make_user):
    return make_user('Migration032User')


@pytest.fixture(scope='module')
def other_user(make_user):
    return make_user('Migration032Other')


@pytest.fixture
def tournament_id(party):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Migration 032 Tournament {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
    ).unwrap()
    yield tournament.id
    _delete_tournament(tournament.id)


@pytest.fixture
def participant_id(tournament_id, user):
    return _add_participant(tournament_id, user.id)


def test_dbmodel_and_migration_have_the_same_names():
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            # The participants were built from the dbmodel by `create_all`.
            orm = {PARTICIPANTS: _schema(connection, PARTICIPANTS)}
            connection.exec_driver_sql(f'DROP TABLE IF EXISTS {ACTIONS}')
            DbScheduledAction.__table__.create(connection)
            orm[ACTIONS] = _schema(connection, ACTIONS)

            _strip(connection)
            _apply(connection, FORWARD)

            for table in TABLES:
                assert _schema(connection, table) == orm[table], table
                assert orm[table]['columns'], table
                assert orm[table]['constraints'], table
            assert [r[0] for r in orm[PARTICIPANTS]['constraints']] == [
                CHECK_IN_CHECK,
                CHECK_IN_FK,
            ]
            assert 'uq_lan_tournament_scheduled_actions_open' in [
                r[0] for r in orm[ACTIONS]['indexes']
            ]
            assert CHECK_IN_CHECK in {
                c.name for c in DbTournamentParticipant.__table__.constraints
            }
        finally:
            transaction.rollback()


def test_032_applies_twice_and_rolls_back(tournament_id, participant_id, user):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            _apply(connection, FORWARD)
            full = _snapshot(connection)
            assert _insert_action(connection, tournament_id) is None
            assert (
                _set_check_in(connection, participant_id, NOW, user.id) is None
            )

            _apply(connection, FORWARD)
            assert _snapshot(connection) == full
            assert connection.execute(
                text(f'SELECT count(*) FROM {ACTIONS}')  # noqa: S608
            ).scalar_one()

            _apply(connection, ROLLBACK)
            assert _snapshot(connection) == EMPTY
            assert (
                connection.execute(
                    text('SELECT to_regclass(:table)'), {'table': ACTIONS}
                ).scalar_one()
                is None
            )

            # A second run is a no-op, and 032 applies again afterwards.
            _apply(connection, ROLLBACK)
            _apply(connection, FORWARD)
            assert _snapshot(connection) == full
        finally:
            transaction.rollback()


def test_migration_032_checks_refuse_bad_values(
    tournament_id, participant_id, user
):
    db.session.close()
    _assert_isolated_test_database()

    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            _strip(connection)
            _apply(connection, FORWARD)

            for kind in ScheduledActionKind:
                assert (
                    _insert_action(connection, tournament_id, kind=kind.name)
                    is None
                )
            assert _insert_action(
                connection, tournament_id, kind='OTHER', done=NOW, out='done'
            ) == (f'ck_{ACTIONS}_kind')
            # One open action per kind; finished ones may repeat.
            assert _insert_action(connection, tournament_id) == (
                f'uq_{ACTIONS}_open'
            )
            for _ in range(2):
                assert (
                    _insert_action(
                        connection, tournament_id, done=NOW, out='done'
                    )
                    is None
                )
            for half in ({'done': NOW}, {'out': 'done'}):
                assert _insert_action(connection, tournament_id, **half) == (
                    f'ck_{ACTIONS}_done'
                )

            for at, by in ((NOW, None), (None, user.id)):
                assert (
                    _set_check_in(connection, participant_id, at, by)
                    == CHECK_IN_CHECK
                )
            assert (
                _set_check_in(connection, participant_id, NOW, generate_uuid7())
                == CHECK_IN_FK
            )
        finally:
            transaction.rollback()


def test_set_check_in_and_rejoin_reset(
    tournament_id, participant_id, user, other_user
):
    other_id = _add_participant(tournament_id, other_user.id)

    tournament_repository.set_checked_in_flush(
        [participant_id], at=NOW, by=user.id
    )
    db.session.commit()
    checked_in = tournament_repository.find_participant(participant_id)
    assert (checked_in.checked_in_at, checked_in.checked_in_by) == (
        NOW,
        user.id,
    )
    other = tournament_repository.find_participant(other_id)
    assert other.checked_in_at is None

    # A soft delete keeps the check-in; a rejoin resets it.
    tournament_repository.soft_delete_participants_by_ids({participant_id}, NOW)
    db.session.commit()
    removed = tournament_repository.find_participant(participant_id)
    assert removed.checked_in_at == NOW

    tournament_repository.reactivate_participant(
        participant_id,
        substitute_player=False,
        team_id=None,
        created_at=datetime(2026, 12, 24, 13, 0),
    )
    db.session.commit()
    rejoined = tournament_repository.find_participant(participant_id)
    assert (rejoined.checked_in_at, rejoined.checked_in_by) == (None, None)

    tournament_repository.set_checked_in_flush(
        [participant_id], at=NOW + timedelta(minutes=1), by=user.id
    )
    tournament_repository.set_checked_in_flush(
        [participant_id], at=None, by=None
    )
    db.session.commit()
    undone = tournament_repository.find_participant(participant_id)
    assert (undone.checked_in_at, undone.checked_in_by) == (None, None)


def test_tournament_with_actions_can_be_deleted(tournament_id):
    db.session.add(
        DbScheduledAction(
            generate_uuid7(),
            tournament_id,
            ScheduledActionKind.OPEN_REGISTRATION.name,
            NOW,
        )
    )
    db.session.commit()

    tournament_service.delete_tournament(tournament_id)

    assert tournament_repository.find_tournament(tournament_id) is None
    assert not db.session.execute(
        text(f'SELECT count(*) FROM {ACTIONS} WHERE tournament_id = :id'),  # noqa: S608
        {'id': tournament_id},
    ).scalar_one()
