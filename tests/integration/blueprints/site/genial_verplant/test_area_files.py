"""
tests.integration.blueprints.site.genial_verplant.test_area_files
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re

import pytest

from byceps.services.board import board_service
from byceps.services.board.models import BoardID
from byceps.services.news import news_channel_service
from byceps.services.news.models import NewsChannelID
from byceps.services.page import page_service
from byceps.services.shop.order import order_sequence_service
from byceps.services.shop.shop import shop_service
from byceps.services.shop.storefront import storefront_service
from byceps.services.site import site_service

from .conftest import BASE, update_site


COMMON_SHEETS = [
    'base',
    'components',
    'community',
    'news',
    'account',
    'content',
    'event',
]
TOURNAMENT_SHEETS = [
    'lan-tournament',
    'lan-bracket',
    'lan-match',
    'lan-pages',
    'lan-overview',
    'lan-orga',
    'lan-server',
]
AREA_SHEETS = {'pizza', *TOURNAMENT_SHEETS}
AREA_SCRIPTS = ['gv-tournament.js', 'gv-bracket.js']


@pytest.fixture(scope='module')
def configured_site(
    gv_site, brand, make_shop, make_order_number_sequence, make_storefront
):
    """Give the site what the news, board and shop pages need."""
    channel = news_channel_service.create_channel(
        brand, NewsChannelID('gv-area-files')
    )
    site_service.add_news_channel(gv_site.id, channel.id)
    board = board_service.create_board(brand, BoardID('gv-area-files'))
    shop = make_shop(brand)
    sequence = make_order_number_sequence(shop.id)
    storefront = make_storefront(shop.id, sequence.id)
    update_site(gv_site.id, board_id=board.id, storefront_id=storefront.id)

    yield

    update_site(gv_site.id, board_id=None, storefront_id=None)
    site_service.remove_news_channel(gv_site.id, channel.id)
    news_channel_service.delete_channel(channel.id)
    board_service.delete_board(board.id)
    storefront_service.delete_storefront(storefront.id)
    order_sequence_service.delete_order_number_sequence(sequence.id)
    shop_service.delete_shop(shop.id)


@pytest.fixture
def content_url(gv_site, make_user):
    version, _ = page_service.create_page(
        site_service.get_site(gv_site.id),
        'faq',
        'de',
        '/inhalt/dateien',
        make_user(),
        'Dateien',
        '<p>Text</p>',
    )
    yield '/inhalt/dateien'
    page_service.delete_page(version.page.id)


def _load(client, url, status=200):
    response = client.get(url)
    assert response.status_code == status, (url, response.status_code)
    return response.get_data(as_text=True)


def _sheets(html):
    return [
        name
        for name in re.findall(r'style/gv-([\w-]+)\.css', html)
        if name != 'fonts'
    ]


def _scripts(html):
    return [
        src.rsplit('/', 1)[-1]
        for src in re.findall(r'<script[^>]*\bsrc="([^"?]+)', html)
    ]


def _assert_no_area_file(html, url):
    assert not AREA_SHEETS & set(_sheets(html)), url
    assert not set(AREA_SCRIPTS) & set(_scripts(html)), url
    assert 'gv-site.js' in _scripts(html), url


def _assert_sheet_order(html, area):
    expected = [*COMMON_SHEETS, *area, 'subpages']
    assert _sheets(html)[: len(expected)] == expected


@pytest.mark.parametrize(
    ('who', 'url', 'status'),
    # fmt: off
    [
        ('anonymous', '/', 200),
        ('anonymous', None, 200),
        ('anonymous', '/news/', 200),
        ('anonymous', '/board/', 200),
        ('anonymous', '/authentication/log_in', 200),
        ('reader', '/shop/order', 200),
        ('reader', '/tickets/mine', 200),
        ('reader', '/dashboard', 200),
        ('reader', '/shop/orders', 200),
        ('anonymous', '/gibt-es-nicht', 404),
    ],
    # fmt: on
    ids=[
        'home',
        'content-page',
        'news',
        'board',
        'log-in',
        'shop',
        'tickets',
        'dashboard',
        'orders',
        'not-found',
    ],
)
def test_common_pages_load_no_area_file(
    anonymous, reader, configured_site, content_url, who, url, status
):
    client = anonymous if who == 'anonymous' else reader[1]

    html = _load(client, url or content_url, status)

    _assert_no_area_file(html, url)


@pytest.mark.parametrize(
    ('who', 'path'),
    # fmt: off
    [
        ('anonymous', lambda lan: f'{BASE}/'),
        ('anonymous', lambda lan: f'{BASE}/{lan.single.id}'),
        ('anonymous', lambda lan: f'{BASE}/{lan.single.id}/bracket'),
        ('player', lambda lan: f'{BASE}/mine'),
    ],
    # fmt: on
    ids=['list', 'tournament', 'bracket', 'mine'],
)
def test_tournament_pages_load_their_files(lan, who, path):
    html = _load(lan.clients[who], path(lan))

    sheets = _sheets(html)
    assert [n for n in sheets if n in AREA_SHEETS] == TOURNAMENT_SHEETS
    assert _scripts(html)[-2:] == AREA_SCRIPTS


@pytest.mark.parametrize('url', ['/pizza/', '/pizza/my-status'])
def test_pizza_pages_load_their_sheet(reader, url):
    html = _load(reader[1], url)

    assert [n for n in _sheets(html) if n in AREA_SHEETS] == ['pizza']
    assert not set(AREA_SCRIPTS) & set(_scripts(html))


@pytest.mark.parametrize(
    ('url', 'area'),
    [
        ('/', []),
        (f'{BASE}/', TOURNAMENT_SHEETS),
        ('/pizza/', ['pizza']),
    ],
    ids=['common', 'tournament', 'pizza'],
)
def test_sheet_order_is_kept(anonymous, url, area):
    _assert_sheet_order(_load(anonymous, url), area)


def test_missing_tournament_keeps_the_area_files(anonymous):
    url = f'{BASE}/00000000-0000-0000-0000-000000000000'

    html = _load(anonymous, url, 404)

    _assert_sheet_order(html, TOURNAMENT_SHEETS)
    assert _scripts(html)[-2:] == AREA_SCRIPTS
