"""
tests.integration.services.onsite.test_strip
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The strip and the header link in the real `genial-verplant` layout.
"""

from datetime import datetime, timedelta
import re

from flask import g
import pytest
from sqlalchemy import event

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
from byceps.services.onsite.blueprints.site.views import announcement_strip
from byceps.services.onsite.models import OnsiteMode
from byceps.services.orga_team import orga_team_service
from byceps.services.party.dbmodels import DbParty
from byceps.services.site import site_service
from byceps.services.site.models import SiteID
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_service,
)

from tests.helpers import create_site, generate_token, log_in_user


HOST = 'gv-strip.test'

PAGE = '/lan-tournaments/'

STRIP = '<details class="gv-strip">'


class Site:
    def __init__(self, app, party, category, orga, make_user, make_client):
        self.app = app
        self.party = party
        self.category = category
        self.orga = orga
        self.make_user = make_user
        self.make_client = make_client

    def get(self, user, path=PAGE):
        if user is None:
            client = self.make_client(self.app)
        else:
            log_in_user(user.id)
            client = self.make_client(self.app, user_id=user.id)

        return client.get(f'http://{HOST}{path}')

    def guest(self, *, checked_in=True, category=None):
        user = self.make_user()
        ticket = ticket_creation_service.create_ticket(
            category or self.category, user, user=user
        )
        ticket.user_checked_in = checked_in
        db.session.commit()
        return user

    def publish(self, title, *, pinned=True, body='Come over.'):
        now = datetime.utcnow()
        draft = AnnouncementDraft(
            origin=Origin.onsite,
            title=title,
            highlight='',
            body=body,
            screen_text='',
            category=AnnouncementCategory.tech,
            priority=AnnouncementPriority.normal,
            sensitive=False,
            in_guest_feed=True,
            screen_keys=(),
            all_screens=False,
            display_mode=DisplayMode.banner,
            banner_at_top=False,
            accent=Accent.orange,
            is_draft=False,
            publish_at=now,
            expires_at=now + timedelta(hours=2),
            pinned_until=now + timedelta(hours=1) if pinned else None,
            hide_after_expiry=False,
        )
        announcement_service.create_announcement(
            self.party.id,
            draft,
            initiator_id=self.orga.id,
            module=Origin.onsite,
        ).unwrap()


def _running_party(make_party, brand):
    party = make_party(brand, title=f'Party {generate_token()}')
    db_party = db.session.get(DbParty, party.id)
    db_party.starts_at = datetime.utcnow() - timedelta(days=1)
    db_party.ends_at = datetime.utcnow() + timedelta(days=1)
    db.session.commit()
    return party


@pytest.fixture()
def site(
    admin_app,
    make_brand,
    make_client,
    make_email_config,
    make_party,
    make_site_app,
    make_ticket_category,
    make_user,
):
    brand = make_brand()
    make_email_config(brand.id)
    party = _running_party(make_party, brand)
    web_site = create_site(
        SiteID('genial-verplant'),
        brand.id,
        server_name=HOST,
        party_id=party.id,
    )
    app = make_site_app(HOST, web_site.id)

    orga = make_user()
    team = orga_team_service.create_team(party.id, generate_token())
    orga_team_service.create_membership(team.id, orga.id, None)

    yield Site(
        app,
        party,
        make_ticket_category(party.id, generate_token()),
        orga,
        make_user,
        make_client,
    )

    site_service.delete_site(web_site.id)


def _html(response) -> str:
    assert response.status_code == 200
    return response.get_data(as_text=True)


# fmt: off
@pytest.mark.parametrize(
    ('case', 'shown'),
    [
        ('anonymous',           False),
        ('not_checked_in',      False),
        ('checked_in',          True),
        ('checked_in_elsewhere', False),
        ('closed_page',         False),
    ],
)
# fmt: on
def test_strip_only_for_checked_in_users(
    site,
    make_brand,
    make_party,
    make_ticket_category,
    monkeypatch,
    case,
    shown,
):
    site.publish('Pizza is here')

    if case == 'anonymous':
        user = None
    elif case == 'not_checked_in':
        user = site.guest(checked_in=False)
    elif case == 'checked_in_elsewhere':
        other = _running_party(make_party, make_brand())
        category = make_ticket_category(other.id, generate_token())
        user = site.guest(category=category)
    else:
        user = site.guest()

    if case == 'closed_page':
        onsite_service.set_settings(
            site.party.id,
            mode=OnsiteMode.closed,
            opens_at=None,
            closes_at=None,
            initiator_id=site.orga.id,
        ).unwrap()

    get_strip = announcement_delivery_service.get_strip
    calls = []

    def counted(*args):
        calls.append(args)
        return get_strip(*args)

    monkeypatch.setattr(announcement_delivery_service, 'get_strip', counted)

    page = _html(site.get(user))

    assert (STRIP in page) == shown
    assert ('style/gv-strip.css' in page) == shown
    assert ('Pizza is here' in page) == shown
    # once for the head and the body together
    assert len(calls) == (0 if user is None else 1)


@pytest.mark.parametrize(
    'permission', ['onsite.view', 'onsite.manage', 'announcement.publish']
)
def test_strip_for_orgas_without_ticket_or_check_in(
    site, make_admin, permission
):
    site.publish('Pizza is here')
    orga = make_admin({permission})

    page = _html(site.get(orga))

    assert STRIP in page
    assert 'Pizza is here' in page
    assert STRIP not in _html(site.get(orga, '/onsite/'))


@pytest.mark.parametrize('window', ['closed', 'early'])
def test_no_strip_for_orgas_outside_the_opening_window(
    site, make_admin, window
):
    site.publish('Pizza is here')
    onsite_service.set_settings(
        site.party.id,
        mode=OnsiteMode.closed if window == 'closed' else OnsiteMode.auto,
        opens_at=datetime.utcnow() + timedelta(hours=1)
        if window == 'early'
        else None,
        closes_at=None,
        initiator_id=site.orga.id,
    ).unwrap()

    page = _html(site.get(make_admin({'onsite.manage'})))

    assert STRIP not in page
    assert 'Pizza is here' not in page


def test_orga_strip_runs_no_check_in_query(site, make_user, monkeypatch):
    site.publish('Pinned')
    user = make_user()

    def fail(*args):
        raise AssertionError('check-in was queried')

    monkeypatch.setattr(ticket_service, 'get_tickets_used_by_user', fail)

    with site.app.test_request_context(f'http://{HOST}{PAGE}'):
        site.app.preprocess_request()
        g.user = CurrentUser.create_authenticated(
            user, None, frozenset({'onsite.view'})
        )

        assert [item.title for item in announcement_strip()] == ['Pinned']


def test_strip_lists_the_pins_and_links_the_page(site):
    site.publish('First pin', body='Line one\nLine two')
    site.publish('Second pin')

    page = _html(site.get(site.guest()))
    strip = page[page.index(STRIP) : page.index('</details>')]

    assert page.index('</header>') < page.index(STRIP) < page.index('<main')
    assert 'First pin' in strip
    assert 'Second pin' in strip
    assert '<p>Line one\nLine two</p>' in strip
    assert 'href="/onsite/"' in strip


def test_no_strip_on_the_guest_page(site):
    site.publish('Pinned')
    guest = site.guest()

    page = _html(site.get(guest, '/onsite/'))

    assert STRIP not in page
    assert 'style/gv-strip.css' not in page
    # the page has its own head, so the band of the layout is left out
    assert 'class="gv-band"' not in page
    assert 'style/gv-onsite.css' in page
    assert 'style/gv-onsite.css' not in _html(site.get(guest))


def test_page_without_pins_costs_one_query(site):
    site.publish('Not pinned', pinned=False)
    guest = site.guest()

    def count_queries(user):
        statements = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        with site.app.test_request_context(f'http://{HOST}{PAGE}'):
            site.app.preprocess_request()
            if user is not None:
                g.user = CurrentUser.create_authenticated(
                    user, None, frozenset()
                )
            assert g.party.id == site.party.id

            event.listen(db.engine, 'before_cursor_execute', record)
            try:
                assert announcement_strip() == []
            finally:
                event.remove(db.engine, 'before_cursor_execute', record)

        return len(statements)

    assert count_queries(guest) == 1
    assert count_queries(None) == 0


def test_markup_in_a_message_stays_text(site):
    site.publish('<b>bold</b>', body='<img src=x onerror=alert(1)>')

    page = _html(site.get(site.guest()))

    assert STRIP in page
    assert '<img src=x' not in page
    assert '<b>bold</b>' not in page
    assert '&lt;img src=x onerror=alert(1)&gt;' in page
    assert '&lt;b&gt;bold&lt;/b&gt;' in page


def _badge(page: str) -> re.Match | None:
    return re.search(
        r'<a href="/onsite/"(?P<link>[^>]*)><span>[^<]*'
        r'<span class="gv-unread" data-onsite-unread aria-label="(?P<label>[^"]*)"'
        r'(?P<hidden> hidden)?>(?P<count>\d+)</span>',
        page,
    )


def test_header_link_only_with_access_and_with_its_count(site):
    guest = site.guest(checked_in=False)

    page = _html(site.get(guest))
    badge = _badge(page)

    assert badge['count'] == '0'
    assert badge['hidden']
    assert 'aria-labelledby="gv-menu-button' not in page

    site.publish('One', pinned=False)
    site.publish('Two', pinned=False)

    page = _html(site.get(guest))
    badge = _badge(page)

    # The menu button of the phone shows and names the count, too.
    assert 'aria-labelledby="gv-menu-button gv-menu-unread"' in page
    assert re.search(r'id="gv-menu-unread"[^>]*>2</span></button>', page)
    assert badge['count'] == '2'
    assert badge['label'].startswith('2 ')
    assert not badge['hidden']
    assert 'aria-current' not in badge['link']
    on_page = _badge(_html(site.get(guest, '/onsite/')))
    assert 'aria-current="page"' in on_page['link']

    assert 'href="/onsite/"' not in _html(site.get(None))
    assert 'href="/onsite/"' not in _html(site.get(site.make_user()))
