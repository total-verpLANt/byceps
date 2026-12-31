"""
tests.integration.services.lan_tournament.test_tmt2_match_page
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811 -- imported fixtures

from datetime import datetime
import html
import re

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
    tournament_tmt2_reconcile_service as reconcile_service,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.party.models import PartyID
from byceps.services.site import site_service
from byceps.services.site.models import SiteID

from .test_tmt2_session_service import (
    _assigned,
    _finish_veto,
    _force,
    _queue,
    _ready,
    _session,
    _start,
    A,
    B,
    calls,  # noqa: F401
    clean_session,  # noqa: F401
    make_match,  # noqa: F401
    settings,  # noqa: F401
)

from tests.helpers import log_in_user


PASSWORD = 'pw-secret-91'
CONNECT = 'connect 127.0.0.1:27015'
GV_SITE_ID = SiteID('genial-verplant')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-page'), 'TMT2 page')


@pytest.fixture(scope='module')
def users(make_user):
    users = [make_user(f'Tmt2Page{i}') for i in range(8)]
    for user in users:
        log_in_user(user.id)
    return users


def _bound_to(site, party_id):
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


def _app_for(make_site_app, party, site_id, server_name):
    previous = site_service.find_site(site_id)
    if previous is None:
        site = site_service.create_site(
            site_id,
            site_id,
            server_name,
            party.brand_id,
            enabled=True,
            user_account_creation_enabled=True,
            login_enabled=True,
            party_id=party.id,
        )
    else:
        site = _bound_to(previous, party.id)

    app = make_site_app(site.server_name, site.id)
    yield app

    if previous is None:
        site_service.delete_site(site_id)
    else:
        _bound_to(previous, previous.party_id)


@pytest.fixture(scope='module')
def gv_app(database, make_site_app, party):
    yield from _app_for(
        make_site_app, party, GV_SITE_ID, 'tmt2-page-gv.acmecon.test'
    )


@pytest.fixture(scope='module')
def plain_app(database, make_site_app, party):
    yield from _app_for(
        make_site_app,
        party,
        SiteID('tmt2-page-plain'),
        'tmt2-page-plain.acmecon.test',
    )


@pytest.fixture(scope='module')
def orga(make_user):
    user = make_user('Tmt2PageOrga')
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def stranger(make_user):
    user = make_user('Tmt2PageStranger')
    log_in_user(user.id)
    return user


@pytest.fixture(autouse=True)
def no_jobs(monkeypatch):
    monkeypatch.setattr(reconcile_service, 'ensure_tick', lambda party_id: None)


@pytest.fixture
def page(make_client, gv_app):
    def _wrapper(setup, user=None, *, app=None):
        client = make_client(app or gv_app, user_id=user.id if user else None)
        response = client.get(f'/lan-tournaments/matches/{setup.match_id}')
        assert response.status_code == 200
        return response.get_data(as_text=True)

    return _wrapper


@pytest.fixture
def team_match(make_match, orga):
    """Two teams of two: a captain and a member each."""

    def _wrapper(**details):
        setup = make_match(team_size=2, **details)
        tournament_orga_service.assign_orga(
            setup.tournament_id, orga.id, orga.id
        ).unwrap()
        return setup

    return _wrapper


def _panel(page_html):
    found = re.findall(r'<section class="lt-srv.*?</section>', page_html, re.S)
    assert len(found) <= 1, 'the panel stands once on a page'
    return html.unescape(found[0]) if found else ''


def _member(setup, side):
    return setup.members[side][1]


def _codes(panel):
    return [
        html.unescape(code)
        for code in re.findall(
            r'<div class="lt-line">\s*<code>(.*?)</code>', panel
        )
    ]


def _assert_no_connect_data(page_html):
    text = html.unescape(page_html)
    for secret in (PASSWORD, CONNECT, '127.0.0.1', 'say .team'):
        assert secret not in text


def test_veto_gives_the_form_to_the_captain_on_turn_only(
    team_match, page, orga, stranger
):
    setup = team_match()
    _start(setup)
    turn = next(s for s in _session(setup).steps if s.map_name is None).side
    other = B if turn == A else A

    mine = _panel(page(setup, setup.captain[turn]))
    assert 'Your turn: ban a map' in mine
    assert f'/matches/{setup.match_id}/server/veto' in mine
    assert mine.count('type="radio"') == 5
    assert 'data-remaining="' in mine

    for user in (
        setup.captain[other],
        _member(setup, turn),
        orga,
        stranger,
        None,
    ):
        theirs = _panel(page(setup, user))
        assert 'bans a map' in theirs
        assert '<form' not in theirs
        assert 'type="radio"' not in theirs


def test_ready_check_hides_the_card_and_gives_captains_the_button(
    team_match, page, stranger
):
    setup = team_match()
    _start(setup)
    _finish_veto(setup)

    full = page(setup, setup.captain[A])
    panel = _panel(full)
    assert 'We are ready' in panel
    assert 'style/gv-lan-server.css' in full
    assert f'/matches/{setup.match_id}/server/ready' in panel
    assert 'readiness-card' not in full
    assert 'lt-series' in full
    assert 'Ready check before the server' in full

    for user in (_member(setup, A), stranger, None):
        assert '<form' not in _panel(page(setup, user))

    assert _ready(setup, A).is_ok()
    waiting = _panel(page(setup, setup.captain[A]))
    assert 'Waiting for' in waiting
    assert f'/matches/{setup.match_id}/server/unready' in waiting
    assert 'is ready already' in _panel(page(setup, setup.captain[B]))


def test_queue_replaces_the_withdraw_button(team_match, page):
    setup = team_match()
    _queue(setup)

    full = page(setup, setup.captain[A])

    assert 'in the queue' in _panel(full) or 'Looking for a server' in full
    assert f'/matches/{setup.match_id}/server/unready' in full
    assert f'/matches/{setup.match_id}/ready/revoke' not in full


def test_each_team_sees_only_its_own_line(team_match, page):
    setup = team_match()
    _assigned(setup)

    for side, other in ((A, B), (B, A)):
        for user in (setup.captain[side], _member(setup, side)):
            panel = _panel(page(setup, user))
            assert _codes(panel) == [
                f'password "{PASSWORD}"; {CONNECT}',
                f'say .team {side.value}',
                'say .ready',
            ]
            assert f'.team {other.value}' not in panel
            assert f'.team {side.value}</code>' in panel


def test_orga_sees_the_connect_line_without_a_team_line(team_match, page, orga):
    setup = team_match()
    _assigned(setup)

    assert _codes(_panel(page(setup, orga))) == [
        f'password "{PASSWORD}"; {CONNECT}'
    ]


@pytest.mark.parametrize(
    'state', [Tmt2State.ASSIGNED, Tmt2State.LIVE, Tmt2State.FINISHED]
)
def test_guest_page_has_no_connect_data(
    team_match,
    make_match,
    page,
    plain_app,
    make_client,
    gv_app,
    stranger,
    state,
):
    setup = team_match()
    _assigned(setup, state)
    # A member of a team of another match of the same page's party.
    foreign = make_match(team_size=1).captain[A]
    log_in_user(foreign.id)

    for app in (None, plain_app):
        for user in (None, stranger):
            _assert_no_connect_data(page(setup, user, app=app))

    client = make_client(gv_app)
    live = client.get(f'/lan-tournaments/matches/{setup.match_id}/live')
    assert PASSWORD not in live.get_data(as_text=True)
    assert '127.0.0.1' not in live.get_data(as_text=True)


def test_member_sees_no_buttons(team_match, page):
    setup = team_match()
    _assigned(setup)

    member = page(setup, _member(setup, A))

    assert '/server/' not in member
    assert '/ready/revoke' not in member


def test_password_that_breaks_the_console_is_not_shown(team_match, page):
    setup = team_match()
    _assigned(setup, server_password='x"; quit')

    panel = _panel(page(setup, setup.captain[A]))

    assert 'quit' not in panel
    assert _codes(panel)[0] == CONNECT
    assert 'The password is not there yet.' in panel


def test_live_hides_the_withdraw_button_and_shows_the_score(team_match, page):
    setup = team_match()
    _assigned(
        setup,
        Tmt2State.LIVE,
        live_at=None,
        maps=(
            SeriesMap(map_name='de_nuke', score_a=7, score_b=5, state='LIVE'),
        ),
    )

    full = page(setup, setup.captain[A])

    assert 'Readiness can no longer be withdrawn.' in full
    assert '/ready/revoke' not in full
    assert '/server/unready' not in full
    assert 'class="score-submit-card' not in full
    assert re.search(r'gv-duel-score">(7 : 5|5 : 7)<', full)
    assert 'running now' in full
    assert 'Connection lost?' in _panel(full)


def test_fast_live_check_only_while_the_panel_needs_it(team_match, page):
    setup = team_match()
    _start(setup)

    assert ' data-fast' in page(setup, setup.captain[A])
    assert ' data-fast' not in page(setup)

    _force(_session(setup), state=Tmt2State.FAILED)
    assert ' data-fast' not in page(setup, setup.captain[A])


def test_failed_and_orga_states(team_match, page):
    setup = team_match()
    _assigned(setup, Tmt2State.FAILED)

    panel = _panel(page(setup, setup.captain[A]))
    assert 'No server found' in panel
    _assert_no_connect_data(panel)

    _force(
        _session(setup),
        state=Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.UNCLEAR_RESULT,
        live_at=_session(setup).created_at,
    )
    panel = _panel(page(setup, setup.captain[A]))
    assert 'The orgas check the result' in panel
    _assert_no_connect_data(panel)


def test_entered_result_keeps_the_map_strip(team_match, page, users):
    setup = team_match()
    session = _assigned(
        setup,
        Tmt2State.FINISHED,
        maps=(
            SeriesMap(
                map_name='de_nuke', score_a=13, score_b=9, state='FINISHED'
            ),
        ),
    )
    ids = {
        c.id: c.team_id
        for c in tournament_match_service.get_contestants_for_match(
            setup.match_id
        )
    }
    tournament_match_service.admin_set_and_confirm_match(
        setup.match_id,
        users[7].id,
        {
            ids[session.contestant_a_id]: 13,
            ids[session.contestant_b_id]: 9,
        },
        automatic=True,
    ).unwrap()
    service.on_match_gone(setup.match_id, 'confirmed')
    closed = repository.find_session(session.id)
    _force(closed, closed_reason='result_entered')

    full = page(setup, setup.captain[A])

    assert _panel(full) == ''
    assert 'Entered automatically by the server' in full
    assert 'lt-series' in full
    _assert_no_connect_data(full)


def test_plain_site_gets_the_panel_once(team_match, page, plain_app):
    setup = team_match()
    _assigned(setup)

    full = page(setup, setup.captain[A], app=plain_app)

    assert PASSWORD in html.unescape(_panel(full))
    assert 'lan_tournament_server.css' in full
    assert 'lan_tournament_server.js' in full
    assert 'lt-series' in full
    assert full.index('readiness-card') < full.index('class="lt-srv')


def test_match_without_connector_is_unchanged(team_match, page):
    setup = team_match(tmt2_enabled=False)

    full = page(setup, setup.captain[A])

    assert 'lt-srv' not in full
    assert 'lan_tournament_server.js' not in full
    assert 'readiness-card' in full


def _post(make_client, app, setup, user, path, **data):
    client = make_client(app, user_id=user.id)
    url = f'/lan-tournaments/matches/{setup.match_id}'
    token = re.search(
        r'name="csrf_token"[^>]*value="([^"]+)"',
        client.get(url).get_data(as_text=True),
    )
    data.setdefault('csrf_token', token[1] if token else 'x' * 43)
    return client.post(f'{url}/{path}', data=data)


def test_routes_check_token_and_side(team_match, make_client, gv_app, stranger):
    setup = team_match()
    _start(setup)
    turn = next(s for s in _session(setup).steps if s.map_name is None).side
    other = B if turn == A else A
    choice = {'side': turn.value, 'step': '0', 'map': 'de_nuke'}

    def post(user, path, **data):
        return _post(make_client, gv_app, setup, user, path, **data)

    assert (
        post(
            setup.captain[turn], 'server/veto', csrf_token='x' * 43, **choice
        ).status_code
        == 403
    )
    assert (
        post(_member(setup, turn), 'server/veto', **choice).status_code == 403
    )
    assert (
        post(setup.captain[other], 'server/veto', **choice).status_code == 403
    )
    assert post(setup.captain[turn], 'orga/server/release').status_code == 403
    assert _session(setup).steps[0].map_name is None

    assert post(setup.captain[turn], 'server/veto', **choice).status_code == 302
    assert _session(setup).steps[0].map_name == 'de_nuke'


def test_ready_and_unready_routes(team_match, make_client, gv_app):
    setup = team_match()
    _start(setup)
    _finish_veto(setup)

    def post(side, path):
        return _post(
            make_client,
            gv_app,
            setup,
            setup.captain[side],
            path,
            side=side.value,
        )

    assert post(A, 'server/ready').status_code == 302
    assert _session(setup).confirmed_at_a is not None
    assert post(A, 'server/unready').status_code == 302
    assert _session(setup).confirmed_at_a is None


def _queue_time():
    return datetime(2026, 12, 30, 12, 0)


def _switch_off(setup):
    row = db.session.get(DbTournament, setup.tournament_id)
    row.details = row.details | {'tmt2_enabled': False}
    db.session.commit()


def _complete(setup, *, third_place):
    if third_place:
        db.session.execute(
            update(DbTournamentMatch)
            .filter_by(id=setup.match_id)
            .values(bracket='P3')
        )
    db.session.execute(
        update(DbTournament)
        .filter_by(id=setup.tournament_id)
        .values(tournament_status='COMPLETED')
    )
    db.session.commit()


def test_switched_off_keeps_the_open_session_on_the_page(
    team_match, page, orga
):
    setup = team_match()
    _assigned(setup, Tmt2State.LIVE, live_at=_queue_time())
    _switch_off(setup)

    player = page(setup, setup.captain[A])
    orga_page = page(setup, orga)

    assert PASSWORD in html.unescape(_panel(player))
    assert 'lan_tournament_server.js' in player
    assert 'id="orga-server"' in orga_page
    assert '/orga/server/release' in orga_page


def test_switched_off_offers_no_new_server(team_match, page, orga):
    setup = team_match()
    _assigned(setup, Tmt2State.FAILED)
    _switch_off(setup)

    orga_page = page(setup, orga)

    assert '/orga/server/dismiss' not in orga_page
    assert '/orga/server/take_over' in orga_page
    assert '/orga/server/retry' not in orga_page
    assert '/orga/server/restart_veto' not in orga_page


def test_completed_third_place_keeps_its_actions(
    team_match, page, orga, make_client, gv_app
):
    setup = team_match()
    _start(setup)
    _finish_veto(setup)
    _complete(setup, third_place=True)

    full = page(setup, setup.captain[A])
    assert 'server/ready' in _panel(full)
    assert '/orga/server/restart_veto' in page(setup, orga)
    response = _post(
        make_client,
        gv_app,
        setup,
        setup.captain[A],
        'server/ready',
        side=A.value,
    )

    assert response.status_code == 302
    assert _session(setup).confirmed_at_a is not None


def test_completed_other_match_takes_no_action(team_match):
    setup = team_match()
    _start(setup)
    _finish_veto(setup)
    _complete(setup, third_place=False)

    assert _ready(setup, A).unwrap_err() == service.NOT_ONGOING_ERROR


@pytest.mark.parametrize(
    ('switched_off', 'status', 'open_session', 'armed'),
    [
        (False, 'ONGOING', False, True),
        (True, 'ONGOING', True, True),
        (True, 'ONGOING', False, False),
        (False, 'COMPLETED', True, True),
        (False, 'COMPLETED', False, False),
    ],
)
def test_live_check_restarts_the_tick_for_an_open_session(
    team_match,
    make_client,
    gv_app,
    monkeypatch,
    switched_off,
    status,
    open_session,
    armed,
):
    setup = team_match()
    if open_session:
        _start(setup)
    if switched_off:
        _switch_off(setup)
    db.session.execute(
        update(DbTournament)
        .filter_by(id=setup.tournament_id)
        .values(tournament_status=status)
    )
    db.session.commit()
    parties = []
    monkeypatch.setattr(reconcile_service, 'ensure_tick', parties.append)

    response = make_client(gv_app).get(
        f'/lan-tournaments/matches/{setup.match_id}/live'
    )

    assert response.status_code == 200
    assert bool(parties) == armed
