"""
tests.integration.services.lan_tournament.test_tmt2_orga_actions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811 -- imported fixtures

from dataclasses import replace
import html
import re

import pytest

from byceps.services.lan_tournament import (
    tournament_orga_service,
    tournament_repository,
    tournament_tmt2_reconcile_service as reconcile_service,
    tournament_tmt2_repository as repository,
)
from byceps.services.lan_tournament.blueprints.readiness_csrf import (
    READINESS_CSRF_SESSION_KEY,
)
from byceps.services.lan_tournament.blueprints.site import server_views
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.lan_tournament.models.tournament_details import SeriesScore
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID

from .test_tmt2_match_page import _app_for
from .test_tmt2_session_service import (
    _assigned,
    _audit,
    _finish_veto,
    _queue,
    _set_status,
    _start,
    _force,
    A,
    B,
    calls,  # noqa: F401
    clean_session,  # noqa: F401
    make_match,  # noqa: F401
    NOW,
    settings,  # noqa: F401
)

from tests.helpers import log_in_user


PASSWORD = 'pw-secret-91'
STALE = 'The match changed meanwhile. Reload and try again.'
NO_SESSION = 'The server connector is not active for this match.'
UNCLEAR_MAPS = (
    SeriesMap(map_name='de_nuke', score_a=13, score_b=11, state='FINISHED'),
    SeriesMap(map_name='de_inferno', score_a=3, score_b=13, state='FINISHED'),
    SeriesMap(map_name='de_mirage', score_a=13, score_b=11, state='FINISHED'),
)


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-orga'), 'TMT2 orga')


@pytest.fixture(scope='module')
def users(make_user):
    users = [make_user(f'Tmt2Orga{i}') for i in range(6)]
    for user in users:
        log_in_user(user.id)
    return users


@pytest.fixture(scope='module')
def orga(make_user):
    user = make_user('Tmt2OrgaOfMatch')
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def foreign_orga(make_user):
    user = make_user('Tmt2OrgaForeign')
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def gv_app(database, make_site_app, party):
    yield from _app_for(
        make_site_app,
        party,
        SiteID('genial-verplant'),
        'tmt2-orga-gv.acmecon.test',
    )


@pytest.fixture(autouse=True)
def no_jobs(monkeypatch):
    monkeypatch.setattr(reconcile_service, 'ensure_tick', lambda party_id: None)


@pytest.fixture
def match(make_match, orga):
    def _wrapper(**details):
        setup = make_match(team_size=2, **details)
        tournament_orga_service.assign_orga(
            setup.tournament_id, orga.id, orga.id
        ).unwrap()
        return setup

    return _wrapper


@pytest.fixture
def client(make_client, gv_app, orga):
    return make_client(gv_app, user_id=orga.id)


def _url(setup, action):
    return f'/lan-tournaments/matches/{setup.match_id}/orga/server/{action}'


def _page(client, setup):
    response = client.get(f'/lan-tournaments/matches/{setup.match_id}')
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _block(page_html):
    found = re.findall(
        r'<div class="lt-srvrow" id="orga-server">.*?\n</div>', page_html, re.S
    )
    assert len(found) <= 1
    return html.unescape(found[0]) if found else ''


def _forms(client, setup):
    """Return the data of each button, as the page renders it."""
    block = _block(_page(client, setup))
    forms = {}
    for action, body in re.findall(
        r'<form method="post" action="[^"]*/orga/server/(\w+)[^"]*"[^>]*>'
        r'(.*?)</form>',
        block,
        re.S,
    ):
        data = dict(re.findall(r'name="(\w+)" value="([^"]*)"', body))
        key = f'confirm_{data["side"]}' if action == 'confirm' else action
        forms[key] = data
    return forms


def _post(client, setup, action, data):
    """Send a button and return the flashed messages."""
    response = client.post(_url(setup, action), data=data)
    assert response.status_code == 302, response.status_code
    with client.session_transaction() as session:
        flashes = session.pop('_flashes', [])
    return ' '.join(str(message) for _, message in flashes)


def _session(setup):
    return repository.find_open_session_for_match(setup.match_id)


def _latest(setup):
    session_id, _ = repository.get_session_revisions([setup.match_id])[
        setup.match_id
    ]
    return repository.find_session(session_id)


def _actions(setup):
    return [event for event, _, _ in _audit(setup)]


def _veto(setup):
    _start(setup)


def _ready_check(setup):
    _start(setup)
    _finish_veto(setup)


def _failed(setup):
    _force(
        _queue(setup),
        state=Tmt2State.FAILED,
        problem=Tmt2Problem.NO_SERVER,
        last_error='TMT2 is not reachable.',
        attempts=5,
        alerted_at=NOW,
    )


def _live(setup):
    _assigned(
        setup,
        Tmt2State.LIVE,
        live_at=NOW,
        maps=(
            SeriesMap(
                map_name='de_nuke', score_a=13, score_b=9, state='FINISHED'
            ),
            SeriesMap(
                map_name='de_inferno', score_a=7, score_b=5, state='LIVE'
            ),
            SeriesMap(map_name='de_mirage', score_a=0, score_b=0, state='NEXT'),
        ),
    )


def _problem(problem, **changes):
    def _wrapper(setup):
        _assigned(setup, Tmt2State.NEEDS_ORGA, problem=problem, **changes)

    return _wrapper


@pytest.mark.parametrize(
    ('arrange', 'buttons'),
    [
        (_veto, {'take_over', 'restart_veto'}),
        (
            _ready_check,
            {'confirm_a', 'confirm_b', 'take_over', 'restart_veto'},
        ),
        (_queue, {'take_over', 'restart_veto'}),
        (_assigned, {'take_over', 'release', 'restart_veto'}),
        (_live, {'take_over', 'release'}),
        (_failed, {'retry', 'take_over', 'restart_veto'}),
        (
            _problem(Tmt2Problem.STOPPED),
            {'retry', 'take_over', 'restart_veto'},
        ),
        (_problem(Tmt2Problem.LOCKED), {'retry', 'take_over'}),
        (_problem(Tmt2Problem.REFUSED), {'retry', 'take_over'}),
        (_problem(Tmt2Problem.ALREADY_DECIDED), {'dismiss'}),
        (
            _problem(Tmt2Problem.UNCLEAR_RESULT, maps=UNCLEAR_MAPS),
            {'accept_maps_score'},
        ),
    ],
)
def test_only_the_buttons_of_the_state_are_shown(
    match, client, arrange, buttons
):
    setup = match(best_of=3, tmt2_series_score=SeriesScore.ROUNDS)
    arrange(setup)

    assert set(_forms(client, setup)) == buttons
    assert PASSWORD not in _block(_page(client, setup))


def test_live_block_shows_the_facts(match, client):
    setup = match(best_of=3)
    _live(setup)

    block = _block(_page(client, setup))

    assert 'Live, map 2 of 3 (Inferno, 7 : 5)' in block
    assert '<dd>127.0.0.1:27015</dd>' in block
    assert 'match running since' in block
    assert ': Team A<br>' in block
    assert 'connect ' not in block
    assert 'Open the match in TMT2' not in block  # simulator
    assert "return confirm('Release the server? This ends the game" in block


def test_failed_block_names_the_cause(match, client):
    setup = match()
    _failed(setup)

    block = _block(_page(client, setup))

    assert 'No server could be assigned.' in block
    assert 'TMT2 is not reachable.' in block
    assert 'Attempts: 5, since' in block


def test_unclear_block_shows_maps_and_rounds(match, client):
    setup = match(best_of=3, tmt2_series_score=SeriesScore.ROUNDS)
    _assigned(
        setup,
        Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.UNCLEAR_RESULT,
        maps=UNCLEAR_MAPS,
    )

    block = _block(_page(client, setup))

    assert 'With 29 : 35 the wrong team would advance' in block
    assert 'Enter 2 : 1 by maps' in block
    assert '<td><b>2</b></td>' in block
    assert '<td><b>35</b></td>' in block


def test_paused_tournament_offers_no_new_start(match, client):
    setup = match()
    _failed(setup)
    _set_status(setup, TournamentStatus.PAUSED)

    assert set(_forms(client, setup)) == {'take_over'}


def test_players_and_guests_get_no_block(match, make_client, gv_app, users):
    setup = match()
    _queue(setup)

    for user_id in (setup.captain[A].id, None):
        viewer = make_client(gv_app, user_id=user_id)
        page_html = _page(viewer, setup)
        assert 'orga-server' not in page_html
        assert '/orga/server/' not in page_html


def test_confirm_for_both_sides_queues_once(match, client):
    setup = match()
    _ready_check(setup)
    old = _forms(client, setup)['confirm_a']

    assert 'done' in _post(client, setup, 'confirm', old)
    assert STALE in _post(client, setup, 'confirm', old)
    assert _actions(setup).count('tmt2-ready-confirmed') == 1

    _post(client, setup, 'confirm', _forms(client, setup)['confirm_b'])

    assert _session(setup).state == Tmt2State.WAITING
    assert _actions(setup).count('tmt2-ready-confirmed') == 2


def test_release_is_audited(match, client, orga):
    setup = match()
    _assigned(setup)
    data = _forms(client, setup)['release']

    message = _post(client, setup, 'release', data)

    assert 'The server is released' in message
    session = _session(setup)
    assert session.state == Tmt2State.READY_CHECK
    assert session.release_pending
    assert [
        initiator
        for event, initiator, _ in _audit(setup)
        if event == 'tmt2-release'
    ] == [orga.id]

    assert STALE in _post(client, setup, 'release', data)
    assert _actions(setup).count('tmt2-release') == 1


def test_second_restart_does_not_restart_again(match, client):
    setup = match()
    _failed(setup)
    data = _forms(client, setup)['restart_veto']

    _post(client, setup, 'restart_veto', data)
    restarted = _session(setup)
    message = _post(client, setup, 'restart_veto', data)

    assert restarted.state == Tmt2State.VETO
    assert STALE in message
    assert _session(setup).step_deadline == restarted.step_deadline
    assert _actions(setup).count('tmt2-restart-veto') == 1


def test_retry_queues_again(match, client):
    setup = match()
    _failed(setup)
    data = _forms(client, setup)['retry']

    _post(client, setup, 'retry', data)

    assert _session(setup).state == Tmt2State.WAITING
    assert STALE in _post(client, setup, 'retry', data)
    assert _actions(setup).count('tmt2-retry') == 1


def test_take_over_says_what_happens_next(match, client):
    setup = match()
    _assigned(setup)
    data = _forms(client, setup)['take_over']

    message = _post(client, setup, 'take_over', data)

    assert 'The match is yours now.' in message
    assert 'a running game is not ended' in message
    assert _session(setup) is None
    assert not _latest(setup).release_pending
    assert NO_SESSION in _post(client, setup, 'take_over', data)
    assert _actions(setup).count('tmt2-take-over') == 1


def test_dismiss_closes_the_notice(match, client):
    setup = match()
    _assigned(setup, Tmt2State.NEEDS_ORGA, problem=Tmt2Problem.ALREADY_DECIDED)
    data = _forms(client, setup)['dismiss']

    _post(client, setup, 'dismiss', data)

    assert _session(setup) is None
    assert NO_SESSION in _post(client, setup, 'dismiss', data)
    assert _actions(setup).count('tmt2-dismiss') == 1


def test_accept_maps_score_needs_no_comment(match, client, orga):
    setup = match(best_of=3, tmt2_series_score=SeriesScore.ROUNDS)
    _assigned(
        setup,
        Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.UNCLEAR_RESULT,
        maps=UNCLEAR_MAPS,
    )
    data = _forms(client, setup)['accept_maps_score']
    assert set(data) == {'csrf_token', 'mark'}

    _post(client, setup, 'accept_maps_score', data)

    confirmed = tournament_repository.find_match_fresh(setup.match_id)
    assert confirmed.confirmed_by == orga.id
    contestants = tournament_repository.get_contestants_for_match(
        setup.match_id
    )
    assert sorted(c.score for c in contestants) == [1, 2]
    assert _session(setup) is None
    assert NO_SESSION in _post(client, setup, 'accept_maps_score', data)


def _with_own_token(client, data, user):
    """Give the client a valid token of its own user, so that only the
    authority check can refuse.
    """
    token = 'a' * 43
    with client.session_transaction() as session:
        session[READINESS_CSRF_SESSION_KEY] = {
            'user_id': str(user.id),
            'token': token,
        }
    return data | {'csrf_token': token}


def test_foreign_orga_is_refused(
    match, client, make_client, gv_app, foreign_orga
):
    setup = match()
    _assigned(setup)
    other = match()
    tournament_orga_service.assign_orga(
        other.tournament_id, foreign_orga.id, foreign_orga.id
    ).unwrap()
    before = _session(setup)
    intruder = make_client(gv_app, user_id=foreign_orga.id)
    data = _with_own_token(
        intruder, _forms(client, setup)['release'], foreign_orga
    )

    response = intruder.post(_url(setup, 'release'), data=data)

    assert response.status_code == 403
    assert 'orga-server' not in _page(intruder, setup)
    assert _session(setup) == before
    assert 'tmt2-release' not in _actions(setup)


@pytest.mark.parametrize('who', ['captain', 'guest'])
def test_players_and_guests_may_not_act(
    match, client, make_client, gv_app, who
):
    setup = match()
    _assigned(setup)
    user = setup.captain[B]
    before = _session(setup)
    sender = make_client(gv_app, user_id=user.id if who == 'captain' else None)
    data = _with_own_token(sender, _forms(client, setup)['release'], user)

    response = sender.post(_url(setup, 'release'), data=data)

    if who == 'captain':
        assert response.status_code == 403
    else:
        assert response.status_code in (302, 401, 403)
    assert _session(setup) == before
    assert 'tmt2-release' not in _actions(setup)


def test_bad_token_and_unknown_action_are_refused(match, client):
    setup = match()
    _assigned(setup)
    data = _forms(client, setup)['release']
    before = _session(setup)

    assert client.post(_url(setup, 'destroy'), data=data).status_code == 404
    response = client.post(
        _url(setup, 'release'), data=data | {'csrf_token': 'x'}
    )

    assert response.status_code == 403
    assert _session(setup) == before


def test_mark_of_another_match_reaches_nothing(match, client):
    setup = match()
    _assigned(setup)
    other = match()
    _assigned(other)
    before = _session(setup), _session(other)
    foreign = _forms(client, other)['release']

    message = _post(client, setup, 'release', foreign)

    assert STALE in message
    assert (_session(setup), _session(other)) == before


def test_tmt_link_only_for_a_real_match(match, settings, monkeypatch):
    setup = match()
    _assigned(setup, tmt_match_id='abc/1')
    session = _session(setup)
    monkeypatch.setattr(
        repository,
        'find_settings',
        lambda party_id: replace(settings, base_url='http://tmt2.test:8080/'),
    )

    assert server_views._tmt_url(session) is None
    assert (
        server_views._tmt_url(replace(session, mode=Tmt2Mode.TMT2))
        == 'http://tmt2.test:8080/matches/abc%2F1'
    )
