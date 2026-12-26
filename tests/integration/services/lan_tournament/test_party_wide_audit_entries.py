"""
tests.integration.services.lan_tournament.test_party_wide_audit_entries
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta, UTC
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_service,
    tournament_log_service,
    tournament_repository,
    tournament_service,
    tournament_template_service,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.tournament_template import (
    TournamentTemplateID,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user


MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/migrations'
)
FORWARD = '035_allow_log_entries_without_tournament.sql'
ROLLBACK = 'rollback_035.sql'
TABLE = 'lan_tournament_log_entries'
BASE_URL = 'http://admin.acmecon.test/lan-tournaments'


@pytest.fixture(scope='module')
def brand(make_brand, admin_app):
    return make_brand('partyauditbrand', 'Party Audit Brand')


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.administrate',
            'lan_tournament.view',
        }
    )
    log_in_user(user.id)
    return user


@pytest.fixture
def party(make_party, brand):
    party_id = PartyID(f'party-audit-{generate_uuid7().hex}')
    return make_party(brand, party_id, f'Party Audit {party_id}')


def _entries(initiator):
    db.session.rollback()
    return db.session.scalars(
        select(DbTournamentLogEntry)
        .filter_by(initiator_id=initiator.id)
        .order_by(DbTournamentLogEntry.occurred_at)
    ).all()


def _new_entries(initiator, before):
    known = {entry.id for entry in before}
    return [e for e in _entries(initiator) if e.id not in known]


def _facts(entry):
    return entry.event_type, entry.tournament_id, entry.data


def _create_template(brand, admin, name='Cup'):
    return tournament_template_service.create_template(
        brand.id, name, {'name': name}, None, admin.id
    )


def _set_coins(party, admin, *, enabled=True, default_coins=10, revision=0):
    return tournament_coin_service.set_party_coin_settings(
        party.id,
        enabled=enabled,
        default_coins=default_coins,
        expected_revision=revision,
        confirm_overbook=False,
        initiator=admin,
    )


def test_template_creation_and_deletion_are_logged(brand, admin):
    before = _entries(admin)

    template = _create_template(brand, admin).unwrap()
    created = _new_entries(admin, before)
    data = {
        'template_id': str(template.id),
        'name': 'Cup',
        'brand_id': str(brand.id),
    }
    assert [_facts(e) for e in created] == [('template-created', None, data)]

    tournament_template_service.delete_template(template.id, admin.id).unwrap()

    deleted = _new_entries(admin, before + created)
    assert [_facts(e) for e in deleted] == [('template-deleted', None, data)]


def test_coin_settings_changes_are_logged(party, admin):
    before = _entries(admin)

    _set_coins(party, admin).unwrap()
    first = _new_entries(admin, before)
    _set_coins(party, admin, default_coins=20, revision=1).unwrap()
    second = _new_entries(admin, before + first)

    assert [_facts(e) for e in first + second] == [
        (
            'coin-settings-changed',
            None,
            {
                'party_id': str(party.id),
                'old_enabled': False,
                'enabled': True,
                'old_default_coins': 0,
                'default_coins': 10,
                'revision': 1,
            },
        ),
        (
            'coin-settings-changed',
            None,
            {
                'party_id': str(party.id),
                'old_enabled': True,
                'enabled': True,
                'old_default_coins': 10,
                'default_coins': 20,
                'revision': 2,
            },
        ),
    ]


def test_unchanged_coin_settings_are_not_logged(party, admin):
    before = _entries(admin)
    _set_coins(party, admin, enabled=False, default_coins=0).unwrap()
    assert _new_entries(admin, before) == []

    _set_coins(party, admin, revision=1).unwrap()
    before = _entries(admin)
    _set_coins(party, admin, revision=2).unwrap()
    assert _new_entries(admin, before) == []


def test_refused_actions_are_not_logged(brand, party, admin):
    before = _entries(admin)

    assert _create_template(brand, admin, ' ').is_err()
    unknown = TournamentTemplateID(generate_uuid7())
    assert tournament_template_service.delete_template(
        unknown, admin.id
    ).is_err()
    assert _set_coins(party, admin, revision=5).is_err()
    assert _set_coins(party, admin, default_coins=-1).is_err()

    assert _new_entries(admin, before) == []


@pytest.mark.parametrize('action', ['create', 'delete', 'coins'])
def test_failed_actions_are_not_logged(brand, party, admin, action):
    template = _create_template(brand, admin).unwrap()
    before = _entries(admin)
    run = {
        'create': lambda: _create_template(brand, admin),
        'delete': lambda: tournament_template_service.delete_template(
            template.id, admin.id
        ),
        'coins': lambda: _set_coins(party, admin),
    }[action]

    with patch.object(
        tournament_repository,
        'commit_session',
        side_effect=RuntimeError('commit failed'),
    ):
        with pytest.raises(RuntimeError):
            run()

    assert _new_entries(admin, before) == []


def test_readers_and_purge_cope_with_party_wide_entries(
    brand, party, admin, make_client, admin_app
):
    tournament, _ = tournament_service.create_tournament(
        party.id,
        f'Party Audit Cup {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
    ).unwrap()
    tournament_log_service.create_log_entry(
        'tournament-probe', tournament.id, admin.id
    )
    template = _create_template(brand, admin).unwrap()
    client = make_client(admin_app, user_id=admin.id)

    entries = tournament_log_service.get_entries_for_tournament(tournament.id)
    assert 'template-created' not in {e.event_type for e in entries}
    assert 'tournament-probe' in {e.event_type for e in entries}
    for path in (
        f'/tournaments/{tournament.id}',
        f'/for_party/{party.id}/dashboard',
    ):
        assert client.get(f'{BASE_URL}{path}').status_code == 200

    old = datetime.now(UTC) - timedelta(days=4000)
    db.session.execute(
        update(DbTournamentLogEntry)
        .where(
            DbTournamentLogEntry.data['template_id'].astext == str(template.id)
        )
        .values(occurred_at=old)
    )
    db.session.commit()

    cutoff = datetime.now(UTC) - timedelta(days=3650)
    assert tournament_log_service.purge_entries_older_than(cutoff).unwrap() == 1


def test_delete_route_logs_the_acting_admin(
    brand, party, make_admin, make_client, admin_app
):
    deleter = make_admin(
        {'admin.access', 'lan_tournament.view', 'lan_tournament.delete'}
    )
    log_in_user(deleter.id)
    template = _create_template(brand, deleter).unwrap()
    before = _entries(deleter)

    response = make_client(admin_app, user_id=deleter.id).post(
        f'{BASE_URL}/for_party/{party.id}/templates/{template.id}/delete'
    )

    assert response.status_code == 302
    assert [e.event_type for e in _new_entries(deleter, before)] == [
        'template-deleted'
    ]


# -- migration 035 --


def _apply(connection, filename):
    sql = '\n'.join(
        line
        for line in (MIGRATIONS / filename).read_text().splitlines()
        if line.strip() not in {'BEGIN;', 'COMMIT;'}
    )
    connection.exec_driver_sql(sql)


def _snapshot(connection):
    """Describe columns, constraints and indexes of the log table."""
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


def _nullable(connection):
    return connection.execute(
        text(
            'SELECT is_nullable FROM information_schema.columns '
            'WHERE table_name = :table AND table_schema = current_schema() '
            "AND column_name = 'tournament_id'"
        ),
        {'table': TABLE},
    ).scalar_one()


def _insert_entry(connection):
    connection.execute(
        text(
            f'INSERT INTO {TABLE} (id, occurred_at, event_type, data) '  # noqa: S608
            "VALUES (:id, now(), 'template-created', '{}'::jsonb)"
        ),
        {'id': generate_uuid7()},
    )


@pytest.fixture
def connection(admin_app):
    """Yield a connection with the log table as 012 and 013 leave it.

    DDL is transactional: the rollback restores the dbmodel schema.
    """
    db.session.close()
    database = os.environ.get('POSTGRES_DB', 'byceps_test')
    assert db.engine.url.database == database
    assert database.startswith('byceps_test')
    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(f'DROP TABLE {TABLE}')
            _apply(connection, '012_add_log_entries.sql')
            _apply(connection, '013_drop_log_entry_tournament_fk.sql')
            yield connection
        finally:
            transaction.rollback()


def test_migration_035_applies_twice(connection):
    assert _nullable(connection) == 'NO'

    _apply(connection, FORWARD)
    first = _snapshot(connection)
    assert _nullable(connection) == 'YES'
    _insert_entry(connection)
    _apply(connection, FORWARD)

    assert _snapshot(connection) == first
    assert DbTournamentLogEntry.__table__.c.tournament_id.nullable


def test_rollback_035_restores_the_constraint(connection):
    before = _snapshot(connection)
    _apply(connection, FORWARD)

    _apply(connection, ROLLBACK)
    assert _snapshot(connection) == before
    _apply(connection, ROLLBACK)
    assert _snapshot(connection) == before


def test_rollback_035_refuses_while_entries_lack_a_tournament(connection):
    _apply(connection, FORWARD)
    _insert_entry(connection)
    full = _snapshot(connection)

    savepoint = connection.begin_nested()
    with pytest.raises(DBAPIError, match='entries without a tournament exist'):
        _apply(connection, ROLLBACK)
    savepoint.rollback()

    assert _snapshot(connection) == full
