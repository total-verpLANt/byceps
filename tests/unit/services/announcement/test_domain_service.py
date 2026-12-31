"""
tests.unit.services.announcement.test_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import fields, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from byceps.services.announcement import (
    announcement_domain_service as domain_service,
)
from byceps.services.announcement.models import (
    Accent,
    Announcement,
    AnnouncementCategory,
    AnnouncementDraft,
    AnnouncementID,
    AnnouncementPriority,
    AnnouncementStatus,
    AnnouncementUpdate,
    AnnouncementUpdateID,
    DisplayMode,
    Origin,
    UpdateKind,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID


NOW = datetime(2027, 4, 3, 14, 0)
HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)
SCREEN = 'tournament:halle'


def _announcement(**kwargs) -> Announcement:
    values: dict[str, Any] = {
        'id': AnnouncementID(UUID(int=1)),
        'party_id': PartyID('gv-37'),
        'origin': Origin.onsite,
        'title': 'Duschen',
        'highlight': '',
        'body': 'Bis 16 Uhr offen.',
        'screen_text': '',
        'screen_text_revision': 1,
        'category': AnnouncementCategory.orga,
        'priority': AnnouncementPriority.normal,
        'sensitive': False,
        'in_guest_feed': True,
        'screen_keys': (),
        'all_screens': False,
        'display_mode': DisplayMode.banner,
        'banner_at_top': False,
        'accent': Accent.orange,
        'is_draft': False,
        'publish_at': NOW - HOUR,
        'expires_at': NOW + HOUR,
        'pinned_until': None,
        'hide_after_expiry': False,
        'resolved_at': None,
        'withdrawn_at': None,
        'text_revision': 1,
        'revision': 1,
        'created_at': NOW - HOUR,
        'created_by': UserID(UUID(int=2)),
        'updates': (),
    }
    return Announcement(**(values | kwargs))


def _draft(**kwargs) -> AnnouncementDraft:
    announcement = _announcement()
    values: dict[str, Any] = {
        f.name: getattr(announcement, f.name) for f in fields(AnnouncementDraft)
    }
    return AnnouncementDraft(**(values | kwargs))


def _update(text: str, created_at: datetime) -> AnnouncementUpdate:
    return AnnouncementUpdate(
        id=AnnouncementUpdateID(UUID(int=3)),
        kind=UpdateKind.update,
        text=text,
        created_at=created_at,
        created_by=UserID(UUID(int=2)),
    )


# fmt: off
@pytest.mark.parametrize(
    ('changes', 'now', 'expected'),
    [
        ({'withdrawn_at': NOW, 'is_draft': True}, NOW, 'withdrawn'),
        ({'is_draft': True, 'publish_at': NOW + HOUR}, NOW, 'draft'),
        ({'publish_at': NOW}, NOW - SECOND, 'scheduled'),
        ({'publish_at': NOW}, NOW, 'active'),
        ({'resolved_at': NOW, 'expires_at': NOW}, NOW, 'resolved'),
        ({'expires_at': NOW}, NOW - SECOND, 'active'),
        ({'expires_at': NOW}, NOW, 'expired'),
    ],
)
# fmt: on
def test_status_at(changes, now, expected):
    announcement = _announcement(**changes)

    actual = domain_service.status_at(announcement, now)

    assert actual is AnnouncementStatus(expected)


def test_pin_ends_with_the_message():
    announcement = _announcement(pinned_until=NOW + 3 * HOUR)

    assert domain_service.pin_ends_at(announcement) == NOW + HOUR
    assert domain_service.is_pinned_at(announcement, NOW + HOUR - SECOND)
    assert not domain_service.is_pinned_at(announcement, NOW + HOUR)


def test_pin_of_an_inactive_message_has_no_effect():
    announcement = _announcement(pinned_until=NOW + HOUR, resolved_at=NOW)

    assert not domain_service.is_pinned_at(announcement, NOW)
    assert domain_service.select_for_screen([announcement], SCREEN, NOW) == []


# fmt: off
@pytest.mark.parametrize(
    ('changes', 'expected'),
    [
        ({}, True),
        ({'in_guest_feed': False}, False),
        ({'publish_at': NOW + SECOND}, False),
        ({'is_draft': True}, False),
        ({'withdrawn_at': NOW}, False),
        ({'expires_at': NOW}, True),
        ({'expires_at': NOW, 'hide_after_expiry': True}, False),
        (
            {'expires_at': NOW, 'hide_after_expiry': True, 'resolved_at': NOW},
            False,
        ),
        ({'expires_at': NOW + SECOND, 'hide_after_expiry': True, 'resolved_at': NOW}, True),
    ],
)
# fmt: on
def test_is_visible_to_guests(changes, expected):
    announcement = _announcement(**changes)

    assert domain_service.is_visible_to_guests(announcement, NOW) is expected


def test_two_pins_coexist():
    newer = _announcement(pinned_until=NOW + HOUR, publish_at=NOW - SECOND)
    urgent = _announcement(
        pinned_until=NOW + HOUR, priority=AnnouncementPriority.urgent
    )
    updated = _announcement(
        all_screens=True,
        publish_at=NOW - HOUR,
        updates=(_update('Neu', NOW),),
    )
    elsewhere = _announcement(screen_keys=('show:eingang',))

    actual = domain_service.select_for_screen(
        [newer, elsewhere, updated, urgent], SCREEN, NOW
    )

    assert actual == [urgent, updated, newer]


def test_stale_screen_text_falls_back_to_the_update():
    fresh = _announcement(screen_text='Kurz', updates=(_update('Neu', NOW),))
    stale = replace(fresh, text_revision=2)

    assert domain_service.text_for_screen(fresh) == 'Kurz'
    assert domain_service.text_for_screen(stale) == 'Neu'
    assert (
        domain_service.text_for_screen(replace(stale, updates=())) == 'Duschen'
    )


def test_screen_text_fallback_is_cut():
    announcement = _announcement(updates=(_update('x' * 600, NOW),))

    actual = domain_service.text_for_screen(announcement)

    assert actual == 'x' * 119 + '…'


def test_projector_message_shows_body_or_newest_update_uncut():
    announcement = _announcement(origin=Origin.projector, body='y' * 650)
    updated = replace(
        announcement,
        updates=(_update('alt', NOW - SECOND), _update('neu', NOW)),
    )

    assert domain_service.text_for_screen(announcement) == 'y' * 650
    assert domain_service.text_for_screen(updated) == 'neu'


# fmt: off
@pytest.mark.parametrize(
    ('changes', 'on_air', 'ends_at'),
    [
        ({}, False, NOW + HOUR),
        ({'screen_keys': (SCREEN,)}, True, NOW + HOUR),
        ({'pinned_until': NOW + SECOND}, True, NOW + SECOND),
        ({'pinned_until': NOW + SECOND, 'all_screens': True}, True, NOW + HOUR),
        ({'pinned_until': NOW}, False, NOW),
    ],
)
# fmt: on
def test_on_air(changes, on_air, ends_at):
    announcement = _announcement(**changes)

    assert domain_service.is_on_air(announcement, NOW) is on_air
    assert domain_service.air_ends_at(announcement) == ends_at


def test_due_transitions():
    announcement = _announcement(pinned_until=NOW)
    release = ('released', NOW - HOUR)
    pin_end = ('pin-expired', NOW)
    expiry = ('expired', NOW + HOUR)

    def due(now, **changes):
        return domain_service.due_transitions(
            replace(announcement, **changes), now
        )

    assert due(NOW - HOUR - SECOND) == []
    assert due(NOW - SECOND) == [release]
    assert due(NOW + HOUR) == [release, pin_end, expiry]
    assert due(NOW + HOUR, is_draft=True) == []
    assert due(NOW + HOUR, resolved_at=NOW - SECOND) == [release]
    assert due(NOW + HOUR, withdrawn_at=NOW + SECOND) == [release, pin_end]
    assert due(NOW + HOUR, withdrawn_at=NOW - 2 * HOUR) == []


# fmt: off
@pytest.mark.parametrize(
    'changes',
    [
        {},
        {'title': 'x' * 90, 'highlight': 'x' * 32, 'screen_text': 'x' * 120},
        {'body': 'x' * 649 + '\r\n'},
        {'origin': Origin.projector, 'body': '', 'highlight': 'AB CD 123'},
        {'screen_keys': (SCREEN, 'show:eingang', 'menu:bar-2:portrait')},
        {'origin': Origin.projector, 'title': 'x' * 32},
        {'seconds_per_round': 5},
        {'seconds_per_round': 120},
        {'is_draft': True, 'body': ''},
        {'is_draft': True, 'origin': Origin.projector, 'body': ''},
        {'is_draft': True, 'expires_at': NOW - 2 * HOUR, 'pinned_until': NOW - 3 * HOUR},
    ],
)
# fmt: on
def test_validate_draft_accepts(changes):
    assert domain_service.validate_draft(_draft(**changes), NOW).is_ok()


# fmt: off
@pytest.mark.parametrize(
    ('changes', 'error'),
    [
        ({'title': ' '}, domain_service.TITLE_LENGTH_ERROR),
        ({'title': 'x' * 91}, domain_service.TITLE_LENGTH_ERROR),
        ({'highlight': 'x' * 33}, domain_service.HIGHLIGHT_LENGTH_ERROR),
        ({'body': 'x' * 651}, domain_service.BODY_LENGTH_ERROR),
        ({'screen_text': 'x' * 121}, domain_service.SCREEN_TEXT_LENGTH_ERROR),
        ({'title': 'a\nb'}, domain_service.FORBIDDEN_CHARACTER_ERROR),
        ({'highlight': 'a\u202eb'}, domain_service.FORBIDDEN_CHARACTER_ERROR),
        ({'screen_text': 'a\tb'}, domain_service.FORBIDDEN_CHARACTER_ERROR),
        ({'body': 'a\x00b'}, domain_service.FORBIDDEN_CHARACTER_ERROR),
        ({'body': '', 'highlight': 'x'}, domain_service.BODY_REQUIRED_ERROR),
        ({'origin': Origin.projector, 'body': ' '}, domain_service.BROADCAST_INCOMPLETE_ERROR),
        ({'origin': Origin.projector, 'title': ' '}, domain_service.BROADCAST_INCOMPLETE_ERROR),
        ({'origin': Origin.projector, 'title': 'x' * 33}, domain_service.BROADCAST_TITLE_LENGTH_ERROR),
        ({'screen_keys': ('menu:bar',)}, domain_service.UNKNOWN_SCREEN_ERROR),
        ({'screen_keys': (SCREEN, 'show:A/..')}, domain_service.UNKNOWN_SCREEN_ERROR),
        ({'seconds_per_round': 4}, domain_service.SECONDS_PER_ROUND_ERROR),
        ({'seconds_per_round': 121}, domain_service.SECONDS_PER_ROUND_ERROR),
        ({'is_draft': True, 'seconds_per_round': 4}, domain_service.SECONDS_PER_ROUND_ERROR),
        ({'expires_at': NOW - HOUR}, domain_service.EXPIRY_NOT_AFTER_RELEASE_ERROR),
        ({'pinned_until': NOW - HOUR}, domain_service.PIN_NOT_AFTER_RELEASE_ERROR),
    ],
)
# fmt: on
def test_validate_draft_refuses(changes, error):
    result = domain_service.validate_draft(_draft(**changes), NOW)

    assert result.unwrap_err() == error


# fmt: off
@pytest.mark.parametrize(
    ('text', 'error'),
    [
        ('x', None),
        ('x' * 598 + '\r\ny', None),
        (' \n', domain_service.UPDATE_TEXT_LENGTH_ERROR),
        ('x' * 601, domain_service.UPDATE_TEXT_LENGTH_ERROR),
        ('a\x07b', domain_service.FORBIDDEN_CHARACTER_ERROR),
    ],
)
# fmt: on
def test_validate_update_text(text, error):
    result = domain_service.validate_update_text(text)

    assert (result.unwrap_err() if result.is_err() else None) == error
