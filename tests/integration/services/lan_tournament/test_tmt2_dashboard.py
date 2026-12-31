"""
tests.integration.services.lan_tournament.test_tmt2_dashboard
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The stuck CS2 server matches on the orga dashboard.
"""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import re

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from byceps.database import db
from byceps.services.authn.session.models import CurrentUser
from byceps.services.lan_tournament import (
    permissions as _permissions,  # noqa: F401 -- registers the permissions
    tmt2_client,
    tournament_dashboard_service as dashboard_service,
    tournament_dashboard_settings_service as dashboard_settings_service,
    tournament_orga_service,
    tournament_repository,
    tournament_tmt2_repository as repository,
)
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.lan_tournament.models.tournament_dashboard import (
    DashboardQuery,
)

from byceps.services.party.models import PartyID

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament import (
    test_tmt2_session_service as shared,
)


pytestmark = pytest.mark.usefixtures('admin_app')

A, B = shared.A, shared.B

# The fixtures of the session tests, driven the same way.
settings = shared.settings
calls = shared.calls
clean_session = shared.clean_session
make_match = shared.make_match


ADMIN_URL = 'http://admin.acmecon.test/lan-tournaments/for_party'
SECRETS = ('10.99.88.77', '31999', 'pw-Zq8secret', 'tmt-secret-id', 'hash-abc')


# A party and users of its own: both modules may run in one process.
@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-dashboard'), 'TMT2 dashboard')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Dash{i}') for i in range(6)]


@pytest.fixture(scope='module')
def orga(make_user):
    user = make_user('Tmt2DashOrga')
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'}
    )
    log_in_user(user.id)
    return user


@pytest.fixture(autouse=True)
def close_sessions(party):
    """Leave no open session of the party to the next test."""
    yield
    db.session.rollback()
    for session in repository.get_open_sessions_for_party(party.id):
        repository.update_session_flush(
            replace(session, state=Tmt2State.CLOSED)
        )
    db.session.commit()


@pytest.fixture
def stuck(make_match, orga):
    """Make a match whose session is in the given condition."""

    def _make(*, minutes, state, problem, assign=True, veto=False, **changes):
        setup = make_match(map_veto=veto)
        shared._start(setup)
        session = shared._session(setup)
        now = tournament_repository.get_operation_time()
        since = now - timedelta(minutes=minutes)
        times = {
            Tmt2State.READY_CHECK: {'ready_check_since': since},
            Tmt2State.FAILED: {'queued_at': since},
        }.get(state, {'alerted_at': since})
        values = (
            {
                'state': state,
                'problem': problem,
                'step_deadline': None,
                'server_ip': SECRETS[0],
                'server_port': int(SECRETS[1]),
                'server_password': SECRETS[2],
                'tmt_match_id': SECRETS[3],
                'webhook_token_hash': SECRETS[4],
                'updated_at': now,
            }
            | times
            | changes
        )
        assert repository.update_session_flush(replace(session, **values))
        db.session.commit()
        if assign:
            tournament_orga_service.assign_orga(
                setup.tournament_id, orga.id, orga.id
            ).unwrap()
        setup.tournament = tournament_repository.get_tournament(
            setup.tournament_id
        )
        return setup

    return _make


def _no_server(stuck, minutes=4, **kwargs):
    return stuck(
        minutes=minutes,
        state=Tmt2State.FAILED,
        problem=Tmt2Problem.NO_SERVER,
        last_error=tmt2_client.UNREACHABLE_ERROR,
        **kwargs,
    )


def _not_ready(stuck, minutes=11, **kwargs):
    return stuck(
        minutes=minutes,
        state=Tmt2State.READY_CHECK,
        problem=Tmt2Problem.SIDE_NOT_READY,
        **kwargs,
    )


def _unclear(stuck, minutes=12, **kwargs):
    maps = tuple(
        SeriesMap(map_name=name, score_a=a, score_b=b, state='FINISHED')
        for name, a, b in (
            ('de_nuke', 13, 11),
            ('de_inferno', 3, 13),
            ('de_mirage', 13, 11),
        )
    )
    return stuck(
        minutes=minutes,
        state=Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.UNCLEAR_RESULT,
        maps=maps,
        **kwargs,
    )


def _viewer(user, *permissions):
    return CurrentUser.create_authenticated(user, None, frozenset(permissions))


def _read_page(user, party_id, **query):
    effective = dashboard_settings_service.get_effective_dashboard_settings(
        party_id
    ).unwrap()
    return dashboard_service.get_dashboard_page(
        _viewer(user),
        party_id,
        DashboardQuery(per_page=effective.page_size, **query),
        settings=effective,
    ).unwrap()


def _ids(page):
    return [problem.match.id for problem in page.server_problems]


@contextmanager
def _statements():
    executed = []

    def record(conn, cursor, statement, parameters, context, executemany):
        executed.append(statement)

    event.listen(Engine, 'before_cursor_execute', record)
    try:
        yield executed
    finally:
        event.remove(Engine, 'before_cursor_execute', record)


def _panel_html(admin_app, user, party_id):
    """Return the panel as the poll sends it to the admin dashboard."""
    url = f'{ADMIN_URL}/{party_id}/dashboard/poll?scope=all'
    with http_client(admin_app, user_id=user.id) as client:
        response = client.get(url)
    assert response.status_code == 200
    return response.get_json()['html']


def _group(html):
    found = re.findall(
        r'<section class="ltd-disp ltd-srv".*?</section>', html, re.S
    )
    assert len(found) <= 1
    return found[0] if found else None


def _text(fragment):
    return ' '.join(re.sub(r'<[^>]+>', ' ', fragment).split())


# -------------------------------------------------------------------- reading


def test_problems_are_sorted_by_waiting_time(stuck, orga, party):
    short = _no_server(stuck, minutes=4)
    long = _unclear(stuck, minutes=12)
    middle = _not_ready(stuck, minutes=11)

    page = _read_page(orga, party.id)

    assert _ids(page) == [long.match_id, middle.match_id, short.match_id]
    unclear, unready, failed = page.server_problems
    assert unclear.maps_score == (2, 1)
    assert unclear.rounds_score == (29, 35)
    assert len(unready.unready_names) == 2
    assert failed.error == tmt2_client.UNREACHABLE_ERROR


def test_only_stuck_sessions_are_listed(stuck, orga, party):
    stuck(minutes=30, state=Tmt2State.WAITING, problem=None)
    stuck(minutes=30, state=Tmt2State.LIVE, problem=None)
    stuck(minutes=30, state=Tmt2State.READY_CHECK, problem=None)
    closed = stuck(
        minutes=30, state=Tmt2State.CLOSED, problem=Tmt2Problem.STOPPED
    )
    stopped = stuck(
        minutes=5, state=Tmt2State.NEEDS_ORGA, problem=Tmt2Problem.STOPPED
    )

    page = _read_page(orga, party.id)

    assert _ids(page) == [stopped.match_id]
    assert closed.match_id not in _ids(page)


def test_foreign_tournaments_stay_hidden(stuck, orga, admin, party):
    own = _no_server(stuck)
    foreign = _unclear(stuck, assign=False)

    assert _ids(_read_page(orga, party.id)) == [own.match_id]
    assert _ids(_read_page(orga, party.id, scope='all')) == [own.match_id]
    # The administrator sees others only in the wide scope.
    wide = dashboard_service.get_dashboard_page(
        _viewer(admin, 'lan_tournament.administrate'),
        party.id,
        DashboardQuery(per_page=50, scope='all'),
        settings=dashboard_settings_service.get_effective_dashboard_settings(
            party.id
        ).unwrap(),
    ).unwrap()
    assert {own.match_id, foreign.match_id} <= set(_ids(wide))


def test_query_count_is_fixed(stuck, orga, party, monkeypatch):
    # A tournament without a stuck match, so the orga has a scope.
    stuck(minutes=1, state=Tmt2State.WAITING, problem=None)

    def count():
        with _statements() as executed:
            page = _read_page(orga, party.id)
        return len(executed), len(page.server_problems)

    with monkeypatch.context() as patched:
        patched.setattr(
            dashboard_service,
            '_get_server_problems',
            lambda party_id, tournament_ids: (),
        )
        without_feature, _ = count()

    none, found = count()
    assert found == 0
    # A party without stuck matches costs one lookup.
    assert none == without_feature + 1

    _no_server(stuck)
    one, found = count()
    assert found == 1

    for _ in range(3):
        _not_ready(stuck)
        _unclear(stuck)
    many, found = count()
    assert found == 7
    assert many == one
    assert one <= none + 6


# ------------------------------------------------------------------ rendering


def test_group_reads_like_the_design_and_holds_no_connect_data(
    admin_app, stuck, admin, orga, party
):
    unclear = _unclear(stuck)
    _not_ready(stuck, veto=True)
    _no_server(stuck)

    html = _panel_html(admin_app, admin, party.id)

    group = _group(html)
    assert group is not None
    text = _text(group)
    assert '3 matches are stuck' in text
    assert 'These matches do not continue on their own.' in text
    name = unclear.tournament.name
    # After midnight the time carries the date of the day before.
    since = r'12 min since (\d{1,2}\. \w+\.?, )?\d\d:\d\d '
    assert re.search(
        since + re.escape(f'{name}, Round 1, match 1 '),
        text,
    ), text
    assert 'Result unclear: 2 : 1 by maps, 29 : 35 by rounds.' in text
    assert 'Neither side is ready' in text
    assert 'No server: TMT2 is not reachable.' in text
    assert text.count(' Decide') == 1
    assert text.count(' Show match') == 2
    assert f'id="ltd-server-{unclear.match_id}"' in group
    assert f'/matches/{unclear.match_id}?' in group
    assert html.index('ltd-srv') < html.index('class="ltd-sum"')
    for secret in SECRETS:
        assert secret not in html, secret


@pytest.mark.parametrize(
    'problem, changes, expected',
    [
        (Tmt2Problem.STOPPED, {}, 'stopped in TMT2 without a result.'),
        (Tmt2Problem.ALREADY_DECIDED, {}, 'confirmed with another result.'),
        (Tmt2Problem.LOCKED, {}, 'locked by a dispute.'),
        (Tmt2Problem.REFUSED, {}, 'result could not be entered.'),
        (Tmt2Problem.NO_SERVER, {}, 'No server was found.'),
    ],
)
def test_each_problem_names_its_reason(
    admin_app, stuck, admin, party, problem, changes, expected
):
    stuck(minutes=3, state=Tmt2State.NEEDS_ORGA, problem=problem, **changes)

    html = _panel_html(admin_app, admin, party.id)

    assert expected in _text(_group(html))
    assert '1 match is stuck' in _text(_group(html))


@pytest.mark.parametrize(
    'veto, expected',
    [
        (False, '{} is not ready.'),
        (True, '{} is not ready after the map veto.'),
    ],
)
def test_one_unready_side_is_named(
    admin_app, stuck, admin, party, veto, expected
):
    setup = _not_ready(stuck, veto=veto)
    session = shared._session(setup)
    steps = tuple(
        replace(step, side=A if veto else None) for step in session.steps
    )
    repository.update_session_flush(
        replace(
            session,
            steps=steps,
            confirmed_at_a=tournament_repository.get_operation_time(),
        )
    )
    db.session.commit()

    html = _panel_html(admin_app, admin, party.id)

    name = setup.captain[B].screen_name
    assert expected.format(name) in _text(_group(html))


def test_no_group_without_a_stuck_match(admin_app, stuck, admin, party):
    stuck(minutes=30, state=Tmt2State.LIVE, problem=None)

    html = _panel_html(admin_app, admin, party.id)

    assert _group(html) is None
