"""
tests.integration.blueprints.site.genial_verplant.test_projector
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import re

from flask import render_template
import pytest

from byceps.services.lan_tournament import tournament_projector_service

from .conftest import BASE, SEC_FETCH_SITE
from .test_pages import assert_page


ROOT = Path(__file__).parents[5]
STYLE_PATH = ROOT / 'sites/genial-verplant/static/style'

# Stand-alone documents and their state, outside the site shell.
SCREEN_RULES = {
    f'{BASE}/screens/<slug>',
    f'{BASE}/screens/<slug>/state',
}

SHEETS = [
    '/static_sites/genial-verplant/style/gv-fonts.css',
    '/static/style/lan_tournament_projector.css',
    '/static_sites/genial-verplant/style/gv-lan-projector.css',
    # messages
    '/static/style/projector_banner.css',
    '/static_sites/genial-verplant/style/gv-fonts.css',
    '/static_sites/genial-verplant/style/gv-projector.css',
]

# screen token -> token of `gv-base.css`
TOKENS = {
    'bg': 'base',
    'panel': 'panel',
    'ink': 'ink',
    'muted': 'sub',
    'line': 'line',
    'rule': 'line-ui',
    'accent': 'orange',
    'on-accent': 'on-orange',
    'ok': 'ok',
    'warn': 'warn',
}


@pytest.fixture(scope='module')
def screen(lan, gv_party):
    screen = tournament_projector_service.create_screen(
        gv_party.id, 'Halle GV', initiator_id=lan.orga.id
    ).unwrap()

    yield screen

    tournament_projector_service.delete_screen(
        gv_party.id, screen.id, initiator_id=lan.orga.id
    ).unwrap()


def _screen_url(screen):
    return f'{BASE}/screens/{screen.slug}'


def _settings_url(screen):
    return f'{BASE}/orga/screens/{screen.slug}'


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    return response.get_data(as_text=True)


def _declarations(css, selector):
    block = re.search(rf'^{re.escape(selector)} \{{(.*?)^\}}', css, re.M | re.S)
    assert block, selector
    return dict(re.findall(r'([\w-]+):\s*([^;]+);', block[1]))


def test_screen_uses_the_site_style(lan, screen, anonymous):
    html = _get(anonymous, _screen_url(screen))

    assert re.findall(r'<link rel="stylesheet" href="([^"]+)"', html) == SHEETS
    assert 'gv-header' not in html
    assert 'common.css' not in html

    base = (STYLE_PATH / 'gv-base.css').read_text()
    css = (STYLE_PATH / 'gv-lan-projector.css').read_text()
    gv = _declarations(base, ':root')
    stage = _declarations(css, '.ltp-screen')
    assert {name: stage[f'--ltp-{name}'] for name in TOKENS} == {
        name: gv[f'--gv-{token}'] for name, token in TOKENS.items()
    }
    assert stage['--ltp-font'].startswith("'Reddit Sans'")
    assert stage['--ltp-font-display'].startswith('Anton')


def test_standby_title_is_the_brand(gv_app):
    with gv_app.test_request_context(BASE):
        gv_app.preprocess_request()
        title = render_template(
            'site/lan_tournament/projector/_idle_title.html',
            party_title='genial verpLANt #37',
        )

    assert title == 'genial verp<em>LAN</em>t'


def test_settings_page_in_site_look(lan, screen):
    url = _settings_url(screen)

    html = assert_page(lan.clients['orga'].get(url), url)

    assert 'style/gv-lan-tournament.css' in html
    # The sheet of the screen is not a sheet of the site.
    assert 'gv-lan-projector.css' not in html
    assert 'class="button color-primary ltp-form-submit"' in html
    assert f'/lan-tournaments/screens/{screen.slug}' in html


def test_german_texts(lan, screen, anonymous):
    orga = lan.clients['orga']
    settings = _get(orga, _settings_url(screen))
    for text in (
        'Beamer-Bildschirme',
        'Öffentliche Adresse',
        'Wechselnde Show',
        'Wechselt zwischen den gewählten Ansichten',
        'Nur „Jetzt dran“ für alle gewählten Turniere',
        'Ein Turnier, dauerhaft',
        'Gruppen und Bestenlisten erscheinen als Tabelle.',
        'Alle laufenden',
        'Neue Turniere kommen von selbst dazu',
        'Sekunden je Ansicht',
        'Letzte Ergebnisse',
        'Nächste Starts',
        'Turnierbaum oder Tabelle',
        'Leere Ansichten werden übersprungen.',
    ):
        assert text in settings, text

    shown = _get(anonymous, _screen_url(screen))
    assert 'data-age-text="Stand vor {minutes} Minuten"' in shown
    assert 'Jetzt dran' in shown
    assert 'Up now' not in shown

    token = re.search(r'name="csrf_token" value="([^"]+)"', settings)[1]
    revision = re.search(r'name="expected_revision" value="(\d+)"', settings)[1]
    response = orga.post(
        _settings_url(screen),
        data={
            'csrf_token': token,
            'expected_revision': revision,
            'mode': 'show',
            'all_tournaments': '1',
            'view': ['now', 'results'],
            'seconds': '20',
        },
        headers=SEC_FETCH_SITE,
    )
    assert response.status_code == 303
    following = _get(orga, response.location)
    assert (
        'Gespeichert. „Halle GV“ zeigt die Änderung beim nächsten Wechsel.'
        in following
    )
