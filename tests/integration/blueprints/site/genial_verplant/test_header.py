"""
tests.integration.blueprints.site.genial_verplant.test_header
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re

import pytest

from byceps.database import db
from byceps.services.page import page_service
from byceps.services.site_navigation import site_navigation_service
from byceps.services.site_navigation.dbmodels import DbNavMenu
from byceps.services.site_navigation.models import NavItemTargetType

from .conftest import update_site


@pytest.fixture
def menus(gv_app, gv_site):
    items = []
    menu_ids = []
    for name, labels in [
        ('main', ['Programm', 'Sitzplan </a><script>']),
        ('community', ['Galerie', 'Orga </a><script>']),
    ]:
        menu = site_navigation_service.create_menu(gv_site.id, name, 'de')
        menu_ids.append(menu.id)
        for number, label in enumerate(labels):
            items.append(
                site_navigation_service.create_item(
                    menu.id,
                    NavItemTargetType.url,
                    f'/gv-{name}-{number}',
                    label,
                    f'gv-{name}-{number}',
                ).unwrap()
            )
    yield
    for item in items:
        site_navigation_service.delete_item(item.id).unwrap()
    for menu_id in menu_ids:
        db.session.delete(db.session.get(DbNavMenu, menu_id))
    db.session.commit()


def test_header_renders_menus_escaped(anonymous, menus):
    response = anonymous.get('/authentication/log_in')

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    nav = re.search(r'<nav class="gv-links".*?</nav>', html, re.S).group()
    main, community = nav.split('<div class="gv-drop">')

    assert '<a href="/gv-main-0">Programm</a>' in main
    assert 'Sitzplan &lt;/a&gt;&lt;script&gt;</a>' in main
    assert 'aria-controls="gv-community">Community' in community
    assert 'id="gv-community" hidden' in community
    assert '<a href="/gv-community-0">Galerie</a>' in community
    assert 'Orga &lt;/a&gt;&lt;script&gt;</a>' in community
    assert '<script>' not in nav


@pytest.fixture
def no_party(gv_app, gv_site):
    update_site(gv_site.id, party_id=None)
    yield
    update_site(gv_site.id, party_id=gv_site.party_id)


def _account_menu(client):
    response = client.get('/dashboard')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    menu = re.search(r'id="gv-account-menu".*?</div>', html, re.S).group()
    return re.findall(r'href="([^"]+)"', menu)


PARTY_LINKS = {'/tickets/mine', '/lan-tournaments/mine'}


def test_account_menu_offers_party_links(reader):
    _, client = reader

    assert PARTY_LINKS <= set(_account_menu(client))


def test_account_menu_without_party(reader, no_party):
    _, client = reader

    links = set(_account_menu(client))

    assert not PARTY_LINKS & links
    assert {'/dashboard', '/shop/orders'} <= links


@pytest.fixture
def section(gv_app, gv_site, make_user):
    creator = make_user()
    pages = []
    for name in ('gv-section', 'gv-detail', 'gv-ticket'):
        version, _ = page_service.create_page(
            gv_site, name, 'de', f'/{name}', creator, name, '<p>Text</p>'
        )
        pages.append(version.page_id)
    main = site_navigation_service.create_menu(gv_site.id, 'main', 'de')
    rail = site_navigation_service.create_menu(
        gv_site.id, 'rail', 'de', parent_menu_id=main.id
    )
    items = [
        site_navigation_service.create_item(
            menu.id, target_type, target, label, current_page_id
        ).unwrap()
        for menu, target_type, target, label, current_page_id in [
            (
                main,
                NavItemTargetType.page,
                'gv-section',
                'Infos',
                'page_gv-section',
            ),
            (
                main,
                NavItemTargetType.page,
                'gv-ticket',
                'Tickets',
                'page_gv-ticket',
            ),
            (main, NavItemTargetType.url, '/lan-tournaments', 'Turniere', 'x'),
            (
                rail,
                NavItemTargetType.page,
                'gv-section',
                'Infos',
                'page_gv-section',
            ),
            (
                rail,
                NavItemTargetType.page,
                'gv-detail',
                'Detail',
                'page_gv-detail',
            ),
            (
                rail,
                NavItemTargetType.page,
                'gv-ticket',
                'Tickets',
                'page_gv-ticket',
            ),
        ]
    ]
    yield
    for item in items:
        site_navigation_service.delete_item(item.id).unwrap()
    for menu in (rail, main):
        db.session.delete(db.session.get(DbNavMenu, menu.id))
        db.session.commit()
    for page_id in pages:
        page_service.delete_page(page_id)


@pytest.mark.parametrize(
    ('url', 'expected'),
    [
        ('/gv-section', [('page', 'Infos')]),
        ('/gv-detail', [('true', 'Infos')]),
        ('/gv-ticket', [('page', 'Tickets')]),
        ('/lan-tournaments/', [('true', 'Turniere')]),
        ('/authentication/log_in', []),
    ],
)
def test_header_marks_active_section(anonymous, section, url, expected):
    response = anonymous.get(url)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    nav = re.search(r'<nav class="gv-links".*?</nav>', html, re.S).group()
    assert re.findall(r'aria-current="(\w+)">(\w+)</a>', nav) == expected
