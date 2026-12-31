"""
tests.integration.services.announcement.test_purge
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from byceps.database import db
from byceps.services.announcement import (
    announcement_delivery_service as delivery,
    announcement_log_service,
    announcement_purge_service as purge,
    announcement_repository,
    announcement_service as service,
    announcement_template_service as templates,
)
from byceps.services.announcement.dbmodels import (
    DbAnnouncement,
    DbAnnouncementRead,
    DbAnnouncementTemplate,
)
from byceps.services.announcement.models import Accent, DisplayMode
from byceps.services.party import party_service
from byceps.services.party.dbmodels import DbParty

from .conftest import act, create, expire


SECRET = 'S3CR3T'


def _end_party(event):
    """Move the end of the party into the past and return the party."""
    db.session.execute(
        update(DbParty)
        .filter_by(id=event.party.id)
        .values(ends_at=datetime.utcnow() - timedelta(minutes=1))
    )
    db.session.commit()
    return party_service.get_party(event.party.id)


def _fill(event):
    """Create messages of all kinds, a template and a read mark."""
    soon = datetime.utcnow() + timedelta(hours=1)
    texts = {
        'title': SECRET,
        'highlight': SECRET,
        'body': SECRET,
        'screen_text': SECRET,
    }

    active = create(event, pinned_until=soon, **texts)
    act(service.add_update, event, active, SECRET).unwrap()
    create(event, is_draft=True, **texts)
    create(
        event,
        publish_at=soon,
        expires_at=soon + timedelta(hours=1),
        **texts,
    )
    deleted = create(event, is_draft=True, **texts)
    act(service.delete, event, deleted).unwrap()

    templates.save_template(
        event.party.id,
        title='Car',
        highlight=SECRET,
        body='Move it.',
        accent=Accent.red,
        display_mode=DisplayMode.banner,
        minutes=10,
        sensitive=True,
        initiator_id=event.orga.id,
    ).unwrap()

    delivery.mark_read(
        event.party.id,
        event.orga.id,
        {active.id: 1},
        datetime.utcnow(),
    )


def _announcements(event):
    return announcement_repository.get_announcements_for_party(event.party.id)


def _entries(event):
    return announcement_log_service.get_entries_for_party(
        event.party.id, page=1
    ).items


def _reads(event):
    return db.session.scalars(
        select(DbAnnouncementRead)
        .join(
            DbAnnouncement,
            DbAnnouncement.id == DbAnnouncementRead.announcement_id,
        )
        .filter(DbAnnouncement.party_id == event.party.id)
    ).all()


def _template_highlights(event):
    return db.session.scalars(
        select(DbAnnouncementTemplate.highlight).filter_by(
            party_id=event.party.id
        )
    ).all()


def _purge(event, party):
    # A user who is no orga: the permission alone counts.
    return purge.purge_texts(party, initiator_id=event.orga.id)


def test_purge_removes_every_text(event, make_user):
    _fill(event)
    party = _end_party(event)
    assert purge.count_messages_with_text(party.id) == 3

    result = purge.purge_texts(party, initiator_id=make_user().id)

    assert result.unwrap() == 3
    assert purge.count_messages_with_text(party.id) == 0
    for a in _announcements(event):
        assert (a.title, a.highlight, a.body, a.screen_text) == ('',) * 4
        assert [u.text for u in a.updates] == [''] * len(a.updates)
        assert a.withdrawn_at is not None
        assert a.pinned_until is None
    assert _template_highlights(event) == ['']
    assert all(e.before is None and e.after is None for e in _entries(event))
    assert _reads(event) == []

    now = datetime.utcnow()
    feed = delivery.get_feed(party.id, event.orga.id, now)
    assert (feed.pinned, feed.others) == ((), ())
    assert delivery.get_strip(party.id, now) == []
    assert delivery.get_screen_messages(party.id, 'tournament:main', now) == []


def test_purge_keeps_the_events(event):
    _fill(event)
    before = {(e.id, e.operation, e.occurred_at) for e in _entries(event)}
    count = len(_announcements(event))
    party = _end_party(event)

    _purge(event, party).unwrap()

    entries = _entries(event)
    after = {(e.id, e.operation, e.occurred_at) for e in entries}
    assert before <= after
    assert len(_announcements(event)) == count

    [purged] = [e for e in entries if e.operation == 'texts-purged']
    assert (purged.announcement_id, purged.revision) == (None, None)
    assert (purged.module, purged.initiator_id) == ('onsite', event.orga.id)


def test_purge_records_due_transitions_first(event):
    a = create(event, expires_at=datetime.utcnow() + timedelta(hours=2))
    db.session.execute(
        update(DbAnnouncement)
        .filter_by(id=a.id)
        .values(
            publish_at=datetime.utcnow() - timedelta(hours=3),
            expires_at=datetime.utcnow() - timedelta(hours=1),
        )
    )
    db.session.commit()

    _purge(event, _end_party(event)).unwrap()

    automatic = {e.operation for e in _entries(event) if not e.initiator_id}
    assert 'expired' in automatic


def test_second_purge_changes_nothing(event):
    _fill(event)
    party = _end_party(event)
    _purge(event, party).unwrap()
    announcements = _announcements(event)
    entries = _entries(event)

    assert _purge(event, party).unwrap() == 0

    assert _announcements(event) == announcements
    assert _entries(event) == entries


@pytest.mark.parametrize('ends_in', [timedelta(days=3), timedelta(minutes=1)])
def test_purge_is_refused_before_party_end(make_event, ends_in):
    event = make_event(ends_in=ends_in)
    _fill(event)
    announcements = _announcements(event)
    entries = _entries(event)

    result = _purge(event, event.party)

    assert result.unwrap_err() == purge.PARTY_NOT_OVER_ERROR
    assert _announcements(event) == announcements
    assert _entries(event) == entries
    assert len(_reads(event)) == 1


def test_other_party_is_untouched(event, other_event):
    _fill(event)
    _fill(other_event)
    announcements = _announcements(other_event)
    entries = _entries(other_event)

    _purge(event, _end_party(event)).unwrap()

    assert _announcements(other_event) == announcements
    assert _entries(other_event) == entries
    assert _template_highlights(other_event) == [SECRET]
    assert len(_reads(other_event)) == 1


def test_purge_is_overdue_30_days_after_the_party(event):
    _fill(event)
    party = _end_party(event)
    due_at = party.ends_at + timedelta(days=30)

    assert not purge.is_purge_overdue(party, due_at - timedelta(seconds=1))
    assert purge.is_purge_overdue(party, due_at)

    _purge(event, party).unwrap()

    assert not purge.is_purge_overdue(party, due_at)


def test_log_of_a_deleted_message_keeps_the_purge_overdue(event):
    a = create(event, is_draft=True, body=SECRET)
    act(service.delete, event, a).unwrap()
    party = _end_party(event)
    due_at = party.ends_at + timedelta(days=30)

    assert purge.count_messages_with_text(party.id) == 0
    assert purge.is_purge_overdue(party, due_at)

    _purge(event, party).unwrap()

    assert not purge.is_purge_overdue(party, due_at)


def find(event, a):
    return announcement_repository.find_announcement(event.party.id, a.id)


def test_purged_message_cannot_be_restored_or_extended(event):
    closed = create(event)
    expire(closed)
    hidden = create(event)
    party = _end_party(event)
    _purge(event, party).unwrap()
    by_id = {a.id: a for a in _announcements(event)}

    restored = act(service.restore, event, by_id[hidden.id])

    assert restored.unwrap_err() == service.TEXTS_DELETED_ERROR
    assert find(event, hidden).withdrawn_at is not None

    # As left behind by a restore before this check.
    db.session.execute(
        update(DbAnnouncement).filter_by(id=closed.id).values(withdrawn_at=None)
    )
    db.session.commit()
    for writer, args in (
        (service.add_update, ('Late.',)),
        (
            service.reopen,
            ('Again.', datetime.utcnow() + timedelta(hours=1)),
        ),
    ):
        refused = act(writer, event, find(event, closed), *args)
        assert refused.unwrap_err() == service.TEXTS_DELETED_ERROR
    assert [u.text for u in find(event, closed).updates] == []
