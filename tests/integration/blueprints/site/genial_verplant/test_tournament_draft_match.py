"""
tests.integration.blueprints.site.genial_verplant.test_tournament_draft_match
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re
from types import SimpleNamespace

import pytest

from byceps.services.lan_tournament import (
    tournament_participant_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)

from .conftest import (
    _confirm,
    _contestants,
    _create,
    _elimination,
    _generate,
    _matches,
    _ok,
    _playable,
    _status,
    BASE,
)


@pytest.fixture
def team_match(lan):
    users = [
        p.user_id
        for p in tournament_participant_service.get_participants_for_tournament(
            lan.single.id
        )
    ]
    tournament = _create(
        SimpleNamespace(id=lan.single.party_id),
        'Matrix Team Duel',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=3,
    )
    _status(tournament, TournamentStatus.REGISTRATION_OPEN)
    participants = [
        _ok(
            tournament_participant_service.join_tournament(
                tournament.id, user_id
            )
        )[0]
        for user_id in users
    ]
    for name, captain, member in (
        ('Echte Hacker <gv-x>', 0, 2),
        ('Sofa Kommando', 1, 3),
    ):
        team, _ = _ok(
            tournament_team_service.create_team(
                tournament.id, name, users[captain]
            )
        )
        _ok(tournament_team_service.join_team(participants[member].id, team.id))
    _status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    initiator = lan.captain
    _generate(tournament, initiator)
    _status(tournament, TournamentStatus.ONGOING)
    yield _matches(tournament)[0]
    tournament_service.delete_tournament(tournament.id)


def _get(lan, who, path):
    response = lan.clients[who].get(f'{BASE}{path}')
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _match_page(lan, who, attr):
    return _get(lan, who, f'/matches/{getattr(lan, attr).id}')


def _positions(html, *needles):
    return [html.index(needle) for needle in needles]


def test_list_heading_puts_all_and_mine_before_the_states(lan):
    html = _get(lan, 'player', f'/{lan.single.id}/matches')
    bar = re.search(r"<nav class='match-filter-bar'.*?</nav>", html, re.DOTALL)
    labels = re.findall(r"(?:>|'>)\s*([^<>]+?)(?:<span|</button>)", bar[0])

    assert '<h2>Partien</h2>' in html
    assert labels[:2] == ['Alle', 'Meine Partien']
    assert not re.search(r"__count'>0<", bar[0])


def test_list_names_empty_slots_and_byes(lan):
    html = _get(lan, 'anonymous', f'/{lan.double.id}/matches')

    assert 'class="gv-slot">Sieger Gewinnerrunde, Runde 1, Partie 1' in html
    assert 'DEFWIN' not in html


def test_match_page_title_uses_normal_names_and_offers_actions(lan):
    html = _match_page(lan, 'player', 'played')
    head = re.search(r'<div class="match-header gv-match-head">.*?</div>\s*</div>', html, re.DOTALL)[0]

    assert 'Runde 1, Partie' in re.search(r'<h1>(.*?)</h1>', head)[1]
    assert f'{BASE}/{lan.single.id}/bracket"' in head
    assert f'{BASE}/{lan.single.id}/bracket#verfolgen' in head
    assert 'Mein Team verfolgen' not in _match_page(lan, 'anonymous', 'played')


def test_match_page_order_is_the_phone_order(lan):
    open_html = _match_page(lan, 'orga', 'waiting')
    done_html = _match_page(lan, 'anonymous', 'played')

    for html, result in ((open_html, 'class="gv-ready'), (done_html, 'class="gv-result"')):
        order = _positions(
            html,
            'class="gv-duel"',
            'class="readiness-card gv-ready"',
            result,
            "class='comments-section'",
        )
        assert order == sorted(order)


def test_confirmed_match_shows_result_panel_and_no_readiness_form(lan):
    html = _match_page(lan, 'player', 'played')

    assert 'Ergebnis bestätigt.' in html
    assert 'readiness-claim-form' not in html
    assert 'Sieg <span' in html


def test_readiness_offers_one_button_to_the_player(lan):
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            lan.single.id
        )
    )
    assert participants

    html = _match_page(lan, 'player', 'waiting')
    forms = re.findall(r'<form method="post" class="readiness-.*?</form>', html, re.DOTALL)

    for form in forms:
        assert 'csrf_token' in form
        assert 'expected_pairing_generation' in form
        assert 'expected_readiness_revision' in form
    assert html.count('<details class="gv-more">') <= 1


def test_comment_button_is_named_senden(lan):
    html = _match_page(lan, 'orga', 'waiting')

    assert 'formnovalidate>Senden</button>' in html


def test_ffa_page_lists_entrants_with_seats(lan):
    html = _match_page(lan, 'anonymous', 'ffa_open')

    assert 'gv-startlist' in html
    assert 'class="gv-duel"' not in html
    assert 'readiness-card' not in html
    assert '<h2 class="title">Startliste</h2>' in html


def test_team_match_lists_both_line_ups(lan, team_match):
    html = _get(lan, 'player', f'/matches/{team_match.id}')

    assert html.count('class="gv-lineup"') == 2
    assert html.count('<li><span>GvMatrix') == 4
    assert '<gv-x>' not in html
    order = _positions(
        html, 'class="gv-duel"', 'class="gv-lineups', "class='comments-section'"
    )
    assert order == sorted(order)
    assert 'class="gv-duel-own">Dein Team<' in html
    hero = html.split('class="gv-duel"', 1)[1].split('class="readiness-card', 1)[0]
    assert 'lt-hover' not in hero


def _participant_users(tournament, count):
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    by_id = {p.id: p.user_id for p in participants}
    return [SimpleNamespace(id=user_id) for user_id in by_id.values()][:count]


@pytest.fixture
def bracket(lan):
    """Create SE/DE tournaments for single states, delete them afterwards."""
    created = []

    def create(name, player_count, mode):
        users = _participant_users(lan.ffa, player_count)
        tournament = _elimination(
            SimpleNamespace(id=lan.single.party_id), name, users, mode
        )
        created.append(tournament)
        return tournament

    yield create

    for tournament in created:
        tournament_service.delete_tournament(tournament.id)


def _page(lan, match, who='anonymous'):
    return _get(lan, who, f'/matches/{match.id}')


def _next_line(html):
    found = re.search(r'<p class="gv-duel-next">(.*?)</p>', html, re.DOTALL)
    if not found:
        return None
    return ' '.join(re.sub(r'<span class="gv-arrow.*?</span>|<[^>]+>', ' ', found[1]).split())


def _is_third_place(match):
    return match.bracket is not None and match.bracket.value == 'P3'


def _play_to_grand_final(tournament, initiator):
    """Play both brackets; return the grand final and who has lost already."""
    lost = set()
    while True:
        open_matches = [
            m for m in _playable(tournament) if m.confirmed_by is None
        ]
        others = [m for m in open_matches if m.bracket.value != 'GF']
        if not others:
            return open_matches[0], lost
        lost.add(_contestants(others[0])[1].participant_id)
        _confirm(others[0], initiator)


def test_next_line_of_final_and_third_place_match(lan):
    open_matches = [m for m in _matches(lan.single) if m.next_match_id is None]
    third = next(m for m in open_matches if _is_third_place(m))
    final = next(m for m in open_matches if not _is_third_place(m))

    assert _next_line(_page(lan, final)) == (
        'Sieg nach Turniersieg · Niederlage nach 2. Platz'
    )
    assert _next_line(_page(lan, third)) == (
        'Sieg nach 3. Platz · Niederlage nach 4. Platz'
    )


def test_bracket_of_three_ends_with_the_game_for_places_two_and_three(
    lan, bracket
):
    tournament = bracket(
        'Matrix Trio', 3, EliminationMode.SINGLE_ELIMINATION
    )
    third = next(m for m in _matches(tournament) if _is_third_place(m))
    final = next(
        m
        for m in _matches(tournament)
        if m.next_match_id is None and not _is_third_place(m)
    )

    assert _next_line(_page(lan, final)) == (
        'Sieg nach Turniersieg · Niederlage nach Spiel um Platz 2 und 3'
    )
    html = _page(lan, third)
    assert _next_line(html) == 'Sieg nach 2. Platz · Niederlage nach 3. Platz'
    assert 'Spiel um Platz 2 und 3' in re.search(r'<h1>(.*?)</h1>', html)[1]
    assert 'Spiel um Platz 3' not in html

    for path in ('matches', 'bracket'):
        listing = _get(lan, 'anonymous', f'/{tournament.id}/{path}')
        assert 'Spiel um Platz 2 und 3' in listing
        # The strings of the bracket script name both games.
        assert 'Spiel um Platz 3' not in listing.replace(
            '"Spiel um Platz 3"', ''
        )

    while open_matches := [
        m for m in _playable(tournament) if m.confirmed_by is None
    ]:
        _confirm(open_matches[0], lan.captain)

    assert _next_line(_page(lan, third)).endswith('wird 2.')
    done = tournament_service.get_tournament(tournament.id)
    assert done.tournament_status is TournamentStatus.COMPLETED


def test_grand_final_with_reset_promises_nothing_early(lan, bracket):
    tournament = bracket(
        'Matrix Reset', 4, EliminationMode.DOUBLE_ELIMINATION
    )
    first, lost = _play_to_grand_final(tournament, lan.captain)

    assert _next_line(_page(lan, first)) is None

    lower_wins = [
        3 if c.participant_id in lost else 1 for c in _contestants(first)
    ]
    _confirm(first, lan.captain, tuple(lower_wins))
    decider = next(
        m
        for m in _matches(tournament)
        if m.bracket.value == 'GF' and m.match_order == 1
    )

    assert _next_line(_page(lan, first)).startswith('Entscheidungsspiel : ')
    assert _next_line(_page(lan, decider)) == (
        'Sieg nach Turniersieg · Niederlage nach 2. Platz'
    )

    _confirm(decider, lan.captain)

    assert _next_line(_page(lan, decider)).endswith('gewinnt das Turnier')


def test_bye_match_shows_freilos(lan, bracket):
    tournament = bracket(
        'Matrix Bye', 3, EliminationMode.SINGLE_ELIMINATION
    )
    bye = next(
        m
        for m in _matches(tournament)
        if m.confirmed_by is not None and len(_contestants(m)) == 1
    )

    html = _page(lan, bye)

    assert 'Freilos: Diese Partie wird nicht gespielt.' in html
    assert 'gv-duel-name--none">Freilos<' in html
    assert _next_line(html) is None
    assert 'DEFWIN' not in html


def test_unplayed_matches_of_a_cancelled_tournament(lan, bracket):
    tournament = bracket(
        'Matrix Cancelled', 5, EliminationMode.DOUBLE_ELIMINATION
    )
    matches = _matches(tournament)
    _status(tournament, TournamentStatus.CANCELLED)
    ready = next(
        m
        for m in matches
        if m.confirmed_by is None and len(_contestants(m)) == 2
    )
    pages = [_page(lan, m, 'player') for m in matches]
    html = _page(lan, ready)
    listed = _get(lan, 'anonymous', f'/{tournament.id}/matches')

    assert 'Diese Partie wurde nicht gespielt.' in html
    assert 'Nicht gespielt' in listed
    assert 'DEFWIN' not in listed + ''.join(pages)
    assert _next_line(html) is None


def test_open_slots_of_a_running_double_elimination(lan, bracket):
    tournament = bracket(
        'Matrix Sehr Langer Turniername', 5,
        EliminationMode.DOUBLE_ELIMINATION,
    )
    pages = [_page(lan, m, 'player') for m in _matches(tournament)]

    assert any('gv-duel-name--none">Verlierer ' in html for html in pages)
    _get(lan, 'anonymous', f'/{tournament.id}/matches')

    states = [
        re.search(r'class="gv-duel-state">(.*?)</p>', html, re.DOTALL)[1]
        for html in pages
    ]
    assert any('Freilos' in state for state in states)
    assert any('Entfällt' in state for state in states)


def test_follow_link_on_a_foreign_match(lan):
    own = {
        p.id
        for p in tournament_participant_service.get_participants_for_tournament(
            lan.single.id
        )
        if p.user_id == lan.captain.id
    }
    foreign = next(
        m
        for m in _matches(lan.single)
        if not own & {c.participant_id for c in _contestants(m)}
    )
    path = f'{BASE}/{lan.single.id}/bracket#verfolgen'

    assert path in _page(lan, foreign, 'player')
    # The orga plays in no tournament.
    assert path not in _page(lan, foreign, 'orga')


def _three_places(lan, tournament, match):
    """Return the state in the hero, the readiness stamp and the list row."""
    page = _page(lan, match)
    listed = _get(lan, 'anonymous', f'/{tournament.id}/matches')
    row = listed.split(f"/matches/{match.id}'", 1)[1].split('</a>', 1)[0]
    stamp = re.search(r'class="readiness-state [^"]*">(.*?)</span>', page, re.DOTALL)
    return (
        re.search(r'gv-duel-state">(.*?)</p>', page, re.DOTALL)[1].split()[-1],
        stamp[1].strip() if stamp else None,
        re.search(r"'readiness-badge [^']*'>(.*?)</span>", row, re.DOTALL)[1],
    )


def test_dead_slot_of_a_double_ko_reads_the_same_everywhere(lan, bracket):
    tournament = bracket(
        'Matrix Lone', 5, EliminationMode.DOUBLE_ELIMINATION
    )
    (first,) = [m for m in _playable(tournament) if m.round == 0]
    target = first.loser_next_match_id
    match = next(m for m in _matches(tournament) if m.id == target)

    assert _three_places(lan, tournament, match) == (
        'Offen',
        'Wartet auf Gegner',
        'Wartet auf Gegner',
    )

    # The loser arrives alone, so the match is a bye without a stamp.
    _confirm(first, lan.captain)
    match = next(m for m in _matches(tournament) if m.id == target)

    assert _three_places(lan, tournament, match) == ('Freilos', None, 'Freilos')
