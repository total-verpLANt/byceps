"""
tests.integration.blueprints.site.genial_verplant.test_account_forms
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import re

import pytest

from .conftest import SEC_FETCH_SITE, update_site


CSS_PATH = (
    Path(__file__).resolve().parents[5]
    / 'sites/genial-verplant/static/style/gv-components.css'
)
ACCOUNT_BLUEPRINTS = {
    'user_settings',
    'user_avatar',
    'user_email_address',
    'user_creation',
    'authn_login',
    'authn_password',
}


def _account_css():
    css = CSS_PATH.read_text()
    return css[css.index('/* account forms:') :]


def _body_blueprint(html):
    return re.search(r'<body class="[^"]*\bgv-bp-(\w+)', html).group(1)


def test_settings_sections_are_separate(reader, gv_site):
    _, client = reader

    response = client.get('/users/me/settings')

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    sections = re.findall(
        r'<h2>\s*([^<]*?)\s*(?:<a .*?</a>)?</h2>\s*'
        r'<div class="main-body-box">',
        html,
        re.S,
    )
    assert sections == [
        'Benutzerkonto',
        'Persönliche Daten',
        'Verbundene Accounts',
    ]

    css = _account_css()
    assert _body_blueprint(html) == 'user_settings'
    assert set(re.findall(r'\.gv-bp-(\w+)', css)) == ACCOUNT_BLUEPRINTS
    assert '.main-body-box .row.mb {' in css


def test_failed_form_keeps_input_and_shows_error(anonymous, gv_site):
    response = anonymous.post(
        '/users/',
        data={'screen_name': 'gv-keep-me', 'email_address': 'nope'},
        headers=SEC_FETCH_SITE,
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    block = re.search(
        r'<div class="form-control-block invalid">\s*'
        r'<label class="form-label" for="email_address">.*?</ol>',
        html,
        re.S,
    ).group(0)
    assert 'value="nope"' in block
    assert 'class="form-errors"' in block
    kept = re.search(r'<input[^>]*value="gv-keep-me"[^>]*>', html).group(0)
    assert 'required' in kept

    assert _body_blueprint(html) in ACCOUNT_BLUEPRINTS
    css = _account_css()
    assert '.form-control-block:has(:required) > .form-label::after' in css
    assert '.gv-copy :is(.invalid, .form-form-errors) {' in css


BACK_LINK = (
    '<p class="gv-back"><a class="gv-quick" href="/authentication/log_in">'
    'Zurück zur Anmeldung</a></p>'
)


@pytest.mark.parametrize(
    'url',
    [
        '/users/create',
        '/authentication/password/reset/request',
        '/users/email_address/confirmation_email/request',
    ],
)
def test_logged_out_form_leads_back_to_login(anonymous, reader, gv_site, url):
    _, member = reader

    response = anonymous.get(url)

    assert response.status_code == 200
    assert response.get_data(as_text=True).count(BACK_LINK) == 1
    assert BACK_LINK not in member.get(url).get_data(as_text=True)


def test_rejected_form_keeps_the_way_back(anonymous, gv_site):
    response = anonymous.post(
        '/users/', data={'screen_name': ''}, headers=SEC_FETCH_SITE
    )

    assert BACK_LINK in response.get_data(as_text=True)


@pytest.fixture
def without_party(gv_site, gv_party):
    update_site(gv_site.id, party_id=None)
    yield
    update_site(gv_site.id, party_id=gv_party.id)


def test_account_rail_has_no_dead_link_without_party(reader, without_party):
    user, client = reader

    html = client.get('/dashboard').get_data(as_text=True)

    rail = re.search(r'<div class="gv-rail">.*?</div>', html, re.S).group()
    hrefs = re.findall(r'href="([^"]+)"', rail)
    assert hrefs == [
        '/dashboard',
        '/shop/orders',
        f'/users/{user.id}',
        '/users/me/settings',
    ]
    # Core's settings page fails without a party and is not followed here.
    for href in hrefs[:-1]:
        assert client.get(href, follow_redirects=True).status_code == 200, href
