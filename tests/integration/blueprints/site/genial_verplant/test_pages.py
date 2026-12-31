"""
tests.integration.blueprints.site.genial_verplant.test_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from pathlib import Path
import re
from types import SimpleNamespace

from moneyed import EUR
import pytest

from byceps.services.board import (
    board_category_command_service,
    board_posting_command_service,
    board_service,
    board_topic_command_service,
)
from byceps.services.board.models import BoardID
from byceps.services.consent import consent_subject_service
from byceps.services.gallery import gallery_service
from byceps.services.news import news_channel_service, news_item_service
from byceps.services.news.models import BodyFormat, NewsChannelID
from byceps.services.orga_team import orga_team_service
from byceps.services.page import page_service
from byceps.services.party import party_service, party_setting_service
from byceps.services.party.models import PartyID
from byceps.services.seating import seat_service, seating_area_service
from byceps.services.shop.cart.models import Cart
from byceps.services.shop.order import (
    order_checkout_service,
    order_command_service,
)
from byceps.services.site import site_service
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
)
from byceps.services.timetable import timetable_service
from byceps.services.tourney import tourney_category_service, tourney_service
from byceps.services.user_badge import (
    user_badge_awarding_service,
    user_badge_service,
)
from byceps.services.user_group import user_group_service
from byceps.services.verification_token import verification_token_service

from tests.helpers import log_in_user

from .conftest import update_party, update_site
from .test_pizza import BEAMERSHOW_RULE


SERVER_NAME = 'gv-kontur.test'

STYLE_PATH = Path(__file__).parents[5] / 'sites/genial-verplant/static/style'
# The page bodies live in the CMS; the shell reads only the page name.
CONTENT_PAGE_NAMES = [
    'agb',
    'anfahrt',
    'ausstattung',
    'erste-lan',
    'event infos',
    'faq',
    'gaming night',
    'impressum',
    'lan',
    'packliste',
    'privacy',
    'tickets',
    'verein',
    'zeitplan',
]
CONTENT_BODY = '<h2>Abschnitt</h2>\n<p>Text der Seite.</p>'

# GET rules of the site app that render no page inside the site shell.
SKIPPED_RULES = {
    # JSON
    '/health',
    '/users/me.json',
    '/lan-tournaments/orga-dashboard/poll',
    '/lan-tournaments/matches/<match_id>/live',
    '/lan-tournaments/<tournament_id>/live',
    '/lan-tournaments/mine/live',
    '/menu/screens/<slug>/<any(landscape, portrait):orientation>/state',
    '/onsite/state',
    '/projector/messages',
    '/projector/messages/<uuid:announcement_id>/state',
    '/projector/shows/<slug>/state',
    # redirects
    '/locale/set',
    '/chair_planning/',
    '/connected_external_accounts/discord/connect',
    '/connected_external_accounts/discord/connect/verify',
    '/board/postings/<uuid:posting_id>',
    '/guest_servers/servers/<server_id>/admin',
    # standalone documents with their own doctype
    '/guest_servers/<uuid:server_id>/printable_card.html',
    '/tickets/tickets/<uuid:ticket_id>/printable.html',
    '/menu/screens/<slug>/<any(landscape, portrait):orientation>',
    '/projector/messages/<uuid:announcement_id>',
    '/projector/shows/<slug>',
    # rendered by the tests of their modules
    '/menu/',
    '/onsite/',
}


def assert_rule(app, url, rule):
    adapter = app.url_map.bind(SERVER_NAME)
    found, _ = adapter.match(
        url.partition('?')[0], method='GET', return_rule=True
    )
    assert found.rule == rule


def assert_page(response, url, *, headings=1, status=200):
    """Assert the response is a complete page inside the site shell."""
    html = response.get_data(as_text=True)
    assert response.status_code == status, (
        url,
        response.status_code,
        response.headers.get('Location'),
    )
    if headings == 'hero':
        assert 'gv-hero-title' in html, url
    else:
        band = re.search(r'<div class="gv-band">.*?</div>\s*</div>', html, re.S)
        assert band, f'no title band: {url}'
        assert re.sub(r'<[^>]*>', '', band.group()).strip(), url
    expected = 1 if headings == 'hero' else headings
    assert len(re.findall(r'<h1[\s>]', html)) == expected, (
        url,
        re.findall(r'<h1.*?</h1>', html, re.S),
    )
    assert '{{' not in html, url
    assert '{%' not in html, url
    assert 'layout/' not in html, url
    assert '<gv-x>' not in html, url
    return html


@pytest.fixture(scope='module')
def site_data(
    gv_app,
    gv_site,
    gv_party,
    brand,
    make_party,
    make_user,
    make_admin,
    make_client,
    make_ticket_category,
    make_shop,
    make_order_number_sequence,
    make_storefront,
    make_product,
    make_orderer,
):
    member = make_user('GvPagesMember')
    buddy = make_user('GvPagesBuddy')
    moderator = make_admin(
        {
            'board.hide',
            'board_posting.create',
            'board_posting.update',
            'board_topic.create',
            'board_topic.update',
        },
        screen_name='GvPagesModerator',
    )
    for user in (member, buddy, moderator):
        log_in_user(user.id)

    # A running party, so that tickets and seats can be managed.
    original_party = party_service.get_party(gv_party.id)
    update_party(
        original_party,
        starts_at=datetime(2038, 4, 2, 15, 0),
        ends_at=datetime(2038, 4, 4, 8, 0),
        ticket_management_enabled=True,
        seat_management_enabled=True,
    )

    # seat
    category = make_ticket_category(gv_party.id, 'Entry GV Pages')
    area = seating_area_service.create_area(gv_party.id, 'halle', 'Halle 1')
    seat_service.create_seat(area.id, 10, 10, category.id, label='A-1')

    # news
    channel = news_channel_service.create_channel(
        brand, NewsChannelID('gv-kontur-pages')
    )
    site_service.add_news_channel(gv_site.id, channel.id)
    news_items = []
    for number in (1, 2):
        item = news_item_service.create_item(
            channel,
            f'gv-pages-{number}',
            member,
            f'Meldung {number} <gv-x>',
            'Text',
            BodyFormat.html,
        ).unwrap()
        news_item_service.publish_item(
            item.id, publish_at=datetime(2026, 10, number, 12, 0)
        ).unwrap()
        news_items.append(item)

    # board
    board = board_service.create_board(brand, BoardID('gv-pages-board'))
    update_site(gv_site.id, board_id=board.id)
    board_category = board_category_command_service.create_category(
        board.id, 'allgemein', 'Allgemein', 'Alles'
    )
    topic, _ = board_topic_command_service.create_topic(
        board_category.id, moderator, 'Thema <gv-x>', 'Text'
    )
    posting, _ = board_posting_command_service.create_posting(
        topic.id, moderator, 'Antwort'
    )

    # content pages
    version, _ = page_service.create_page(
        site_service.get_site(gv_site.id),
        'gv-pages-info',
        'de',
        '/packliste',
        member,
        'Packliste <gv-x>',
        '<p>Text</p>',
    )

    # community
    gallery = gallery_service.create_gallery(brand.id, 'lan', 'LAN', False)
    gallery_service.create_image(gallery, 'a.jpg', 'a_small.jpg')
    badge = user_badge_service.create_badge(
        'gv-pages-badge', 'Abzeichen', 'owl.svg', brand_id=brand.id
    )
    user_badge_awarding_service.award_badge_to_user(badge, member).unwrap()
    group, _ = user_group_service.create_group(
        gv_party, member, 'Gruppe', 'Beschreibung'
    )
    orga_team = orga_team_service.create_team(gv_party.id, 'Technik')
    orga_team_service.create_membership(orga_team.id, buddy.id, 'Netz')

    # event
    timetable = timetable_service.create_timetable(gv_party, False)
    timetable_service.create_item(
        timetable.id,
        datetime(2027, 4, 2, 18, 0),
        'Einlass',
        'Halle',
        None,
        None,
        False,
    )
    tourney_category = tourney_category_service.create_category(
        gv_party.id, 'Spaß'
    )
    tourney, _ = tourney_service.create_tourney(
        gv_party,
        member,
        'Tischkicker',
        tourney_category,
        2,
        8,
        datetime(2027, 4, 3, 12, 0),
    )
    old_party = make_party(brand, PartyID('gv-pages-2025'), 'verpLANt #35')
    update_party(old_party, archived=True)
    subject = consent_subject_service.create_subject(
        'gv-pages-subject', 'Datenschutz', 'Einverstanden', None
    )

    # shop
    shop = make_shop(brand)
    sequence = make_order_number_sequence(shop.id)
    storefront = make_storefront(shop.id, sequence.id)
    update_site(gv_site.id, storefront_id=storefront.id)
    party_setting_service.create_or_update_setting(
        gv_party.id, 'order_cancellation_requesting_enabled', 'true'
    )
    product = make_product(shop.id, name='Pizzagutschein')

    def place_order():
        cart = Cart(EUR)
        cart.add_item(product, 1)
        order, _ = order_checkout_service.place_order(
            storefront, make_orderer(member), cart
        ).unwrap()
        return order

    open_order = place_order()
    paid_order = place_order()
    order_command_service.mark_order_as_paid(
        paid_order.id, 'bank_transfer', moderator
    ).unwrap()
    # The tickets page links every owned ticket to its order.
    ticket = ticket_creation_service.create_ticket(
        category, member, user=member, order_number=paid_order.order_number
    )

    def client(user=None):
        wrapped = make_client(gv_app, user_id=user.id if user else None)
        wrapped.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
        return wrapped

    yield SimpleNamespace(
        clients={
            'anonymous': client(),
            'member': client(member),
            'moderator': client(moderator),
        },
        member=member,
        buddy=buddy,
        ticket=ticket,
        area=area,
        board_category=board_category,
        topic=topic,
        posting=posting,
        group=group,
        tourney=tourney,
        old_party=old_party,
        subject=subject,
        product=product,
        open_order=open_order,
        paid_order=paid_order,
        tokens=SimpleNamespace(
            consent=verification_token_service.create_for_consent(buddy).token,
            password=verification_token_service.create_for_password_reset(
                buddy
            ).token,
            change=verification_token_service.create_for_email_address_change(
                buddy, 'gv-new@users.test'
            ).token,
            confirm=verification_token_service.create_for_email_address_confirmation(
                buddy, buddy.screen_name.lower() + '@users.test'
            ).token,
        ),
    )

    # Undo what other modules of this package could see.
    update_site(gv_site.id, board_id=None, storefront_id=None)
    party_setting_service.create_or_update_setting(
        gv_party.id, 'order_cancellation_requesting_enabled', 'false'
    )
    site_service.remove_news_channel(gv_site.id, channel.id)
    for item in news_items:
        news_item_service.delete_item(item.id)
    news_channel_service.delete_channel(channel.id)
    page_service.delete_page(version.page.id)
    ticket_revocation_service.revoke_ticket(ticket.id, moderator)
    update_party(original_party)


def _fixed(path):
    return lambda data: path


# (id, URL rule, client, path)
PUBLIC_PAGES = [
    # fmt: off
    ('home', '/', 'anonymous', _fixed('/')),
    ('page', '/<path:url_path>', 'anonymous', _fixed('/packliste')),
    (
        'log-in',
        '/authentication/log_in',
        'anonymous',
        _fixed('/authentication/log_in'),
    ),
    ('account-create', '/users/create', 'anonymous', _fixed('/users/create')),
    (
        'password-reset-request',
        '/authentication/password/reset/request',
        'anonymous',
        _fixed('/authentication/password/reset/request'),
    ),
    (
        'password-reset',
        '/authentication/password/reset/token/<token>',
        'anonymous',
        lambda d: f'/authentication/password/reset/token/{d.tokens.password}',
    ),
    (
        'email-confirm-request',
        '/users/email_address/confirmation_email/request',
        'anonymous',
        _fixed('/users/email_address/confirmation_email/request'),
    ),
    (
        'email-confirm',
        '/users/email_address/confirmation/<token>',
        'anonymous',
        lambda d: f'/users/email_address/confirmation/{d.tokens.confirm}',
    ),
    (
        'email-change',
        '/users/email_address/change/<token>',
        'anonymous',
        lambda d: f'/users/email_address/change/{d.tokens.change}',
    ),
    (
        'consent',
        '/consent/consent/<token>',
        'anonymous',
        lambda d: f'/consent/consent/{d.tokens.consent}',
    ),
    ('news', '/news/', 'anonymous', _fixed('/news/')),
    (
        'news-page',
        '/news/pages/<int:page>',
        'anonymous',
        _fixed('/news/pages/2'),
    ),
    ('news-item', '/news/<slug>', 'anonymous', _fixed('/news/gv-pages-1')),
    ('news-archive', '/news/archive', 'anonymous', _fixed('/news/archive')),
    (
        'news-archive-page',
        '/news/archive/pages/<int:page>',
        'anonymous',
        _fixed('/news/archive/pages/2'),
    ),
    ('board', '/board/', 'anonymous', _fixed('/board/')),
    (
        'board-category',
        '/board/categories/<slug>',
        'anonymous',
        _fixed('/board/categories/allgemein'),
    ),
    (
        'board-category-page',
        '/board/categories/<slug>/pages/<int:page>',
        'anonymous',
        _fixed('/board/categories/allgemein/pages/2'),
    ),
    ('board-topics', '/board/topics', 'anonymous', _fixed('/board/topics')),
    (
        'board-topics-page',
        '/board/topics/pages/<int:page>',
        'anonymous',
        _fixed('/board/topics/pages/2'),
    ),
    (
        'board-topic',
        '/board/topics/<uuid:topic_id>',
        'anonymous',
        lambda d: f'/board/topics/{d.topic.id}',
    ),
    (
        'board-topic-page',
        '/board/topics/<uuid:topic_id>/pages/<int:page>',
        'anonymous',
        lambda d: f'/board/topics/{d.topic.id}/pages/1',
    ),
    ('seating', '/seating/', 'anonymous', _fixed('/seating/')),
    (
        'seating-area',
        '/seating/areas/<slug>',
        'anonymous',
        _fixed('/seating/areas/halle'),
    ),
    (
        'attendees',
        '/attendance/attendees',
        'anonymous',
        _fixed('/attendance/attendees'),
    ),
    (
        'attendees-page',
        '/attendance/attendees/pages/<int:page>',
        'anonymous',
        _fixed('/attendance/attendees/pages/2'),
    ),
    ('orga-team', '/orgas/', 'anonymous', _fixed('/orgas/')),
    ('party-history', '/party_history', 'anonymous', _fixed('/party_history')),
    (
        'party-history-party',
        '/party_history/<party_id>',
        'anonymous',
        lambda d: f'/party_history/{d.old_party.id}',
    ),
    ('galleries', '/galleries/', 'anonymous', _fixed('/galleries/')),
    ('gallery', '/galleries/<slug>', 'anonymous', _fixed('/galleries/lan')),
    (
        'user-profile',
        '/users/<uuid:user_id>',
        'anonymous',
        lambda d: f'/users/{d.member.id}',
    ),
    ('user-badges', '/user_badges/', 'anonymous', _fixed('/user_badges/')),
    (
        'user-badge',
        '/user_badges/<slug>',
        'anonymous',
        _fixed('/user_badges/gv-pages-badge'),
    ),
    ('user-groups', '/user_groups/', 'anonymous', _fixed('/user_groups/')),
    (
        'user-group',
        '/user_groups/<uuid:group_id>',
        'anonymous',
        lambda d: f'/user_groups/{d.group.id}',
    ),
    ('timetable', '/timetable', 'anonymous', _fixed('/timetable')),
    (
        'tourneys',
        '/tourneys/tourneys',
        'anonymous',
        _fixed('/tourneys/tourneys'),
    ),
    (
        'tourney',
        '/tourneys/tourneys/<tourney_id>',
        'anonymous',
        lambda d: f'/tourneys/tourneys/{d.tourney.id}',
    ),
    ('pizza-board', '/pizza/', 'anonymous', _fixed('/pizza/')),
    # fmt: on
]

LOGGED_IN_PAGES = [
    # fmt: off
    ('dashboard', '/dashboard', 'member', _fixed('/dashboard')),
    ('home', '/', 'member', _fixed('/')),
    (
        'log-out',
        '/authentication/log_out',
        'member',
        _fixed('/authentication/log_out'),
    ),
    (
        'password-update',
        '/authentication/password/update',
        'member',
        _fixed('/authentication/password/update'),
    ),
    ('settings', '/users/me/settings', 'member', _fixed('/users/me/settings')),
    (
        'settings-details',
        '/users/me/settings/details',
        'member',
        _fixed('/users/me/settings/details'),
    ),
    (
        'settings-email',
        '/users/me/settings/email_address',
        'member',
        _fixed('/users/me/settings/email_address'),
    ),
    (
        'settings-screen-name',
        '/users/me/settings/screen_name',
        'member',
        _fixed('/users/me/settings/screen_name'),
    ),
    (
        'avatar',
        '/users/me/avatar/update',
        'member',
        _fixed('/users/me/avatar/update'),
    ),
    (
        'message',
        '/user_messages/to/<uuid:recipient_id>',
        'member',
        lambda d: f'/user_messages/to/{d.buddy.id}',
    ),
    (
        'profile-own',
        '/users/<uuid:user_id>',
        'member',
        lambda d: f'/users/{d.member.id}',
    ),
    ('tickets', '/tickets/mine', 'member', _fixed('/tickets/mine')),
    (
        'ticket-user-manager',
        '/tickets/tickets/<uuid:ticket_id>/appoint_user_manager',
        'member',
        lambda d: f'/tickets/tickets/{d.ticket.id}/appoint_user_manager',
    ),
    (
        'ticket-user',
        '/tickets/tickets/<uuid:ticket_id>/appoint_user',
        'member',
        lambda d: f'/tickets/tickets/{d.ticket.id}/appoint_user',
    ),
    (
        'ticket-seat-manager',
        '/tickets/tickets/<uuid:ticket_id>/appoint_seat_manager',
        'member',
        lambda d: f'/tickets/tickets/{d.ticket.id}/appoint_seat_manager',
    ),
    (
        'seating-manage',
        '/seating/areas/<slug>/manage_seats',
        'member',
        _fixed('/seating/areas/halle/manage_seats'),
    ),
    ('shop-order', '/shop/order', 'member', _fixed('/shop/order')),
    (
        'shop-order-single',
        '/shop/order_single/<uuid:product_id>',
        'member',
        lambda d: f'/shop/order_single/{d.product.id}',
    ),
    ('orders', '/shop/orders', 'member', _fixed('/shop/orders')),
    (
        'order',
        '/shop/orders/<uuid:order_id>',
        'member',
        lambda d: f'/shop/orders/{d.open_order.id}',
    ),
    (
        'order-paid',
        '/shop/orders/<uuid:order_id>',
        'member',
        lambda d: f'/shop/orders/{d.paid_order.id}',
    ),
    (
        'order-cancel',
        '/shop/orders/<uuid:order_id>/cancel',
        'member',
        lambda d: f'/shop/orders/{d.open_order.id}/cancel',
    ),
    (
        'order-cancellation-choices',
        '/shop/orders/<uuid:order_id>/request_cancellation',
        'member',
        lambda d: f'/shop/orders/{d.paid_order.id}/request_cancellation',
    ),
    (
        'order-donate',
        '/shop/orders/<uuid:order_id>/request_cancellation/donate_everything',
        'member',
        lambda d: (
            f'/shop/orders/{d.paid_order.id}/request_cancellation/donate_everything'
        ),
    ),
    (
        'order-full-refund',
        '/shop/orders/<uuid:order_id>/request_full_refund',
        'member',
        lambda d: f'/shop/orders/{d.paid_order.id}/request_full_refund',
    ),
    (
        'order-partial-refund',
        '/shop/orders/<uuid:order_id>/request_partial_refund',
        'member',
        lambda d: f'/shop/orders/{d.paid_order.id}/request_partial_refund',
    ),
    ('pizza-status', '/pizza/my-status', 'member', _fixed('/pizza/my-status')),
    ('guest-servers', '/guest_servers', 'member', _fixed('/guest_servers')),
    (
        'guest-server-create',
        '/guest_servers/create',
        'member',
        _fixed('/guest_servers/create'),
    ),
    (
        'user-group-create',
        '/user_groups/create',
        'member',
        _fixed('/user_groups/create'),
    ),
    (
        'user-group-update',
        '/user_groups/<uuid:group_id>/update',
        'member',
        lambda d: f'/user_groups/{d.group.id}/update',
    ),
    (
        'topic-create',
        '/board/categories/<category_id>/create',
        'moderator',
        lambda d: f'/board/categories/{d.board_category.id}/create',
    ),
    (
        'topic-update',
        '/board/topics/<uuid:topic_id>/update',
        'moderator',
        lambda d: f'/board/topics/{d.topic.id}/update',
    ),
    (
        'topic-moderate',
        '/board/topics/<uuid:topic_id>/moderate',
        'moderator',
        lambda d: f'/board/topics/{d.topic.id}/moderate',
    ),
    (
        'posting-create',
        '/board/topics/<uuid:topic_id>/create',
        'moderator',
        lambda d: f'/board/topics/{d.topic.id}/create',
    ),
    (
        'posting-update',
        '/board/postings/<uuid:posting_id>/update',
        'moderator',
        lambda d: f'/board/postings/{d.posting.id}/update',
    ),
    (
        'posting-moderate',
        '/board/postings/<uuid:posting_id>/moderate',
        'moderator',
        lambda d: f'/board/postings/{d.posting.id}/moderate',
    ),
    # fmt: on
]


def _params(pages):
    return [pytest.param(*page[1:], id=page[0]) for page in pages]


def _check(app, data, rule, who, path):
    url = path(data)
    assert_rule(app, url, rule)
    response = data.clients[who].get(url)

    if rule == '/':
        headings = 'hero'
    else:
        headings = 1

    assert_page(response, url, headings=headings)


@pytest.mark.parametrize(('rule', 'who', 'path'), _params(PUBLIC_PAGES))
def test_public_page(gv_app, site_data, rule, who, path):
    _check(gv_app, site_data, rule, who, path)


@pytest.mark.parametrize(('rule', 'who', 'path'), _params(LOGGED_IN_PAGES))
def test_logged_in_page(gv_app, site_data, rule, who, path):
    _check(gv_app, site_data, rule, who, path)


@pytest.mark.parametrize('name', CONTENT_PAGE_NAMES)
def test_content_page(gv_app, content_page, anonymous, name):
    url = content_page(name)

    assert_rule(gv_app, url, '/<path:url_path>')
    html = assert_page(anonymous.get(url), url)
    assert CONTENT_BODY in html


@pytest.mark.parametrize(
    ('who', 'url', 'status', 'title'),
    # fmt: off
    [
        ('anonymous', '/gibt-es-nicht', 404, 'Seite nicht gefunden'),
        ('anonymous', '/news/gibt-es-nicht', 404, 'Seite nicht gefunden'),
        (
            'member',
            '/guest_servers/servers/nope/admin',
            403,
            'Zugriff verweigert',
        ),
    ],
    # fmt: on
    ids=['not-found', 'not-found-in-blueprint', 'forbidden'],
)
def test_error_pages(site_data, who, url, status, title):
    response = site_data.clients[who].get(url)

    html = assert_page(response, url, status=status)
    band_title = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.S).group(1)
    assert title in band_title


def test_every_get_route_is_covered(gv_app):
    from .test_projector import SCREEN_RULES
    from .test_tournament_pages import TOURNAMENT_PAGES

    routes = {
        rule.rule
        for rule in gv_app.url_map.iter_rules()
        if 'GET' in rule.methods and not rule.rule.endswith('/<path:filename>')
    }
    covered = {
        page[1] for page in [*PUBLIC_PAGES, *LOGGED_IN_PAGES, *TOURNAMENT_PAGES]
    }
    # Standalone document, rendered by `test_pizza`.
    covered.add(BEAMERSHOW_RULE)
    # Projector screens, rendered by `test_projector`.
    covered |= SCREEN_RULES

    assert routes - covered - SKIPPED_RULES == set()
    assert (covered | SKIPPED_RULES) - routes == set()
    assert covered & SKIPPED_RULES == set()


@pytest.fixture
def content_page(gv_site, make_user):
    versions = []

    def _wrapper(name):
        url = f'/inhalt/{name.replace(" ", "-")}'
        version, _ = page_service.create_page(
            site_service.get_site(gv_site.id),
            name,
            'de',
            url,
            make_user(),
            name,
            CONTENT_BODY,
        )
        versions.append(version)
        return url

    yield _wrapper

    for version in versions:
        page_service.delete_page(version.page.id)


@pytest.fixture
def party_state(gv_site, gv_party):
    """Put the site's party into a phase, or take it away."""
    original = party_service.get_party(gv_party.id)
    dates = {
        'before': (2038, 2038),
        'running': (2020, 2038),
        'over': (2020, 2020),
    }

    def _wrapper(phase):
        if phase is None:
            update_site(gv_site.id, party_id=None)
            return
        start, end = dates[phase]
        update_party(
            original,
            starts_at=datetime(start, 4, 2, 15, 0),
            ends_at=datetime(end, 4, 4, 8, 0),
        )

    yield _wrapper

    update_party(original)
    update_site(gv_site.id, party_id=gv_party.id)


@pytest.mark.parametrize('phase', ['before', 'running', 'over', None])
def test_lan_page_carries_the_party_phase(
    content_page, party_state, anonymous, phase
):
    url = content_page('lan')
    party_state(phase)

    html = anonymous.get(url).get_data(as_text=True)

    body = re.search(r'<body [^>]*>', html).group()
    assert re.findall(r'data-gv-phase="(\w+)"', body) == (
        [phase] if phase else []
    )


def test_other_pages_carry_no_party_phase(content_page, anonymous):
    html = anonymous.get(content_page('faq')).get_data(as_text=True)

    assert 'data-gv-phase' not in html


def test_lan_seating_row_hides_without_a_released_plan():
    css = (STYLE_PATH / 'gv-content.css').read_text(encoding='utf-8')

    assert re.search(
        r"body\[data-gv-seating='none'\] \.gv-needs-plan \{\s*display: none;",
        css,
    )


def test_faq_topic_links_keep_wrapping_on_phones():
    css = (STYLE_PATH / 'gv-base.css').read_text(encoding='utf-8')

    assert re.search(
        r'\.gv-copy \.gv-actionRow\.gv-topics \{\s*flex-direction: row;', css
    )
