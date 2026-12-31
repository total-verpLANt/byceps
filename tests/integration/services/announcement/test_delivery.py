"""
tests.integration.services.announcement.test_delivery
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from contextlib import contextmanager
from datetime import datetime, timedelta
from itertools import product

import pytest
from sqlalchemy import event as sqlalchemy_event, select, update

from byceps.database import db
from byceps.services.announcement import (
    announcement_delivery_service as delivery,
    announcement_domain_service as rules,
    announcement_repository,
    announcement_service as service,
)
from byceps.services.announcement.dbmodels import DbAnnouncement
from byceps.services.announcement.models import (
    Accent,
    AnnouncementCategory,
    AnnouncementPriority,
    DisplayMode,
    Origin,
)

from .conftest import act, create, expire


SCREEN = 'tournament:main'


def _now() -> datetime:
    return datetime.utcnow()


def _later(**kwargs) -> datetime:
    return _now() + timedelta(**kwargs)


@contextmanager
def _queries():
    statements: list[str] = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    sqlalchemy_event.listen(db.engine, 'before_cursor_execute', record)
    try:
        yield statements
    finally:
        sqlalchemy_event.remove(db.engine, 'before_cursor_execute', record)


def _feed(event):
    return delivery.get_feed(event.party.id, event.orga.id, _now())


def _feed_ids(event) -> set:
    feed = _feed(event)
    return {a.id for a in (*feed.pinned, *feed.others)}


def _mark_read(event, revisions) -> None:
    delivery.mark_read(event.party.id, event.orga.id, revisions, _now())


def _count_unread(event) -> int:
    return delivery.count_unread(event.party.id, event.orga.id, _now())


def test_update_marks_a_read_message_unread(event):
    a = create(event)
    assert _feed(event).unread_ids == {a.id}

    _mark_read(event, {a.id: a.text_revision})
    assert _feed(event).unread_ids == set()
    assert _count_unread(event) == 0

    updated = act(service.add_update, event, a, 'Gate is open.').unwrap()

    assert _feed(event).unread_ids == {a.id}
    assert _count_unread(event) == 1

    # The page that was loaded before the update reports the old revision.
    _mark_read(event, {a.id: a.text_revision})
    assert _count_unread(event) == 1

    _mark_read(event, {a.id: updated.text_revision})
    assert _count_unread(event) == 0


def test_read_mark_is_never_lowered_nor_above_the_text(event):
    a = create(event)

    _mark_read(event, {a.id: 99})
    a = act(service.add_update, event, a, 'One.').unwrap()
    # A mark of 99 would hide this update.
    assert _count_unread(event) == 1

    _mark_read(event, {a.id: a.text_revision})
    _mark_read(event, {a.id: 1})
    assert _count_unread(event) == 0


def test_mark_read_ignores_messages_of_other_parties(event, other_event):
    foreign = create(other_event)

    delivery.mark_read(
        event.party.id,
        other_event.orga.id,
        {foreign.id: foreign.text_revision},
        _now(),
    )

    assert _count_unread(other_event) == 1


def test_guests_get_no_hidden_message(event, other_event):
    shown = create(event)
    expired_shown = create(event)
    expire(expired_shown)
    resolved = create(event, hide_after_expiry=True)
    act(service.resolve, event, resolved, 'Done.').unwrap()

    hidden = create(event, hide_after_expiry=True)
    expire(hidden)
    withdrawn = create(event, pinned_until=_later(hours=1))
    act(service.withdraw, event, withdrawn).unwrap()
    unseen = [
        hidden,
        withdrawn,
        create(event, is_draft=True),
        create(event, publish_at=_later(hours=1), expires_at=_later(hours=2)),
        create(event, in_guest_feed=False),
        create(other_event, pinned_until=_later(hours=1)),
    ]
    expected = {shown.id, expired_shown.id, resolved.id}

    assert _feed_ids(event) == expected
    assert _feed(event).unread_ids == expected
    assert _count_unread(event) == len(expected)
    assert delivery.get_strip(event.party.id, _now()) == []

    _mark_read(event, {a.id: 1 for a in unseen})
    assert _count_unread(event) == len(expected)


def test_feed_lists_urgent_pins_first_then_newest(event):
    urgent = create(
        event,
        priority=AnnouncementPriority.urgent,
        pinned_until=_later(hours=1),
    )
    pin = create(event, pinned_until=_later(hours=1))
    older = create(event)
    newer = create(event)

    feed = _feed(event)
    assert [a.id for a in feed.pinned] == [urgent.id, pin.id]
    assert [a.id for a in feed.others] == [newer.id, older.id]

    act(service.add_update, event, older, 'News.').unwrap()

    assert [a.id for a in _feed(event).others] == [older.id, newer.id]


def test_strip_needs_a_pin(event):
    a = create(event)
    with _queries() as statements:
        assert delivery.get_strip(event.party.id, _now()) == []
    assert len(statements) == 1

    a = act(service.pin, event, a, _later(hours=1)).unwrap()
    a = act(service.add_update, event, a, 'Newest.').unwrap()

    [item] = delivery.get_strip(event.party.id, _now())
    assert (item.id, item.title, item.text) == (a.id, 'Parking', 'Newest.')
    assert delivery.get_strip(event.party.id, _later(hours=1)) == []

    act(service.unpin, event, a).unwrap()

    assert delivery.get_strip(event.party.id, _now()) == []
    assert a.id in _feed_ids(event)


def test_strip_drops_pins_without_an_active_message(event):
    create(
        event,
        publish_at=_later(hours=1),
        expires_at=_later(hours=3),
        pinned_until=_later(hours=2),
    )
    create(event, pinned_until=_later(hours=5))  # ends after two hours

    assert len(delivery.get_strip(event.party.id, _now())) == 1
    assert delivery.get_strip(event.party.id, _later(hours=4)) == []


def test_unread_count_needs_at_most_two_queries(event):
    create(event)
    party_id, user_id = event.party.id, event.orga.id

    with _queries() as statements:
        assert delivery.count_unread(party_id, user_id, _now()) == 1

    assert len(statements) <= 2


def test_screen_gets_only_its_messages(event, other_event):
    own = create(event, screen_keys=(SCREEN,), in_guest_feed=False)
    everywhere = create(event, screen_keys=(), all_screens=True)
    pinned = create(event, screen_keys=(), pinned_until=_later(minutes=30))

    create(event, screen_keys=('show:foyer',))
    create(event, screen_keys=())
    create(event, is_draft=True)
    create(event, publish_at=_later(hours=1), expires_at=_later(hours=2))
    expired = create(event)
    expire(expired)
    resolved = create(event)
    act(service.resolve, event, resolved, 'Done.').unwrap()
    withdrawn = create(event)
    act(service.withdraw, event, withdrawn).unwrap()
    create(other_event, all_screens=True, screen_keys=())

    messages = delivery.get_screen_messages(event.party.id, SCREEN, _now())

    assert [m.id for m in messages] == [pinned.id, everywhere.id, own.id]
    ends = {m.id: m.ends_at for m in messages}
    assert ends[pinned.id] == pinned.pinned_until
    assert ends[own.id] == own.expires_at


def test_screen_message_of_vor_ort_shows_category_and_screen_text(event):
    create(
        event,
        highlight='AB-CD 1',
        screen_text='Move your car.',
        category=AnnouncementCategory.tech,
        priority=AnnouncementPriority.urgent,
        accent=Accent.blue,
        banner_at_top=True,
        seconds_per_round=20,
    )

    [m] = delivery.get_screen_messages(event.party.id, SCREEN, _now())

    assert m.title is AnnouncementCategory.tech
    assert (m.highlight, m.text) == ('', 'Move your car.')
    assert (m.accent, m.at_top, m.seconds) == (Accent.red, True, 20)


def test_screen_message_of_beamer_shows_shows_its_texts(event):
    create(event, origin=Origin.projector, highlight='AB-CD 1')

    [m] = delivery.get_screen_messages(event.party.id, SCREEN, _now())

    assert (m.title, m.highlight) == ('Parking', 'AB-CD 1')
    assert m.text == 'Please keep the gate clear.'
    assert m.accent is Accent.orange


@pytest.mark.parametrize(
    ('overrides', 'found'),
    [
        ({'display_mode': DisplayMode.fullscreen}, True),
        ({'display_mode': DisplayMode.banner}, False),
        ({'display_mode': DisplayMode.fullscreen, 'screen_keys': ()}, False),
        ({'display_mode': DisplayMode.fullscreen, 'is_draft': True}, False),
    ],
)
def test_single_screen_message(event, other_event, overrides, found):
    a = create(event, **overrides)

    message = delivery.find_single_screen_message(event.party.id, a.id, _now())

    assert (message is not None) is found
    assert (
        delivery.find_single_screen_message(other_event.party.id, a.id, _now())
        is None
    )


FLAGS = ('resolved', 'withdrawn', 'draft', 'expired', 'hide')


@pytest.mark.parametrize(
    'flags',
    list(product((False, True), repeat=len(FLAGS))),
    ids=lambda f: (
        '-'.join(n for n, on in zip(FLAGS, f, strict=True) if on) or 'plain'
    ),
)
def test_visibility_rule_and_query_agree(event, flags):
    resolved, withdrawn, draft, expired, hide = flags
    now = _now()
    a = create(event)
    db.session.execute(
        update(DbAnnouncement)
        .filter_by(id=a.id)
        .values(
            publish_at=now - timedelta(hours=2),
            expires_at=now + timedelta(hours=-1 if expired else 1),
            resolved_at=now - timedelta(minutes=90) if resolved else None,
            withdrawn_at=now - timedelta(minutes=80) if withdrawn else None,
            is_draft=draft,
            hide_after_expiry=hide,
        )
    )
    db.session.commit()
    expected = not (withdrawn or draft or (expired and hide))

    stored = announcement_repository.find_announcement(event.party.id, a.id)
    queried = db.session.scalars(
        select(DbAnnouncement.id).filter(
            *delivery._visible_to_guests(event.party.id, now)
        )
    ).all()

    assert rules.is_visible_to_guests(stored, now) is expected
    assert (queried == [a.id]) is expected
