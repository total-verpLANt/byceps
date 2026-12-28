"""
tests.integration.services.lan_tournament.test_admin_list_status_return
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Status actions of the admin list lead back to the list.
"""

import html
from itertools import count
from urllib.parse import parse_qs, urlsplit

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_orga_service,
    tournament_repository,
    tournament_service,
    tournament_start_check_service,
)
from byceps.services.lan_tournament.models import ContestantType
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

PARTY_ID = PartyID('lan-party-list-status-return')

_counter = count(1)


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('liststatusbrand', 'List Status Brand')
    return make_party(brand, PARTY_ID, 'LAN Party List Status')


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'}
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def client(make_client, admin_app, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture
def make_tournament(party):
    created = []

    def _make(status=TournamentStatus.DRAFT, **extra):
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID,
            f'List Status Cup {next(_counter)}',
            contestant_type=ContestantType.SOLO,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=status,
            **extra,
        ).unwrap()
        created.append(tournament)
        return tournament

    yield _make
    db.session.rollback()
    for tournament in created:
        tournament_service.delete_tournament(tournament.id)


def _post(client, tournament, action, data=None):
    return client.post(
        f'{BASE_URL}/tournaments/{tournament.id}/{action}',
        data=data,
        headers={'Accept-Language': 'en'},
    )


def _target(response) -> tuple[str, dict[str, str]]:
    assert response.status_code == 302, response.status_code
    url = urlsplit(response.headers['Location'])
    return url.path, {k: v[0] for k, v in parse_qs(url.query).items()}


def _list_target(tournament, **filters) -> tuple[str, dict[str, str]]:
    return (
        f'/lan-tournaments/for_party/{PARTY_ID}',
        {'selected': str(tournament.id), **filters},
    )


def _status(tournament):
    db.session.rollback()
    return tournament_repository.get_tournament(tournament.id).tournament_status


def _messages(client) -> str:
    with client.session_transaction() as session:
        return ' '.join(
            message['text'] for _, message in session.pop('_flashes', [])
        )


def test_status_change_from_the_list_returns_to_the_list(
    client, make_tournament
):
    tournament = make_tournament()

    response = _post(
        client, tournament, 'open_registration', {'return_to': 'list'}
    )

    assert _target(response) == _list_target(tournament)
    assert _status(tournament) is TournamentStatus.REGISTRATION_OPEN


def test_refused_change_from_the_list_returns_to_the_list(
    client, make_tournament
):
    tournament = make_tournament()
    _messages(client)

    response = _post(client, tournament, 'pause', {'return_to': 'list'})

    assert _target(response) == _list_target(tournament)
    assert 'Status change failed' in _messages(client)
    assert _status(tournament) is TournamentStatus.DRAFT


def test_missing_confirmation_from_the_list_returns_to_the_list(
    client, admin, make_tournament, monkeypatch
):
    tournament = make_tournament(TournamentStatus.REGISTRATION_CLOSED)
    missing = tournament_start_check_service.MissingPlayer(
        user=admin,
        team_name=None,
        reason=next(iter(tournament_start_check_service.MissingReason)),
    )
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        lambda tournament: [missing],
    )
    change_calls = []
    monkeypatch.setattr(
        tournament_service,
        'change_status',
        lambda *args, **kwargs: change_calls.append(args),
    )
    _messages(client)

    response = _post(client, tournament, 'start', {'return_to': 'list'})

    assert _target(response) == _list_target(tournament)
    assert 'Status change failed' in _messages(client)
    assert change_calls == []


def test_status_change_keeps_category_and_assignment(
    client, admin, make_tournament
):
    tournament = make_tournament(category=TournamentCategory.FUN)
    tournament_orga_service.assign_orga(
        tournament.id, admin.id, admin.id
    ).unwrap()
    filters = {
        'category': TournamentCategory.FUN.value,
        'assignment': 'mine',
    }

    response = _post(
        client,
        tournament,
        'open_registration',
        {'return_to': 'list', **filters},
    )

    assert _target(response) == _list_target(tournament, **filters)

    page = client.get(response.headers['Location'])
    assert page.status_code == 200
    markup = page.get_data(as_text=True)
    pane_url = markup.split('data-pane-url="')[1].split('"')[0]
    assert parse_qs(urlsplit(html.unescape(pane_url)).query) == {
        key: [value] for key, value in filters.items()
    }


def test_unknown_filter_values_are_dropped(client, make_tournament):
    tournament = make_tournament()

    response = _post(
        client,
        tournament,
        'open_registration',
        {'return_to': 'list', 'category': 'nope', 'assignment': 'theirs'},
    )

    assert _target(response) == _list_target(tournament)


def test_supervised_filter_is_dropped_for_a_foreign_tournament(
    client, make_tournament
):
    tournament = make_tournament()

    response = _post(
        client,
        tournament,
        'open_registration',
        {'return_to': 'list', 'assignment': 'mine'},
    )

    assert _target(response) == _list_target(tournament)
    assert client.get(response.headers['Location']).status_code == 200


@pytest.mark.parametrize(
    'return_to', [None, '//evil.example', 'https://evil.example']
)
def test_other_return_values_lead_to_the_tournament_page(
    client, make_tournament, return_to
):
    tournament = make_tournament()
    data = {} if return_to is None else {'return_to': return_to}

    response = _post(client, tournament, 'open_registration', data)

    assert _target(response) == (
        f'/lan-tournaments/tournaments/{tournament.id}',
        {},
    )


def test_remove_missing_returns_to_the_list(client, make_tournament):
    tournament = make_tournament(TournamentStatus.REGISTRATION_CLOSED)

    from_list = _post(
        client, tournament, 'remove_missing', {'return_to': 'list'}
    )
    from_seeding = _post(
        client, tournament, 'remove_missing', {'return_to': 'seeding'}
    )

    assert _target(from_list) == _list_target(tournament)
    assert _target(from_seeding) == (
        f'/lan-tournaments/tournaments/{tournament.id}/seeding',
        {},
    )
