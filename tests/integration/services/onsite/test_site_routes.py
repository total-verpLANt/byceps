"""
tests.integration.services.onsite.test_site_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
import html
import re
from zoneinfo import ZoneInfo

from babel.dates import format_datetime
from flask import g, render_template_string
import pytest

from byceps.database import db
from byceps.services.announcement import (
    announcement_delivery_service,
    announcement_service,
)
from byceps.services.announcement.models import (
    Accent,
    AnnouncementCategory,
    AnnouncementDraft,
    AnnouncementPriority,
    DisplayMode,
    Origin,
)
from byceps.services.authn.session.models import CurrentUser
from byceps.services.onsite import onsite_service
from byceps.services.onsite.models import OnsiteMode, ServerKind
from byceps.services.orga_team import orga_team_service
from byceps.services.party.dbmodels import DbParty
from byceps.services.ticketing import ticket_creation_service

from tests.helpers import create_site, generate_token, log_in_user


ADDRESS = '10.37.0.21:27015'
HIDDEN_ADDRESS = '10.37.0.40:2350'


class OnsiteSite:
    def __init__(self, app, party, category, orga, make_user, make_client):
        self.app = app
        self.party = party
        self.category = category
        self.orga = orga
        self.make_user = make_user
        self.make_client = make_client

    def client(self, user=None):
        if user is None:
            return self.make_client(self.app)

        log_in_user(user.id)
        return self.make_client(self.app, user_id=user.id)

    def guest(self):
        user = self.make_user()
        ticket_creation_service.create_ticket(self.category, user, user=user)
        return user

    def get(self, user, path='/onsite/'):
        return self.client(user).get(f'http://{self.app.config["HOST"]}{path}')

    def post(self, user, path, data):
        return self.client(user).post(
            f'http://{self.app.config["HOST"]}{path}', data=data
        )

    def set_party_times(self, starts_in: timedelta, ends_in: timedelta):
        db_party = db.session.get(DbParty, self.party.id)
        assert db_party is not None
        db_party.starts_at = datetime.utcnow() + starts_in
        db_party.ends_at = datetime.utcnow() + ends_in
        db.session.commit()

    def set_mode(self, mode):
        onsite_service.set_settings(
            self.party.id,
            mode=mode,
            opens_at=None,
            closes_at=None,
            initiator_id=self.orga.id,
        ).unwrap()

    def publish(self, title, **fields):
        now = datetime.utcnow()
        values = {
            'origin': Origin.onsite,
            'title': title,
            'highlight': '',
            'body': f'Body of {title}',
            'screen_text': '',
            'category': AnnouncementCategory.tech,
            'priority': AnnouncementPriority.normal,
            'sensitive': False,
            'in_guest_feed': True,
            'screen_keys': (),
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
        return announcement_service.create_announcement(
            self.party.id,
            AnnouncementDraft(**values | fields),
            initiator_id=self.orga.id,
            module=Origin.onsite,
        ).unwrap()


@pytest.fixture()
def site(
    admin_app,
    make_brand,
    make_email_config,
    make_party,
    make_site_app,
    make_ticket_category,
    make_user,
    make_client,
):
    brand = make_brand()
    make_email_config(brand.id)
    party = make_party(brand, title=f'Party {generate_token()}')
    server_name = f'{generate_token()}.onsite.test'
    web_site = create_site(
        generate_token(), brand.id, server_name=server_name, party_id=party.id
    )
    app = make_site_app(server_name, web_site.id)
    app.config['HOST'] = server_name

    orga = make_user()
    team = orga_team_service.create_team(party.id, generate_token())
    orga_team_service.create_membership(team.id, orga.id, None)

    site = OnsiteSite(
        app,
        party,
        make_ticket_category(party.id, generate_token()),
        orga,
        make_user,
        make_client,
    )
    site.set_party_times(timedelta(days=-1), timedelta(days=1))
    return site


def _text(response) -> str:
    return html.unescape(response.get_data(as_text=True))


def _add_server(site, name, address, *, hidden=False):
    onsite_service.create_server(
        site.party.id,
        name=name,
        address=address,
        kind=ServerKind.game,
        hidden=hidden,
        initiator_id=site.orga.id,
    ).unwrap()


def _add_entry(site, title, starts_in, ends_in, tournament_id=None):
    now = datetime.utcnow()
    onsite_service.create_entry(
        site.party.id,
        title=title,
        place='Stage',
        starts_at=now + starts_in,
        ends_at=now + ends_in,
        tournament_id=tournament_id,
        initiator_id=site.orga.id,
    ).unwrap()


def test_anonymous_is_sent_to_the_login(site):
    response = site.get(None)

    assert response.status_code == 302
    assert '/authentication/log_in' in response.location


def test_without_ticket_403_with_explanation_and_no_content(site):
    _add_server(site, 'CS2', ADDRESS)
    site.publish('Secret message')
    stranger = site.make_user()

    response = site.get(stranger)
    text = _text(response)

    assert response.status_code == 403
    assert response.headers['Cache-Control'] == 'no-store'
    assert '/tickets/mine' in text
    assert 'ons-gate' in text
    assert ADDRESS not in text
    assert 'Secret message' not in text
    assert 'data-state-url' not in text


@pytest.mark.parametrize('user_kind', ['anonymous', 'stranger'])
def test_state_and_read_refuse_without_access(site, user_kind):
    message = site.publish('Secret message')
    user = None if user_kind == 'anonymous' else site.make_user()

    state = site.get(user, '/onsite/state')
    read = site.post(
        user, '/onsite/read', {'read': f'{message.id}:{message.text_revision}'}
    )

    assert state.status_code == 403
    assert 'Secret message' not in _text(state)
    assert read.status_code == 403


def test_closed_page_shows_no_content(site):
    site.publish('Secret message')
    guest = site.guest()
    site.set_mode(OnsiteMode.closed)

    page = site.get(guest)
    state = site.get(guest, '/onsite/state')

    assert page.status_code == 200
    assert 'ons-gate' in _text(page)
    assert 'Secret message' not in _text(page)
    assert 'data-state-url' not in _text(page)
    assert state.status_code == 404
    assert 'Secret message' not in _text(state)


def test_page_before_the_window_names_the_opening_time(site):
    site.set_party_times(timedelta(days=30), timedelta(days=32))
    db_party = db.session.get(DbParty, site.party.id)
    assert db_party is not None
    opens_at = db_party.starts_at - timedelta(days=7)

    text = _text(site.get(site.guest()))

    day = format_datetime(
        opens_at, 'EEEE, d. MMMM', tzinfo=ZoneInfo('Europe/Berlin'), locale='de'
    )
    assert day in text
    assert 'data-state-url' not in text


def test_state_returns_the_content(site):
    message = site.publish('Doors open')

    response = site.get(site.guest(), '/onsite/state')

    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    payload = response.get_json()
    assert payload['unread'] == 1
    assert 'Doors open' in payload['html']
    assert f'value="{message.id}:{message.text_revision}"' in payload['html']
    assert '<html' not in payload['html']


def test_guests_get_no_hidden_or_internal_data(site):
    _add_server(site, 'CS2', ADDRESS)
    _add_server(site, 'Secret server', HIDDEN_ADDRESS, hidden=True)
    _add_entry(site, 'Meme night', timedelta(hours=2), timedelta(hours=3))
    site.publish('Shown', screen_text='Only for screens', all_screens=True)
    site.publish('Screens only', in_guest_feed=False, all_screens=True)
    site.publish('Still a draft', is_draft=True)
    site.publish(
        'Planned', publish_at=datetime.utcnow() + timedelta(minutes=30)
    )

    text = _text(site.get(site.guest()))

    assert ADDRESS in text
    assert 'Meme night' in text
    assert 'Shown' in text
    assert HIDDEN_ADDRESS not in text
    assert 'Secret server' not in text
    assert 'Only for screens' not in text
    assert 'Screens only' not in text
    assert 'Still a draft' not in text
    assert 'Planned' not in text
    assert site.orga.screen_name not in text


def test_hidden_tournament_entry_is_not_shown(site):
    from byceps.services.lan_tournament import tournament_service

    tournament, _ = tournament_service.create_tournament(
        site.party.id, f'Hidden cup {generate_token()}'
    ).unwrap()
    _add_entry(
        site,
        'Draft tournament slot',
        timedelta(hours=1),
        timedelta(hours=2),
        tournament_id=tournament.id,
    )

    text = _text(site.get(site.guest()))

    assert 'Draft tournament slot' not in text


@pytest.mark.parametrize(
    ('starts_in', 'ends_in'),
    [
        (timedelta(days=2), timedelta(days=4)),
        (timedelta(days=-4), timedelta(days=-2)),
    ],
)
def test_no_addresses_outside_the_party(site, starts_in, ends_in):
    _add_server(site, 'Counter server', ADDRESS)
    site.set_party_times(starts_in, ends_in)

    text = _text(site.get(site.guest()))

    assert 'ons-server' in text
    assert ADDRESS not in text
    assert 'Counter server' not in text


def test_minutes_until_start_are_never_negative(site):
    _add_entry(site, 'Soon', timedelta(minutes=35), timedelta(hours=2))

    text = _text(site.get(site.guest()))

    assert re.search(r'in 3[45] Min|in 3[45] min', text)
    assert not re.search(r'in -\d', text)


def test_mark_read_as_plain_post(site):
    message = site.publish('Doors open')
    guest = site.guest()

    response = site.post(
        guest,
        '/onsite/read',
        {'read': f'{message.id}:{message.text_revision}'},
    )

    assert response.status_code == 302
    assert response.location.endswith('/onsite/')
    assert (
        announcement_delivery_service.count_unread(
            site.party.id, guest.id, datetime.utcnow()
        )
        == 0
    )


def test_no_minutes_for_a_tournament_that_is_late(site):
    from byceps.services.lan_tournament import tournament_service
    from byceps.services.lan_tournament.models.tournament_status import (
        TournamentStatus,
    )

    tournament, _ = tournament_service.create_tournament(
        site.party.id,
        f'Late cup {generate_token()}',
        start_time=datetime.utcnow() - timedelta(minutes=20),
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    ).unwrap()
    _add_entry(
        site,
        'Late slot',
        timedelta(hours=1),
        timedelta(hours=2),
        tournament_id=tournament.id,
    )

    text = _text(site.get(site.guest()))

    assert 'Late slot' in text
    assert not re.search(r'in -?\d+ [Mm]in', text)


@pytest.mark.parametrize(
    'value',
    [
        '{id}',
        '{id}:x',
        '{id}:-1',
        '{id}:\u0661',
        '{{{id}}}:1',
        'urn:uuid:{id}:1',
        'nonsense:1',
    ],
)
def test_mark_read_parses_strictly(site, value):
    message = site.publish('Doors open')
    guest = site.guest()

    response = site.post(
        guest, '/onsite/read', {'read': value.format(id=message.id)}
    )

    assert response.status_code == 400


def test_a_get_does_not_mark_as_read(site):
    message = site.publish('Doors open')
    guest = site.guest()
    query = f'?read={message.id}:{message.text_revision}'

    response = site.get(guest, f'/onsite/read{query}')

    assert response.status_code in (404, 405)
    assert (
        announcement_delivery_service.count_unread(
            site.party.id, guest.id, datetime.utcnow()
        )
        == 1
    )


def _call_global(site, user, expression, path='/', permissions=frozenset()):
    """Evaluate a template global as a page of the site would."""
    with site.app.test_request_context(
        f'http://{site.app.config["HOST"]}{path}'
    ):
        site.app.preprocess_request()
        if user is not None:
            g.user = CurrentUser.create_authenticated(
                user, None, frozenset(permissions)
            )
        return render_template_string(f'{{{{ {expression}|tojson }}}}')


def test_navigation_only_with_access_and_open_page(site):
    site.publish('Doors open')
    guest = site.guest()
    expression = '(onsite_navigation().unread if onsite_navigation() else none)'

    assert _call_global(site, guest, expression) == '1'
    assert _call_global(site, site.make_user(), expression) == 'null'
    assert _call_global(site, None, expression) == 'null'

    site.set_mode(OnsiteMode.closed)
    assert _call_global(site, guest, expression) == 'null'


def test_strip_on_other_pages_only(site):
    site.publish('Pinned', pinned_until=datetime.utcnow() + timedelta(hours=1))
    ticket_user = site.make_user()
    ticket = ticket_creation_service.create_ticket(
        site.category, ticket_user, user=ticket_user
    )
    expression = 'announcement_strip()|map(attribute="title")|list'

    assert _call_global(site, ticket_user, expression) == '[]'

    ticket.user_checked_in = True
    db.session.commit()

    assert _call_global(site, ticket_user, expression) == '["Pinned"]'
    assert _call_global(site, ticket_user, expression, '/onsite/') == '[]'


def test_update_history_entries_and_notes(site):
    message = site.publish('Network down')
    announcement_service.resolve(
        site.party.id,
        message.id,
        'Network is back',
        message.revision,
        initiator_id=site.orga.id,
        module=Origin.onsite,
    ).unwrap()
    _add_entry(site, 'Running', timedelta(minutes=-5), timedelta(hours=1))
    _add_entry(site, 'Finished', timedelta(hours=-3), timedelta(hours=-2))
    onsite_service.create_note(
        site.party.id,
        title='Lost and found',
        body='Ask at the counter.',
        initiator_id=site.orga.id,
    ).unwrap()

    text = _text(site.get(site.guest()))

    assert 'Body of Network down' in text  # first message of the history
    assert 'Network is back' in text
    assert 'data-ons-status-value="resolved"' in text
    assert 'ons-panel ons-live' in text
    assert 'Running' in text
    assert 'Finished' in text
    assert 'Lost and found' in text
    assert 'Ask at the counter.' in text
    assert '_edit' not in text
