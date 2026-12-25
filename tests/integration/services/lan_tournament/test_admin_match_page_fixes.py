"""
tests.integration.services.lan_tournament.test_admin_match_page_fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re
from urllib.parse import parse_qs, urlsplit

import pytest

from byceps.services.lan_tournament import tournament_match_service
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament import (
    test_orga_confirmation_comment as shared,
)


ADMIN_URL = shared.ADMIN_URL
_comment_form = shared._comment_form
_flashes = shared._flashes
_match_page = shared._match_page
_se_match = shared._se_match

PARTY_ID = PartyID('lan-party-2026-admin-match-page')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Match Page')


@pytest.fixture(autouse=True)
def own_party(monkeypatch, party):
    """Let the shared helpers create tournaments for this module's party."""
    monkeypatch.setattr(shared, 'PARTY_ID', PARTY_ID)


@pytest.fixture(scope='module')
def ticketed(make_user, make_ticket_category, party):
    category = make_ticket_category(party.id, 'Match Page Entry')
    users = [make_user(f'MatchPage{i:02d}') for i in range(4)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    return users


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('MatchPageAdmin')


@pytest.fixture(scope='module')
def clients(make_admin, make_client, admin_app):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.view',
            'lan_tournament.administrate',
            'lan_tournament.update',
        },
        'MatchPageOrga',
    )
    log_in_user(user.id)
    return {'full': (user, make_client(admin_app, user_id=user.id))}


RETURN = 'view=due&sort=urgency&page=2'
OUTDATED = r'class="tag[^"]*color-disabled[^"]*"[^>]*>\s*(Outdated|Überholt)'


def _with_return(url, value=RETURN):
    from urllib.parse import urlencode

    return f'{url}?{urlencode({"return": value})}'


def _carried(url):
    return parse_qs(urlsplit(url.replace('&amp;', '&')).query).get('return')


def _form_urls(html):
    return [
        url
        for url in re.findall(r"(?:action|formaction)='([^']*)'", html)
        if '/matches/' in url
    ]


def test_return_value_survives_every_post(party, ticketed, admin, clients):
    _, semi, scores = _se_match('Fixes return', ticketed, admin)
    _, client = clients['full']
    base = f'{ADMIN_URL}/matches/{semi.id}'
    form = {f'score_{key}': str(value) for key, value in scores.items()}

    html = client.get(_with_return(base)).get_data(as_text=True)
    urls = _form_urls(html)
    assert urls
    carried = [_carried(url) for url in urls]
    assert all(carried), urls
    assert len({value[0] for value in carried}) == 1

    for path, data in (
        ('confirm_with_scores', form),
        ('add_comment', {'comment': 'Hallo'}),
        ('confirm_with_scores', form | {'comment': 'Passt'}),
    ):
        response = client.post(_with_return(f'{base}/{path}'), data=data)
        assert response.status_code == 302
        assert _carried(response.location) == carried[0]


def test_raw_return_input_is_not_echoed(party, ticketed, admin, clients):
    _, semi, _ = _se_match('Fixes raw return', ticketed, admin)
    _, client = clients['full']
    url = f'{ADMIN_URL}/matches/{semi.id}/add_comment'

    response = client.post(
        _with_return(url, 'https://evil.example/'), data={'comment': 'x'}
    )

    assert 'evil' not in response.location


def test_refused_confirmation_keeps_scores_and_comment(
    party, ticketed, admin, clients
):
    _, semi, scores = _se_match('Fixes draft', ticketed, admin)
    _, client = clients['full']
    url = f'{ADMIN_URL}/matches/{semi.id}/confirm_with_scores'
    draw = {f'score_{key}': '7' for key in scores}

    client.post(url, data=draw | {'comment': 'Mein <Text>'})
    _flashes(client)
    html = _match_page(client, semi.id)

    _, body = _comment_form(html)
    assert 'Mein &lt;Text&gt;</textarea>' in body
    inputs = re.findall(r"<input[^>]*name='score_[^>]*>", html)
    assert len(inputs) == len(scores)
    assert all("value='7'" in tag for tag in inputs), inputs
    assert all(re.search(r"aria-label='[^']+'", tag) for tag in inputs)
    # Shown once.
    assert 'Mein &lt;Text&gt;' not in _match_page(client, semi.id)


def test_header_names_tournament_and_contestants(
    party, ticketed, admin, clients
):
    tournament, semi, _ = _se_match('Fixes header', ticketed, admin)
    _, client = clients['full']

    html = _match_page(client, semi.id)

    heading = re.search(r"<h1 class='title'>(.*?)</h1>", html, re.DOTALL)
    assert tournament.name in heading.group(1)
    assert re.search(r'(vs\.|gegen)', heading.group(1))
    assert "<p class='lt-match__position'>" in html


def test_orga_confirmation_is_marked_outdated_after_a_correction(
    party, ticketed, admin, clients
):
    _, semi, scores = _se_match('Fixes outdated', ticketed, admin)
    _, client = clients['full']
    assert tournament_match_service.admin_set_and_confirm_match(
        semi.id, admin.id, scores, confirmation_comment='Erste Wertung'
    ).is_ok()
    assert not re.search(OUTDATED, _match_page(client, semi.id))

    swapped = dict(zip(scores, reversed(list(scores.values())), strict=True))
    result = tournament_match_service.correct_match_result(
        semi.id,
        admin.id,
        reason='Falsch herum',
        corrected_scores=swapped,
        ack_critical=True,
    )
    assert result.is_ok(), result.unwrap_err()

    assert len(re.findall(OUTDATED, _match_page(client, semi.id))) == 1
