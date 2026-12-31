"""
tests.unit.services.announcement.test_editor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from flask import Flask
from flask_babel import Babel
from jinja2 import ChoiceLoader, FileSystemLoader, StrictUndefined
import pytest

from byceps.services.announcement import announcement_form_helpers as helpers
from byceps.services.announcement.models import (
    Accent,
    Announcement,
    AnnouncementCategory,
    AnnouncementID,
    AnnouncementLogEntry,
    AnnouncementLogEntryID,
    AnnouncementPriority,
    AnnouncementUpdate,
    AnnouncementUpdateID,
    DisplayMode,
    Origin,
    UpdateKind,
)
from byceps.services.brand.models import BrandID
from byceps.services.party.models import Party, PartyID
from byceps.services.user.models import UserID


NOW = datetime(2027, 4, 3, 12, 0)  # 14:00 in Berlin
HOUR = timedelta(hours=1)
PARTY = Party(
    id=PartyID('gv-37'),
    brand_id=BrandID('gv'),
    title='GV 37',
    starts_at=NOW - 24 * HOUR,
    ends_at=NOW + 24 * HOUR,
    max_ticket_quantity=None,
    ticket_management_enabled=False,
    seat_management_enabled=False,
    hidden=False,
    canceled=False,
    archived=False,
)


@pytest.fixture(scope='module')
def app():
    app = Flask(__name__)
    app.config['BABEL_DEFAULT_TIMEZONE'] = 'Europe/Berlin'
    Babel(app)
    app.jinja_env.undefined = StrictUndefined
    app.jinja_env.loader = ChoiceLoader(
        [
            FileSystemLoader(
                'byceps/services/announcement/blueprints/common/templates'
            ),
            FileSystemLoader(
                'byceps/services/core/blueprints/common/templates'
            ),
        ]
    )
    app.jinja_env.filters['to_local_input'] = helpers.to_local_input
    app.jinja_env.globals['announcement_when'] = helpers.format_when
    app.jinja_env.globals['announcement_time_data'] = lambda: (
        helpers.build_time_data(None)
    )
    app.jinja_env.globals['url_for'] = lambda endpoint, **values: endpoint
    app.jinja_env.globals['add_page_arg'] = lambda args, page: {'page': page}
    with app.test_request_context():
        yield app


def _message(number=1, **kwargs) -> Announcement:
    values: dict[str, Any] = {
        'id': AnnouncementID(UUID(int=number)),
        'party_id': PARTY.id,
        'origin': Origin.onsite,
        'title': f'Message {number}',
        'highlight': '',
        'body': 'Body <b>text</b>',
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
        'revision': 7,
        'created_at': NOW - HOUR,
        'created_by': UserID(UUID(int=99)),
        'updates': (),
    }
    return Announcement(**(values | kwargs))


def _states() -> dict[str, Announcement]:
    update = AnnouncementUpdate(
        id=AnnouncementUpdateID(UUID(int=50)),
        kind=UpdateKind.resolved,
        text='All fine again',
        created_at=NOW,
        created_by=UserID(UUID(int=99)),
    )
    return {
        'active': _message(1, priority=AnnouncementPriority.urgent),
        'pinned': _message(
            2,
            pinned_until=NOW + HOUR / 2,
            screen_text='Old',
            screen_text_revision=0,
        ),
        'draft': _message(3, is_draft=True, sensitive=True),
        'scheduled': _message(
            4, publish_at=NOW + HOUR, expires_at=NOW + 2 * HOUR
        ),
        'resolved': _message(5, resolved_at=NOW, updates=(update,)),
        'expired': _message(6, expires_at=NOW),
        'withdrawn': _message(7, withdrawn_at=NOW),
        'projector': _message(
            8,
            origin=Origin.projector,
            highlight='AB CD 1',
            screen_keys=('tournament:halle',),
            in_guest_feed=False,
            sensitive=True,
        ),
        'purged': _message(9, title='', body=''),
    }


def _render(app, template, macro, *args) -> str:
    module = app.jinja_env.get_template(
        f'common/announcement/{template}'
    ).module
    return str(getattr(module, macro)(*args))


def _dialog_url(name, message_id):
    return f'/page?dialog={name}&message={message_id}'


def _action_url(operation, message_id):
    return f'/do/{operation}/{message_id}'


def _dialog(app, name, message, *, values=None, error=None) -> str:
    row = helpers.build_row(message, NOW) if message else None
    if values is None:
        if name in ('new', 'edit'):
            values = helpers.build_message_form(message, PARTY, NOW)
        elif name == 'pin':
            values = helpers.build_pin_form(message)
        else:
            values = helpers.build_update_form(message, PARTY, NOW)
    review = None
    if name in ('new', 'edit', 'pin'):
        review = helpers.build_review(
            message, values, NOW, 6, pin=True if name == 'pin' else None
        )
    return _render(
        app,
        '_editor.html',
        'message_dialog',
        name,
        row,
        values,
        error,
        review,
        NOW,
        helpers.to_local_input(NOW),
        _action_url,
        '/page',
        6,
    )


def test_editor_renders_every_state(app):
    states = _states()
    groups = helpers.group_messages(states.values(), NOW)

    html = _render(
        app,
        '_editor.html',
        'message_list',
        groups,
        NOW,
        _dialog_url,
        _action_url,
        {'tournament:halle': 'Main stage'},
        6,
        'On Site',
    )

    assert [key for key, _ in groups] == ['current', 'upcoming', 'past']
    rows = {
        name: html.split(f'id="message-{a.id}"')[1].split('id="message-')[0]
        for name, a in states.items()
    }
    expected = {
        'active': (['update', 'resolve', 'pin', 'edit', 'withdraw'], []),
        'pinned': (['update', 'resolve', 'edit', 'withdraw'], ['unpin']),
        'draft': (['edit', 'delete'], []),
        'scheduled': (['edit', 'delete'], ['publish']),
        'resolved': (['addendum', 'reopen', 'edit', 'withdraw'], []),
        'expired': (['addendum', 'reopen', 'edit', 'withdraw'], []),
        'withdrawn': (['edit', 'delete'], ['restore']),
        'purged': ([], []),
    }
    for name, (dialogs, operations) in expected.items():
        for dialog in ('update', 'resolve', 'pin', 'addendum', 'reopen'):
            found = f'dialog={dialog}&amp;' in rows[name]
            assert found == (dialog in dialogs), (name, dialog)
        for dialog in ('edit', 'delete', 'withdraw'):
            if dialog in dialogs:
                assert f'dialog={dialog}&amp;' in rows[name], (name, dialog)
        for operation in ('unpin', 'publish', 'restore'):
            found = f'action="/do/{operation}/' in rows[name]
            assert found == (operation in operations), (name, operation)
        # Every POST carries the revision.
        assert rows[name].count('<form') == rows[name].count(
            'name="expected_revision" value="7"'
        )
    assert 'Main stage' in rows['projector']
    assert 'screen text is older' in rows['pinned']
    assert '(Text deleted)' in rows['purged']
    assert '<b>text</b>' not in html

    for name, message in [
        ('new', None),
        *[('edit', a) for a in states.values()],
        ('update', states['pinned']),
        ('addendum', states['expired']),
        ('resolve', states['active']),
        ('reopen', states['resolved']),
        ('pin', states['projector']),
        ('withdraw', states['active']),
        ('delete', states['draft']),
    ]:
        out = _dialog(app, name, message)
        assert f'id="ann-{name}"' in out
        assert 'method="post"' in out
        assert 'name="expected_revision"' in out

    assert 'name="screen_text"' in _dialog(app, 'update', states['pinned'])
    assert 'name="confirm_sensitive"' in _dialog(
        app, 'pin', states['projector']
    )
    closed = _dialog(app, 'edit', states['resolved'])
    assert 'name="pin"' not in closed
    assert 'name="expires_at"' not in closed

    typed = helpers.build_message_form(states['active'], PARTY, NOW)
    refused = _dialog(
        app,
        'edit',
        replace(states['active'], revision=8),
        values=typed | {'body': 'My <typed> text'},
        error='The message has been changed in the meantime.',
    )
    assert 'My &lt;typed&gt; text' in refused
    assert 'changed in the meantime' in refused
    assert 'name="expected_revision" value="8"' in refused


def test_log_renders_with_and_without_texts(app):
    def entry(number, operation, **kwargs):
        values: dict[str, Any] = {
            'id': AnnouncementLogEntryID(UUID(int=number)),
            'occurred_at': NOW,
            'party_id': PARTY.id,
            'announcement_id': AnnouncementID(UUID(int=number)),
            'operation': operation,
            'revision': 2,
            'module': 'onsite',
            'initiator_id': None,
            'before': None,
            'after': None,
        }
        return AnnouncementLogEntry(**(values | kwargs))

    class Page:
        pages = 1

    rows = helpers.build_log_rows(
        [
            entry(
                1,
                'edited',
                before={'expires_at': NOW.isoformat(), 'sensitive': False},
                after={
                    'expires_at': (NOW + HOUR).isoformat(),
                    'sensitive': True,
                },
            ),
            entry(2, 'expired', module=''),
            entry(3, 'texts-purged', announcement_id=None),
            entry(4, 'published', module='projector'),
            entry(5, 'published'),
            entry(6, 'released', module=''),
            entry(7, 'scheduled'),
        ],
        {AnnouncementID(UUID(int=1)): 'Showers'},
    )

    assert [row.operation for row in rows[3:]] == [
        'Released',
        'Published',
        'Published',
        'Scheduled for publication',
    ]

    html = _render(
        app,
        '_log.html',
        'log_table',
        rows,
        Page(),
        {},
        {'onsite': 'On Site'},
        '.log',
        {},
    )

    assert 'Showers' in html
    assert '2:00' in html and '3:00' in html
    assert 'Text deleted' in html
    assert 'Texts deleted' in html


def _form(**kwargs) -> dict[str, str]:
    values = helpers.build_message_form(None, PARTY, NOW)
    return values | {'title': 'T', 'body': 'B', 'action': 'publish'} | kwargs


def _parse(form, existing=None):
    return helpers.parse_message_form(
        form, existing=existing, party=PARTY, now=NOW
    )


def test_form_converts_local_time_to_utc(app):
    draft, revision, action = _parse(
        _form(
            publish='plan',
            publish_at='2027-04-03T15:00',
            expires_at='2027-04-03T18:30',
            pin='on',
            duration='30',
        )
    ).unwrap()

    assert draft.publish_at == datetime(2027, 4, 3, 13, 0)
    assert draft.expires_at == datetime(2027, 4, 3, 16, 30)
    assert draft.pinned_until == datetime(2027, 4, 3, 13, 30)
    assert (revision, action) == (0, 'publish')
    assert helpers.to_local_input(draft.publish_at) == '2027-04-03T15:00'
    # winter time
    assert helpers.parse_local_input('2027-01-01T12:00') == datetime(
        2027, 1, 1, 11, 0
    )

    for value in ('', 'soon', '2027-04-03T15:00+05:00', '9999-12-31T23:59'):
        result = _parse(_form(expires_at=value))
        assert result.unwrap_err() == helpers.INVALID_TIME_ERROR


def test_kept_pin_and_unchanged_times_stay_exact(app):
    existing = _message(
        pinned_until=NOW + timedelta(minutes=10, seconds=33),
        expires_at=NOW + timedelta(hours=1, seconds=17),
    )
    form = helpers.build_message_form(existing, PARTY, NOW)

    draft, revision, action = _parse(form, existing).unwrap()

    assert form['duration'] == 'keep'
    assert draft.pinned_until == existing.pinned_until
    assert draft.expires_at == existing.expires_at
    assert (revision, action) == (7, 'save')


@pytest.mark.parametrize('minutes', [10, 40])
def test_draft_keeps_the_length_of_its_pin(app, minutes):
    saved = NOW - timedelta(minutes=minutes)
    draft = _message(
        is_draft=True,
        publish_at=saved,
        expires_at=NOW + HOUR,
        pinned_until=saved + HOUR / 2,
    )

    form = helpers.build_message_form(draft, PARTY, NOW)
    parsed, _, _ = _parse(form | {'action': 'publish'}, draft).unwrap()

    assert form['pin'] == 'on'
    assert parsed.pinned_until == NOW + HOUR / 2


def test_pin_of_a_draft_moves_with_a_new_start(app):
    draft = _message(
        is_draft=True,
        publish_at=NOW + HOUR,
        expires_at=NOW + 9 * HOUR,
        pinned_until=NOW + HOUR + HOUR / 2,
    )
    start = NOW + 5 * HOUR

    form = helpers.build_message_form(draft, PARTY, NOW)
    parsed, _, _ = _parse(
        form | {'action': 'draft', 'publish_at': helpers.to_local_input(start)},
        draft,
    ).unwrap()

    assert parsed.publish_at == start
    assert parsed.pinned_until == start + HOUR / 2


@pytest.mark.parametrize(
    ('ends_at', 'changes', 'error'),
    [
        (NOW + HOUR, {'action': 'draft'}, 'already published'),
        (
            NOW + HOUR,
            {'action': 'publish', 'publish_at': '2027-04-04T10:00'},
            'already published',
        ),
        (NOW - HOUR / 4, {'action': 'draft'}, 'not active'),
        (NOW - HOUR / 4, {'action': 'publish'}, 'not active'),
    ],
)
def test_dialog_of_a_message_that_went_live_meanwhile(
    app, ends_at, changes, error
):
    planned = _message(publish_at=NOW - HOUR / 2, expires_at=ends_at)
    opened = helpers.build_message_form(planned, PARTY, NOW - HOUR)
    assert opened['publish'] == 'plan'

    assert error in _parse(opened | changes, planned).unwrap_err()


def test_conflict_comes_before_other_errors(app):
    existing = _message()
    form = helpers.build_message_form(existing, PARTY, NOW)

    result = _parse(
        form | {'expected_revision': '1', 'category': 'x'}, existing
    )

    assert result.unwrap_err() == helpers.STALE_ERROR


def test_projector_fields_survive_editing(app):
    existing = _states()['projector']
    form = helpers.build_message_form(existing, PARTY, NOW)

    draft, _, _ = _parse(form | {'title': 'New'}, existing).unwrap()

    assert draft.origin is Origin.projector
    assert draft.highlight == 'AB CD 1'
    assert draft.screen_keys == ('tournament:halle',)
    assert (draft.display_mode, draft.accent) == (
        existing.display_mode,
        existing.accent,
    )
    assert not draft.in_guest_feed


def test_sensitive_message_needs_confirmation(app):
    refused = helpers.CONFIRM_SENSITIVE_ERROR
    assert _parse(_form(sensitive='on')).unwrap_err() == refused
    assert _parse(_form(sensitive='on', confirm_sensitive='on')).is_ok()
    assert _parse(_form(sensitive='on', action='draft')).is_ok()

    screen_only = _states()['projector']
    edit = helpers.build_message_form(screen_only, PARTY, NOW)
    assert _parse(edit, screen_only).is_ok()
    assert _parse(edit | {'pin': 'on'}, screen_only).unwrap_err() == refused

    pin = helpers.build_pin_form(screen_only)
    result = helpers.parse_pin_form(pin, existing=screen_only, now=NOW)
    assert result.unwrap_err() == refused
    pinned_until, revision = helpers.parse_pin_form(
        pin | {'confirm_sensitive': 'on', 'duration': '120'},
        existing=screen_only,
        now=NOW,
    ).unwrap()
    assert (pinned_until, revision) == (screen_only.expires_at, 7)


def test_bad_input_is_refused(app):
    existing = _message()

    assert _parse(_form(category='x')).unwrap_err() == (
        helpers.INVALID_INPUT_ERROR
    )
    assert _parse(_form(pin='on', duration='keep')).is_err()
    assert _parse(_form(expected_revision=''), existing).is_err()
    assert helpers.parse_update_form({'text': 'x'}, existing=existing).is_err()
    for duration in ('', '17', 'keep'):
        form = helpers.build_pin_form(existing) | {'duration': duration}
        assert helpers.parse_pin_form(form, existing=existing, now=NOW).is_err()

    update = helpers.parse_update_form(
        helpers.build_update_form(existing, PARTY, NOW) | {'screen_text': ' '},
        existing=existing,
    ).unwrap()
    assert update.screen_text is None
    assert update.expires_at == PARTY.ends_at


# fmt: off
@pytest.mark.parametrize(
    ('values', 'pinned', 'outcome'),
    [
        ({},                       False, 'Afterwards shown as expired'),
        ({'after_expiry': 'hide'}, False, 'Afterwards hidden'),
        ({},                       True,  'Afterwards only on the guest page'),
        ({'after_expiry': 'hide', 'duration': 'validity'}, True, 'Afterwards no longer visible'),
    ],
)
# fmt: on
def test_review_tells_what_happens_afterwards(app, values, pinned, outcome):
    typed = helpers.build_message_form(None, PARTY, NOW) | values
    if pinned:
        typed['pin'] = 'on'

    html = _dialog(app, 'new', None, values=typed)

    assert f'{outcome}</span>' in html
    shown = html.split('data-ann-row="screen"')[1].split('</li>')[0]
    assert ('>Also ones that you create later</span>' in shown) == pinned


def test_review_of_a_screen_only_message(app):
    message = _message(origin=Origin.projector, in_guest_feed=False)
    html = _dialog(app, 'edit', message)

    assert 'Afterwards no longer on the screens</span>' in html


# fmt: off
@pytest.mark.parametrize(
    ('moment', 'expected'),
    [
        (datetime(2026, 6, 20, 13, 0), '15:00'),
        (datetime(2026, 6, 19, 19, 45), 'Fri 21:45'),
        (datetime(2026, 6, 10, 19, 45), '10.6. 21:45'),
    ],
)
# fmt: on
def test_times_name_the_day_as_briefly_as_possible(app, moment, expected):
    party = replace(
        PARTY,
        starts_at=datetime(2026, 6, 19, 15, 0),
        ends_at=datetime(2026, 6, 21, 12, 0),
    )
    now = datetime(2026, 6, 20, 8, 0)

    with app.test_request_context():
        assert helpers.format_when(moment, now, party) == expected
