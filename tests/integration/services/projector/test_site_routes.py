"""
tests.integration.services.projector.test_site_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta

from babel.support import NullTranslations
import flask_babel
import pytest

from byceps.services.announcement.models import (
    Accent,
    AnnouncementCategory,
    AnnouncementPriority,
    DisplayMode,
)
from byceps.services.lan_tournament import tournament_projector_service
from byceps.services.menu_card import menu_card_service
from byceps.services.orga_team import orga_team_service
from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.services.projector import projector_show_service
from byceps.services.projector.models import Orientation, ProjectorShowItem
from byceps.services.site.models import SiteID
from byceps.util.uuid import generate_uuid7

from tests.helpers import create_site, generate_token, http_client
from tests.integration.services.announcement.conftest import Event, create


@pytest.fixture(scope='module')
def brand(make_brand, admin_app):
    return make_brand()


@pytest.fixture(scope='module')
def orga(make_user):
    return make_user()


def _create_event(brand, orga) -> Event:
    now = datetime.utcnow()
    party = party_service.create_party(
        PartyID(generate_token()),
        brand,
        generate_token(),
        now - timedelta(days=1),
        now + timedelta(days=3),
    )
    team = orga_team_service.create_team(party.id, generate_token())
    orga_team_service.create_membership(team.id, orga.id, None)
    return Event(party, orga)


@pytest.fixture(scope='module')
def event(brand, orga):
    return _create_event(brand, orga)


@pytest.fixture(scope='module')
def other_event(brand, orga):
    return _create_event(brand, orga)


@pytest.fixture(scope='module')
def make_app(make_site_app, brand):
    def _wrapper(party_id):
        token = generate_token()
        server_name = f'{token}.test'.lower()
        create_site(
            SiteID(token), brand.id, server_name=server_name, party_id=party_id
        )
        return make_site_app(server_name, SiteID(token))

    return _wrapper


@pytest.fixture(scope='module')
def app(make_app, event):
    return make_app(event.party.id)


def _create_screen(event, name):
    return tournament_projector_service.create_screen(
        event.party.id, name, initiator_id=event.orga.id
    ).unwrap()


@pytest.fixture(scope='module')
def screen_key(event):
    return f'tournament:{_create_screen(event, "Hall").slug}'


@pytest.fixture(scope='module')
def menu_slug(event):
    card = menu_card_service.create_card(
        event.party.id, 'Food', 'catering'
    ).unwrap()
    menu_card_service.set_published(card.id, True).unwrap()
    return card.slug


@pytest.fixture(autouse=True)
def english(monkeypatch):
    """Show the msgids, whatever catalogue is compiled."""
    translations = NullTranslations()
    monkeypatch.setattr(
        flask_babel.Domain, 'get_translations', lambda self: translations
    )


def _get(app, path):
    with http_client(app) as client:
        return client.get(f'http://{app.config["SERVER_NAME"]}{path}')


def _messages(app, key):
    return _get(app, f'/projector/messages?screen={key}')


def test_messages_holds_only_what_the_screen_shows(app, event, screen_key):
    now = datetime.utcnow()
    create(
        event,
        screen_keys=(screen_key,),
        category=AnnouncementCategory.tech,
        body='Network is down.',
        priority=AnnouncementPriority.urgent,
    )
    create(
        event,
        screen_keys=(screen_key,),
        display_mode=DisplayMode.rotation,
        banner_at_top=True,
        accent=Accent.green,
        seconds_per_round=30,
    )
    create(event, screen_keys=('tournament:elsewhere',), title='Not here')
    create(event, screen_keys=(screen_key,), is_draft=True)
    create(
        event,
        screen_keys=(screen_key,),
        publish_at=now + timedelta(hours=1),
    )

    response = _messages(app, screen_key)

    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    urgent, rotating = response.get_json()['messages']
    assert set(urgent) == {
        'id',
        'revision',
        'title',
        'highlight',
        'text',
        'accent',
        'mode',
        'at_top',
        'seconds',
        'seconds_left',
    }
    assert urgent['title'] == 'Technology'
    assert urgent['highlight'] == ''
    assert urgent['text'] == 'Parking'
    assert urgent['accent'] == 'red'
    assert urgent['mode'] == 'banner'
    assert isinstance(urgent['seconds_left'], int)
    assert 7100 < urgent['seconds_left'] <= 7200
    assert (rotating['mode'], rotating['at_top']) == ('rotation', True)
    assert (rotating['accent'], rotating['seconds']) == ('green', 30)


def test_messages_of_an_unknown_screen_give_404(
    app, event, other_event, screen_key
):
    foreign = f'tournament:{_create_screen(other_event, "Foyer").slug}'

    for key in ('tournament:nowhere', 'show:nowhere', '', '%00', foreign):
        assert _messages(app, key).status_code == 404, key

    assert _get(app, '/projector/messages').status_code == 404


def test_messages_of_a_site_without_party_give_404(make_app, screen_key):
    assert _messages(make_app(None), screen_key).status_code == 404


def test_screen_pages_load_the_banner(app, event, screen_key, menu_slug):
    tournament_slug = screen_key.removeprefix('tournament:')

    for path, key in (
        (f'/lan-tournaments/screens/{tournament_slug}', screen_key),
        (f'/menu/screens/{menu_slug}/portrait', f'menu:{menu_slug}:portrait'),
        (f'/menu/screens/{menu_slug}/landscape', f'menu:{menu_slug}:landscape'),
    ):
        response = _get(app, path)

        assert response.status_code == 200
        body = response.get_data(as_text=True)
        url = f'/projector/messages?screen={key.replace(":", "%3A")}'
        assert (
            f'data-messages-url="{url}"' in body
            or f'data-messages-url="/projector/messages?screen={key}"' in body
        )
        assert 'behavior/projector_banner.js' in body
        assert '<template data-projector-brand>' in body
        assert f'data-brand="{event.party.title}"' in body
        assert 'data-count="Announcement {number} / {total}"' in body
        assert _messages(app, key).status_code == 200


def _create_show(event, name, *source_keys, announcements_only=False):
    show = projector_show_service.create_show(
        event.party.id,
        name,
        orientation=Orientation.landscape,
        initiator_id=event.orga.id,
    ).unwrap()

    return projector_show_service.update_show(
        event.party.id,
        show.id,
        name=show.name,
        orientation=show.orientation,
        announcements_only=announcements_only,
        items=[
            ProjectorShowItem(source_key=key, seconds=10) for key in source_keys
        ],
        expected_revision=show.revision,
        initiator_id=event.orga.id,
    ).unwrap()


def test_show_lists_the_present_screens(app, event, screen_key, menu_slug):
    slug = screen_key.removeprefix('tournament:')
    show = _create_show(
        event, 'Entrance', screen_key, f'menu:{menu_slug}:portrait'
    )

    page = _get(app, f'/projector/shows/{show.slug}')
    state = _get(app, f'/projector/shows/{show.slug}/state')

    assert page.status_code == state.status_code == 200
    assert page.headers['Cache-Control'] == 'no-store'
    assert state.headers['Cache-Control'] == 'no-store'
    body = page.get_data(as_text=True)
    assert f'data-state-url="/projector/shows/{show.slug}/state"' in body
    assert 'behavior/projector_show.js' in body
    assert f'show%3A{show.slug}"' in body or f'show:{show.slug}"' in body
    assert 'data-announcements-only' not in body
    assert state.get_json() == {
        'revision': show.revision,
        'announcements_only': False,
        'items': [
            {'url': f'/lan-tournaments/screens/{slug}', 'seconds': 10},
            {'url': f'/menu/screens/{menu_slug}/portrait', 'seconds': 10},
        ],
    }

    # The show page may hold the screens in frames.
    for item in state.get_json()['items']:
        screen = _get(app, item['url'] + '?embedded=1')
        assert screen.status_code == 200
        assert 'X-Frame-Options' not in screen.headers
        assert 'Content-Security-Policy' not in screen.headers


def test_show_of_announcements_only_has_no_items(app, event, screen_key):
    show = _create_show(event, 'News', screen_key, announcements_only=True)

    body = _get(app, f'/projector/shows/{show.slug}').get_data(as_text=True)
    state = _get(app, f'/projector/shows/{show.slug}/state').get_json()

    assert 'data-announcements-only' in body
    assert state['items'] == []
    assert state['announcements_only'] is True


def test_show_of_another_party_is_not_found(app, other_event):
    foreign = _create_show(other_event, 'Elsewhere')

    for slug in (foreign.slug, 'nowhere', '%00'):
        assert _get(app, f'/projector/shows/{slug}').status_code == 404
        assert _get(app, f'/projector/shows/{slug}/state').status_code == 404


def test_single_message_on_air(app, event):
    message = create(event, display_mode=DisplayMode.fullscreen)
    path = f'/projector/messages/{message.id}'

    page = _get(app, path)
    state = _get(app, f'{path}/state')

    assert page.status_code == state.status_code == 200
    assert page.headers['Cache-Control'] == 'no-store'
    assert state.headers['Cache-Control'] == 'no-store'
    body = page.get_data(as_text=True)
    assert f'data-state-url="{path}/state"' in body
    assert 'Parking' not in body
    assert state.get_json()['message']['text'] == 'Parking'


def test_single_message_off_air_tells_nothing(app, event, other_event):
    now = datetime.utcnow()
    fullscreen = DisplayMode.fullscreen
    hidden = [
        create(event, display_mode=fullscreen, is_draft=True).id,
        create(
            event,
            display_mode=fullscreen,
            publish_at=now + timedelta(hours=1),
        ).id,
        create(other_event, display_mode=fullscreen).id,
        create(event, display_mode=DisplayMode.banner).id,
        generate_uuid7(),
    ]

    bodies = set()
    for message_id in hidden:
        path = f'/projector/messages/{message_id}'
        page = _get(app, path)
        state = _get(app, f'{path}/state')

        assert page.status_code == state.status_code == 200
        assert state.get_json() == {'message': None}
        bodies.add(page.get_data(as_text=True).replace(str(message_id), '<id>'))

    assert len(bodies) == 1
