"""
tests.integration.services.onsite.test_distribution
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

One message from the orga to every place that shows it.
"""

from datetime import datetime, timedelta
import re

import pytest

from byceps.services.announcement import (
    announcement_log_service,
    announcement_repository,
)
from byceps.services.announcement.announcement_form_helpers import (
    to_local_input,
)
from byceps.services.announcement.models import Origin
from byceps.services.lan_tournament import tournament_projector_service
from byceps.services.menu_card import menu_card_service
from byceps.services.orga_team import orga_team_service
from byceps.services.projector import projector_show_service
from byceps.services.projector.models import Orientation
from byceps.services.ticketing import ticket_creation_service

from tests.helpers import generate_token, log_in_user

from . import test_site_routes
from .test_site_edit_routes import _grant
from .test_site_routes import _call_global, _text


ADMIN_URL = 'http://admin.acmecon.test'
ADMIN_PERMISSIONS = {
    'admin.access',
    'announcement.publish',
    'announcement.view_log',
    'onsite.manage',
    'onsite.view',
    'projector.manage',
    'projector.view',
}

# Texts that occur nowhere else.
TITLE = 'Zebra crossing 7c1f'
BODY = 'Full wording for guests 9d2e, far longer than a screen shows.'
SCREEN = 'Wall wording 4a8b'
PLAIN_TITLE = 'Unpinned neighbour 2b6a'

STRIP_TITLES = 'announcement_strip()|map(attribute="title")|list'
STRIP_TEXTS = 'announcement_strip()|map(attribute="text")|list'


site = test_site_routes.site


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(ADMIN_PERMISSIONS)
    log_in_user(user.id)
    return user


@pytest.fixture()
def admin_client(admin_app, make_client, admin, site):
    team = orga_team_service.create_team(site.party.id, generate_token())
    orga_team_service.create_membership(team.id, admin.id, None)
    return make_client(admin_app, user_id=admin.id)


def _onsite_url(site, path: str) -> str:
    return f'{ADMIN_URL}/onsite/parties/{site.party.id}{path}'


def _projector_url(site, path: str) -> str:
    return f'{ADMIN_URL}/projector/parties/{site.party.id}{path}'


def _form(**overrides) -> dict[str, str]:
    """Return the fields of the message dialog."""
    expires_at = datetime.utcnow() + timedelta(hours=2)
    return {
        'title': TITLE,
        'body': BODY,
        'screen_text': SCREEN,
        'category': 'tech',
        'priority': 'normal',
        'publish': 'now',
        'expires_at': to_local_input(expires_at),
        'duration': '30',
        'expected_revision': '0',
    } | overrides


def _messages(site):
    return announcement_repository.get_announcements_for_party(site.party.id)


def _create_in_onsite(site, admin_client, **overrides):
    known = {a.id for a in _messages(site)}

    response = admin_client.post(
        _onsite_url(site, '/messages'), data=_form(**overrides)
    )

    assert response.status_code == 302
    (created,) = [a for a in _messages(site) if a.id not in known]
    return created


def _create_screens(site) -> list[str]:
    """Set up a tournament screen, a portrait menu and a combined show."""
    tournament_screen = tournament_projector_service.create_screen(
        site.party.id, 'Hall', initiator_id=site.orga.id
    ).unwrap()
    card = menu_card_service.create_card(
        site.party.id, 'Food', 'catering'
    ).unwrap()
    menu_card_service.set_published(card.id, True).unwrap()
    show = projector_show_service.create_show(
        site.party.id,
        'Entrance',
        orientation=Orientation.landscape,
        initiator_id=site.orga.id,
    ).unwrap()

    return [
        f'tournament:{tournament_screen.slug}',
        f'menu:{card.slug}:portrait',
        f'show:{show.slug}',
    ]


def _screen(site, key: str):
    response = site.get(None, f'/projector/messages?screen={key}')
    assert response.status_code == 200, key
    return response


def _screen_texts(site, key: str) -> list[str]:
    return [m['text'] for m in _screen(site, key).get_json()['messages']]


def _checked_in_user(site, category):
    user = site.make_user()
    ticket_creation_service.create_ticket(
        category, user, user=user
    ).user_checked_in = True
    return user


def _split_page(site, user) -> tuple[str, str]:
    """Return the guest page above the message list, and the list."""
    response = site.get(user)
    assert response.status_code == 200
    top, separator, rest = _text(response).partition('class="ons-read"')
    assert separator
    return top, rest


def _entries(site):
    """Return the log entries of users, newest first."""
    page = announcement_log_service.get_entries_for_party(site.party.id, page=1)
    return [e for e in page.items if e.initiator_id]


def test_pin_reaches_every_destination(
    site,
    admin,
    admin_client,
    make_brand,
    make_party,
    make_ticket_category,
):
    screens = _create_screens(site)
    guest = site.guest()
    checked_in = _checked_in_user(site, site.category)
    other_party = make_party(make_brand(), title=generate_token())
    stranger = _checked_in_user(
        site, make_ticket_category(other_party.id, generate_token())
    )
    for key in screens:
        assert _screen_texts(site, key) == [], key

    _create_in_onsite(site, admin_client, pin='on')
    # Newer than the pin, so that only the pin can put the other one on top.
    _create_in_onsite(
        site,
        admin_client,
        title=PLAIN_TITLE,
        body='Neighbour text 5e0d',
        screen_text='',
    )

    top, rest = _split_page(site, guest)
    assert 'class="ons-pin"' in top
    assert TITLE in top
    assert BODY in top
    assert PLAIN_TITLE not in top
    assert PLAIN_TITLE in rest
    assert SCREEN not in top + rest
    assert _call_global(site, guest, STRIP_TITLES) == '[]'

    assert _call_global(site, checked_in, STRIP_TITLES) == f'["{TITLE}"]'
    assert _call_global(site, checked_in, STRIP_TEXTS) == f'["{BODY}"]'

    refused = site.get(stranger)
    assert refused.status_code == 403
    for text in (TITLE, BODY, SCREEN, PLAIN_TITLE):
        assert text not in _text(refused)
    assert _call_global(site, stranger, STRIP_TITLES) == '[]'

    anonymous = site.get(None)
    assert anonymous.status_code == 302
    assert '/authentication/log_in' in anonymous.location
    assert TITLE not in _text(anonymous)
    assert _call_global(site, None, STRIP_TITLES) == '[]'

    for key in screens:
        response = _screen(site, key)
        assert response.headers['Cache-Control'] == 'no-store', key
        assert _screen_texts(site, key) == [SCREEN], key
        payload = _text(response)
        for private in (
            TITLE,
            BODY,
            PLAIN_TITLE,
            admin.screen_name,
            site.orga.screen_name,
        ):
            assert private not in payload, key


def test_unpin_keeps_the_feed_entry(site, admin_client):
    screens = _create_screens(site)
    checked_in = _checked_in_user(site, site.category)
    message = _create_in_onsite(site, admin_client, pin='on')
    assert _call_global(site, checked_in, STRIP_TITLES) == f'["{TITLE}"]'
    for key in screens:
        assert _screen_texts(site, key) == [SCREEN], key
    path = _onsite_url(site, f'/messages/{message.id}/unpin')

    # A GET must never write.
    assert admin_client.get(path).status_code == 405
    assert _call_global(site, checked_in, STRIP_TITLES) == f'["{TITLE}"]'

    response = admin_client.post(
        path, data={'expected_revision': str(message.revision)}
    )

    assert response.status_code == 302
    assert _call_global(site, checked_in, STRIP_TITLES) == '[]'
    for key in screens:
        assert _screen_texts(site, key) == [], key
    top, rest = _split_page(site, checked_in)
    assert TITLE not in top
    assert 'class="ons-pin"' not in top
    assert TITLE in rest
    assert BODY in rest


def test_new_show_receives_current_pins(site, admin_client):
    _create_in_onsite(site, admin_client, pin='on')
    _create_in_onsite(
        site,
        admin_client,
        title=PLAIN_TITLE,
        screen_text='Not for any screen 8f3c',
    )
    name = f'Late show {generate_token()}'

    response = admin_client.post(
        _projector_url(site, '/shows'),
        data={'name': name, 'orientation': 'portrait'},
    )

    assert response.status_code == 302
    (source,) = [
        s
        for s in projector_show_service.get_shows_for_party(site.party.id)
        if s.name == name
    ]
    assert _screen_texts(site, f'show:{source.slug}') == [SCREEN]


def test_edit_on_the_guest_page_logs_once(site):
    _grant(site.orga, {'announcement.publish'})
    message = site.publish(TITLE)
    path = f'/onsite/messages/{message.id}/edit'
    data = _form(title=PLAIN_TITLE, expected_revision=str(message.revision))
    known = [e.id for e in _entries(site)]

    refused = site.post(site.guest(), path, data)

    assert refused.status_code == 403
    assert [e.id for e in _entries(site)] == known

    response = site.post(site.orga, path, data)

    assert response.status_code == 302
    (entry,) = [e for e in _entries(site) if e.id not in known]
    assert entry.announcement_id == message.id
    assert entry.initiator_id == site.orga.id
    assert entry.module == Origin.onsite.value
    top, rest = _split_page(site, site.guest())
    assert PLAIN_TITLE in top + rest
    assert TITLE not in top + rest


def test_edit_from_either_module_logs_once(site, admin, admin_client):
    onsite_message = _create_in_onsite(site, admin_client)
    wall_title = 'Wall only 3d9a'
    screen_key = _create_screens(site)[0]
    wall_form = {
        'title': wall_title,
        'highlight': '',
        'body': 'Wall body 6c4d',
        'mode': 'banner',
        'accent': 'blue',
        'minutes': '10',
        'shown_minutes': '',
        'seconds': '15',
        'screen_key': [screen_key],
        'reach': 'none',
    }
    created = admin_client.post(
        _projector_url(site, '/broadcasts/release'), data=wall_form
    )
    assert created.status_code == 302
    (wall_message,) = [a for a in _messages(site) if a.title == wall_title]

    changes = [
        (
            Origin.onsite,
            onsite_message,
            _onsite_url(site, f'/messages/{onsite_message.id}/edit'),
            _form(
                title='Changed in place 1a7e',
                expected_revision=str(onsite_message.revision),
            ),
        ),
        (
            Origin.projector,
            wall_message,
            _projector_url(site, f'/broadcasts/{wall_message.id}/release'),
            wall_form
            | {
                'title': 'Changed on the wall 0b5f',
                'expected_revision': str(wall_message.revision),
            },
        ),
    ]
    for module, message, path, data in changes:
        known = [e.id for e in _entries(site)]

        response = admin_client.post(path, data=data)

        assert response.status_code == 302, module
        (entry,) = [e for e in _entries(site) if e.id not in known]
        assert entry.announcement_id == message.id
        assert entry.initiator_id == admin.id
        assert entry.module == module.value

    logs = []
    for url in (_onsite_url(site, ''), _projector_url(site, '')):
        response = admin_client.get(f'{url}?tab=log')
        assert response.status_code == 200
        (body,) = re.findall('<tbody>(.*?)</tbody>', _text(response), re.DOTALL)
        rows = re.findall('<tr>(.*?)</tr>', body, re.DOTALL)
        logs.append([' '.join(row.split()) for row in rows])

    assert logs[0] == logs[1]
    areas = []
    for title in ('Changed in place 1a7e', 'Changed on the wall 0b5f'):
        # The newest row that names the title is the change itself.
        row = next(row for row in logs[0] if title in row)
        areas.append(re.findall('<td>(.*?)</td>', row)[-1])
    assert all(areas)
    assert areas[0] != areas[1]
