"""
tests.integration.blueprints.site.genial_verplant.test_account_forms
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import re

import pytest

from byceps.services.user import user_service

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


def _settings_page(client):
    response = client.get('/users/me/settings')

    assert response.status_code == 200
    return response.get_data(as_text=True)


def _forms(html):
    main = html[html.index('<main') : html.index('</main>')]
    return {
        action: (attrs, re.findall(r'<input([^>]*)>', body))
        for action, attrs, body in re.findall(
            r'<form[^>]*action="([^"]+)"([^>]*)>(.*?)</form>', main, re.S
        )
    }


def _attribute(tag, name):
    found = re.search(rf'\b{name}="([^"]*)"', tag)
    return found.group(1) if found else None


def test_settings_sections_are_separate(reader, gv_site):
    _, client = reader

    html = _settings_page(client)

    main = html[html.index('<main') : html.index('</main>')]
    sections = re.findall(
        r'<section class="gv-part" id="\w+">\s*<h2>([^<]*)</h2>', main
    )
    assert sections == [
        'Benutzerkonto',
        'Persönliche Daten',
        'Verknüpfte Konten',
    ]
    assert re.findall(
        r'<section class="gv-paper">\s*<h2>([^<]*)</h2>', main
    ) == ['Dein Profil']

    css = _account_css()
    assert _body_blueprint(html) == 'user_settings'
    assert set(re.findall(r'\.gv-bp-(\w+)', css)) == ACCOUNT_BLUEPRINTS
    assert '.main-body-box .row.mb {' in css


def test_edit_forms_post_core_fields(reader, gv_site):
    _, client = reader

    forms = _forms(_settings_page(client))

    assert {
        action: [_attribute(tag, 'name') for tag in inputs]
        for action, (_, inputs) in forms.items()
    } == {
        '/users/me/avatar': ['image'],
        '/users/me/settings/screen_name': ['screen_name', 'password'],
        '/users/me/settings/email_address': ['new_email_address', 'password'],
        '/authentication/password/': [
            'old_password',
            'new_password',
            'new_password_confirmation',
        ],
        '/users/me/settings/details': [
            'first_name',
            'last_name',
            'date_of_birth',
            'street',
            'postal_code',
            'city',
            'country',
            'phone_number',
        ],
    }
    for action, (attrs, _) in forms.items():
        assert 'method="post"' in attrs, action
    assert 'enctype="multipart/form-data"' in forms['/users/me/avatar'][0]

    birthday = forms['/users/me/settings/details'][1][2]
    assert _attribute(birthday, 'type') == 'date'
    assert _attribute(birthday, 'value') == '1993-02-15'


def test_edit_in_place_saves_personal_data(reader, gv_site):
    user, client = reader
    _, inputs = _forms(_settings_page(client))['/users/me/settings/details']
    data = {_attribute(tag, 'name'): _attribute(tag, 'value') for tag in inputs}

    response = client.post(
        '/users/me/settings/details',
        data=data | {'city': 'gv-Brake'},
        headers=SEC_FETCH_SITE,
    )

    assert response.status_code == 302
    detail = user_service.get_detail(user.id)
    assert detail.city == 'gv-Brake'
    assert detail.date_of_birth.isoformat() == data['date_of_birth']


def test_password_fields_are_never_prefilled(reader, gv_site):
    _, client = reader

    forms = _forms(_settings_page(client))

    passwords = {
        (action, _attribute(tag, 'name')): tag
        for action, (_, inputs) in forms.items()
        for tag in inputs
        if _attribute(tag, 'type') == 'password'
    }
    assert {
        key: _attribute(tag, 'autocomplete') for key, tag in passwords.items()
    } == {
        ('/users/me/settings/screen_name', 'password'): 'current-password',
        ('/users/me/settings/email_address', 'password'): 'current-password',
        ('/authentication/password/', 'old_password'): 'current-password',
        ('/authentication/password/', 'new_password'): 'new-password',
        (
            '/authentication/password/',
            'new_password_confirmation',
        ): 'new-password',
    }
    for tag in passwords.values():
        assert 'value' not in tag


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

    tabs = re.search(r'<nav class="gv-account-tabs".*?</nav>', html, re.S)
    hrefs = re.findall(r'href="([^"]+)"', tabs.group())
    assert hrefs == [
        '/dashboard',
        '/shop/orders',
        f'/users/{user.id}',
        '/users/me/settings',
    ]
    # Core's settings page fails without a party and is not followed here.
    for href in hrefs[:-1]:
        assert client.get(href, follow_redirects=True).status_code == 200, href
