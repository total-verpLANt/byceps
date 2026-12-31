"""
tests.integration.services.lan_tournament.test_tmt2_live_scores
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811 -- imported fixtures

from contextlib import contextmanager
from datetime import datetime, UTC
import html
import json
import re
from types import SimpleNamespace
from uuid import uuid4

from flask_babel import force_locale, gettext
import pytest
from sqlalchemy import event, update
from sqlalchemy.engine import Engine

from byceps.database import db
from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as helpers,
    tournament_projector_service,
    tournament_projector_show_service as show_service,
    tournament_repository,
    tournament_service,
    tournament_tmt2_reconcile_service as reconcile_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.tmt2 import DbTmt2Session
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models.tmt2 import SeriesMap, Tmt2State
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID

from .test_tmt2_match_page import _app_for
from .test_tmt2_session_service import (
    _assigned,
    _finish_veto,
    _force,
    _queue,
    _session,
    _start,
    calls,  # noqa: F401
    clean_session,  # noqa: F401
    make_match,  # noqa: F401
    settings,  # noqa: F401
)

from tests.helpers import log_in_user


PASSWORD = 'pw-live-leak-77'
SERVER_IP = '10.99.88.77'
BASE = '/lan-tournaments'
BADGE = 'Live, Inferno 7 : 5'


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-live'), 'TMT2 live')


@pytest.fixture(scope='module')
def users(make_user):
    users = [make_user(f'Tmt2Live{i}') for i in range(6)]
    for user in users:
        log_in_user(user.id)
    return users


@pytest.fixture(scope='module')
def gv_app(database, make_site_app, party):
    yield from _app_for(
        make_site_app,
        party,
        SiteID('genial-verplant'),
        'tmt2-live-gv.acmecon.test',
    )


@pytest.fixture(scope='module')
def screen(party, users):
    return tournament_projector_service.create_screen(
        party.id, f'Live {uuid4().hex[:6]}', initiator_id=users[5].id
    ).unwrap()


@pytest.fixture(autouse=True)
def no_jobs(monkeypatch):
    monkeypatch.setattr(reconcile_service, 'ensure_tick', lambda party_id: None)


@pytest.fixture
def bracket_match(make_match):
    """A match of a single elimination bracket, both sides ready."""

    def _wrapper(**details):
        setup = make_match(**({'best_of': 3} | details))
        db.session.execute(
            update(DbTournament)
            .filter_by(id=setup.tournament_id)
            .values(
                elimination_mode='SINGLE_ELIMINATION',
                contestant_type='SOLO',
            )
        )
        db.session.execute(
            update(DbTournamentMatch)
            .filter_by(id=setup.match_id)
            .values(round=0, match_order=0)
        )
        db.session.commit()
        return setup

    return _wrapper


def _maps(rounds=(7, 5)):
    return (
        SeriesMap(map_name='de_nuke', score_a=13, score_b=9, state='FINISHED'),
        SeriesMap(
            map_name='de_inferno',
            score_a=rounds[0],
            score_b=rounds[1],
            state='LIVE',
        ),
        SeriesMap(map_name='de_mirage', score_a=0, score_b=0, state='NEXT'),
    )


def _live(setup, **changes):
    return _assigned(
        setup,
        Tmt2State.LIVE,
        **(
            {
                'maps': _maps(),
                'live_at': datetime(2026, 12, 30, 12, 0),
                'server_ip': SERVER_IP,
                'server_password': PASSWORD,
                'webhook_token_hash': 'a' * 64,
            }
            | changes
        ),
    )


def _swap_session_sides(session):
    """Let side A of the session be the second contestant of the match."""
    db.session.execute(
        update(DbTmt2Session)
        .filter_by(id=session.id)
        .values(
            contestant_a_id=session.contestant_b_id,
            contestant_b_id=session.contestant_a_id,
        )
    )
    db.session.commit()


def _get(make_client, app, url):
    response = make_client(app).get(url)
    assert response.status_code == 200
    return response


def _list_page(make_client, app, setup):
    url = f'{BASE}/{setup.tournament_id}/matches'
    return _get(make_client, app, url).get_data(as_text=True)


def _row(page):
    found = re.findall(
        r"<div class='match-row gv-fixture'>.*?</svg>", page, re.S
    )
    assert len(found) == 1
    return html.unescape(found[0])


def _row_score(page):
    found = re.search(r"<div class='match-score'>(.*?)</div>", _row(page), re.S)
    return ' '.join(found.group(1).split())


def _bracket_match(make_client, app, setup):
    url = f'{BASE}/{setup.tournament_id}/bracket'
    page = _get(make_client, app, url).get_data(as_text=True)
    found = re.search(
        r"<script[^>]*id='bracket-data'[^>]*>(.*?)</script>", page, re.S
    )
    (match,) = json.loads(found.group(1))['matches']
    return match, found.group(1)


def _german(app, msgid, **values):
    """Translate as the pages do, whatever the state of the catalogue."""
    with app.app_context(), force_locale('de'):
        return gettext(msgid, **values)


def _now_card(app, screen, setup):
    """Return the card and its mark, built as the screen builds them."""
    name = tournament_service.get_tournament(setup.tournament_id).name
    with app.app_context(), force_locale('de'):
        cards = [
            (card, card.live.map_status if card.live else None)
            for page in show_service.build_pages(screen, datetime.now(UTC))
            if page.kind == 'now'
            for card in page.body
            if card.tournament == name
        ]
    assert len(cards) == 1
    return cards[0]


def _card_html(make_client, app, screen, setup):
    name = tournament_service.get_tournament(setup.tournament_id).name
    payload = _get(
        make_client, app, f'{BASE}/screens/{screen.slug}/state'
    ).get_json()
    found = [
        card
        for page in payload['pages']
        if page['key'].startswith('now:')
        for card in re.split(r'(?=<div class="ltp-card)', page['html'])
        if name in card
    ]
    assert len(found) == 1
    return html.unescape(found[0])


def _numbers(card):
    return re.findall(r'<b>(\d+)</b>', card)


@pytest.mark.parametrize('swapped', [False, True])
def test_list_bracket_and_projector_show_the_same_score(
    bracket_match, make_client, gv_app, screen, swapped
):
    setup = bracket_match()
    session = _live(setup)
    if swapped:
        _swap_session_sides(session)
    contestants = tournament_repository.get_contestants_for_match(
        setup.match_id
    )
    session = _session(setup)
    left_is_a = contestants[0].id == session.contestant_a_id
    assert left_is_a != swapped

    maps, rounds = (1, 0), (7, 5)
    if swapped:
        maps, rounds = maps[::-1], rounds[::-1]
    label = f'Live, Inferno {rounds[0]} : {rounds[1]}'

    page = _list_page(make_client, gv_app, setup)
    assert _row_score(page) == f'{maps[0]} : {maps[1]}'
    assert f"<span class='readiness-badge live'>{label}</span>" in _row(page)

    match, _ = _bracket_match(make_client, gv_app, setup)
    assert match['live'] == {'label': label, 'scores': list(maps)}

    card, mark = _now_card(gv_app, screen, setup)
    assert mark == _german(
        gv_app,
        '%(map)s, maps %(score)s',
        map='Inferno',
        score=f'{maps[0]} : {maps[1]}',
    )
    # The projector lists its sides in an order of its own.
    ids = [c.id for c in sorted(contestants, key=lambda c: c.created_at)]
    expected = (7, 5) if ids[0] == session.contestant_a_id else (5, 7)
    assert card.live.rounds == expected
    html_card = _card_html(make_client, gv_app, screen, setup)
    assert 'ltp-card live' in html_card
    assert _numbers(html_card) == [str(n) for n in expected]


def test_a_changed_score_reaches_the_screen_and_the_state_value(
    bracket_match, make_client, gv_app, screen
):
    setup = bracket_match()
    _live(setup)
    state_url = f'{BASE}/matches/{setup.match_id}/live'
    before = _get(make_client, gv_app, state_url).get_data(as_text=True)
    first = _numbers(_card_html(make_client, gv_app, screen, setup))

    _force(_session(setup), maps=_maps((8, 5)))

    second = _numbers(_card_html(make_client, gv_app, screen, setup))
    assert sorted(first) == ['5', '7']
    assert sorted(second) == ['5', '8']
    assert _get(make_client, gv_app, state_url).get_data(as_text=True) != before
    page = _list_page(make_client, gv_app, setup)
    assert 'Inferno 8 : 5' in page or 'Inferno 5 : 8' in page


def test_single_map_shows_its_rounds_as_the_score(
    bracket_match, make_client, gv_app, screen
):
    setup = bracket_match(best_of=1)
    _live(setup, maps=_maps()[1:2])

    assert _row_score(_list_page(make_client, gv_app, setup)) == '7 : 5'
    match, _ = _bracket_match(make_client, gv_app, setup)
    assert match['live']['scores'] == [7, 5]
    card, mark = _now_card(gv_app, screen, setup)
    assert mark == 'Inferno'
    assert card.live.rounds in ((7, 5), (5, 7))


@pytest.mark.parametrize(
    ('prepare', 'label', 'badge_class'),
    [
        (_start, 'Map veto', 'readiness-badge--both'),
        (_queue, 'Waiting for a server', 'readiness-badge--wait'),
    ],
)
def test_veto_and_queue_are_named_without_a_score(
    bracket_match, make_client, gv_app, screen, prepare, label, badge_class
):
    setup = bracket_match()
    prepare(setup)

    label = _german(gv_app, label)
    page = _list_page(make_client, gv_app, setup)
    assert f"<span class='readiness-badge {badge_class}'>{label}</span>" in (
        _row(page)
    )
    assert _row_score(page) == '– : –'
    match, _ = _bracket_match(make_client, gv_app, setup)
    assert 'live' not in match
    card = _card_html(make_client, gv_app, screen, setup)
    assert f'<span class="ltp-mk">{label}</span>' in card
    assert 'ltp-card live' not in card
    assert '<em>' in card


def test_ready_check_keeps_the_readiness(bracket_match, make_client, gv_app):
    setup = bracket_match()
    _start(setup)
    _finish_veto(setup)

    row = _row(_list_page(make_client, gv_app, setup))

    assert 'readiness-badge--both' in row
    assert _german(gv_app, 'Map veto') not in row


def test_confirmed_match_shows_its_own_result(
    bracket_match, make_client, gv_app, users
):
    setup = bracket_match()
    _live(setup)
    contestants = tournament_repository.get_contestants_for_match(
        setup.match_id
    )
    for contestant, score in zip(contestants, (2, 1), strict=True):
        db.session.execute(
            update(DbTournamentMatchToContestant)
            .filter_by(id=contestant.id)
            .values(score=score)
        )
    db.session.execute(
        update(DbTournamentMatch)
        .filter_by(id=setup.match_id)
        .values(
            confirmed_by=users[5].id,
            confirmed_at=datetime(2026, 12, 30, 13, 0),
        )
    )
    db.session.commit()

    page = _list_page(make_client, gv_app, setup)
    assert _row_score(page) == '2 : 1'
    assert 'Live,' not in _row(page)
    match, _ = _bracket_match(make_client, gv_app, setup)
    assert 'live' not in match
    assert [c['score'] for c in match['contestants']] == [2, 1]


@pytest.mark.parametrize(
    ('disputed', 'locked_by'), [(True, None), (False, 'other-match')]
)
def test_flagged_match_has_no_live_data_in_the_bracket(
    bracket_match, gv_app, disputed, locked_by
):
    setup = bracket_match()
    _live(setup)
    tournament = tournament_service.get_tournament(setup.tournament_id)
    matches = tournament_repository.get_matches_for_tournaments(
        {setup.tournament_id}
    )
    contestants = tournament_repository.get_contestants_for_match(
        setup.match_id
    )
    live = helpers.build_live_scores([tournament], matches)[setup.match_id]
    flagged = SimpleNamespace(
        disputed=disputed, locked_by=locked_by, is_ruled=False
    )

    with gv_app.app_context(), force_locale('de'):
        assert helpers._public_live_facts(live, contestants, None)
        assert helpers._public_live_facts(live, contestants, flagged) == {}


def test_session_of_an_older_pairing_is_not_shown(
    bracket_match, make_client, gv_app
):
    setup = bracket_match()
    session = _live(setup)
    db.session.execute(
        update(DbTmt2Session)
        .filter_by(id=session.id)
        .values(pairing_generation=session.pairing_generation + 1)
    )
    db.session.commit()

    assert 'Live,' not in _list_page(make_client, gv_app, setup)
    match, _ = _bracket_match(make_client, gv_app, setup)
    assert 'live' not in match


def test_public_payloads_hold_no_connect_data(
    bracket_match, make_client, gv_app, screen
):
    setup = bracket_match()
    session = _live(setup)

    _, payload = _bracket_match(make_client, gv_app, setup)
    texts = (
        _list_page(make_client, gv_app, setup),
        payload,
        _card_html(make_client, gv_app, screen, setup),
    )

    assert BADGE.split(',')[0] in texts[0]
    for text in texts:
        for secret in (PASSWORD, SERVER_IP, str(session.id), 'a' * 64):
            assert secret not in text


@contextmanager
def _statements():
    recorded = []

    def record(conn, cursor, statement, parameters, context, executemany):
        recorded.append(statement)

    event.listen(Engine, 'before_cursor_execute', record)
    try:
        yield recorded
    finally:
        event.remove(Engine, 'before_cursor_execute', record)


def _set_connector(setup, enabled):
    db_tournament = db.session.get(DbTournament, setup.tournament_id)
    db_tournament.details = db_tournament.details | {'tmt2_enabled': enabled}
    db.session.commit()


def _views(make_client, app, screen, setup):
    page = _list_page(make_client, app, setup)
    _, payload = _bracket_match(make_client, app, setup)
    card = _card_html(make_client, app, screen, setup)
    return _row(page), payload, card


def test_without_session_nothing_changes(
    bracket_match, make_client, gv_app, screen
):
    setup = bracket_match()

    with_connector = _views(make_client, gv_app, screen, setup)
    _set_connector(setup, False)
    without = _views(make_client, gv_app, screen, setup)

    assert with_connector == without
    assert '"live"' not in with_connector[1]
    assert 'ltp-card live' not in with_connector[2]

    tournament = tournament_service.get_tournament(setup.tournament_id)
    matches = tournament_repository.get_matches_for_tournaments(
        {setup.tournament_id}
    )
    with _statements() as recorded:
        assert helpers.build_live_scores([tournament], matches) == {}
    assert recorded == []


def test_all_tournaments_of_a_party_are_read_at_once(bracket_match):
    setups = [bracket_match() for _ in range(3)]
    for setup in setups:
        _live(setup)
    tournaments = [
        tournament_service.get_tournament(s.tournament_id) for s in setups
    ]
    matches = tournament_repository.get_matches_for_tournaments(
        {s.tournament_id for s in setups}
    )

    with _statements() as recorded:
        scores = helpers.build_live_scores(tournaments, matches)

    assert set(scores) == {s.match_id for s in setups}
    assert len(recorded) == 1
