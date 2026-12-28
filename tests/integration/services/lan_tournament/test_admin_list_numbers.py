"""
tests.integration.services.lan_tournament.test_admin_list_numbers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The former overview page and what the tournament list took over from it.
"""

import re
from urllib.parse import parse_qs, urlsplit

import pytest

from byceps.services.lan_tournament import (
    tournament_orga_service,
    tournament_participant_service,
    tournament_service,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_category import (
    TournamentCategory,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID

from tests.helpers import log_in_user


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'

PARTY_ID = PartyID('lan-party-list-numbers')


@pytest.fixture(scope='module')
def party(make_brand, make_party):
    brand = make_brand('listnumbersbrand', 'List Numbers Brand')
    return make_party(brand, PARTY_ID, 'List Numbers Party')


@pytest.fixture(scope='module')
def make_admin_client(make_admin, make_client, admin_app):
    def _make(permissions):
        user = make_admin(permissions)
        log_in_user(user.id)
        return make_client(admin_app, user_id=user.id)

    return _make


@pytest.fixture(scope='module')
def viewer_client(make_admin_client):
    return make_admin_client({'admin.access', 'lan_tournament.view'})


def _redirect_target(client, query=''):
    response = client.get(f'{BASE_URL}/for_party/{PARTY_ID}/overview{query}')
    assert response.status_code == 302
    target = urlsplit(response.location)
    assert target.path == f'/lan-tournaments/for_party/{PARTY_ID}'
    return parse_qs(target.query)


def test_overview_redirects_to_the_list(party, viewer_client):
    assert _redirect_target(viewer_client) == {}


def test_overview_redirect_keeps_category_and_assignment(party, viewer_client):
    query = _redirect_target(viewer_client, '?category=FUN&assignment=mine')

    assert query == {'category': ['FUN'], 'assignment': ['mine']}


def test_overview_redirect_drops_an_invalid_category(party, viewer_client):
    assert _redirect_target(viewer_client, '?category=BOGUS') == {}


def test_overview_needs_the_view_permission(party, make_admin_client):
    client = make_admin_client({'admin.access'})

    response = client.get(f'{BASE_URL}/for_party/{PARTY_ID}/overview')

    assert response.status_code == 403


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('listcountsbrand', 'List Counts Brand')


@pytest.fixture(scope='module')
def make_list_party(brand, make_party):
    def _make(suffix):
        party_id = PartyID(f'lan-party-list-{suffix}')
        return make_party(brand, party_id, f'List Party {suffix}')

    return _make


@pytest.fixture(scope='module')
def admin(make_admin):
    return make_admin({'admin.access', 'lan_tournament.administrate'})


@pytest.fixture(scope='module')
def make_orga(make_admin, make_client, admin_app, admin):
    def _make(tournament):
        user = make_admin({'admin.access', 'lan_tournament.view'})
        log_in_user(user.id)
        tournament_orga_service.assign_orga(
            tournament.id, user.id, admin.id
        ).unwrap()
        return make_client(admin_app, user_id=user.id)

    return _make


def _create(party, name, **kwargs):
    kwargs.setdefault('tournament_status', TournamentStatus.DRAFT)
    tournament, _ = tournament_service.create_tournament(
        party.id,
        name,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        **kwargs,
    ).unwrap()
    return tournament


def _get(client, party, query=''):
    response = client.get(
        f'{BASE_URL}/for_party/{party.id}{query}',
        headers={'Accept-Language': 'en'},
    )
    assert response.status_code == 200, response.status_code
    return response.get_data(as_text=True)


def _numbers(html):
    """Return tournaments, ongoing, registration open, registrations."""
    found = re.findall(r'lt-admin-list__number\b[^>]*>\s*<b>(\d+)</b>', html)
    return [int(number) for number in found]


@pytest.fixture(scope='module')
def counted(make_list_party, make_user):
    party = make_list_party('counted')
    ongoing = _create(
        party,
        'Ongoing Cup',
        category=TournamentCategory.MAIN,
        tournament_status=TournamentStatus.ONGOING,
    )
    open_cup = _create(
        party,
        'Open Cup',
        category=TournamentCategory.FUN,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    )
    _create(party, 'Draft Cup', category=TournamentCategory.MAIN)
    for _ in range(2):
        tournament_participant_service.admin_add_participant(
            open_cup.id, make_user().id
        ).unwrap()

    return party, ongoing


def test_numbers_count_the_whole_party(counted, viewer_client):
    party, _ = counted

    html = _get(viewer_client, party)

    assert _numbers(html) == [3, 1, 1, 2]
    assert re.findall(r'data-list-number="(\w*)" disabled', html) == [
        '',
        'ONGOING',
        'REGISTRATION_OPEN',
    ]


def test_numbers_follow_assignment_and_category(
    counted, make_orga, viewer_client
):
    party, ongoing = counted
    orga_client = make_orga(ongoing)

    mine = _get(orga_client, party, '?assignment=mine')
    fun = _get(viewer_client, party, '?category=FUN')

    assert _numbers(mine) == [1, 1, 0, 0]
    assert _numbers(fun) == [1, 0, 1, 2]


def _switch(html):
    match = re.search(
        r'<nav class="lt-admin-list__switch".*?</nav>', html, re.S
    )
    return match.group(0) if match else None


def test_switch_needs_an_assignment(make_list_party, make_orga, viewer_client):
    party = make_list_party('switch')
    tournament = _create(party, 'Switch Cup')
    orga_client = make_orga(tournament)

    assert _switch(_get(viewer_client, party)) is None
    assert _switch(_get(orga_client, party)) is not None
    assert _switch(_get(viewer_client, party, '?assignment=mine')) is not None


def test_switch_keeps_the_category(make_list_party, make_orga):
    party = make_list_party('switchcategory')
    tournament = _create(party, 'Fun Cup', category=TournamentCategory.FUN)
    orga_client = make_orga(tournament)

    switch = _switch(_get(orga_client, party, '?category=FUN'))

    links = [
        parse_qs(urlsplit(href.replace('&amp;', '&')).query)
        for href in re.findall(r'href="([^"]+)"', switch)
    ]
    assert links == [
        {'assignment': ['all'], 'category': ['FUN']},
        {'assignment': ['mine'], 'category': ['FUN']},
    ]


def test_notice_needs_administrate_and_missing_templates(
    make_list_party, make_admin_client, viewer_client
):
    party = make_list_party('notice')
    client = make_admin_client(
        {'admin.access', 'lan_tournament.view', 'lan_tournament.administrate'}
    )
    action = f'/for_party/{party.id}/setup_email_templates"'

    assert action in _get(client, party)
    assert action not in _get(viewer_client, party)

    response = client.post(
        f'{BASE_URL}/for_party/{party.id}/setup_email_templates'
    )
    assert response.status_code == 302
    assert action not in _get(client, party)


def test_row_names_the_game_escaped(make_list_party, viewer_client):
    party = make_list_party('game')
    with_game = _create(party, 'Game Cup', game='<b>Game</b>')
    without_game = _create(party, 'Plain Cup')

    html = _get(viewer_client, party)

    def subtitle(tournament):
        row = html[html.index(f'data-tournament-id="{tournament.id}"') :]
        match = re.search(r'lt-admin-list__format">(.*?)</div>', row, re.S)
        return match.group(1).strip()

    assert subtitle(with_game) == (
        '&lt;b&gt;Game&lt;/b&gt; · 1v1 · Single Elim.'
    )
    assert subtitle(without_game) == '1v1 · Single Elim.'
    assert '<b>Game</b>' not in html
