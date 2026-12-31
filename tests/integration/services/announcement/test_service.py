"""
tests.integration.services.announcement.test_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.announcement import (
    announcement_domain_service as rules,
    announcement_repository as repository,
    announcement_service as service,
)
from byceps.services.announcement.dbmodels import DbAnnouncement
from byceps.services.announcement.models import (
    AnnouncementStatus,
    Origin,
    UpdateKind,
)

from .conftest import act, create, expire, make_draft


def _reload(a):
    return repository.find_announcement(a.party_id, a.id)


def _in(**kwargs):
    return datetime.utcnow() + timedelta(**kwargs)


def test_resolve_removes_the_pin(event):
    a = create(event, pinned_until=_in(hours=1))
    assert (a.screen_keys, a.all_screens, a.in_guest_feed) == ((), False, True)

    resolved = act(service.resolve, event, a, ' Moved.\r\nThanks. ').unwrap()

    assert resolved == _reload(a)
    assert resolved.pinned_until is None
    assert resolved.resolved_at is not None
    assert (resolved.revision, resolved.text_revision) == (2, 2)
    [update] = resolved.updates
    assert (update.kind, update.text) == (
        UpdateKind.resolved,
        'Moved.\nThanks.',
    )


def test_reopen_starts_unpinned(event):
    a = create(event, pinned_until=_in(hours=1))
    a = act(service.resolve, event, a, 'Done.').unwrap()

    past = act(service.reopen, event, a, 'Again.', _in(seconds=-1))
    reopened = act(service.reopen, event, a, 'Again.', _in(hours=1)).unwrap()

    assert past.unwrap_err() == service.END_NOT_IN_FUTURE_ERROR
    assert reopened == _reload(a)
    assert reopened.resolved_at is None
    assert reopened.pinned_until is None
    status = rules.status_at(reopened, datetime.utcnow())
    assert status is AnnouncementStatus.active


def test_second_pin_keeps_the_first(event):
    first = create(event, pinned_until=_in(hours=1))
    second = create(event)

    act(service.pin, event, second, _in(hours=1)).unwrap()

    pinned = repository.get_pinned_announcements(
        event.party.id, datetime.utcnow()
    )
    assert [a.id for a in pinned] == [first.id, second.id]


def test_stale_revision_is_refused(event):
    a = create(event)
    act(service.resolve, event, a, 'Done.').unwrap()

    result = act(service.withdraw, event, a)

    assert result.unwrap_err() == service.STALE_ERROR
    assert _reload(a).withdrawn_at is None


def test_withdraw_hides_from_guests(event):
    a = create(event, pinned_until=_in(hours=1))

    withdrawn = act(service.withdraw, event, a).unwrap()

    assert not rules.is_visible_to_guests(_reload(a), datetime.utcnow())
    assert withdrawn.pinned_until is None

    restored = act(service.restore, event, withdrawn).unwrap()

    assert rules.is_visible_to_guests(_reload(a), datetime.utcnow())
    assert restored.pinned_until is None


def test_actions_on_an_ended_message_are_refused(event):
    a = create(event)
    expire(a)

    for writer, args in [
        (service.resolve, ('Done.',)),
        (service.pin, (_in(hours=1),)),
        (service.unpin, ()),
        (service.extend, ()),
        (service.end_broadcast, ()),
    ]:
        result = act(writer, event, a, *args)
        assert result.unwrap_err() == service.NOT_ACTIVE_ERROR


def test_edit_of_an_expired_message_keeps_its_status(event):
    a = create(event)
    expire(a)
    before = _reload(a)

    edited = act(
        service.edit_announcement,
        event,
        a,
        make_draft(title='Typo fixed', expires_at=before.expires_at),
    ).unwrap()

    assert edited.title == 'Typo fixed'
    assert (edited.publish_at, edited.expires_at) == (
        before.publish_at,
        before.expires_at,
    )
    assert edited.pinned_until is None
    assert edited.screen_keys == ('tournament:main',)


@pytest.mark.parametrize(
    'overrides',
    [
        {'expires_at': _in(hours=5)},
        {'pinned_until': _in(hours=1)},
        {'is_draft': True},
    ],
)
def test_edit_does_not_drop_new_times_of_an_expired_message(event, overrides):
    a = create(event)
    expire(a)
    before = _reload(a)

    result = act(
        service.edit_announcement,
        event,
        a,
        make_draft(**({'expires_at': before.expires_at} | overrides)),
    )

    assert result.unwrap_err() == service.NOT_ACTIVE_ERROR
    assert _reload(a) == before


@pytest.mark.parametrize(
    ('origin', 'pinned_for', 'expected'),
    [
        # until the end of the message, which stays in Vor Ort
        (Origin.onsite, timedelta(hours=2), timedelta(hours=22)),
        (Origin.onsite, timedelta(minutes=30), timedelta(minutes=30)),
        (Origin.projector, timedelta(minutes=30), timedelta(minutes=30)),
        (Origin.projector, timedelta(hours=2), timedelta(hours=2)),
    ],
)
def test_publish_keeps_the_duration_of_the_pin(
    event, origin, pinned_for, expected
):
    planned = _in(hours=20)
    a = create(
        event,
        origin=origin,
        publish_at=planned,
        expires_at=planned + timedelta(hours=2),
        pinned_until=planned + pinned_for,
    )

    published = act(service.publish, event, a).unwrap()

    duration = published.pinned_until - published.publish_at
    assert abs(duration - expected) < timedelta(seconds=10)


def test_publish_of_an_old_draft_keeps_its_pin(event):
    saved = _in(minutes=-40)
    a = create(
        event,
        is_draft=True,
        publish_at=saved,
        expires_at=_in(hours=2),
        pinned_until=saved + timedelta(minutes=30),
    )

    published = act(service.publish, event, a).unwrap()

    assert rules.is_pinned_at(published, _in(minutes=29))
    assert not rules.is_pinned_at(published, _in(minutes=31))


def test_edit_does_not_revive_an_outdated_screen_text(event):
    a = create(event, screen_text='Gate!')
    a = act(service.add_update, event, a, 'Gate is closed.').unwrap()
    assert rules.text_for_screen(a) == 'Gate is closed.'

    def edit(a, **overrides):
        draft = make_draft(**({'screen_text': 'Gate!'} | overrides))
        return act(service.edit_announcement, event, a, draft).unwrap()

    a = edit(a, accent=a.accent)
    assert rules.text_for_screen(a) == 'Gate is closed.'
    assert a.text_revision == 2

    a = edit(a, screen_text='Closed!', body='Changed.')
    assert rules.text_for_screen(a) == 'Closed!'
    assert (a.text_revision, a.screen_text_revision) == (3, 3)


def test_extend_stops_at_the_party_end(make_event):
    event = make_event(ends_in=timedelta(hours=2, minutes=3))
    a = create(event, pinned_until=_in(hours=2))

    extended = act(service.extend, event, a).unwrap()
    again = act(service.extend, event, extended)

    assert extended.pinned_until == event.party.ends_at
    assert extended.expires_at == event.party.ends_at
    assert again.unwrap_err() == service.PARTY_END_ERROR


def test_end_broadcast_without_feed_expires(event):
    a = create(event, in_guest_feed=False)

    ended = act(service.end_broadcast, event, a).unwrap()

    assert ended.screen_keys == ()
    status = rules.status_at(ended, datetime.utcnow())
    assert status is AnnouncementStatus.expired


def test_publish_keeps_the_duration_of_a_projector_message(event):
    a = create(
        event,
        origin=Origin.projector,
        publish_at=_in(hours=1),
        expires_at=_in(hours=1, minutes=15),
    )

    published = act(service.publish, event, a).unwrap()

    duration = published.expires_at - published.publish_at
    assert duration == a.expires_at - a.publish_at
    assert published.publish_at < a.publish_at


@pytest.mark.parametrize(
    ('origin', 'error'),
    [
        (Origin.onsite, rules.BODY_REQUIRED_ERROR),
        (Origin.projector, rules.BROADCAST_INCOMPLETE_ERROR),
    ],
)
def test_incomplete_draft_cannot_be_published(event, origin, error):
    a = create(event, origin=origin, is_draft=True, body='', highlight='')

    result = act(service.publish, event, a)

    assert result.unwrap_err() == error
    assert _reload(a) == a


def test_old_long_broadcast_title_does_not_block_changes(event):
    long_title = 'x' * 40
    a = create(event, origin=Origin.projector, title='Short')
    draft = create(event, origin=Origin.projector, is_draft=True)
    db.session.execute(
        update(DbAnnouncement)
        .filter(DbAnnouncement.id.in_([a.id, draft.id]))
        .values(title=long_title)
    )
    db.session.commit()
    a, draft = _reload(a), _reload(draft)

    a = act(service.add_update, event, a, 'News.', screen_text='Hi').unwrap()
    a = act(service.pin, event, a, _in(hours=1)).unwrap()
    a = act(service.unpin, event, a).unwrap()
    edited = make_draft(origin=Origin.projector, title=long_title, body='New.')
    a = act(service.edit_announcement, event, a, edited).unwrap()
    longer = make_draft(origin=Origin.projector, title=long_title + 'y')
    refused = act(service.edit_announcement, event, a, longer)
    a = act(service.resolve, event, a, 'Done.').unwrap()
    act(service.withdraw, event, a).unwrap()
    act(service.publish, event, draft).unwrap()

    assert refused.unwrap_err() == rules.BROADCAST_TITLE_LENGTH_ERROR
    assert a.title == long_title
