"""
tests.integration.blueprints.site.genial_verplant.test_tournament_live
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from contextlib import contextmanager
from html import unescape
import re
from urllib.parse import urlencode
from uuid import uuid4

from flask import template_rendered
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_live_service,
    tournament_match_service,
    tournament_orga_service,
    tournament_participant_service,
    tournament_service,
)
from byceps.services.lan_tournament.models import (
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.match_ruling import RulingKind
from byceps.services.party.models import PartyID

from tests.helpers import log_in_user

from .conftest import (
    _confirm,
    _contestants,
    _create,
    _generate,
    _matches,
    _ok,
    _playable,
    _status,
    BASE,
    SEC_FETCH_SITE,
)


STATE = re.compile(r'[0-9a-f]{32}')

# At most this many queries per check, as a logged-in player.
QUERY_BUDGET = 14

# (page, client, path, path of the check)
# fmt: off
PAGES = [
    ('view_match', 'player', lambda d: f'/matches/{d.waiting.id}', lambda d: f'/matches/{d.waiting.id}/live'),
    ('view_match-anonymous', 'anonymous', lambda d: f'/matches/{d.played.id}', lambda d: f'/matches/{d.played.id}/live'),
    ('view_match-team', 'player', lambda d: f'/matches/{d.playoff_match.id}', lambda d: f'/matches/{d.playoff_match.id}/live'),
    ('view_match-ffa', 'player', lambda d: f'/matches/{d.ffa_open.id}', lambda d: f'/matches/{d.ffa_open.id}/live'),
    ('matches', 'player', lambda d: f'/{d.single.id}/matches', lambda d: f'/{d.single.id}/live'),
    ('matches-ffa', 'anonymous', lambda d: f'/{d.ffa.id}/matches', lambda d: f'/{d.ffa.id}/live'),
    ('bracket', 'player', lambda d: f'/{d.double.id}/bracket', lambda d: f'/{d.double.id}/live'),
    ('bracket-playoffs', 'player', lambda d: f'/{d.groups_two.id}/bracket', lambda d: f'/{d.groups_two.id}/live'),
    ('highscore', 'player', lambda d: f'/{d.highscore.id}/highscore', lambda d: f'/{d.highscore.id}/live'),
    ('view', 'player', lambda d: f'/{d.single.id}', lambda d: f'/mine/live?tournament_id={d.single.id}'),
    ('view-teams', 'player', lambda d: f'/{d.teams.id}', lambda d: f'/mine/live?tournament_id={d.teams.id}'),
    ('view-orga', 'orga', lambda d: f'/{d.single.id}', lambda d: f'/{d.single.id}/live'),
    ('index', 'player', lambda d: '/', lambda d: '/mine/live'),
    ('my_tournaments', 'player', lambda d: '/mine', lambda d: '/mine/live'),
]
# fmt: on


@contextmanager
def _captured(app):
    """Collect the context of every rendered template."""
    contexts = []

    def record(sender, template, context, **extra):
        contexts.append((template.name, context))

    template_rendered.connect(record, app)
    try:
        yield contexts
    finally:
        template_rendered.disconnect(record, app)


@contextmanager
def _statements():
    """Collect the SQL statements of all engines."""
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(Engine, 'before_cursor_execute', record)
    try:
        yield statements
    finally:
        event.remove(Engine, 'before_cursor_execute', record)


def _get_page(app, client, path, **kwargs):
    """Return the response and the context of the page's template."""
    with _captured(app) as contexts:
        response = client.get(f'{BASE}{path}', **kwargs)
    assert response.status_code == 200, path
    # The page is rendered first; it includes the layout.
    return response, contexts[0][1]


def _running(party, name, users):
    """Return a running single elimination; the users need no tickets."""
    tournament = _create(
        party,
        name,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=(
            EliminationMode.SINGLE_ELIMINATION
            if len(users) < 4
            else EliminationMode.DOUBLE_ELIMINATION
        ),
        max_players=8,
    )
    _status(tournament, TournamentStatus.REGISTRATION_OPEN)
    for user in users:
        _ok(
            tournament_participant_service.admin_add_participant(
                tournament.id, user.id
            )
        )
    _status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    _generate(tournament, users[0])
    _status(tournament, TournamentStatus.ONGOING)
    return tournament


def _state_of(client, url):
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    return response.get_json()['state']


@pytest.mark.parametrize(
    'path',
    [
        lambda d: f'/matches/{d.waiting.id}/live',
        lambda d: f'/{d.single.id}/live',
        lambda d: '/mine/live',
        lambda d: f'/mine/live?tournament_id={d.single.id}',
    ],
    ids=['match', 'tournament', 'own', 'own-in-tournament'],
)
def test_check_answers_only_the_state(lan, path):
    response = lan.clients['player'].get(f'{BASE}{path(lan)}')

    assert response.status_code == 200
    assert response.mimetype == 'application/json'
    assert list(response.get_json()) == ['state']
    assert STATE.fullmatch(response.get_json()['state'])
    assert response.headers['Cache-Control'] == 'private, no-store'


def test_static_rule_of_the_own_check_wins(gv_app):
    adapter = gv_app.url_map.bind('gv-kontur.test')

    endpoint, _ = adapter.match(f'{BASE}/mine/live')

    assert endpoint == 'lan_tournament.own_live_state'


@pytest.mark.parametrize('match_id', ['nonsense', str(uuid4())])
def test_check_of_no_match_is_not_found(lan, match_id):
    client = lan.clients['player']

    assert client.get(f'{BASE}/matches/{match_id}/live').status_code == 404


@pytest.mark.parametrize('tournament_id', ['nonsense', str(uuid4())])
@pytest.mark.parametrize(
    'path', ['/{}/live', '/mine/live?tournament_id={}'], ids=['all', 'own']
)
def test_check_of_no_tournament_is_not_found(lan, path, tournament_id):
    url = f'{BASE}{path.format(tournament_id)}'

    assert lan.clients['player'].get(url).status_code == 404


def test_own_check_with_an_empty_tournament_is_not_found(lan):
    url = f'{BASE}/mine/live?tournament_id='

    assert lan.clients['player'].get(url).status_code == 404


@pytest.fixture(scope='module')
def other_party(lan, make_party, brand):
    """A running tournament of another party."""
    party = make_party(brand, PartyID('gv-live-other'), 'Other Party')
    tournament = _running(party, 'Live Other Party', [lan.captain, lan.orga])

    yield tournament, _matches(tournament)[0]

    db.session.rollback()
    tournament_service.delete_tournament(tournament.id)


@pytest.fixture(scope='module')
def draft(lan, gv_party):
    """A draft that already has a match, as a reset one can."""
    tournament = _running(gv_party, 'Live Draft', [lan.captain, lan.orga])
    match = _matches(tournament)[0]
    _set_status_directly(tournament.id, TournamentStatus.DRAFT)

    yield tournament, match

    db.session.rollback()
    tournament_service.delete_tournament(tournament.id)


def _set_status_directly(tournament_id, status):
    """Set a status that no transition leads to."""
    db.session.execute(
        db.text(
            'UPDATE lan_tournaments SET tournament_status = :status'
            ' WHERE id = :id'
        ),
        {'status': status.name, 'id': tournament_id},
    )
    db.session.commit()


@pytest.mark.parametrize('hidden', ['other_party', 'draft'])
@pytest.mark.parametrize('who', ['player', 'anonymous'])
def test_check_refuses_like_the_page(lan, request, hidden, who):
    tournament, match = request.getfixturevalue(hidden)
    client = lan.clients[who]

    for page, check in [
        (f'/matches/{match.id}', f'/matches/{match.id}/live'),
        (f'/{tournament.id}', f'/{tournament.id}/live'),
    ]:
        assert client.get(f'{BASE}{page}').status_code == 404, page
        assert client.get(f'{BASE}{check}').status_code == 404, check


@pytest.mark.parametrize('hidden', ['other_party', 'draft'])
def test_own_check_of_a_hidden_tournament_is_not_found(lan, request, hidden):
    tournament, _ = request.getfixturevalue(hidden)
    url = f'{BASE}/mine/live?tournament_id={tournament.id}'

    assert lan.clients['player'].get(url).status_code == 404


@pytest.mark.parametrize('query', ['', '?tournament_id=nonsense'])
def test_own_check_without_login_answers_401(lan, query):
    response = lan.clients['anonymous'].get(f'{BASE}/mine/live{query}')

    assert response.status_code == 401
    assert response.mimetype == 'application/json'
    assert response.get_json() == {}
    assert 'Location' not in response.headers
    assert response.headers['Cache-Control'] == 'private, no-store'


@pytest.fixture(scope='module')
def larger(lan, gv_party, make_user):
    """Two running tournaments that differ in size only."""
    users = [lan.captain] + [make_user() for _ in range(7)]
    tournaments = [
        _running(gv_party, f'Live Size {size}', users[:size]) for size in (4, 8)
    ]

    yield tournaments

    db.session.rollback()
    for tournament in tournaments:
        tournament_service.delete_tournament(tournament.id)


def test_check_query_count_is_small_and_constant(lan, larger):
    client = lan.clients['player']

    def count(path):
        with _statements() as statements:
            _state_of(client, f'{BASE}{path}')
        return len(statements)

    def counts(tournament):
        return {
            'match': count(f'/matches/{_playable(tournament)[0].id}/live'),
            'tournament': count(f'/{tournament.id}/live'),
            'own': count(f'/mine/live?tournament_id={tournament.id}'),
        }

    # The first request may do work that later ones find cached.
    count('/mine/live')
    small, large = [counts(tournament) for tournament in larger]

    assert small == large
    assert max(small.values()) <= QUERY_BUDGET, small
    assert count('/mine/live') <= QUERY_BUDGET


def test_check_writes_nothing(lan):
    client = lan.clients['player']
    paths = [check(lan) for _, who, _, check in PAGES if who == 'player']
    # The first request may do work that later ones find cached.
    _state_of(client, f'{BASE}{paths[0]}')

    with _statements() as statements:
        for path in paths:
            _state_of(client, f'{BASE}{path}')

    assert statements
    assert [
        s for s in statements if not s.lstrip().upper().startswith('SELECT')
    ] == []


@pytest.mark.parametrize(
    ('who', 'path', 'check'),
    [page[1:] for page in PAGES],
    ids=[page[0] for page in PAGES],
)
def test_page_context_carries_the_state_of_its_check(
    lan, gv_app, who, path, check
):
    client = lan.clients[who]

    _, context = _get_page(gv_app, client, path(lan))
    live_check = context['live_check']

    assert live_check['url'] == f'{BASE}{check(lan)}'
    assert live_check['state'] == _state_of(client, live_check['url'])
    assert live_check['held'] is False
    assert live_check['page_url'].startswith(BASE)


def test_ended_tournament_and_anonymous_tournament_page_have_no_check(
    lan, gv_app, gv_party, make_user
):
    player = lan.clients['player']
    anonymous = lan.clients['anonymous']

    for path in (f'/{lan.single.id}', '/'):
        _, context = _get_page(gv_app, anonymous, path)
        assert context.get('live_check') is None, path

    ended = _running(gv_party, 'Live Ended', [lan.captain, make_user()])
    highscore = _create(
        gv_party,
        'Live Ended Highscore',
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
    )
    try:
        for tournament in (ended, highscore):
            _ok(
                tournament_orga_service.assign_orga(
                    tournament.id, lan.orga.id, lan.orga.id
                )
            )
        match = _matches(ended)[0]
        _confirm(match, lan.captain)
        _status(highscore, TournamentStatus.REGISTRATION_OPEN)
        _status(highscore, TournamentStatus.CANCELLED)
        assert (
            tournament_service.find_tournament(ended.id).tournament_status
            is TournamentStatus.COMPLETED
        )

        for path in (
            f'/{ended.id}',
            f'/{ended.id}/matches',
            f'/{ended.id}/bracket',
            f'/{highscore.id}/highscore',
        ):
            _, context = _get_page(gv_app, player, path)
            assert context['live_check'] is None, path

        _, context = _get_page(gv_app, lan.clients['orga'], f'/{ended.id}')
        assert context['live_check'] is None

        # Comments and disputes go on.
        _, context = _get_page(gv_app, player, f'/matches/{match.id}')
        assert context['live_check']['state']
    finally:
        db.session.rollback()
        tournament_service.delete_tournament(ended.id)
        tournament_service.delete_tournament(highscore.id)


def test_refused_form_holds_the_page(lan, gv_app):
    client = lan.clients['player']

    with _captured(gv_app) as contexts:
        response = client.post(
            f'{BASE}/{lan.highscore.id}/highscore/submit',
            data={'score': 'nonsense'},
            headers=SEC_FETCH_SITE,
        )

    assert response.status_code == 200
    live_check = contexts[0][1]['live_check']
    assert live_check['held'] is True
    assert live_check['page_url'] == f'{BASE}/{lan.highscore.id}/highscore'
    assert live_check['url'] == f'{BASE}/{lan.highscore.id}/live'


def test_refused_match_form_holds_the_page(lan, gv_app):
    client = lan.clients['orga']

    with _captured(gv_app) as contexts:
        response = client.post(
            f'{BASE}/orga/matches/{lan.waiting.id}/decide',
            data={'kind': RulingKind.RANDOM_DEFWIN.value},
            headers=SEC_FETCH_SITE,
        )

    assert response.status_code == 200
    live_check = contexts[0][1]['live_check']
    assert live_check['held'] is True
    assert live_check['page_url'] == f'{BASE}/matches/{lan.waiting.id}'
    assert live_check['url'] == f'{BASE}/matches/{lan.waiting.id}/live'


@pytest.mark.parametrize(
    ('function', 'path'),
    [
        ('get_match_state', lambda d: f'/matches/{d.waiting.id}'),
        ('get_tournament_state', lambda d: f'/{d.single.id}/matches'),
        ('get_tournament_state', lambda d: f'/{d.single.id}/bracket'),
        ('get_tournament_state', lambda d: f'/{d.highscore.id}/highscore'),
        ('get_own_state', lambda d: f'/{d.single.id}'),
        ('get_own_state', lambda d: '/'),
        ('get_own_state', lambda d: '/mine'),
    ],
    ids=[
        'view_match',
        'matches',
        'bracket',
        'highscore',
        'view',
        'index',
        'my_tournaments',
    ],
)
def test_state_is_read_before_the_data(
    lan, gv_app, monkeypatch, function, path
):
    original = getattr(tournament_live_service, function)
    events = []

    def read_state(*args):
        events.append('state')
        state = original(*args)
        events.append('read')
        return state

    monkeypatch.setattr(tournament_live_service, function, read_state)
    with _statements() as statements:

        def mark(conn, cursor, statement, parameters, context, executemany):
            if events[-1:] != ['state']:
                events.append(statement)

        event.listen(Engine, 'before_cursor_execute', mark)
        try:
            _get_page(gv_app, lan.clients['player'], path(lan))
        finally:
            event.remove(Engine, 'before_cursor_execute', mark)

    assert statements
    before = ' '.join(events[: events.index('state')])
    for table in (
        'lan_tournament_match_contestants',
        'lan_tournament_match_comments',
        'lan_tournament_score_submissions',
        'lan_tournament_participants',
    ):
        assert table not in before, table


def test_match_changed_while_the_state_is_read_is_shown(
    lan, gv_app, gv_party, make_user, monkeypatch
):
    tournament = _running(
        gv_party, 'Live Race', [make_user() for _ in range(2)]
    )
    match = _playable(tournament)[0]
    original = tournament_live_service.get_match_state

    def confirm_first(*args):
        _ok(
            tournament_match_service.admin_set_and_confirm_match(
                match.id,
                lan.orga.id,
                {
                    c.participant_id: score
                    for c, score in zip(
                        _contestants(match), (2, 1), strict=True
                    )
                },
            )
        )
        return original(*args)

    monkeypatch.setattr(
        tournament_live_service, 'get_match_state', confirm_first
    )
    try:
        _, context = _get_page(
            gv_app, lan.clients['anonymous'], f'/matches/{match.id}'
        )

        assert context['match'].confirmed_by == lan.orga.id
    finally:
        db.session.rollback()
        tournament_service.delete_tournament(tournament.id)


def _refused_score(lan):
    fields = {
        f'score_{c.participant_id}': '2' for c in _contestants(lan.waiting)
    }
    return (
        lan.waiting,
        'confirm_with_scores',
        fields | {'comment': 'A long text of the orga.'},
    )


def _refused_placements(lan):
    fields = {
        f'placement_{c.participant_id}': '1' for c in _contestants(lan.ffa_open)
    }
    return lan.ffa_open, 'submit_ffa_result', fields


@pytest.mark.parametrize('refused', [_refused_score, _refused_placements])
def test_kept_orga_input_holds_the_page(lan, refused):
    client = lan.clients['orga']
    match, action, fields = refused(lan)
    path = f'{BASE}/matches/{match.id}'

    response = client.post(
        f'{BASE}/orga/matches/{match.id}/{action}',
        data=fields,
        headers=SEC_FETCH_SITE,
    )
    assert response.status_code == 302
    html = client.get(response.location).get_data(as_text=True)

    name, value = next(iter(fields.items()))
    kept = (
        f'name="{name}"[^>]*value="{value}"'
        if name.startswith('score_')
        else f'name="{name}"((?!</select>).)*<option value="{value}" selected'
    )
    assert re.search(kept, html, re.S)
    attributes, _ = _notice(html)
    assert 'held' in attributes
    assert attributes['page-url'] == path

    attributes, _ = _notice(client.get(path).get_data(as_text=True))
    assert 'held' not in attributes


@pytest.mark.parametrize(
    'path',
    [lambda t: f'/{t.id}', lambda t: '/'],
    ids=['view', 'index'],
)
def test_status_change_reaches_a_user_who_does_not_take_part(
    lan, gv_app, gv_party, make_user, reader, path
):
    _, client = reader
    tournament = _running(
        gv_party, f'Live Watch {uuid4()}', [make_user() for _ in range(2)]
    )
    try:
        _, context = _get_page(gv_app, client, path(tournament))
        url = context['live_check']['url']
        before = context['live_check']['state']
        assert _state_of(client, url) == before

        _status(tournament, TournamentStatus.PAUSED)

        assert _state_of(client, url) != before
    finally:
        db.session.rollback()
        tournament_service.delete_tournament(tournament.id)


def test_result_reaches_the_orga_on_the_tournament_page(
    lan, gv_app, gv_party, make_user
):
    client = lan.clients['orga']
    tournament = _running(
        gv_party, 'Live Orga Count', [make_user() for _ in range(4)]
    )
    try:
        _ok(
            tournament_orga_service.assign_orga(
                tournament.id, lan.orga.id, lan.orga.id
            )
        )
        _, context = _get_page(gv_app, client, f'/{tournament.id}')
        url = context['live_check']['url']
        before = context['live_check']['state']

        _confirm(_playable(tournament)[0], lan.orga)

        assert _state_of(client, url) != before
    finally:
        db.session.rollback()
        tournament_service.delete_tournament(tournament.id)


def test_status_changed_while_the_state_is_read_is_shown(
    lan, gv_app, gv_party, make_user, reader, monkeypatch
):
    _, client = reader
    tournament = _running(
        gv_party, 'Live Status Race', [make_user() for _ in range(2)]
    )
    original = tournament_live_service.get_own_state

    def pause_first(*args):
        _status(tournament, TournamentStatus.PAUSED)
        return original(*args)

    monkeypatch.setattr(tournament_live_service, 'get_own_state', pause_first)
    try:
        _, context = _get_page(gv_app, client, f'/{tournament.id}')

        assert (
            context['tournament'].tournament_status is TournamentStatus.PAUSED
        )
    finally:
        db.session.rollback()
        tournament_service.delete_tournament(tournament.id)


# Values of the attributes of the notice bar.
NOTICE = re.compile(
    r'<div class="lt-live" data-lt-live ([^>]*)>(.*?)</div>', re.S
)
SCRIPT = 'behavior/lan_tournament_live.js'


def _notice(html):
    """Return the attributes and the body of the one notice bar."""
    assert len(re.findall(r'data-lt-live[ >]', html)) == 1
    assert html.count(SCRIPT) == 1
    attributes, body = NOTICE.search(html).groups()
    return dict(re.findall(r'data-([a-z-]+)(?:="([^"]*)")?', attributes)), body


@pytest.mark.parametrize(
    ('who', 'path', 'check'),
    [page[1:] for page in PAGES],
    ids=[page[0] for page in PAGES],
)
def test_page_carries_the_state_of_its_check(lan, who, path, check):
    client = lan.clients[who]

    response = client.get(f'{BASE}{path(lan)}')
    attributes, body = _notice(response.get_data(as_text=True))
    url = unescape(attributes['url'])

    assert url == f'{BASE}{check(lan)}'
    assert attributes['state'] == _state_of(client, url)
    # Only a held page needs its GET URL.
    assert 'held' not in attributes
    assert 'page-url' not in attributes
    assert re.search(
        r'<p role="status" data-lt-live-text data-text="[^"]+"></p>', body
    )
    assert re.search(r'<button type="button"[^>]* hidden>', body)


@pytest.mark.parametrize(
    ('who', 'path'),
    [page[1:3] for page in PAGES],
    ids=[page[0] for page in PAGES],
)
def test_scripts_of_the_page_can_start_again(lan, who, path):
    """Without the mark, the page reloads instead of swapping its content."""
    html = lan.clients[who].get(f'{BASE}{path(lan)}').get_data(as_text=True)

    scripts = re.findall(r'<script\b[^>]*\bsrc=[^>]*>', html)

    assert len(scripts) >= 7
    assert [tag for tag in scripts if 'data-lt-swap' not in tag] == []


@pytest.mark.parametrize(
    ('who', 'path'),
    [
        ('anonymous', lambda d: f'/{d.single.id}'),
        ('anonymous', lambda d: '/'),
        ('player', lambda d: f'/{d.teams.id}/teams'),
        ('player', lambda d: '/requests'),
    ],
    ids=['anonymous-view', 'anonymous-index', 'teams', 'requests'],
)
def test_page_without_check_has_no_notice(lan, who, path):
    response = lan.clients[who].get(f'{BASE}{path(lan)}')

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'data-lt-live' not in html
    assert SCRIPT not in html


def test_ended_tournament_page_has_no_notice(lan, gv_party, make_user):
    ended = _running(gv_party, 'Live Ended Page', [lan.captain, make_user()])
    try:
        _confirm(_matches(ended)[0], lan.captain)

        for path in ('', '/matches', '/bracket'):
            response = lan.clients['player'].get(f'{BASE}/{ended.id}{path}')

            assert response.status_code == 200, path
            assert SCRIPT not in response.get_data(as_text=True), path
    finally:
        db.session.rollback()
        tournament_service.delete_tournament(ended.id)


def test_refused_form_notice_is_held(lan):
    response = lan.clients['player'].post(
        f'{BASE}/{lan.highscore.id}/highscore/submit',
        data={'score': 'nonsense'},
        headers=SEC_FETCH_SITE,
    )

    assert response.status_code == 200
    attributes, _ = _notice(response.get_data(as_text=True))
    assert 'held' in attributes
    assert attributes['page-url'] == f'{BASE}/{lan.highscore.id}/highscore'


def test_notice_is_german(lan):
    response = lan.clients['player'].get(f'{BASE}/mine')

    attributes, body = _notice(response.get_data(as_text=True))
    assert 'data-text="Neuer Stand."' in body
    assert 'Seite aktualisieren</button>' in body


# A list of the orga dashboard, as its links name it.
DASHBOARD_RETURN = 'view=due&state=all&sort=urgency&page=2'


@pytest.mark.parametrize(
    ('sent', 'kept'),
    [
        (None, None),
        (DASHBOARD_RETURN, DASHBOARD_RETURN),
        # Only the rebuilt value gets into the URL: here the default list.
        ('https://evil.example/', 'view=due&state=all&sort=urgency&page=1'),
    ],
    ids=['without', 'dashboard', 'hostile'],
)
def test_held_match_page_keeps_the_way_back(lan, sent, kept):
    client = lan.clients['orga']
    match, action, fields = _refused_score(lan)
    path = f'{BASE}/matches/{match.id}'
    response = client.post(
        f'{BASE}/orga/matches/{match.id}/{action}',
        data=fields,
        headers=SEC_FETCH_SITE,
    )
    assert response.status_code == 302

    query = {} if sent is None else {'return': sent}
    html = client.get(path, query_string=query).get_data(as_text=True)

    attributes, _ = _notice(html)
    assert 'held' in attributes
    expected = path if kept is None else f'{path}?{urlencode({"return": kept})}'
    assert unescape(attributes['page-url']) == expected


def test_refused_decision_keeps_the_way_back(lan):
    path = f'{BASE}/matches/{lan.waiting.id}'

    response = lan.clients['orga'].post(
        f'{BASE}/orga/matches/{lan.waiting.id}/decide',
        query_string={'return': DASHBOARD_RETURN},
        data={'kind': RulingKind.RANDOM_DEFWIN.value},
        headers=SEC_FETCH_SITE,
    )

    assert response.status_code == 200
    attributes, _ = _notice(response.get_data(as_text=True))
    query = urlencode({'return': DASHBOARD_RETURN})
    assert unescape(attributes['page-url']) == f'{path}?{query}'


@pytest.fixture
def permanent(make_user, make_client, gv_app):
    """A client that stays logged in, as the login form offers."""
    user = make_user()
    log_in_user(user.id)
    client = make_client(gv_app, user_id=user.id)
    with client.session_transaction() as session:
        session.permanent = True
    return client


@pytest.mark.parametrize(
    ('path', 'status'),
    [
        (lambda d: f'/matches/{d.waiting.id}/live', 200),
        (lambda d: f'/{d.single.id}/live', 200),
        (lambda d: '/mine/live', 200),
        (lambda d: f'/mine/live?tournament_id={d.single.id}', 200),
        (lambda d: '/matches/nonsense/live', 404),
        (lambda d: f'/matches/{uuid4()}/live', 404),
        (lambda d: '/nonsense/live', 404),
        (lambda d: '/mine/live?tournament_id=nonsense', 404),
    ],
    ids=[
        'match',
        'tournament',
        'own',
        'own-in-tournament',
        'match-nonsense',
        'match-unknown',
        'tournament-nonsense',
        'own-nonsense',
    ],
)
def test_check_sends_no_session_cookie(lan, permanent, path, status):
    response = permanent.get(f'{BASE}{path(lan)}')

    assert response.status_code == status
    assert response.headers.getlist('Set-Cookie') == []


def test_refused_own_check_sends_no_session_cookie(permanent):
    with permanent.session_transaction() as session:
        session['user_auth_token'] = 'stale'

    response = permanent.get(f'{BASE}/mine/live')

    assert response.status_code == 401
    assert response.headers.getlist('Set-Cookie') == []


def test_late_check_answer_does_not_undo_a_logout(permanent):
    answer = permanent.get(f'{BASE}/mine/live')
    assert answer.status_code == 200
    response = permanent.post('/authentication/log_out', headers=SEC_FETCH_SITE)
    assert response.status_code == 302
    assert permanent.get(f'{BASE}/mine/live').status_code == 401

    # The answer of the check arrives only now.
    for cookie in answer.headers.getlist('Set-Cookie'):
        name, value = cookie.split(';')[0].split('=', 1)
        permanent.set_cookie(name, value, domain='gv-kontur.test')

    assert permanent.get(f'{BASE}/mine/live').status_code == 401


def test_page_still_renews_a_permanent_session(permanent):
    permanent.get(f'{BASE}/mine/live')

    response = permanent.get(f'{BASE}/mine')

    assert response.status_code == 200
    [cookie] = response.headers.getlist('Set-Cookie')
    assert cookie.startswith('session=')
    assert 'Expires=' in cookie
    with permanent.session_transaction() as session:
        assert session.permanent
