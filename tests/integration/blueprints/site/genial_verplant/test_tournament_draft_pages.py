"""
tests.integration.blueprints.site.genial_verplant.test_tournament_draft_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import UTC, datetime, timedelta
import re

import pytest

from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_participant_service,
    tournament_request_service,
    tournament_service,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)

from .conftest import (
    BASE,
    _confirm,
    _create,
    _fill,
    _generate,
    _matches,
    _ok,
    _status,
)
from .test_pages import assert_page


@pytest.fixture(scope='module')
def drafts(lan, gv_party):
    captain = lan.captain
    players = [captain]
    players += [
        _user_of(p) for p in _participants(lan.ffa.id) if p != captain.id
    ][:3]
    tournaments = []

    def keep(tournament):
        tournaments.append(tournament)
        return tournament

    robin = {
        'game_format': GameFormat.ONE_V_ONE,
        'elimination_mode': EliminationMode.ROUND_ROBIN,
        'max_players': 8,
    }
    fresh = keep(_create(gv_party, 'Draft Robin Fresh', **robin))
    _fill(fresh, players)
    played = keep(_create(gv_party, 'Draft Robin Played', **robin))
    _fill(played, players)
    _generate(played, captain)
    _status(played, TournamentStatus.ONGOING)
    _confirm(_matches(played)[0], captain)

    empty = keep(
        _create(
            gv_party,
            'Draft Highscore Empty',
            game_format=GameFormat.HIGHSCORE,
            elimination_mode=EliminationMode.NONE,
            score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        )
    )
    _fill(empty, players)
    _status(empty, TournamentStatus.ONGOING)

    now = datetime.now(UTC)
    requests = []
    for name in ('Draft Request Withdrawn', 'Draft Request Rejected'):
        request, _ = _ok(
            tournament_request_service.submit_request(
                gv_party.id,
                captain.id,
                party_capacity=None,
                name=name,
                game='Some Game',
                game_format=GameFormat.ONE_V_ONE,
                elimination_mode=EliminationMode.SINGLE_ELIMINATION,
                team_size=1,
                participant_limit=8,
                preferred_start_time=now + timedelta(days=1),
                preferred_end_time=now + timedelta(days=1, hours=4),
                description='A friendly cup.',
            )
        )
        requests.append(request)
    _ok(tournament_request_service.withdraw_request(requests[0].id, captain.id))
    _ok(
        tournament_request_service.reject_request(
            requests[1].id, captain.id, 'No room left.'
        )
    )

    yield {'fresh': fresh, 'played': played, 'empty': empty}

    for tournament in tournaments:
        tournament_service.delete_tournament(tournament.id)


def _participants(tournament_id):
    return [
        p.user_id
        for p in tournament_participant_service.get_participants_for_tournament(
            tournament_id
        )
    ]


def _user_of(user_id):
    from byceps.services.user import user_service

    return user_service.get_user(user_id)


def _get(lan, who, path):
    url = f'{BASE}{path}'
    return assert_page(lan.clients[who].get(url), url)


def _rows(html):
    return re.findall(r'<li class="gv-st-row[ "].*?</li>', html, re.DOTALL)


def test_round_robin_lists_all_entrants_before_the_first_result(lan, drafts):
    html = _get(lan, 'anonymous', f'/{drafts["fresh"].id}/bracket')

    assert len(_rows(html)) == 4
    assert html.count('0 Spiele') == 4
    assert "<table class='rr-standings'>" not in html


def test_round_robin_keeps_the_results(lan, drafts):
    tournament = drafts['played']
    assert tournament_match_service.get_matches_for_tournament(tournament.id)

    html = _get(lan, 'anonymous', f'/{tournament.id}/bracket')

    assert len(_rows(html)) == 4
    assert '1 Spiel · 1-0-0 · 3:1 · +2' in html
    assert '<details class="gv-more">' in html


def test_group_tables_use_rows(lan):
    html = _get(lan, 'anonymous', f'/{lan.groups_two.id}/bracket?phase=1')

    assert 'data-lt-ranking' in html
    assert 'Gruppenphase' in html
    assert 'class="lt-st' not in html


def test_free_for_all_shows_ranking_and_unplaced_entrants(lan):
    html = _get(lan, 'anonymous', f'/{lan.ffa.id}/bracket')

    assert 'Rangliste</h3>' in html
    assert len(_rows(html)) == 8


def test_highscore_panels_share_one_row_without_entries(lan, drafts):
    html = _get(lan, 'player', f'/{drafts["empty"].id}/highscore')

    assert 'class="gv-st-split"' in html
    assert 'Dein Ergebnis' in html
    assert 'name="score"' in html


def test_requests_offer_the_actions_of_today(lan, drafts):
    html = _get(lan, 'player', '/requests')

    assert 'class="gv-btn gv-primary"' in html
    assert f'{BASE}/requests/{lan.request.id}/withdraw' in html
    assert 'No room left.' in html
    assert 'class="breadcrumbs"' not in html
    assert '>Turniervorschläge</h1>' in html


def test_proposal_fields_follow_the_reading_order(lan):
    html = _get(lan, 'player', '/requests/propose')

    names = re.findall(r'<(?:input|textarea|select)[^>]*name="(\w+)"', html)
    assert list(dict.fromkeys(names)) == [
        'name',
        'game',
        'game_format',
        'team_size',
        'elimination_mode',
        'participant_limit',
        'desired_template',
        'preferred_start_time',
        'preferred_end_time',
        'description',
        'special_rules',
        'notes',
    ]


@pytest.mark.parametrize('who', ['player', 'anonymous'])
def test_team_page_has_lineup_and_profile(lan, who):
    html = _get(lan, who, f'/teams/{lan.team.id}')

    assert 'Aufstellung' in html
    assert 'Teamprofil' in html
    assert 'Kapitän' in html
    assert ('/leave"' in html) == (who == 'player')
    assert ('#verfolgen' in html) is False


def test_band_names_the_mode(lan):
    html = _get(lan, 'anonymous', f'/{lan.double.id}/bracket')

    kicker = re.search(r'<p class="gv-kicker">.*?</p>', html, re.DOTALL)[0]
    assert 'Doppeltes K.-o.' in kicker
