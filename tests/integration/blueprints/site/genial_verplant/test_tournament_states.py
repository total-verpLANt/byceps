"""
tests.integration.blueprints.site.genial_verplant.test_tournament_states
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import dataclasses
import re

import pytest

from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_participant_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.ticketing import ticket_creation_service

from .conftest import (
    _confirm,
    _create,
    _elimination,
    _generate,
    _matches,
    _ok,
    _status,
    BASE,
)
from .test_pages import assert_page


WINNER = 'class="gv-event-winner"'
RESULTS = '>Ergebnisse</a>'


@pytest.fixture(scope='module')
def players(lan, gv_party, make_user, make_ticket_category):
    category = make_ticket_category(gv_party.id, 'Entry GV States')
    users = [make_user(f'GvState<{i}>') for i in range(2)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    return [lan.captain, *users]


@pytest.fixture(scope='module')
def solo_done(lan, gv_party, players):
    tournament = _elimination(
        gv_party,
        'States Solo Done',
        players[:2],
        EliminationMode.SINGLE_ELIMINATION,
    )
    match = _matches(tournament)[0]
    _confirm(match, lan.captain)

    yield tournament_service.get_tournament(tournament.id)

    tournament_service.delete_tournament(tournament.id)


@pytest.fixture(scope='module')
def team_done(lan, gv_party, players):
    tournament = _create(
        gv_party,
        'States Team Done',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=2,
    )
    _status(tournament, TournamentStatus.REGISTRATION_OPEN)
    for i, user in enumerate(players[:2]):
        _ok(
            tournament_participant_service.join_tournament(
                tournament.id, user.id
            )
        )
        _ok(
            tournament_team_service.create_team(
                tournament.id, f'States <team {i}>', user.id
            )
        )
    _status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    _generate(tournament, lan.captain)
    _status(tournament, TournamentStatus.ONGOING)
    _confirm_teams(_matches(tournament)[0], lan.captain)

    yield tournament_service.get_tournament(tournament.id)

    tournament_service.delete_tournament(tournament.id)


def _confirm_teams(match, initiator):
    contestants = tournament_match_service.get_contestants_for_match(match.id)
    _ok(
        tournament_match_service.admin_set_and_confirm_match(
            match.id,
            initiator.id,
            {
                c.team_id: score
                for c, score in zip(contestants, (3, 1), strict=True)
            },
        )
    )


def _cards(lan, path):
    url = f'{BASE}{path}'
    html = assert_page(lan.clients['player'].get(url), url)
    return re.findall(
        r'<article class="tournament-card.*?</article>', html, re.DOTALL
    )


def _card(cards, tournament):
    return next(c for c in cards if f'{BASE}/{tournament.id}"' in c)


@pytest.mark.parametrize('path', ['/', '/mine'])
def test_finished_card_shows_winner_and_results(lan, solo_done, path):
    card = _card(_cards(lan, path), solo_done)
    winner = tournament_service.get_winner_display_names([solo_done])[
        solo_done.id
    ]

    assert 'gv-event--done' in card
    assert 'gv-state--completed' in card
    assert WINNER in card
    escaped = winner.replace('<', '&lt;').replace('>', '&gt;')
    assert f'<strong>{escaped}</strong>' in card
    assert RESULTS in card
    assert 'gv-event-main' not in card
    assert 'gv-event-go' not in card


@pytest.mark.parametrize('path', ['/', '/mine'])
def test_unfinished_card_shows_no_winner(lan, path):
    card = _card(_cards(lan, path), lan.double)

    assert 'gv-event--done' not in card
    assert 'gv-state--ongoing' in card
    assert WINNER not in card
    assert RESULTS not in card


def test_winner_names_for_team_solo_and_none(lan, solo_done, team_done):
    names = tournament_service.get_winner_display_names(
        [solo_done, team_done, lan.double]
    )

    assert set(names) == {solo_done.id, team_done.id}
    assert names[team_done.id].startswith('States <team ')
    assert names[solo_done.id] in {
        lan.captain.screen_name,
        'GvState<0>',
        'GvState<1>',
    }


def test_winner_names_skip_completed_tournament_without_winner(lan, solo_done):
    cleared = dataclasses.replace(
        solo_done, winner_participant_id=None, winner_team_id=None
    )

    assert tournament_service.get_winner_display_names([cleared]) == {}
    assert tournament_service.get_winner_display_names([]) == {}


def test_finished_team_card_escapes_winner(lan, team_done):
    card = _card(_cards(lan, '/'), team_done)

    assert re.search(r'<strong>States &lt;team [01]&gt;</strong>', card)
    assert '<team' not in card
