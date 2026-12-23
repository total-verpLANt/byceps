"""
tests.integration.blueprints.site.genial_verplant.test_draft_subpages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811

from datetime import datetime
import re
from types import SimpleNamespace

import pytest

from byceps.database import db
from byceps.services.board import (
    board_category_command_service,
    board_posting_command_service,
    board_service,
    board_topic_command_service,
)
from byceps.services.board.models import BoardID
from byceps.services.news import news_channel_service, news_item_service
from byceps.services.news.models import BodyFormat, NewsChannelID
from byceps.services.page import page_service
from byceps.services.seating import seating_area_service
from byceps.services.site import site_service
from byceps.services.site_navigation import site_navigation_service
from byceps.services.site_navigation.dbmodels import DbNavMenu
from byceps.services.site_navigation.models import NavItemTargetType

from tests.helpers import log_in_user

from .conftest import update_site
from .test_ticket_sale import (  # noqa: F401
    catalog,
    make_sale_product,
    sale_brand,
    sale_category,
    sale_shop,
    storefront,
)


CMS_PAGES = [
    ('gaming night', '/gn'),
    ('verein', '/verein'),
    ('agb', '/agb'),
    ('privacy', '/privacy'),
    ('datenschutzerklärung', '/datenschutz'),
    ('impressum', '/impressum'),
    ('event infos', '/event-infos'),
]


def _get(client, url, status=200):
    response = client.get(url)
    assert response.status_code == status, url
    return response.get_data(as_text=True)


def _main_tag(html):
    return re.search(r'<main [^>]*>', html).group()


def _band_title(html):
    [title] = re.findall(
        r'<(?:h1|p) class="gv-band-title">(.*?)</(?:h1|p)>', html, re.S
    )
    return title.strip()


def _client(make_client, app, user=None):
    client = make_client(app, user_id=user.id if user else None)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    return client


@pytest.fixture(scope='module')
def data(gv_app, gv_site, gv_party, brand, make_user, make_admin):
    member = make_user('GvShellMember')
    buddy = make_user('GvShellBuddy')
    writer = make_admin(
        {'board_topic.create', 'board_posting.create'},
        screen_name='GvShellWriter',
    )
    for user in (member, buddy, writer):
        log_in_user(user.id)

    board = board_service.create_board(brand, BoardID('gv-shell-board'))
    category = board_category_command_service.create_category(
        board.id, 'allgemeines', 'Allgemeines', 'Alles'
    )
    other = board_category_command_service.create_category(
        board.id, 'turniere', 'Turniere', 'Spiel'
    )
    topic, _ = board_topic_command_service.create_topic(
        category.id, writer, 'Thema', 'Text'
    )
    board_posting_command_service.create_posting(topic.id, writer, 'Antwort')
    board_topic_command_service.create_topic(other.id, writer, 'Cup', 'Text')

    channel = news_channel_service.create_channel(
        brand, NewsChannelID('gv-shell-news')
    )
    site_service.add_news_channel(gv_site.id, channel.id)
    item = news_item_service.create_item(
        channel, 'gv-shell-item', writer, 'Meldung', 'Text', BodyFormat.html
    ).unwrap()
    news_item_service.publish_item(
        item.id, publish_at=datetime(2026, 1, 1, 12, 0)
    ).unwrap()

    versions = [
        page_service.create_page(
            site_service.get_site(gv_site.id),
            name,
            'de',
            path,
            writer,
            f'Seite {number}',
            '<p>Text</p>',
        )[0]
        for number, (name, path) in enumerate(CMS_PAGES)
    ]
    # The seating plan answers 404 without an area.
    area = seating_area_service.create_area(gv_party.id, 'gv-shell', 'Halle')

    previous_board = site_service.get_site(gv_site.id).board_id
    update_site(gv_site.id, board_id=board.id)

    yield SimpleNamespace(
        member=member,
        buddy=buddy,
        writer=writer,
        category=category,
        topic=topic,
        item=item,
    )

    update_site(gv_site.id, board_id=previous_board)
    seating_area_service.delete_area(area.id)
    for version in versions:
        page_service.delete_page(version.page.id)
    site_service.remove_news_channel(gv_site.id, channel.id)
    news_item_service.delete_item(item.id)
    news_channel_service.delete_channel(channel.id)


@pytest.fixture
def clients(make_client, gv_app, data):
    return {
        'anonymous': _client(make_client, gv_app),
        'member': _client(make_client, gv_app, data.member),
        'writer': _client(make_client, gv_app, data.writer),
    }


@pytest.fixture
def board_menu(gv_app, gv_site):
    created = []
    menus = []

    def _create(*items):
        menu = site_navigation_service.create_menu(gv_site.id, 'board', 'de')
        menus.append(menu.id)
        for number, (target, label) in enumerate(items):
            created.append(
                site_navigation_service.create_item(
                    menu.id,
                    NavItemTargetType.url,
                    target,
                    label,
                    f'gv-shell-nav-{number}',
                ).unwrap()
            )

    yield _create

    for item in created:
        site_navigation_service.delete_item(item.id).unwrap()
    for menu_id in menus:
        db.session.delete(db.session.get(DbNavMenu, menu_id))
    db.session.commit()


def _url(url, data):
    return url.format(
        buddy=data.buddy.id,
        member=data.member.id,
        topic=data.topic.id,
        category=data.category.id,
        slug=data.item.slug,
    )


@pytest.mark.parametrize(
    ('url', 'who', 'kind'),
    [
        ('/dashboard', 'member', 'account'),
        ('/tickets/mine', 'member', 'account'),
        ('/shop/orders', 'member', 'account'),
        ('/users/me/settings', 'member', 'account'),
        ('/users/{member}', 'member', 'account'),
        ('/authentication/password/update', 'member', 'account'),
        ('/users/{buddy}', 'member', 'board'),
        ('/users/{member}', 'anonymous', 'board'),
        ('/board/', 'anonymous', 'board'),
        ('/board/topics', 'anonymous', 'board'),
        ('/board/categories/allgemeines', 'anonymous', 'board'),
        ('/board/topics/{topic}', 'anonymous', 'board'),
        ('/board/categories/{category}/create', 'writer', 'board'),
        ('/news/', 'anonymous', 'news'),
        ('/news/{slug}', 'anonymous', 'legal'),
        ('/gn', 'anonymous', 'story'),
        ('/verein', 'anonymous', 'story'),
        ('/agb', 'anonymous', 'legal'),
        ('/privacy', 'anonymous', 'legal'),
        ('/datenschutz', 'anonymous', 'legal'),
        ('/impressum', 'anonymous', 'legal'),
        ('/authentication/log_in', 'anonymous', 'form'),
        ('/authentication/password/reset/request', 'anonymous', 'form'),
        ('/users/create', 'anonymous', 'form'),
        (
            '/users/email_address/confirmation_email/request',
            'anonymous',
            'form',
        ),
        ('/shop/order', 'anonymous', 'shop'),
        ('/shop/order', 'member', 'shop'),
    ],
)
def test_page_kind(clients, data, storefront, url, who, kind):
    html = _get(clients[who], _url(url, data))

    assert _main_tag(html) == (
        f'<main id="gv-content" tabindex="-1" data-gv-subpage="{kind}">'
    )
    assert 'style/gv-subpages.css' in html


@pytest.mark.parametrize(
    'url', ['/', '/seating/', '/lan-tournaments/', '/event-infos']
)
def test_page_without_kind(clients, url):
    html = _get(clients['member'], url)

    assert _main_tag(html) == '<main id="gv-content" tabindex="-1">'
    for sheet in ['ticket', 'shop', 'forum', 'topic', 'profile', 'settings']:
        assert f'style/gv-{sheet}.css' not in html


@pytest.mark.parametrize(
    ('url', 'who', 'title', 'kicker', 'page_title'),
    [
        ('/dashboard', 'member', 'Mein Bereich', 'party', None),
        ('/tickets/mine', 'member', 'Meine Tickets', 'party', None),
        ('/shop/orders', 'member', 'Bestellungen', 'party', None),
        ('/users/me/settings', 'member', 'Einstellungen', 'party', None),
        ('/users/{member}', 'member', 'Profil', 'party', 'GvShellMember'),
        ('/users/{buddy}', 'member', 'Profil', 'Community', 'GvShellBuddy'),
        ('/shop/order', 'anonymous', 'Tickets bestellen', 'party', None),
        ('/board/', 'anonymous', 'Forum', 'Community', None),
        ('/board/topics', 'anonymous', 'Forum', 'Community', None),
        (
            '/board/categories/allgemeines',
            'anonymous',
            'Forum',
            'Community',
            'Allgemeines',
        ),
        ('/board/topics/{topic}', 'anonymous', 'Forum', 'Community', 'Thema'),
        # the new topic form and account sub-forms keep their own title
        (
            '/board/categories/{category}/create',
            'writer',
            'Thema erstellen',
            'Community',
            None,
        ),
        (
            '/authentication/password/update',
            'member',
            'Passwort ändern',
            'party',
            None,
        ),
    ],
)
def test_band_title_and_kicker(
    clients, data, storefront, gv_party, url, who, title, kicker, page_title
):
    html = _get(clients[who], _url(url, data))

    assert _band_title(html).endswith(title)
    [found] = re.findall(r'<p class="gv-kicker">.*?</p>', html, re.S)
    if kicker == 'party':
        assert gv_party.title in found
    else:
        assert found == f'<p class="gv-kicker">{kicker}</p>'
    headings = re.findall(r'<h2 class="gv-page-title">(.*?)</h2>', html, re.S)
    if page_title is None:
        assert headings == []
    else:
        [heading] = headings
        assert page_title in heading


@pytest.mark.parametrize(
    ('url', 'current'),
    [
        ('/dashboard', 'Übersicht'),
        ('/tickets/mine', 'Meine Tickets'),
        ('/shop/orders', 'Bestellungen'),
        ('/users/{member}', 'Profil'),
        ('/users/me/settings', 'Einstellungen'),
    ],
)
def test_account_tabs_mark_current_page(clients, data, url, current):
    html = _get(clients['member'], _url(url, data))

    [tabs] = re.findall(r'<nav class="gv-account-tabs".*?</nav>', html, re.S)
    assert re.findall(r'<a [^>]*>([^<]*)</a>', tabs) == [
        'Übersicht',
        'Meine Tickets',
        'Bestellungen',
        'Meine Turniere',
        'Profil',
        'Einstellungen',
    ]
    assert re.findall(r'<a [^>]*aria-current="page">([^<]*)</a>', tabs) == [
        current
    ]
    [switch] = re.findall(
        r'<label class="gv-account-switch" hidden>.*?</label>', html, re.S
    )
    assert re.findall(r'<option [^>]*selected>([^<]*)<', switch) == [current]
    assert 'class="gv-rail"' not in html


def _column(html):
    found = re.search(r'<nav class="gv-areas".*?</nav>', html, re.S)
    return found.group() if found else None


def _current_areas(html):
    return re.findall(
        r'<a href="([^"]*)" aria-current="page">', _column(html) or ''
    )


def test_forum_column_needs_menu(clients, data, board_menu):
    without = _get(clients['member'], '/board/')

    assert _column(without) is None
    assert 'gv-layout--board' not in without
    assert 'gv-layout--wide' in without

    board_menu(
        ('/board/categories/allgemeines', 'Allgemeines'),
        ('/board/categories/turniere', 'Turniere'),
    )

    index = _get(clients['member'], '/board/')
    category = _get(clients['member'], '/board/categories/allgemeines')
    topic = _get(clients['member'], f'/board/topics/{data.topic.id}')
    profile = _get(clients['member'], f'/users/{data.buddy.id}')

    form = _get(
        clients['writer'], f'/board/categories/{data.category.id}/create'
    )

    assert _column(form) is None
    assert 'gv-layout--board' in index
    assert _current_areas(index) == ['/board/']
    assert _current_areas(category) == ['/board/categories/allgemeines']
    assert _current_areas(topic) == ['/board/categories/allgemeines']
    assert _column(profile) is None
    assert 'images/band-forum-960.webp' in profile
    assert 'href="#gv-i-cup"' in _column(index)
    assert 'Neue Beiträge' in _column(index)
    [switch] = re.findall(
        r'<label class="gv-area-switch" hidden>.*?</label>', category, re.S
    )
    assert re.findall(r'<option [^>]*selected>([^<]*)<', switch) == [
        'Allgemeines'
    ]


def test_forum_column_escapes_labels(clients, board_menu):
    board_menu(('/board/categories/allgemeines', 'A </a><script>x</script>'))

    html = _get(clients['anonymous'], '/board/')

    column = _column(html)
    assert '&lt;/a&gt;&lt;script&gt;x&lt;/script&gt;' in column
    assert '<script>x' not in html
