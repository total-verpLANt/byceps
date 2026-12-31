"""
tests.integration.services.announcement.conftest
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
from typing import Any, NamedTuple

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.announcement import (
    announcement_log_service,
    announcement_service as service,
)
from byceps.services.announcement.dbmodels import DbAnnouncement
from byceps.services.announcement.models import (
    Accent,
    AnnouncementCategory,
    AnnouncementDraft,
    AnnouncementPriority,
    DisplayMode,
    Origin,
)
from byceps.services.orga_team import orga_team_service
from byceps.services.party import party_service
from byceps.services.party.models import Party, PartyID
from byceps.services.user.models import User

from tests.helpers import generate_token


class Event(NamedTuple):
    party: Party
    orga: User


@pytest.fixture
def make_event(make_brand, make_user):
    """Create a running party with one orga."""

    def _wrapper(*, ends_in: timedelta = timedelta(days=3)) -> Event:
        now = datetime.utcnow()
        party = party_service.create_party(
            PartyID(generate_token()),
            make_brand(),
            generate_token(),
            now - timedelta(days=1),
            now + ends_in,
        )
        orga = make_user()
        team = orga_team_service.create_team(party.id, generate_token())
        orga_team_service.create_membership(team.id, orga.id, None)
        return Event(party, orga)

    return _wrapper


@pytest.fixture
def event(make_event) -> Event:
    return make_event()


@pytest.fixture
def other_event(make_event) -> Event:
    return make_event()


def make_draft(**overrides) -> AnnouncementDraft:
    now = datetime.utcnow()
    values: dict[str, Any] = {
        'origin': Origin.onsite,
        'title': 'Parking',
        'highlight': '',
        'body': 'Please keep the gate clear.',
        'screen_text': '',
        'category': AnnouncementCategory.orga,
        'priority': AnnouncementPriority.normal,
        'sensitive': False,
        'in_guest_feed': True,
        'screen_keys': ('tournament:main',),
        'all_screens': False,
        'display_mode': DisplayMode.banner,
        'banner_at_top': False,
        'accent': Accent.orange,
        'is_draft': False,
        'publish_at': now,
        'expires_at': now + timedelta(hours=2),
        'pinned_until': None,
        'hide_after_expiry': False,
    }
    return AnnouncementDraft(**(values | overrides))


def create(event: Event, **overrides):
    return service.create_announcement(
        event.party.id,
        make_draft(**overrides),
        initiator_id=event.orga.id,
        module=Origin.onsite,
    ).unwrap()


def act(writer, event: Event, a, *args, **kwargs):
    """Call a writer on the current revision of the announcement."""
    return writer(
        event.party.id,
        a.id,
        *args,
        a.revision,
        initiator_id=event.orga.id,
        module=Origin.onsite,
        **kwargs,
    )


def expire(a) -> None:
    """Move the end of the announcement into the past."""
    now = datetime.utcnow()
    db.session.execute(
        update(DbAnnouncement)
        .filter_by(id=a.id)
        .values(
            publish_at=now - timedelta(hours=2),
            expires_at=now - timedelta(hours=1),
        )
    )
    db.session.commit()


def user_operations(party_id: PartyID) -> list[str]:
    """Return the operations of users, oldest first."""
    entries = announcement_log_service.get_entries_for_party(party_id, page=1)
    return [e.operation for e in reversed(entries.items) if e.initiator_id]


def _soon(**kwargs) -> datetime:
    return datetime.utcnow() + timedelta(**kwargs)


def _scheduled(event):
    return create(event, publish_at=_soon(hours=1))


def _pinned(event):
    return create(event, pinned_until=_soon(hours=1))


def _expired(event):
    a = create(event)
    expire(a)
    return a


def _withdrawn(event):
    return act(service.withdraw, event, create(event)).unwrap()


class Writer(NamedTuple):
    prepare: object  # creates the announcement to work on
    writer: object
    args: object  # returns the arguments of the writer
    operation: str


# `create_announcement` is covered by the tests themselves.
WRITERS = {
    'edit': Writer(
        create,
        service.edit_announcement,
        lambda: (make_draft(title='New'),),
        'edited',
    ),
    'update': Writer(create, service.add_update, lambda: ('More.',), 'updated'),
    'addendum': Writer(
        _expired, service.add_update, lambda: ('Late.',), 'addendum-added'
    ),
    'resolve': Writer(create, service.resolve, lambda: ('Done.',), 'resolved'),
    'reopen': Writer(
        _expired,
        service.reopen,
        lambda: ('Again.', _soon(hours=1)),
        'reopened',
    ),
    'pin': Writer(create, service.pin, lambda: (_soon(hours=1),), 'pinned'),
    'unpin': Writer(_pinned, service.unpin, tuple, 'unpinned'),
    'withdraw': Writer(create, service.withdraw, tuple, 'withdrawn'),
    'restore': Writer(_withdrawn, service.restore, tuple, 'restored'),
    'publish': Writer(_scheduled, service.publish, tuple, 'published'),
    'extend': Writer(create, service.extend, tuple, 'extended'),
    'end_broadcast': Writer(
        create, service.end_broadcast, tuple, 'broadcast-ended'
    ),
    'delete': Writer(_scheduled, service.delete, tuple, 'deleted'),
}
