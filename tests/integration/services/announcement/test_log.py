"""
tests.integration.services.announcement.test_log
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta

import pytest

from byceps.services.announcement import (
    announcement_log_service as log_service,
    announcement_repository as repository,
    announcement_service as service,
)
from byceps.services.announcement.models import Origin

from .conftest import (
    act,
    create,
    expire,
    make_draft,
    user_operations,
    WRITERS,
)


def _in(**kwargs):
    return datetime.utcnow() + timedelta(**kwargs)


def _entries(party_id):
    """Return all entries, oldest first."""
    page = log_service.get_entries_for_party(party_id, page=1)
    return list(reversed(page.items))


def _automatic(party_id):
    return [
        (e.operation, e.occurred_at)
        for e in _entries(party_id)
        if e.initiator_id is None
    ]


@pytest.mark.parametrize(
    ('overrides', 'operation'),
    [
        ({}, 'published'),
        ({'pinned_until': timedelta(hours=1)}, 'published'),
        ({'publish_at': timedelta(hours=1)}, 'scheduled'),
        ({'is_draft': True}, 'draft-created'),
    ],
)
def test_creation_logs_once(event, overrides, operation):
    now = datetime.utcnow()
    overrides = {
        name: now + value if isinstance(value, timedelta) else value
        for name, value in overrides.items()
    }

    a = create(event, **overrides)
    log_service.record_due_transitions_and_commit(
        event.party.id, datetime.utcnow()
    )

    [entry] = _entries(event.party.id)
    assert (entry.operation, entry.announcement_id) == (operation, a.id)
    assert (entry.module, entry.initiator_id) == ('onsite', event.orga.id)
    assert entry.before is None
    assert entry.after['title'] == 'Parking'


@pytest.mark.parametrize('name', WRITERS)
def test_each_operation_logs_once(event, name):
    writer = WRITERS[name]
    a = writer.prepare(event)
    a = repository.find_announcement(event.party.id, a.id)
    operations = user_operations(event.party.id)

    act(writer.writer, event, a, *writer.args()).unwrap()

    assert user_operations(event.party.id) == [*operations, writer.operation]


def test_entry_holds_changed_fields_and_texts(event):
    a = create(event)
    a = act(service.add_update, event, a, 'First.').unwrap()
    a = act(service.add_update, event, a, 'Second.').unwrap()

    entry = _entries(event.party.id)[-1]

    assert entry.revision == a.revision
    assert entry.before == {'text_revision': 2, 'text': 'First.'}
    assert entry.after == {'text_revision': 3, 'text': 'Second.'}


def test_automatic_transitions_are_logged_once(event):
    a = create(
        event,
        publish_at=_in(hours=1),
        pinned_until=_in(hours=2),
        expires_at=_in(hours=3),
    )
    later = _in(hours=4)

    log_service.record_due_transitions_and_commit(event.party.id, later)
    log_service.record_due_transitions_and_commit(event.party.id, later)

    assert _automatic(event.party.id) == [
        ('released', a.publish_at),
        ('pin-expired', a.pinned_until),
        ('expired', a.expires_at),
    ]
    assert {e.module for e in _entries(event.party.id)[1:]} == {''}


def test_deadline_changed_in_time_is_never_logged(event):
    a = create(event, expires_at=_in(hours=1))
    a = act(
        service.edit_announcement,
        event,
        a,
        make_draft(expires_at=_in(hours=5)),
    ).unwrap()

    log_service.record_due_transitions_and_commit(event.party.id, _in(hours=6))

    assert _automatic(event.party.id) == [('expired', a.expires_at)]


def test_write_records_due_transitions_first(event):
    a = create(event)
    expire(a)
    old_expires_at = repository.find_announcement(a.party_id, a.id).expires_at

    act(service.add_update, event, a, 'Late.').unwrap()

    assert _automatic(event.party.id) == [
        ('released', old_expires_at - timedelta(hours=1)),
        ('expired', old_expires_at),
    ]


def test_failed_write_leaves_no_entry(event):
    a = create(event)
    expired = create(event)
    # An automatic entry is due, which a failed write must not keep.
    expire(expired)
    entries = _entries(event.party.id)

    invalid = act(service.resolve, event, a, '')
    stale = service.withdraw(
        event.party.id,
        a.id,
        a.revision + 1,
        initiator_id=event.orga.id,
        module=Origin.onsite,
    )
    refused = service.create_announcement(
        event.party.id,
        make_draft(title=''),
        initiator_id=event.orga.id,
        module=Origin.onsite,
    )

    assert invalid.is_err() and stale.is_err() and refused.is_err()
    assert _entries(event.party.id) == entries
    assert repository.find_announcement(event.party.id, a.id) == a
