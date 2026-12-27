"""
tests.integration.services.lan_tournament.test_coin_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the coin pages and acknowledgements of the admin, the site and the
tournament orgas through the real apps, templates and database.
"""

from collections.abc import Iterator
from datetime import datetime, UTC
from html import unescape
from html.parser import HTMLParser
import json
import re
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from babel import Locale
from jinja2 import StrictUndefined
from markupsafe import escape
import pytest
from sqlalchemy import update

from byceps.byceps_app import BycepsApp
from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_history_service as coin_history,
    tournament_coin_repository as coin_repo,
    tournament_coin_service as coins,
    tournament_match_service,
    tournament_orga_service,
    tournament_repository,
    tournament_schedule_service,
    tournament_service,
    tournament_start_check_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.blueprints.admin import (
    views as admin_views,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.coin import CoinMovementKind
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.party.models import PartyID
from byceps.services.site import site_service
from byceps.services.site.models import Site, SiteID
from byceps.services.ticketing import ticket_service

from tests.helpers import create_site, http_client, log_in_user
from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)

from .edit_form_helpers import opened_fingerprint


SITE = '/lan-tournaments'
ADMIN = 'http://admin.acmecon.test/lan-tournaments'

EN = {'Accept-Language': 'en'}

OPEN = TournamentStatus.REGISTRATION_OPEN
ACK_REQUIRED = coins.COIN_OVERBOOK_ACK_REQUIRED_ERROR
ADMIN_REQUIRED = coins.COIN_OVERBOOK_ADMIN_REQUIRED_ERROR


# -------------------------------------------------------------------- apps


def _bound_to(site: Site, party_id: PartyID | None) -> Site:
    return site_service.update_site(
        site.id,
        site.title,
        site.server_name,
        party_id,
        site.enabled,
        site.user_account_creation_enabled,
        site.login_enabled,
        site.board_id,
        site.storefront_id,
        site.is_intranet,
        site.check_in_on_login,
        site.archived,
    )


def _bind_site(site_id: SiteID, server_name: str, party) -> Iterator[Site]:
    """Bind the real on-disk site to the shared party, then undo it."""
    previous = site_service.find_site(site_id)
    if previous is None:
        site = create_site(
            site_id,
            party.brand_id,
            server_name=server_name,
            party_id=party.id,
        )
    else:
        site = _bound_to(previous, party.id)

    yield site

    if previous is None:
        site_service.delete_site(site_id)
    else:
        _bound_to(previous, previous.party_id)


@pytest.fixture(scope='module')
def generic_site(site: Site) -> Iterator[Site]:
    yield site
    _bound_to(site, site.party_id)


@pytest.fixture(scope='module')
def tv36_site(party) -> Iterator[Site]:
    yield from _bind_site(
        SiteID('totalverplant-36'), 'tv36-coin-routes.acmecon.test', party
    )


@pytest.fixture(scope='module')
def gv_site(party) -> Iterator[Site]:
    yield from _bind_site(
        SiteID('genial-verplant'), 'gv-coin-routes.acmecon.test', party
    )


@pytest.fixture(scope='module')
def tv36_app(database, make_site_app, tv36_site: Site) -> BycepsApp:
    app = make_site_app(tv36_site.server_name, tv36_site.id)
    with app.app_context():
        return app


@pytest.fixture(scope='module')
def gv_app(database, make_site_app, gv_site: Site) -> BycepsApp:
    app = make_site_app(gv_site.server_name, gv_site.id)
    with app.app_context():
        return app


@pytest.fixture(scope='module')
def site_apps(
    site_app, tv36_app, gv_app, generic_site, tv36_site, gv_site
) -> dict[str, tuple[BycepsApp, Site]]:
    return {
        'generic': (site_app, generic_site),
        'totalverplant-36': (tv36_app, tv36_site),
        'genial-verplant': (gv_app, gv_site),
    }


def _bound_app(site_apps, name: str, party) -> BycepsApp:
    """Point the site of the app at the party of the test."""
    app, site = site_apps[name]
    _bound_to(site, party.id)
    assert app.jinja_env.undefined is StrictUndefined
    return app


@pytest.fixture
def generic_app(world, site_apps) -> BycepsApp:
    return _bound_app(site_apps, 'generic', world.party)


@pytest.fixture(params=['generic', 'totalverplant-36', 'genial-verplant'])
def any_site_app(request, world, site_apps) -> BycepsApp:
    """Provide each site app that renders the tournament templates."""
    return _bound_app(site_apps, request.param, world.party)


# ------------------------------------------------------------------- users


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:8]
    en = Locale('en')
    return [make_user(f'CoinRoutes{i}x{token}', locale=en) for i in range(8)]


@pytest.fixture(scope='module')
def initiator(make_user):
    return make_user(f'CoinRoutesInitiator{uuid4().hex[:8]}')


@pytest.fixture(scope='module')
def extra(make_user):
    return make_user(f'CoinRoutesExtra{uuid4().hex[:8]}')


def _actor(make_admin, permissions: set[str], label: str):
    user = make_admin(
        {'admin.access', *permissions},
        screen_name=f'{label}{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def administrator(make_admin):
    return _actor(
        make_admin,
        {'lan_tournament.administrate', 'lan_tournament.view'},
        'CoinAdmin',
    )


@pytest.fixture(scope='module')
def other_admin(make_admin):
    return _actor(
        make_admin,
        {'lan_tournament.administrate', 'lan_tournament.view'},
        'CoinAdminTwo',
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    return _actor(make_admin, {'lan_tournament.view'}, 'CoinViewer')


@pytest.fixture(scope='module')
def outsider(make_admin):
    return _actor(make_admin, set(), 'CoinOutsider')


@pytest.fixture(scope='module')
def orga(make_user):
    user = make_user(f'CoinRoutesOrga{uuid4().hex[:8]}', locale=Locale('en'))
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def wizard_admin(make_admin):
    return _actor(
        make_admin,
        {
            'lan_tournament.create',
            'lan_tournament.update',
            'lan_tournament.view',
        },
        'CoinWizard',
    )


@pytest.fixture
def world(brand, make_party, users, initiator, extra):
    """Make a party of its own: coins are settings and accounts per party."""
    suffix = uuid4().hex[:8]
    party = make_party(
        brand,
        PartyID(f'lan-party-coin-routes-{suffix}'),
        f'LAN Party Coin Routes {suffix}',
    )
    created = []
    yield SimpleNamespace(
        party=party,
        users=users,
        admin=initiator,
        extra=extra,
        created=created,
    )
    db.session.rollback()
    for tournament_id in created:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


# ----------------------------------------------------------------- helpers


def _client(app: BycepsApp, user=None):
    if user is not None:
        log_in_user(user.id)
    with http_client(app, user_id=None if user is None else user.id) as client:
        return client


def _enable(
    world, default: int = 10, *, confirm: bool = False, party=None
) -> None:
    """Turn coins on through the service, whatever the revision is."""
    party = party or world.party
    current = coin_repo.find_settings(party.id)
    enabled = coins.set_party_coin_settings(
        party.id,
        enabled=True,
        default_coins=default,
        expected_revision=0 if current is None else current.revision,
        confirm_overbook=confirm,
        initiator=world.admin,
    )
    assert enabled.is_ok(), enabled.unwrap_err()


def _disable(world, party=None) -> None:
    """Switch coins off again, keeping the settings row."""
    party = party or world.party
    current = coin_repo.find_settings(party.id)
    assert current is not None
    off = coins.set_party_coin_settings(
        party.id,
        enabled=False,
        default_coins=current.default_coins,
        expected_revision=current.revision,
        confirm_overbook=False,
        initiator=world.admin,
    )
    assert off.is_ok(), off.unwrap_err()
    assert not coins.is_enabled(party.id)


def _tournament(world, label: str, *, cost: int, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    settings.setdefault('max_players', 8)
    created = tournament_service.create_tournament(
        world.party.id,
        f'Coin routes {label} {uuid4().hex[:8]}',
        tournament_status=OPEN,
        coin_cost=cost,
        **settings,
    )
    assert created.is_ok(), created.unwrap_err()
    tournament, _ = created.unwrap()
    world.created.append(tournament.id)
    return tournament


def _assign_orga(tournament, user) -> None:
    assigned = tournament_orga_service.assign_orga(
        tournament.id, user.id, user.id
    )
    assert assigned.is_ok(), assigned.unwrap_err()


def _settings(world):
    return coin_repo.find_settings(world.party.id)


def _adjustment(world, user) -> int:
    account = coin_repo.get_accounts(world.party.id).get(user.id)
    return 0 if account is None else account.adjustment


def _history(world):
    return coin_repo.get_adjustments(world.party.id)


def _shown(html: str, text: str) -> bool:
    return str(escape(text)) in html


def _hidden(html: str, name: str) -> str:
    tag = re.search(rf'<input[^>]*name="{name}"[^>]*>', html)
    assert tag is not None, name
    value = re.search(r'value="([^"]*)"', tag.group(0))
    return value.group(1) if value else ''


def _textarea(html: str, name: str) -> str:
    tag = re.search(
        rf'<textarea[^>]*name="{name}"[^>]*>(.*?)</textarea>', html, re.S
    )
    assert tag is not None, name
    return unescape(tag.group(1))


def _section(html: str, start: str, end: str | None = None) -> str:
    """Return the part of the page from `start` to `end`."""
    first = html.index(start)
    return html[first : None if end is None else html.index(end, first)]


# ------------------------------------------------------------ admin client


def _coins_url(world, tail: str = '') -> str:
    return f'{ADMIN}/for_party/{world.party.id}/coins{tail}'


def _page(client, world, **params):
    response = client.get(_coins_url(world), query_string=params, headers=EN)
    return response, response.get_data(as_text=True)


def _csrf_token(client) -> str:
    """Return the token the coin page put into the session of the client."""
    with client.session_transaction() as session:
        return session['lan_tournament_dashboard_csrf']['token']


def _submit(client, world, tail: str, *, token: str | None, **data):
    if token is not None:
        data['csrf_token'] = token
    response = client.post(_coins_url(world, tail), data=data, headers=EN)
    return response, response.get_data(as_text=True)


def _flashes_of(client) -> list[str]:
    with client.session_transaction() as session:
        return [m['text'] for _, m in session.get('_flashes', [])]


def _settings_form(world, **fields) -> dict[str, str]:
    current = _settings(world)
    revision = 0 if current is None else current.revision
    return {
        'enabled': '1',
        'default_coins': '10',
        'revision': str(revision),
        **fields,
    }


def _adjust_form(user, **fields) -> dict[str, str]:
    return {
        'user': user.screen_name,
        'delta': '3',
        'reason': 'Played the final',
        'expected_adjustment': '0',
        **fields,
    }


# -------------------------------------------------------------- site client


def _get(app, path: str, user=None) -> str:
    response = _client(app, user).get(path, headers=EN)
    assert response.status_code == 200, (path, response.status_code)
    return response.get_data(as_text=True)


def _post(app, user, path: str, *, headers=EN, **data):
    """Return the response and the flashed messages as `(category, text)`."""
    client = _client(app, user)
    response = client.post(path, data=data, headers=headers)
    with client.session_transaction() as session:
        flashes = [
            (message['category'], message['text'])
            for _, message in session.get('_flashes', [])
        ]
    return response, flashes


FIGURES = re.compile(r'data-coin-standing.*?<dl[^>]*>(.*?)</dl>', re.S)
DD = re.compile(r'<dd[^>]*>\s*(-?\d+)\s*</dd>')


def _figures(html: str) -> list[int]:
    """Return the viewer's own total, used and free coins of the page."""
    if 'class="gv-coins"' in html:
        box = re.sub(r'<[^>]+>', '', _section(html, 'class="gv-coins"'))
        free, total = re.search(r'(-?\d+) von (\d+) frei', box).groups()
        bound = re.search(r'(\d+) gebunden', box)
        return [int(total), int(bound[1]) if bound else 0, int(free)]

    match = FIGURES.search(html)
    assert match is not None, 'no coin standing in the page'
    return [int(value) for value in DD.findall(match.group(1))]


# =============================================================== admin page


def test_coin_page_permissions(
    world, admin_app, administrator, viewer, outsider
):
    _enable(world)
    player = world.users[0]
    anonymous = _client(admin_app)
    writes = {
        '/settings': _settings_form(world, default_coins='12'),
        '/adjust': _adjust_form(player),
    }

    # Reading needs `lan_tournament.view`.
    for refused in (anonymous, _client(admin_app, outsider)):
        response, _ = _page(refused, world)
        assert response.status_code == 403

    viewer_client = _client(admin_app, viewer)
    response, html = _page(viewer_client, world)
    assert response.status_code == 200
    assert 'id="coin-balances"' in html
    assert '/coins/settings' not in html
    assert '/coins/adjust' not in html

    # Writing needs `lan_tournament.administrate`. The viewer comes with a
    # valid token, so that only the permission can refuse them.
    token = _csrf_token(viewer_client)
    for client in (viewer_client, anonymous):
        for tail, data in writes.items():
            response, _ = _submit(client, world, tail, token=token, **data)
            assert response.status_code == 403, tail
    assert _settings(world).default_coins == 10
    assert _adjustment(world, player) == 0
    assert _history(world) == []

    # The same forms, sent by an administrator, go through.
    admin_client = _client(admin_app, administrator)
    response, html = _page(admin_client, world)
    assert response.status_code == 200
    assert f'action="/lan-tournaments/for_party/{world.party.id}/coins/' in html
    assert '/coins/settings"' in html
    assert '/coins/adjust"' in html
    token = _csrf_token(admin_client)
    for tail, data in writes.items():
        response, _ = _submit(admin_client, world, tail, token=token, **data)
        assert response.status_code == 303, tail
    assert _settings(world).default_coins == 12
    assert _adjustment(world, player) == 3


def test_settings_revision_guard(world, admin_app, administrator, other_admin):
    first = _client(admin_app, administrator)
    second = _client(admin_app, other_admin)

    # Both administrators open the page of a party without a settings row.
    _, first_page = _page(first, world)
    _, second_page = _page(second, world)
    assert _hidden(first_page, 'revision') == '0'
    assert _hidden(second_page, 'revision') == '0'
    settings_form = _section(first_page, 'id="coin-settings"')
    assert _hidden(settings_form, 'csrf_token') == _csrf_token(first)

    saved, _ = _submit(
        first,
        world,
        '/settings',
        token=_csrf_token(first),
        enabled='1',
        default_coins='7',
        revision=_hidden(first_page, 'revision'),
    )
    assert saved.status_code == 303
    settings = _settings(world)
    assert (settings.enabled, settings.default_coins, settings.revision) == (
        True,
        7,
        1,
    )

    # The second one sends what their page showed, and the hidden revision
    # of a form that is garbled in any other way is no better.
    for revision in (_hidden(second_page, 'revision'), '', 'abc', '-1', '1.5'):
        response, html = _submit(
            second,
            world,
            '/settings',
            token=_csrf_token(second),
            enabled='1',
            default_coins='9',
            revision=revision,
        )
        assert response.status_code == 409, revision
        assert _shown(html, coins.COIN_SETTINGS_STALE_ERROR), revision
        assert _hidden(html, 'revision') == '1'
        settings = _settings(world)
        assert (settings.default_coins, settings.revision) == (7, 1), revision
        assert settings.updated_by == administrator.id

    # A page loaded afterwards carries the fresh revision.
    _, second_page = _page(second, world)
    assert _hidden(second_page, 'revision') == '1'
    saved, _ = _submit(
        second,
        world,
        '/settings',
        token=_csrf_token(second),
        enabled='1',
        default_coins='9',
        revision=_hidden(second_page, 'revision'),
    )
    assert saved.status_code == 303
    settings = _settings(world)
    assert (settings.default_coins, settings.revision) == (9, 2)
    assert settings.updated_by == other_admin.id

    # Once there is a row, an old revision is stale, and so is one from
    # the future.
    for revision in ('1', '3'):
        response, html = _submit(
            first,
            world,
            '/settings',
            token=_csrf_token(first),
            enabled='1',
            default_coins='4',
            revision=revision,
        )
        assert response.status_code == 409, revision
        assert _shown(html, coins.COIN_SETTINGS_STALE_ERROR), revision
        assert _hidden(html, 'revision') == '2'
        settings = _settings(world)
        assert (settings.default_coins, settings.revision) == (9, 2), revision

    # A form without the tick switches coins off.
    saved, _ = _submit(
        first,
        world,
        '/settings',
        token=_csrf_token(first),
        default_coins='9',
        revision='2',
    )
    assert saved.status_code == 303
    settings = _settings(world)
    assert (settings.enabled, settings.revision) == (False, 3)
    assert settings.updated_by == administrator.id


def test_adjust_requires_reason(world, admin_app, administrator):
    _enable(world)
    client = _client(admin_app, administrator)
    player = world.users[1]
    _page(client, world)
    token = _csrf_token(client)

    blank = ({'reason': ''}, {'reason': '   '}, {'reason': ' \t\r\n '}, {})
    for variant in blank:
        form = _adjust_form(player, **variant)
        if not variant:
            del form['reason']
        response, html = _submit(client, world, '/adjust', token=token, **form)
        assert response.status_code == 422, variant
        assert _shown(html, coins.COIN_REASON_REQUIRED_ERROR), variant
        # The page keeps what was typed, for another try.
        assert f'value="{player.screen_name}"' in html
        assert 'name="delta" value="3"' in html
        assert _textarea(html, 'reason') == variant.get('reason', '')
        assert _adjustment(world, player) == 0
        assert _history(world) == []

    response, _ = _submit(
        client,
        world,
        '/adjust',
        token=token,
        **_adjust_form(player, reason='  For the final  '),
    )
    assert response.status_code == 303
    assert _adjustment(world, player) == 3
    (entry,) = _history(world)
    assert (entry.reason, entry.initiator_id) == (
        'For the final',
        administrator.id,
    )


def test_double_submit_adjustment_applies_once(world, admin_app, administrator):
    _enable(world)
    client = _client(admin_app, administrator)
    player = world.users[2]

    # The page of a user prefills the adjustment the form builds on.
    response, html = _page(client, world, user=player.screen_name)
    assert response.status_code == 200
    adjust = _section(html, 'id="coin-adjust"', 'id="coin-balances"')
    assert _hidden(adjust, 'expected_adjustment') == '0'
    form = _adjust_form(
        player,
        delta='+5',
        reason='Extra for the host',
        expected_adjustment=_hidden(adjust, 'expected_adjustment'),
        csrf_token=_hidden(adjust, 'csrf_token'),
    )

    first = client.post(_coins_url(world, '/adjust'), data=form, headers=EN)
    assert first.status_code == 303
    assert _flashes_of(client) == [
        f'Adjusted the coins of {player.screen_name} by +5. Free coins now: 15.'
    ]
    second = client.post(_coins_url(world, '/adjust'), data=form, headers=EN)

    assert second.status_code == 409
    body = second.get_data(as_text=True)
    assert _shown(body, coins.COIN_ADJUSTMENT_STALE_ERROR)
    assert _adjustment(world, player) == 5
    (entry,) = _history(world)
    assert (entry.delta, entry.reason) == (5, 'Extra for the host')

    # The refused page shows the fresh adjustment and keeps the draft.
    assert _hidden(body, 'expected_adjustment') == '5'
    assert 'name="delta" value="+5"' in body

    # The history lists it once, and the balance holds it once.
    _, html = _page(client, world)
    history = _section(html, 'id="coin-history"')
    assert history.count('Extra for the host') == 1
    assert coins.get_balance(world.party.id, player.id).total == 15

    # The form of the refused page, sent again, is a new adjustment.
    response, _ = _submit(
        client,
        world,
        '/adjust',
        token=_csrf_token(client),
        user=player.screen_name,
        delta='-2',
        reason='Taken back',
        expected_adjustment=_hidden(body, 'expected_adjustment'),
    )
    assert response.status_code == 303
    assert _adjustment(world, player) == 3
    assert len(_history(world)) == 2


# ========================================================== admin acknowledge


def _cells(fragment: str) -> list[list[str]]:
    """Return the text of every cell of every table row of the fragment."""
    rows = []
    for row in re.findall(r'<tr>(.*?)</tr>', fragment, re.S):
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        rows.append(
            [
                unescape(' '.join(re.sub(r'<[^>]+>', '', c).split()))
                for c in cells
            ]
        )
    return [row for row in rows if row]


def _ack_box(html: str) -> str:
    """Return the coin acknowledgement box of the page."""
    return _section(
        html,
        'class="notification color-warning lt-coin-ack"',
        'name="coin_overbook_reason"',
    )


def test_admin_ack_box_lists_at_stake_bindings(
    world, admin_app, administrator, viewer
):
    w = rb._se_world(world)
    # The loser binds coins in a second tournament as well: 8 + 1 of 10.
    side = rb._tournament(world, 'Second', cost=1)
    rb._join(side, w.victim, 1)
    owners = rb._owners(world, w.tournament)
    # The winner of the other match meets the winner of this one next.
    others = sorted(
        (
            owners[str(side_id)].screen_name
            for side_id in (w.winner, w.other_winner)
        ),
        key=str.casefold,
    )
    first, second = rb._scores(w.match)
    client = _client(admin_app, administrator)
    correction = {
        'reason': 'Sides swapped.',
        f'corrected_score_{first}': '1',
        f'corrected_score_{second}': '2',
    }

    # The correction would overbook the loser, so the admin is refused ...
    response = client.post(
        f'{ADMIN}/matches/{w.match.id}/correct_result',
        data=correction,
        headers=EN,
    )
    assert response.status_code == 200
    assert rb._confirmed(w.match)
    assert rb._marked(w.tournament) == set()

    # ... and the page names who is at stake, with their coins.
    html = response.get_data(as_text=True)
    assert _shown(html, ACK_REQUIRED)
    box = _ack_box(html)
    rows = _cells(box)
    assert [row[0] for row in rows] == [w.victim.screen_name, *others]
    victim_row, *winner_rows = rows
    assert victim_row[1:4] == ['10', str(rb.ELSEWHERE_COST + 1), '1']
    bindings = victim_row[4].split(', ')
    assert len(bindings) == 2
    assert f'{side.name} (1)' in bindings
    assert any(
        re.fullmatch(rf'Rebind Elsewhere \w+ \({rb.ELSEWHERE_COST}\)', b)
        for b in bindings
    ), bindings
    # Everybody who is still in holds the cost of this tournament.
    assert [row[1:] for row in winner_rows] == [
        ['10', '5', '5', f'{w.tournament.name} (5)']
    ] * 2
    assert 'tag is-danger' not in box
    assert 'name="ack_coin_overbook"' in box
    assert 'Confirm the coin overbooking' in box
    # It sits in the correction form of the page.
    assert 'id="coin-ack-correction-title"' in html

    # A viewer without `lan_tournament.administrate` is offered no box.
    view_html = _get(admin_app, f'{ADMIN}/matches/{w.match.id}', viewer)
    assert 'lt-coin-ack' not in view_html
    assert 'ack_coin_overbook' not in view_html

    # Posting the box back, with a reason, does the correction.
    response = client.post(
        f'{ADMIN}/matches/{w.match.id}/correct_result',
        data={
            **correction,
            'ack_coin_overbook': 'y',
            'coin_overbook_reason': 'Agreed at the desk',
        },
        headers=EN,
    )
    assert response.status_code == 302
    assert rb._marked(w.tournament) == {w.victim.id}
    (entry,) = rb._overbook_entries(w.tournament)
    assert entry.initiator_id == administrator.id
    assert entry.data['reason'] == 'Agreed at the desk'


def test_unrelease_route_accepts_admin_ack(world, admin_app, administrator):
    w = rb._playoff_world(world)
    client = _client(admin_app, administrator)
    url = f'{ADMIN}/tournaments/{w.tournament.id}/qualification'
    assert rb._free(world, w.victim) == rb.FREE_BEFORE

    def unchanged():
        released = tournament_repository.get_tournament(
            w.tournament.id, fresh=True
        )
        assert released.playoff_released_at is not None
        assert rb._phase_two(w.tournament)
        assert rb._out(w.tournament) == w.left_out
        assert rb._marked(w.tournament) == set()
        assert rb._overbook_entries(w.tournament) == []
        assert rb._account_unlocked(world, w.victim)

    # The page offers the box, and names the user who would be overbooked.
    response = client.get(url, headers=EN)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'id="coin-ack-unrelease-title"' in html
    assert html.count('name="ack_coin_overbook"') == 1
    rows = [
        row for row in _cells(_ack_box(html)) if row[0] == w.victim.screen_name
    ]
    assert [row[1:4] for row in rows] == [
        ['10', str(rb.ELSEWHERE_COST), str(rb.FREE_BEFORE)]
    ]

    # Without the acknowledgement the release stays.
    response = client.post(
        f'{url}/unrelease', data={'reason': 'Wrong qualifiers'}, headers=EN
    )
    assert response.status_code == 302
    assert _flashes_of(client) == [ACK_REQUIRED]
    unchanged()

    # A tick without a reason is no acknowledgement either.
    for reason in ('', '   '):
        response = client.post(
            f'{url}/unrelease',
            data={
                'reason': 'Wrong qualifiers',
                'ack_coin_overbook': 'y',
                'coin_overbook_reason': reason,
            },
            headers=EN,
        )
        assert response.status_code == 302
        assert coins.COIN_REASON_REQUIRED_ERROR in _flashes_of(client)[-1]
        unchanged()

    # With the tick and a reason the release is undone, and the overbooking
    # of the user is marked and audited.
    response = client.post(
        f'{url}/unrelease',
        data={
            'reason': 'Wrong qualifiers',
            'ack_coin_overbook': 'y',
            'coin_overbook_reason': '  Table decision  ',
        },
        headers=EN,
    )
    assert response.status_code == 302
    released = tournament_repository.get_tournament(w.tournament.id, fresh=True)
    assert released.playoff_released_at is None
    assert not rb._phase_two(w.tournament)
    assert rb._out(w.tournament) == {}
    assert rb._marked(w.tournament) == {w.victim.id}
    row = rb._participant(w.tournament, w.victim)
    assert row.coin_overbooked_by == administrator.id
    assert row.coin_overbook_reason == 'Table decision'
    (entry,) = rb._overbook_entries(w.tournament)
    assert entry.initiator_id == administrator.id
    assert entry.data == {
        'participant_id': str(row.id),
        'user_id': str(w.victim.id),
        'free_before': rb.FREE_BEFORE,
        'free_after': rb.FREE_AFTER,
        'trigger': 'unrelease_playoffs',
        'reason': 'Table decision',
    }
    assert rb._free(world, w.victim) == rb.FREE_AFTER


# ================================================================ site orga

FORGED_ACK = {'ack_coin_overbook': '1', 'coin_overbook_reason': 'Agreed'}


def _nothing_acknowledged(world, w) -> None:
    """Assert that no overbooking was confirmed, marked or audited."""
    assert rb._free(world, w.victim) == rb.FREE_BEFORE
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []
    assert rb._account_unlocked(world, w.victim)


def test_orga_route_cannot_acknowledge_overbook(world, generic_app, orga):
    w = rb._se_world(world)
    _assign_orga(w.tournament, orga)
    first, second = rb._scores(w.match)
    scores = rb._scores(w.match)
    url = f'{SITE}/orga/matches/{w.match.id}/correct_result'
    swapped = {
        'reason': 'Sides swapped.',
        f'corrected_score_{first}': '1',
        f'corrected_score_{second}': '2',
    }
    refusal = (
        f'Error correcting match result: {ADMIN_REQUIRED} Nothing was'
        ' changed; the original result remains confirmed.'
    )

    # The orga's page has no box to tick.
    page = _get(generic_app, f'{SITE}/matches/{w.match.id}', orga)
    assert 'ack_coin_overbook' not in page
    assert 'coin_overbook_reason' not in page

    # Whatever the form says, the orga is sent to an admin.
    forged = (
        {},
        {'ack_critical': 'y'},
        FORGED_ACK,
        {'ack_coin_overbook': 'y', 'coin_overbook_reason': 'x' * 400},
        {'ack_coin_overbook': 'on'},
        {'coin_overbook_reason': 'Agreed'},
        {'ack_coin_conflicts': '1', **FORGED_ACK},
    )
    for extra_fields in forged:
        response, _ = _post(generic_app, orga, url, **swapped, **extra_fields)
        assert response.status_code == 200, extra_fields
        assert _shown(response.get_data(as_text=True), refusal), extra_fields
        assert rb._confirmed(w.match)
        assert rb._scores(w.match) == scores
        _nothing_acknowledged(world, w)


def test_orga_correction_without_an_overbooking_still_works(
    world, generic_app, orga
):
    w = rb._se_world(world, coins_on=False)
    rb._enable(world)
    _assign_orga(w.tournament, orga)
    first, second = rb._scores(w.match)

    response, flashes = _post(
        generic_app,
        orga,
        f'{SITE}/orga/matches/{w.match.id}/correct_result',
        reason='Sides swapped.',
        **{f'corrected_score_{first}': '1', f'corrected_score_{second}': '2'},
    )

    assert response.status_code == 302
    assert [category for category, _ in flashes] == ['success']
    assert rb._scores(w.match) == {first: 1, second: 2}
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []


def test_orga_unconfirm_cannot_acknowledge_overbook(world, generic_app, orga):
    w = rb._ffa_world(world)
    _assign_orga(w.tournament, orga)
    lobby = w.lobbies[0]
    out_before = rb._out(w.tournament)

    response, flashes = _post(
        generic_app,
        orga,
        f'{SITE}/orga/matches/{lobby.id}/unconfirm',
        reason='Wrong result.',
        **FORGED_ACK,
    )

    assert response.status_code == 302
    assert any(ADMIN_REQUIRED in text for _, text in flashes), flashes
    assert rb._confirmed(lobby)
    assert rb._out(w.tournament) == out_before
    _nothing_acknowledged(world, w)


@pytest.mark.parametrize('wants_json', [False, True], ids=['html', 'json'])
def test_orga_withdrawal_cannot_acknowledge_overbook(
    world, generic_app, orga, wants_json
):
    w = rb._ffa_world(world)
    _assign_orga(w.tournament, orga)
    out_before = rb._out(w.tournament)
    client = _client(generic_app, orga)

    response = client.post(
        f'{SITE}/orga/tournaments/{w.tournament.id}/qualification/decisions',
        data={
            'scope': tournament_match_service.ffa_lobby_scope(w.lobbies[0]),
            'action': 'withdraw',
            'order': w.tied[0],
            'reason': 'Withdrawn at the table.',
            **FORGED_ACK,
        },
        headers={**EN, 'Accept': 'application/json'} if wants_json else EN,
    )

    if wants_json:
        assert response.status_code == 422
        assert response.get_json() == {'error': ADMIN_REQUIRED}
    else:
        assert response.status_code == 302
        assert ADMIN_REQUIRED in _flashes_of(client)[-1]
    assert rb._out(w.tournament) == out_before
    _nothing_acknowledged(world, w)


def test_orga_unrelease_cannot_acknowledge_overbook(world, generic_app, orga):
    w = rb._playoff_world(world)
    _assign_orga(w.tournament, orga)

    response, flashes = _post(
        generic_app,
        orga,
        f'{SITE}/orga/tournaments/{w.tournament.id}/qualification/unrelease',
        reason='The seeding was wrong.',
        **FORGED_ACK,
    )

    assert response.status_code == 302
    assert any(ADMIN_REQUIRED in text for _, text in flashes), flashes
    released = tournament_repository.get_tournament(w.tournament.id, fresh=True)
    assert released.playoff_released_at is not None
    assert rb._phase_two(w.tournament)
    assert rb._out(w.tournament) == w.left_out
    _nothing_acknowledged(world, w)


def test_orga_regeneration_cannot_acknowledge_overbook(
    world, generic_app, orga
):
    w = rb._replacement_world(world)
    _assign_orga(w.tournament, orga)
    phase_two = rb._phase_two_ids(w.tournament)

    response, flashes = _post(
        generic_app,
        orga,
        f'{SITE}/orga/tournaments/{w.tournament.id}/seeding/generate',
        target=w.target,
        version=str(w.version),
        **FORGED_ACK,
    )

    assert response.status_code == 302
    assert any(ADMIN_REQUIRED in text for _, text in flashes), flashes
    assert rb._phase_two_ids(w.tournament) == phase_two
    assert w.replacement in rb._out(w.tournament)
    _nothing_acknowledged(world, w)


def test_orga_start_confirms_coin_conflicts_not_overbookings(
    world, generic_app, orga, monkeypatch
):
    # The start check has tests of its own.
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        lambda tournament: [],
    )
    tournament = rb._tournament(
        world,
        'Start',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    for user in world.users:
        rb._join(tournament, user, rb.COST)
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    rb._enable(world)
    victim = world.users[0]
    rb._spend_elsewhere(world, victim)
    assert rb._free(world, victim) < 0
    _assign_orga(tournament, orga)
    url = f'{SITE}/orga/tournaments/{tournament.id}/start'
    refusal = (
        'Status change failed: ' + coins.COIN_CONFLICT_START_ACK_REQUIRED_ERROR
    )

    def status():
        return tournament_repository.get_tournament(
            tournament.id, fresh=True
        ).tournament_status

    # The page asks for the conflict, with its own tick.
    html = _get(generic_app, f'{SITE}/{tournament.id}', orga)
    assert 'name="ack_coin_conflicts" value="1" required' in html
    assert 'ack_coin_overbook' not in html

    # The overbooking acknowledgement of an admin is no way to start.
    for fields in ({}, FORGED_ACK):
        response, flashes = _post(generic_app, orga, url, **fields)
        assert response.status_code == 302
        assert flashes == [('danger', refusal)], fields
        assert status() is TournamentStatus.REGISTRATION_CLOSED

    # The conflicts are the orga's to confirm: nothing is overbooked.
    response, flashes = _post(generic_app, orga, url, ack_coin_conflicts='1')
    assert response.status_code == 302
    assert [category for category, _ in flashes] == ['success']
    assert status() is TournamentStatus.ONGOING
    assert rb._marked(tournament) == set()
    assert rb._overbook_entries(tournament) == []


# ============================================================== site display


def _mentions(html: str, number: int) -> bool:
    """Tell if the page shows the number, not as a part of an ID."""
    return re.search(rf'(?<![\w.-]){number}(?![\w.-])', html) is not None


def test_user_sees_only_own_balance(world, any_site_app):
    app = any_site_app
    owner, other, orga = world.users[:3]
    _enable(world)
    granted = coins.adjust_user_coins(
        world.party.id,
        owner.id,
        2345,
        expected_adjustment=0,
        reason='Won the raffle',
        confirm_overbook=False,
        initiator=world.admin,
    )
    assert granted.is_ok(), granted.unwrap_err()
    paid = _tournament(world, 'Paid', cost=7)
    owners_row = rb._join(paid, owner, 7)
    rb._join(paid, other, 7)
    marked = tournament_repository.set_participant_coin_overbooked_flush(
        owners_row.id,
        at=tournament_repository.get_operation_time(),
        by=world.admin.id,
        reason='Marked for the table',
    )
    assert marked
    tournament_repository.commit_session()
    _assign_orga(paid, orga)
    view, index, mine = f'{SITE}/{paid.id}', f'{SITE}/', f'{SITE}/mine'

    # The owner of the coins sees them, and nobody else's.
    own = _get(app, view, owner)
    assert _figures(own) == [2355, 7, 2348]
    assert _figures(_get(app, mine, owner)) == [2355, 7, 2348]

    # Another participant sees their own figures on every page ...
    for path in (view, index, mine):
        html = _get(app, path, other)
        for number in (2355, 2348, 2345):
            assert not _mentions(html, number), (path, number)
        for hidden in ('Overbooked', 'orga-coins', 'Marked for the table'):
            assert hidden not in html, (path, hidden)
    page = _get(app, view, other)
    assert _figures(page) == [10, 7, 3]
    assert _figures(_get(app, mine, other)) == [10, 7, 3]

    # ... and the list of the participants shows the owner without coins.
    listed = [('<ul class="ov-list">', '</ul>'), ('<ol class="gv-rows">', '</ol>')]
    players = _section(page, *next(m for m in listed if m[0] in page))
    assert owner.screen_name in players
    text = ' '.join(re.sub(r'<[^>]+>', ' ', players).split())
    for user in (owner, other):
        text = text.replace(user.screen_name, '')
    assert set(text.split()) <= {'01', '02', '\u2013'}, text

    # Nobody who is signed out sees a balance.
    for path in (view, index):
        html = _get(app, path)
        assert 'data-coin-standing' not in html
        for number in (2355, 2348, 2345):
            assert not _mentions(html, number), (path, number)
        assert 'Overbooked' not in html

    # An orga sees their own standing, and the marker that the plain
    # participants are spared.
    html = _get(app, view, orga)
    assert _figures(html) == [10, 0, 10]
    assert 'Overbooked' in _section(html, 'id="orga-coins"')
    assert 'data-coin-standing' not in _get(app, f'{SITE}/supervised', orga)


@pytest.mark.usefixtures('with_ticket')
@pytest.mark.parametrize('how', ['no_settings', 'switched_off'])
def test_party_without_coins_renders_no_coin_markup_on_the_site(
    world, any_site_app, how
):
    app = any_site_app
    player, other, orga = world.users[:3]
    if how == 'switched_off':
        _enable(world)
        _disable(world)
    assert not coins.is_enabled(world.party.id)
    paid = _tournament(world, 'Paid', cost=5)
    unjoined = _tournament(world, 'Unjoined', cost=5)
    for tournament, cost in (
        (paid, 5),
        (_tournament(world, 'Other', cost=8), 8),
    ):
        rb._join(tournament, player, cost)
    _assign_orga(paid, orga)
    markups = (
        'data-coin-standing',
        'Coin cost',
        'tournament-coins',
        'lt-coin-join',
        'coin-join-reason',
        'Not enough free coins',
        'orga-coins',
        'ack_coin_conflicts',
        'Overbooked',
    )

    def shown(path, user):
        html = _get(app, path, user)
        return {markup for markup in markups if markup in html}

    # The player holds 13 coins of 10 and cannot join a third tournament:
    # the pages show nothing of it.
    for path, user in (
        (f'{SITE}/{paid.id}', player),
        (f'{SITE}/{paid.id}', other),
        (f'{SITE}/{paid.id}', orga),
        (f'{SITE}/{paid.id}', None),
        (f'{SITE}/{unjoined.id}', player),
        (f'{SITE}/', player),
        (f'{SITE}/', None),
        (f'{SITE}/mine', player),
        (f'{SITE}/supervised', orga),
    ):
        assert shown(path, user) == set(), (path, user)

    # Joining is as plain as it was before there were coins.
    assert f'/{unjoined.id}/join"' in _get(app, f'{SITE}/{unjoined.id}', player)

    # With coins on, the same pages do show them.
    _enable(world, confirm=True)
    assert {'data-coin-standing', 'Coin cost'} <= shown(
        f'{SITE}/{paid.id}', other
    )
    assert 'tournament-coins' in shown(f'{SITE}/', other)
    assert 'orga-coins' in shown(f'{SITE}/{paid.id}', orga)
    assert {
        'lt-coin-join',
        'coin-join-reason',
        'Not enough free coins',
    } <= shown(f'{SITE}/{unjoined.id}', player)


@pytest.mark.parametrize('how', ['no_settings', 'switched_off'])
def test_admin_page_of_a_party_without_coins_shows_only_the_settings(
    world, admin_app, administrator, how
):
    player = world.users[0]
    if how == 'switched_off':
        _enable(world)
        granted = coins.adjust_user_coins(
            world.party.id,
            player.id,
            4,
            expected_adjustment=0,
            reason='Before the switch',
            confirm_overbook=False,
            initiator=world.admin,
        )
        assert granted.is_ok(), granted.unwrap_err()
        _disable(world)
    client = _client(admin_app, administrator)

    response, html = _page(client, world)

    assert response.status_code == 200
    assert _shown(
        html,
        'Coins are off for this party. Participants see nothing about coins.',
    )
    assert 'id="coin-settings"' in html
    for section in ('coin-balances', 'coin-conflicts', 'coin-adjust'):
        assert f'id="{section}"' not in html, section
    assert 'name="enabled" value="1" checked' not in html
    current = _settings(world)
    assert _hidden(html, 'revision') == str(
        0 if current is None else current.revision
    )

    # The form still turns coins on, from whatever revision it holds.
    response, _ = _submit(
        client,
        world,
        '/settings',
        token=_csrf_token(client),
        enabled='1',
        default_coins='6',
        revision=_hidden(html, 'revision'),
    )
    assert response.status_code == 303
    assert coins.is_enabled(world.party.id)
    _, html = _page(client, world)
    assert 'id="coin-balances"' in html
    assert 'id="coin-adjust"' in html


def test_coin_posts_need_the_form_token_of_the_session(
    world, admin_app, administrator, other_admin
):
    _enable(world)
    client = _client(admin_app, administrator)
    player = world.users[1]
    _page(client, world)
    other_client = _client(admin_app, other_admin)
    _page(other_client, world)
    own_token = _csrf_token(client)
    writes = {
        '/settings': _settings_form(world, default_coins='99'),
        '/adjust': _adjust_form(player),
    }

    refused_tokens = {
        'missing': None,
        'empty': '',
        'forged': 'x' * 43,
        'of another session': _csrf_token(other_client),
    }
    for tail, data in writes.items():
        for label, token in refused_tokens.items():
            response, _ = _submit(client, world, tail, token=token, **data)
            assert response.status_code == 403, (tail, label)
            assert _settings(world).default_coins == 10, (tail, label)
            assert _adjustment(world, player) == 0, (tail, label)
            assert _history(world) == []

    for tail, data in writes.items():
        response, _ = _submit(client, world, tail, token=own_token, **data)
        assert response.status_code == 303, tail
    assert _settings(world).default_coins == 99
    assert _adjustment(world, player) == 3


# ================================================================== wizard


class _Controls(HTMLParser):
    """Collect the form controls of a page with their ancestor elements."""

    _VOID = {'input', 'br', 'hr', 'img', 'meta', 'link'}

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, dict]] = []
        self.found: list[tuple[dict, list[tuple[str, dict]]]] = []

    def handle_starttag(self, tag, attrs) -> None:
        attributes = dict(attrs)
        if tag in ('input', 'select', 'textarea'):
            self.found.append((attributes, list(self.stack)))
        if tag not in self._VOID:
            self.stack.append((tag, attributes))

    def handle_endtag(self, tag) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


def _controls(html: str, name: str):
    parser = _Controls()
    parser.feed(html)
    return [found for found in parser.found if found[0].get('name') == name]


def _wizard_config(html: str) -> dict:
    match = re.search(
        r'<script type="application/json" id="lt-create-wizard-config">'
        r'(.*?)</script>',
        html,
        re.S,
    )
    assert match is not None
    return json.loads(match.group(1))


def _wizard_form(name: str, **fields) -> dict[str, str]:
    return {
        'category': 'MAIN',
        'name': name,
        'contestant_type': 'SOLO',
        'game_format': 'ONE_V_ONE',
        'elimination_mode': 'SINGLE_ELIMINATION',
        'min_players': '4',
        'max_players': '16',
        'image_id': '',
        **fields,
    }


def _stored_cost(tournament) -> int:
    return tournament_repository.get_tournament(
        tournament.id, fresh=True
    ).coin_cost


def _solo(world, party, label: str, *, cost: int):
    created = tournament_service.create_tournament(
        party.id,
        f'Coin wizard {label} {uuid4().hex[:8]}',
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        min_players=4,
        max_players=16,
        coin_cost=cost,
    )
    assert created.is_ok(), created.unwrap_err()
    tournament, _ = created.unwrap()
    world.created.append(tournament.id)
    return tournament


def _create(client, world, party, **fields):
    token = str(uuid4())
    response = client.post(
        f'{ADMIN}/for_party/{party.id}',
        data=_wizard_form(
            f'Coin wizard create {uuid4().hex[:8]}',
            submission_token=token,
            **fields,
        ),
        headers=EN,
    )
    tournament = tournament_service.find_tournament_by_creation_token(
        UUID(token)
    )
    if tournament is not None:
        world.created.append(tournament.id)
    return response, tournament


def _update(client, tournament, **fields):
    return client.post(
        f'{ADMIN}/tournaments/{tournament.id}',
        data=_wizard_form(
            tournament.name,
            settings_fingerprint=opened_fingerprint(tournament.id),
            **fields,
        ),
        headers=EN,
    )


def test_wizard_hides_coin_cost_when_disabled(
    world, admin_app, wizard_admin, brand, make_party
):
    client = _client(admin_app, wizard_admin)
    no_row = world.party
    switched_off = make_party(
        brand,
        PartyID(f'lan-party-coin-routes-off-{uuid4().hex[:8]}'),
        'Coin Routes Switched Off',
    )
    enabled_party = make_party(
        brand,
        PartyID(f'lan-party-coin-routes-on-{uuid4().hex[:8]}'),
        'Coin Routes Enabled',
    )
    _enable(world, party=switched_off)
    _disable(world, switched_off)
    _enable(world, party=enabled_party)
    assert coin_repo.find_settings(no_row.id) is None
    assert not coins.is_enabled(no_row.id)
    assert coins.is_enabled(enabled_party.id)

    # Without coins the wizard knows no cost: not on the create page, not on
    # the edit page, and a forged value is dropped, not stored.
    for party in (no_row, switched_off):
        html = client.get(
            f'{ADMIN}/for_party/{party.id}/create', headers=EN
        ).get_data(as_text=True)
        assert _controls(html, 'coin_cost') == []
        assert _wizard_config(html)['coinsEnabled'] is False

        response, tournament = _create(client, world, party, coin_cost='7')
        assert response.status_code == 302
        assert tournament is not None
        assert _stored_cost(tournament) == 0

        edited = _solo(world, party, 'edit', cost=5)
        html = client.get(
            f'{ADMIN}/tournaments/{edited.id}/update', headers=EN
        ).get_data(as_text=True)
        assert _controls(html, 'coin_cost') == []
        assert _wizard_config(html)['coinsEnabled'] is False
        for fields in ({}, {'coin_cost': '99'}, {'coin_cost': ''}):
            response = _update(client, edited, **fields)
            assert response.status_code == 302, fields
            assert _stored_cost(edited) == 5, fields

    # With coins the field is there, and what is sent is stored.
    html = client.get(
        f'{ADMIN}/for_party/{enabled_party.id}/create', headers=EN
    ).get_data(as_text=True)
    ((attributes, ancestors),) = _controls(html, 'coin_cost')
    assert attributes.get('value') == '0'
    assert 'disabled' not in attributes
    assert _wizard_config(html)['coinsEnabled'] is True
    steps = [a['data-wiz-step'] for _, a in ancestors if 'data-wiz-step' in a]
    assert steps == ['2']
    # Not within a scope that the script hides, and disables, per type.
    assert not [a for _, a in ancestors if 'data-wiz-scope' in a]

    for raw, stored in (('12', 12), ('0', 0), ('', 0), ('10000', 10000)):
        response, tournament = _create(
            client, world, enabled_party, coin_cost=raw
        )
        assert response.status_code == 302, raw
        assert _stored_cost(tournament) == stored, raw
    for raw in ('10001', '-1', 'abc'):
        response, tournament = _create(
            client, world, enabled_party, coin_cost=raw
        )
        assert response.status_code == 200, raw
        assert tournament is None, raw

    edited = _solo(world, enabled_party, 'edit', cost=5)
    html = client.get(
        f'{ADMIN}/tournaments/{edited.id}/update', headers=EN
    ).get_data(as_text=True)
    ((attributes, _),) = _controls(html, 'coin_cost')
    assert attributes.get('value') == '5'
    for raw, stored in (('8', 8), ('', 0), ('10000', 10000)):
        response = _update(client, edited, coin_cost=raw)
        assert response.status_code == 302, raw
        assert _stored_cost(edited) == stored, raw
    for raw in ('10001', '-1', 'abc'):
        response = _update(client, edited, coin_cost=raw)
        assert response.status_code == 200, raw
        assert _stored_cost(edited) == 10000, raw


def test_coin_page_counts_each_conflicting_user_once(
    world, admin_app, administrator
):
    first = _tournament(world, 'CountA', cost=3)
    second = _tournament(world, 'CountB', cost=3)
    victim, other = world.users[0], world.users[1]
    for tournament in (first, second):
        for user in (victim, other):
            rb._join(tournament, user, 3)
    _enable(world, 4, confirm=True)
    # `victim` is in both tables and twice in the second, `other` in one.
    for tournament, user in ((first, victim), (second, victim)):
        row = tournament_repository.find_participant_by_user(
            tournament.id, user.id
        )
        assert tournament_repository.set_participant_coin_overbooked_flush(
            row.id, at=datetime.now(UTC), by=world.admin.id, reason='count'
        )
    db.session.commit()

    client = _client(admin_app, administrator)
    response, html = _page(client, world)

    assert response.status_code == 200
    section = _section(html, 'id="coin-conflicts"', 'id="coin-adjust"')
    heading = section[: section.index('</h2>')]
    assert re.findall(r'\d+', heading.split('Conflicts', 1)[1]) == ['2']


# ========================================================= free tournaments


@pytest.fixture(scope='module')
def team_admin(make_admin):
    return _actor(
        make_admin,
        {
            'lan_tournament.administrate',
            'lan_tournament.create',
            'lan_tournament.update',
            'lan_tournament.view',
        },
        'CoinTeamAdmin',
    )


def _running_team_world(world, *, cost: int, snapshot: int = 0):
    """Start a team tournament; its sign-ups hold `snapshot` coins each."""
    tournament = rb._tournament(
        world,
        'Free',
        cost=cost,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players_in_team=2,
    )
    teams = []
    for captain in world.users[:2]:
        rb._join(tournament, captain, snapshot)
        team, _ = tournament_team_service.create_team(
            tournament.id, f'FreeTeam{uuid4().hex[:8]}', captain.id
        ).unwrap()
        teams.append(team)
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    rb._start(world, tournament)
    return tournament, teams[0]


@pytest.mark.parametrize(
    ('cost', 'snapshot', 'has_box'),
    # fmt: off
    [
        (0, 0, False),
        # The price was lowered to nothing: the sign-ups still hold coins.
        (0, 5, True),
        # The price was raised: no sign-up holds coins yet.
        (5, 0, True),
    ],
    # fmt: on
)
def test_coin_box_only_where_coins_can_be_bound(
    world, admin_app, team_admin, cost, snapshot, has_box
):
    _enable(world)
    tournament, team = _running_team_world(world, cost=cost, snapshot=snapshot)
    base = f'{ADMIN}/tournaments/{tournament.id}'

    for url in (
        f'{ADMIN}/teams/{team.id}',
        f'{base}/teams/create',
        f'{base}/participants/add',
    ):
        html = _get(admin_app, url, team_admin)
        assert ('name="ack_coin_overbook"' in html) is has_box, url

    # A started tournament deletes no team, so its list has no box.
    html = _get(admin_app, f'{base}/teams', team_admin)
    assert 'name="ack_coin_overbook"' not in html


def test_free_bindings_are_not_listed(world, admin_app, administrator):
    _enable(world)
    free_user, paying_user = world.users[:2]
    free = rb._tournament(world, 'Gratis', cost=0)
    paid = rb._tournament(world, 'Paid', cost=2)
    rb._join(free, free_user)
    rb._join(free, paying_user)
    rb._join(paid, paying_user, 2)

    page = _get(
        admin_app, f'{ADMIN}/for_party/{world.party.id}/coins', administrator
    )
    table = _section(page, 'id="coin-balances"', 'id="coin-history"')
    bindings = {row[0]: row[4] for row in _cells(table) if row}
    assert bindings[free_user.screen_name] == '–'
    assert bindings[paying_user.screen_name] == f'{paid.name} (2)'

    # The box of the add page lists the balance of the typed user.
    box = _ack_box(
        _client(admin_app, administrator)
        .post(
            f'{ADMIN}/tournaments/{paid.id}/participants/add',
            data={'screen_name': paying_user.screen_name},
            headers=EN,
        )
        .get_data(as_text=True)
    )
    assert [row[4] for row in _cells(box)] == [f'{paid.name} (2)']


# ============================================================ coin history


def _movements(world) -> list[tuple]:
    """Return who gained or lost coins and why, oldest first."""
    entries = coin_repo.get_history(world.party.id, offset=0, limit=1000)
    return [(e.user_id, e.kind, e.delta) for e in reversed(entries) if e.kind]


@pytest.fixture
def with_ticket(monkeypatch):
    monkeypatch.setattr(
        ticket_service, 'uses_any_ticket_for_party', lambda *_: True
    )


@pytest.mark.usefixtures('with_ticket')
def test_joining_and_leaving_on_the_site_is_recorded(world, generic_app):
    _enable(world)
    player = world.users[0]
    tournament = _tournament(world, 'History', cost=4)
    client = _client(generic_app, player)

    joined = client.post(f'{SITE}/{tournament.id}/join')
    assert joined.status_code in (302, 303)
    assert _movements(world) == [(player.id, CoinMovementKind.BOUND, -4)]

    left = client.post(f'{SITE}/{tournament.id}/leave')
    assert left.status_code in (302, 303)
    assert _movements(world) == [
        (player.id, CoinMovementKind.BOUND, -4),
        (player.id, CoinMovementKind.LEFT, 4),
    ]


def test_each_change_is_recorded_once_with_its_cause(world):
    _enable(world)
    player = world.users[0]
    ended = rb._tournament(world, 'Ended', cost=2)
    deleted = rb._tournament(world, 'Deleted', cost=3)
    free = rb._tournament(world, 'Gratis', cost=0)
    rb._join(ended, player, 2)
    participant = rb._join(deleted, player, 3)
    rb._join(free, player)
    record = coin_history.record_movements

    assert {(m.kind, m.delta) for m in record(world.party.id)} == {
        (CoinMovementKind.BOUND, -2),
        (CoinMovementKind.BOUND, -3),
    }
    assert record(world.party.id) == []

    db.session.execute(
        update(DbTournamentParticipant)
        .where(DbTournamentParticipant.id == participant.id)
        .values(coin_cost_bound=5)
    )
    db.session.commit()
    (changed,) = record(world.party.id)
    assert (changed.kind, changed.delta) == (CoinMovementKind.COST_CHANGED, -2)

    tournament_service.change_status(
        ended.id, TournamentStatus.CANCELLED, world.admin.id
    ).unwrap()
    tournament_service.delete_tournament(deleted.id)
    assert {
        (m.kind, m.delta, m.tournament_name) for m in record(world.party.id)
    } == {
        (CoinMovementKind.TOURNAMENT_ENDED, 2, ended.name),
        (CoinMovementKind.TOURNAMENT_DELETED, 5, deleted.name),
    }
    assert record(world.party.id) == []


def test_eliminated_player_gets_the_coins_back_in_the_history(world):
    _enable(world)
    tournament = rb._tournament(world, 'Knockout', cost=2)
    rb._join(tournament, world.users[0], 2)
    coin_history.record_movements(world.party.id)

    with patch.object(coins, 'get_paid_bindings', return_value={}):
        (movement,) = coin_history.record_movements(world.party.id)

    assert (movement.kind, movement.delta) == (CoinMovementKind.ELIMINATED, 2)


def test_first_run_dates_older_sign_ups_with_their_sign_up(world):
    _enable(world)
    tournament = rb._tournament(world, 'Old', cost=2)
    first = rb._join(tournament, world.users[0], 2)
    (old,) = coin_history.record_movements(world.party.id)
    rb._join(tournament, world.users[1], 2)
    (new,) = coin_history.record_movements(world.party.id)

    assert old.occurred_at.replace(tzinfo=None) == first.created_at.replace(
        tzinfo=None
    )
    assert new.occurred_at > first.created_at


def test_worker_records_what_planned_actions_changed(world):
    _enable(world)
    tournament = rb._tournament(world, 'Planned', cost=2)
    rb._join(tournament, world.users[0], 2)

    tournament_schedule_service.run_due(tournament.id)

    assert _movements(world) == [
        (world.users[0].id, CoinMovementKind.BOUND, -2)
    ]


@pytest.mark.usefixtures('with_ticket')
def test_failing_recorder_does_not_break_the_request(world, generic_app):
    _enable(world)
    player = world.users[0]
    tournament = _tournament(world, 'Robust', cost=4)

    with patch.object(
        coin_history, 'record_movements', side_effect=RuntimeError
    ):
        response = _client(generic_app, player).post(
            f'{SITE}/{tournament.id}/join'
        )

    assert response.status_code in (302, 303)
    assert coins.get_balance(world.party.id, player.id).bound == 4
    # The next run catches up.
    assert len(coin_history.record_movements(world.party.id)) == 1


def test_history_shows_actions_and_adjustments(world, admin_app, administrator):
    _enable(world)
    player = world.users[0]
    kept = rb._tournament(world, 'Kept', cost=2)
    gone = rb._tournament(world, 'Gone', cost=3)
    rb._join(kept, player, 2)
    rb._join(gone, player, 3)
    coin_history.record_movements(world.party.id)
    tournament_service.delete_tournament(gone.id)
    coin_history.record_movements(world.party.id)
    coins.adjust_user_coins(
        world.party.id,
        player.id,
        4,
        expected_adjustment=0,
        reason='<b>Helper</b>',
        confirm_overbook=False,
        initiator=world.admin,
    ).unwrap()

    _, html = _page(_client(admin_app, administrator), world)

    history = _section(html, 'id="coin-history"')
    rows = [row[1:] for row in _cells(history) if row]
    name = player.screen_name
    assert rows[:2] == [
        [name, 'Adjustment', '+4', '<b>Helper</b>', world.admin.screen_name],
        [name, 'Returned: tournament deleted', '+3', gone.name, '–'],
    ]
    assert sorted(rows[2:]) == [
        [name, 'Spent on a tournament', '-2', kept.name, '–'],
        [name, 'Spent on a tournament', '-3', gone.name, '–'],
    ]
    assert f'/tournaments/{kept.id}"' in history
    assert str(gone.id) not in history
    assert '<b>Helper' not in history


def test_balances_and_history_are_paginated(
    world, admin_app, administrator, monkeypatch
):
    monkeypatch.setattr(admin_views, '_COIN_ROWS_PER_PAGE', 2)
    _enable(world)
    tournament = rb._tournament(world, 'Many', cost=1)
    players = world.users[:5]
    for player in players:
        rb._join(tournament, player, 1)
    coin_history.record_movements(world.party.id)
    client = _client(admin_app, administrator)

    def tables(**args):
        response, html = _page(client, world, **args)
        assert response.status_code == 200
        parts = (
            _section(html, 'id="coin-balances"', 'id="coin-history"'),
            _section(html, 'id="coin-history"'),
        )
        return html, *([row for row in _cells(part) if row] for part in parts)

    balance_names, history_names = [], []
    for page in (1, 2, 3):
        _, balances, history = tables(balance_page=page, history_page=page)
        assert len(balances) == len(history) == (1 if page == 3 else 2)
        balance_names += [row[0] for row in balances]
        history_names += [row[1] for row in history]
    names = sorted(p.screen_name for p in players)
    assert sorted(balance_names) == sorted(history_names) == names

    # A link of one table keeps the page of the other one.
    html, *_ = tables(balance_page=2, history_page=3)
    assert 'balance_page=3&amp;history_page=3#coin-balances"' in html
    assert 'balance_page=2&amp;history_page=2#coin-history"' in html

    first, last = tables()[1:], tables(balance_page=3, history_page=3)[1:]
    for value in ('0', '-1', 'x', '', '9999999', '٣'):
        assert tables(balance_page=value, history_page=value)[1:] == first
    assert tables(balance_page=99, history_page=99)[1:] == last


def test_coin_tables_filter_and_sort(world, admin_app, administrator):
    _enable(world)
    low, high = sorted(world.users[:2], key=lambda u: u.screen_name.casefold())
    cheap = rb._tournament(world, 'Alpha', cost=1)
    dear = rb._tournament(world, 'Beta', cost=3)
    rb._join(cheap, high, 1)
    rb._join(dear, low, 3)
    coin_history.record_movements(world.party.id)
    coins.adjust_user_coins(
        world.party.id,
        high.id,
        4,
        expected_adjustment=0,
        reason='Zeal',
        confirm_overbook=False,
        initiator=world.admin,
    ).unwrap()
    client = _client(admin_app, administrator)

    def tables(**args):
        response, html = _page(client, world, **args)
        assert response.status_code == 200
        balances = _section(html, 'id="coin-balances"', 'id="coin-history"')
        history = _section(html, 'id="coin-history"')
        return (
            html,
            [row[0] for row in _cells(balances) if row],
            [(row[1], row[3]) for row in _cells(history) if row],
        )

    a, b = low.screen_name, high.screen_name
    adjusted, cheap_row, dear_row = (b, '+4'), (b, '-1'), (a, '-3')

    _, all_balances, all_history = tables()

    # A search filters its own table only.
    html, balances, history = tables(balance_q=b.upper())
    assert balances == [b]
    assert history == all_history
    assert html.count('data-filtered') == 1
    # The history search also finds the acting orga.
    _, balances, history = tables(history_q=b.upper())
    assert balances == all_balances
    assert history == [adjusted, cheap_row]
    _, balances, history = tables(history_q=world.admin.screen_name)
    assert balances == all_balances
    assert history == [adjusted]
    _, balances, history = tables(balance_q=a, history_q=b)
    assert balances == [a]
    assert history == [adjusted, cheap_row]
    # The former argument of both tables is not read.
    _, balances, history = tables(q=b)
    assert (balances, history) == (all_balances, all_history)

    html, balances, history = tables(balance_q='nobody-has-this-name')
    assert balances == []
    assert history == all_history
    assert html.count('No entries.') == 1
    html, balances, history = tables(history_q='nobody-has-this-name')
    assert balances == all_balances
    assert history == []
    assert html.count('No entries.') == 1
    assert html.count('data-filtered') == 1

    def balance_order(key, direction):
        return tables(balance_sort=key, balance_dir=direction)[1]

    assert balance_order('user', 'asc') == [a, b]
    assert balance_order('user', 'desc') == [b, a]
    assert balance_order('bound', 'desc') == [a, b]
    assert balance_order('bound', 'asc') == [b, a]
    assert balance_order('total', 'desc') == [b, a]
    assert balance_order('free', 'asc') == [a, b]
    assert balance_order('bogus', 'desc') == [a, b]

    def history_order(key, direction):
        return tables(history_sort=key, history_dir=direction)[2]

    assert history_order('coins', 'asc') == [dear_row, cheap_row, adjusted]
    assert history_order('coins', 'desc') == [adjusted, cheap_row, dear_row]
    assert history_order('user', 'asc')[0] == dear_row
    assert history_order('user', 'desc')[-1] == dear_row
    assert history_order('action', 'asc')[0] == adjusted
    assert history_order('action', 'desc')[-1] == adjusted
    assert history_order('by', 'asc')[0] == adjusted
    assert history_order('by', 'desc')[0] == adjusted
    assert history_order('subject', 'asc')[-1] == adjusted
    assert history_order('time', 'desc')[0] == adjusted
    assert history_order('time', 'asc')[-1] == adjusted

    # Every link keeps the filters and the order of both tables.
    html, *_ = tables(
        balance_q=b,
        history_q=a,
        balance_sort='free',
        balance_dir='asc',
        history_sort='coins',
        history_dir='asc',
    )
    balance_kept = (
        f'balance_q={b}&amp;balance_sort=free&amp;balance_dir=asc&amp;'
    )
    history_kept = (
        f'history_q={a}&amp;history_sort=coins&amp;history_dir=asc&amp;'
    )
    assert (
        f'{balance_kept}history_q={a}&amp;history_sort=user&amp;'
        'history_dir=asc&amp;'
    ) in html
    assert (
        f'balance_q={b}&amp;balance_sort=free&amp;balance_dir=desc'
        f'&amp;{history_kept}'
    ) in html
    assert f'user={b}&amp;{balance_kept}{history_kept}' in html


def test_coin_search_keeps_the_other_table(
    world, admin_app, administrator, monkeypatch
):
    monkeypatch.setattr(admin_views, '_COIN_ROWS_PER_PAGE', 1)
    _enable(world)
    tournament = rb._tournament(world, 'Keep', cost=1)
    player, other = world.users[:2]
    rb._join(tournament, player, 1)
    rb._join(tournament, other, 1)
    coin_history.record_movements(world.party.id)
    client = _client(admin_app, administrator)
    a, b = player.screen_name, other.screen_name

    _, html = _page(
        client,
        world,
        balance_q=a,
        balance_sort='free',
        history_q=b,
        history_sort='coins',
        history_page=1,
    )
    balances = _section(html, 'id="coin-balances"', 'id="coin-history"')
    history = _section(html, 'id="coin-history"')
    assert _hidden_fields(balances) == {
        'balance_sort': 'free',
        'balance_dir': 'desc',
        'history_q': b,
        'history_sort': 'coins',
        'history_dir': 'desc',
    }
    assert _hidden_fields(history) == {
        'balance_q': a,
        'balance_sort': 'free',
        'balance_dir': 'desc',
        'history_sort': 'coins',
        'history_dir': 'desc',
    }

    # The page of the other table is kept, the own one starts over.
    _, html = _page(client, world, balance_page=2, history_q=b)
    balances = _section(html, 'id="coin-balances"', 'id="coin-history"')
    history = _section(html, 'id="coin-history"')
    assert _hidden_fields(balances) == {'history_q': b}
    assert _hidden_fields(history) == {'balance_page': '2'}
    assert 'name="history_q"' in history
    assert 'Reset filters' not in html
    # Without the script, a button sends the form.
    assert html.count('Apply filter</button></noscript>') == 2
    assert f'history_q={b}&amp;history_page=1#coin-balances"' in balances

    _, html = _page(client, world, history_page=2, balance_q=a)
    balances = _section(html, 'id="coin-balances"', 'id="coin-history"')
    assert _hidden_fields(balances) == {'history_page': '2'}


def _hidden_fields(fragment: str) -> dict[str, str]:
    return {
        name: unescape(value)
        for name, value in re.findall(
            r'<input type="hidden" name="(\w+)" value="([^"]*)">', fragment
        )
    }


def _options(html: str, table: str) -> list[tuple[str, str]]:
    body = _section(
        html, f'<datalist id="coin-{table}-suggestions">', '</datalist>'
    )
    return [
        (unescape(value), unescape(meta))
        for value, meta in re.findall(
            r'<option value="([^"]*)" data-meta="([^"]*)">', body
        )
    ]


def _suggested(html: str, table: str) -> list[str]:
    return [name for name, _ in _options(html, table)]


def test_coin_suggestions_carry_numbers_and_exact_names_filter_one_user(
    world, admin_app, administrator, make_user
):
    _enable(world)
    stem = f'Exact{uuid4().hex[:8]}'
    one, ten = make_user(f'{stem}-1'), make_user(f'{stem}-10')
    tagged = make_user(f'<b>{stem}"')
    for user, deltas in ((one, (1,)), (ten, (2, -1)), (tagged, (1,))):
        adjustment = 0
        for delta in deltas:
            coins.adjust_user_coins(
                world.party.id,
                user.id,
                delta,
                expected_adjustment=adjustment,
                reason='Exact',
                confirm_overbook=False,
                initiator=world.admin,
            ).unwrap()
            adjustment += delta
    client = _client(admin_app, administrator)

    def page(**args):
        response, html = _page(client, world, **args)
        assert response.status_code == 200
        balances = _section(html, 'id="coin-balances"', 'id="coin-history"')
        history = _section(html, 'id="coin-history"')
        return (
            html,
            sorted(row[0] for row in _cells(balances) if row),
            sorted(row[1] for row in _cells(history) if row),
        )

    html, *_ = page()
    free = dict(_options(html, 'balance'))
    entries = dict(_options(html, 'history'))
    for user in (one, ten, tagged):
        balance = coins.get_balance(world.party.id, user.id)
        assert free[user.screen_name] == f'{balance.free} free'
    assert entries[one.screen_name] == '1 entry'
    assert entries[ten.screen_name] == '2 entries'
    # The orga started all four adjustments.
    assert entries[world.admin.screen_name] == '4 entries'
    assert f'<b>{stem}' not in html
    assert str(escape(tagged.screen_name)) in html

    # A whole name means that user only, a part of it every match.
    _, balances, history = page(
        balance_q=one.screen_name.upper(), history_q=one.screen_name.lower()
    )
    assert balances == history == [one.screen_name]
    _, balances, history = page(balance_q=f'{stem}-', history_q=f'{stem}-')
    assert balances == sorted([one.screen_name, ten.screen_name])
    assert history == sorted([one.screen_name] + [ten.screen_name] * 2)
    # The number in the list is the number of rows found.
    for name, meta in entries.items():
        if stem in name or name == world.admin.screen_name:
            _, _, history = page(history_q=name)
            assert len(history) == int(meta.split()[0]), name


def test_user_search_assets_only_on_the_pages_with_a_search(
    world, admin_app, administrator
):
    _enable(world)
    client = _client(admin_app, administrator)
    tournament = rb._tournament(world, 'Assets', cost=1)
    assets = (
        'style/lan_tournament_user_search.css',
        'behavior/lan_tournament_user_search.js',
    )

    _, coin_page = _page(client, world)
    audit_page = client.get(
        f'{ADMIN}/tournaments/{tournament.id}/audit-log', headers=EN
    ).get_data(as_text=True)
    other_page = client.get(
        f'{ADMIN}/tournaments/{tournament.id}', headers=EN
    ).get_data(as_text=True)

    for asset in assets:
        assert asset in coin_page
        assert asset in audit_page
        assert asset not in other_page


def test_coin_search_suggests_only_possible_hits(
    world, admin_app, administrator, make_party, brand, monkeypatch
):
    monkeypatch.setattr(admin_views, '_COIN_ROWS_PER_PAGE', 1)
    _enable(world)
    bound, adjusted, foreign, uninvolved = world.users[:4]
    tournament = rb._tournament(world, 'Suggest', cost=1)
    rb._join(tournament, bound, 1)
    coin_history.record_movements(world.party.id)
    other = make_party(
        brand,
        PartyID(f'lan-party-coin-other-{uuid4().hex[:8]}'),
        f'LAN Party Coin Other {uuid4().hex[:8]}',
    )
    _enable(world, party=other)
    for party, user in ((world.party, adjusted), (other, foreign)):
        coins.adjust_user_coins(
            party.id,
            user.id,
            1,
            expected_adjustment=0,
            reason='Suggest',
            confirm_overbook=False,
            initiator=world.admin,
        ).unwrap()
    client = _client(admin_app, administrator)
    # The acting orga has no balance.
    with_balance, in_history = (
        sorted((u.screen_name for u in people), key=str.casefold)
        for people in ((bound, adjusted), (bound, adjusted, world.admin))
    )

    for search in ('', bound.screen_name, 'nobody-has-this-name'):
        _, html = _page(client, world, balance_q=search, history_q=search)
        assert _suggested(html, 'balance') == with_balance, search
        assert _suggested(html, 'history') == in_history, search
        assert foreign.screen_name not in html
        assert uninvolved.screen_name not in html

    assert html.count('<datalist') == 2
    for table in ('balance', 'history'):
        assert (
            html.count(f'list="coin-{table}-suggestions" autocomplete="off"')
            == 1
        )

    _disable(world)
    _, html = _page(client, world)
    assert '-suggestions' not in html
