"""
tests.integration.blueprints.site.genial_verplant.test_tournament_draft_overview
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re

import pytest

from byceps.services.lan_tournament import tournament_service
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.ticketing import ticket_creation_service

from .conftest import (
    _confirm,
    _create,
    _elimination,
    _fill,
    _matches,
    BASE,
)
from .test_pages import assert_page


def _page(lan, who, path):
    url = f'{BASE}{path}'
    return assert_page(lan.clients[who].get(url), url)


@pytest.fixture(scope='module')
def finished(lan, gv_party, make_user, make_ticket_category):
    category = make_ticket_category(gv_party.id, 'Entry GV Draft')
    players = [make_user(f'GvDraft{i}') for i in range(3)]
    for user in players:
        ticket_creation_service.create_ticket(category, user, user=user)
    players.insert(0, lan.captain)
    tournament = _elimination(
        gv_party,
        'Draft Finished',
        players,
        EliminationMode.SINGLE_ELIMINATION,
    )
    for _ in range(2):
        for match in _matches(tournament):
            if match.confirmed_by is None:
                _confirm(match, players[0])

    yield tournament

    tournament_service.delete_tournament(tournament.id)


@pytest.fixture(scope='module')
def crowded(lan, gv_party, make_user, make_ticket_category):
    category = make_ticket_category(gv_party.id, 'Entry GV Crowd')
    players = [make_user(f'GvCrowd{i:02d}') for i in range(40)]
    for user in players:
        ticket_creation_service.create_ticket(category, user, user=user)
    tournament = _create(
        gv_party,
        'Draft Crowd',
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        max_players=64,
    )
    _fill(tournament, players)

    yield tournament

    tournament_service.delete_tournament(tournament.id)


def test_list_follows_draft_order(lan):
    html = _page(lan, 'player', '/')

    order = [
        html.index('<aside class="gv-own"'),
        html.index('class="gv-head"'),
        html.index('class="tournament-category-filter'),
        html.index('class="gv-tnav"'),
        html.index('<article class="tournament-card'),
    ]
    assert order == sorted(order)
    assert 'Mein Team verfolgen' in html
    assert re.search(r'</span> (?:\w+, )?Runde \d+, Partie \d+ · Offen', html)
    assert 'data-category-dropdown' not in html


def test_list_card_names_own_entry(lan):
    cards = re.findall(
        r'<article class="tournament-card.*?</article>',
        _page(lan, 'player', '/'),
        re.DOTALL,
    )
    card = next(c for c in cards if f'{BASE}/{lan.teams.id}"' in c)

    assert '3 vs. 3 · Team &lt;gv-x&gt;' in card


def test_own_tournaments_are_cards_with_closed_details(lan):
    html = _page(lan, 'player', '/mine')

    cards = re.findall(
        r'<article class="tournament-card.*?</article>', html, re.DOTALL
    )
    card = next(c for c in cards if f'{BASE}/{lan.double.id}"' in c)

    assert f'data-personal-tournament="{lan.double.id}"' in card
    assert 'class="gv-event-go"' in card
    assert '#verfolgen' in card
    details = card[card.index('<details class="gv-more gv-event-more">') :]
    assert 'personal-match-actions' in details
    assert 'GvMatrixOrga' in details
    assert html.count('<h1') == 1


def test_overview_has_summary_facts_and_player_panel(lan):
    html = _page(lan, 'anonymous', f'/{lan.double.id}')

    assert 'class="gv-summary"' in html
    assert '<b>4 / 8</b>' in html
    assert '<dt>Leitung</dt>' in html
    assert html.index('gv-panel-me') < html.index('gv-panel-roster')
    assert html.count('<em>0') == 4
    assert 'Nicht angemeldet' in html
    assert 'Finale ansehen' not in html
    assert html.count('<h1') == 1


def test_team_overview_lists_teams_and_folds_players(lan):
    html = _page(lan, 'player', f'/{lan.teams.id}')

    assert 'Team öffnen' in html
    roster = html[html.index('gv-panel-roster') :]
    assert f'{BASE}/teams/{lan.team.id}' in roster
    assert '<details class="gv-more">' in roster
    assert 'GvMatrix0' in roster


def test_finished_overview_has_podium_and_final(lan, finished):
    html = _page(lan, 'anonymous', f'/{finished.id}')

    assert 'Turniersieger' in html
    assert re.search(rf'href="{BASE}/matches/[^"]+">Finale ansehen</a>', html)


def test_own_rows_offer_one_orange_action_and_no_empty_follow_link(lan):
    cards = re.findall(
        r'<article class="tournament-card.*?</article>',
        _page(lan, 'player', '/mine'),
        re.DOTALL,
    )

    for card in cards:
        actions = card[: card.index('<details')]
        orange = actions.count('gv-event-main') + actions.count('gv-event-go')
        assert orange <= 1, card
    for tournament in (lan.closed, lan.teams):
        card = next(c for c in cards if f'{BASE}/{tournament.id}"' in c)
        assert '#verfolgen' not in card


def test_finished_tournament_stands_last_in_own_list(lan, finished):
    html = _page(lan, 'player', '/mine')

    ids = re.findall(r'data-personal-tournament="([^"]+)"', html)

    assert len(ids) > 1
    assert ids[-1] == str(finished.id)


def test_long_player_panel_is_reachable_by_keyboard(lan, crowded):
    html = _page(lan, 'anonymous', f'/{crowded.id}')

    assert (
        '<div class="gv-roster" tabindex="0" role="region" '
        'aria-label="Teilnehmer">' in html
    )
    assert '<em>40</em>' in html
    assert 'Highscore · Solo' in html
    assert 'Ohne K.-o.' not in html


def test_team_list_shows_players_of_team_size(lan):
    html = _page(lan, 'anonymous', f'/{lan.teams.id}')

    assert '1 / 3 Spieler<' in html
