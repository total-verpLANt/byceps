"""
tests.integration.services.lan_tournament.test_tmt2_mockup_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Texts that show in some states of a TMT2 match only.
"""

# ruff: noqa: F811 -- imported fixtures

import html
import re

import pytest

from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
)
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.party.models import PartyID

from .test_tmt2_match_page import (
    _panel,
    gv_app,  # noqa: F401
    no_jobs,  # noqa: F401
    page,  # noqa: F401
    team_match,  # noqa: F401
)
from .test_tmt2_session_service import (
    _assigned,
    _finish_veto,
    _force,
    _ready,
    _start,
    A,
    B,
    calls,  # noqa: F401
    clean_session,  # noqa: F401
    make_match,  # noqa: F401
    settings,  # noqa: F401
)

from tests.helpers import log_in_user


NO_WITHDRAW = 'Readiness can no longer be withdrawn.'
MAPS = (SeriesMap(map_name='de_nuke', score_a=13, score_b=9, state='FINISHED'),)


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-views'), 'TMT2 views')


@pytest.fixture(scope='module')
def users(make_user):
    users = [make_user(f'Tmt2View{i}') for i in range(8)]
    for user in users:
        log_in_user(user.id)
    return users


@pytest.fixture(scope='module')
def orga(make_user):
    user = make_user('Tmt2ViewOrga')
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def admin_client(make_admin, make_client, admin_app):
    admin = make_admin(
        {'admin.access', 'lan_tournament.view', 'lan_tournament.administrate'}
    )
    log_in_user(admin.id)
    return make_client(admin_app, user_id=admin.id)


def _live(setup):
    _assigned(setup, Tmt2State.LIVE, live_at=None)


def _unclear(setup):
    _assigned(
        setup,
        Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.UNCLEAR_RESULT,
        maps=MAPS,
    )


def test_no_withdraw_hint_once_the_game_is_over(team_match, page):
    setup = team_match()
    _unclear(setup)

    assert NO_WITHDRAW not in page(setup, setup.captain[A])


def test_no_withdraw_hint_for_an_orga(team_match, page, orga):
    setup = team_match()
    _live(setup)

    assert NO_WITHDRAW in page(setup, setup.captain[A])
    assert NO_WITHDRAW not in page(setup, orga)


def test_live_panel_of_an_orga_has_no_player_texts(team_match, page, orga):
    setup = team_match()
    _live(setup)

    assert 'Connection lost?' in _panel(page(setup, setup.captain[A]))
    theirs = _panel(page(setup, orga))
    assert 'connect ' in theirs
    assert 'Connection lost?' not in theirs
    assert 'The result is entered automatically' not in theirs


def test_no_score_in_the_hero_while_an_orga_decides(team_match, page):
    setup = team_match()
    _unclear(setup)

    full = page(setup, setup.captain[A])

    assert 'gv-duel-score">' in full
    assert not re.search(r'gv-duel-score">\s*\d', full)


@pytest.mark.parametrize('ready_side', [A, B])
def test_orga_sees_which_side_is_missing(team_match, page, orga, ready_side):
    setup = team_match()
    _start(setup)
    _finish_veto(setup)
    assert _ready(setup, ready_side).is_ok()

    panel = html.unescape(_panel(page(setup, orga)))

    assert 'Waiting for both teams' not in panel
    assert 'Waiting for Team ' in panel


def test_server_table_heads_its_state_column_in_its_own_context(
    make_match, admin_client, admin_app, party, monkeypatch
):
    _live(make_match(team_size=2))
    monkeypatch.setitem(
        admin_app.jinja_env.globals,
        'pgettext',
        lambda context, message, **kwargs: f'{context}|{message}',
    )

    response = admin_client.get(
        f'/lan-tournaments/for_party/{party.id}/servers'
    )

    assert response.status_code == 200
    assert '<th>server column|State</th>' in response.get_data(as_text=True)


def _entered_by_server(setup, bot, score_a, score_b, **changes):
    """Confirm the match as the reconciler does."""
    session = _assigned(setup, Tmt2State.FINISHED, **changes)
    ids = {
        c.id: c.team_id
        for c in tournament_match_service.get_contestants_for_match(
            setup.match_id
        )
    }
    tournament_match_service.admin_set_and_confirm_match(
        setup.match_id,
        bot.id,
        {
            ids[session.contestant_a_id]: score_a,
            ids[session.contestant_b_id]: score_b,
        },
        automatic=True,
    ).unwrap()
    service.on_match_gone(setup.match_id, 'confirmed')
    _force(repository.find_session(session.id), closed_reason='result_entered')


def _finished_maps(*scores):
    return tuple(
        SeriesMap(map_name='de_nuke', score_a=a, score_b=b, state='FINISHED')
        for a, b in scores
    )


@pytest.mark.parametrize('side', [A, B])
def test_both_sides_get_the_form_for_a_series_of_the_server(
    team_match, page, users, side
):
    setup = team_match(best_of=3)
    _entered_by_server(
        setup,
        users[5],
        2,
        1,
        maps=_finished_maps((13, 11), (3, 13), (13, 11)),
    )

    full = html.unescape(page(setup, setup.captain[side]))

    assert 'Entered automatically by the server: <b>' in full
    assert '</b> by maps. The result counts.' in full
    assert 'name="reason"' in full
    assert (
        'None' not in full.split('class="gv-result"')[1].split('</section>')[0]
    )


def test_single_map_of_the_server_is_not_called_maps(team_match, page, users):
    setup = team_match()
    _entered_by_server(setup, users[5], 13, 9, maps=_finished_maps((13, 9)))

    full = html.unescape(page(setup, setup.captain[B]))

    assert 'Entered automatically by the server: <b>' in full
    assert 'by maps. The result counts.' not in full
    assert '</b>. The result counts.' in full


def test_sent_dispute_reads_right_for_side_and_orga(
    team_match, page, users, orga, make_client, gv_app
):
    setup = team_match()
    _entered_by_server(setup, users[5], 13, 9, maps=_finished_maps((13, 9)))
    client = make_client(gv_app, user_id=setup.captain[A].id)
    response = client.post(
        f'/lan-tournaments/matches/{setup.match_id}/dispute',
        data={'reason': 'Wrong team won.'},
    )
    assert response.status_code == 302

    mine = html.unescape(page(setup, setup.captain[A]))
    theirs = html.unescape(page(setup, orga))

    assert 'Review required' in mine
    assert 'You disputed the result' in mine
    assert 'Entered automatically by the server: ' in theirs
    assert 'Reported by' not in theirs
