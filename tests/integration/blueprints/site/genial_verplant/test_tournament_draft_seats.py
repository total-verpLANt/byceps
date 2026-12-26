"""
tests.integration.blueprints.site.genial_verplant.test_tournament_draft_seats
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import json
import re
from types import SimpleNamespace

import pytest

from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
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
from byceps.services.seating import seat_service, seating_area_service
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
    ticket_seat_management_service,
)

from tests.helpers import log_in_user

from .conftest import (
    BASE,
    _create,
    _fill,
    _generate,
    _matches,
    _ok,
    _status,
)
from .test_pages import assert_page


ORGA_SEAT = 'Z-99'


@pytest.fixture(scope='module')
def seated(gv_app, gv_party, make_user, make_ticket_category, make_client):
    category = make_ticket_category(gv_party.id, 'Entry GV Seats')
    players = [make_user(f'GvSeat{i}') for i in range(6)]
    orga = make_user('GvSeatOrga')
    area = seating_area_service.create_area(gv_party.id, 'seats', 'Halle')
    seats, tickets, labels = [], [], {}
    for index, user in enumerate([*players, orga]):
        label = ORGA_SEAT if user is orga else f'Q-{index + 11}'
        seat = seat_service.create_seat(
            area.id, index * 30, 0, category.id, label=label
        )
        ticket = ticket_creation_service.create_ticket(
            category, user, user=user
        )
        _ok(
            ticket_seat_management_service.occupy_seat(ticket.id, seat.id, user)
        )
        seats.append(seat)
        tickets.append((ticket, user))
        labels[user.id] = label
        log_in_user(user.id)

    captain = players[0]
    solo = _create(
        gv_party,
        'Seats Solo',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    _fill(solo, players[:4])
    _generate(solo, captain)
    _status(solo, TournamentStatus.ONGOING)

    duo = _create(
        gv_party,
        'Seats Team',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=2,
        max_players_in_team=2,
    )
    _status(duo, TournamentStatus.REGISTRATION_OPEN)
    teams = []
    for first, second in (players[:2], players[2:4]):
        for user in (first, second):
            _ok(tournament_participant_service.join_tournament(duo.id, user.id))
        team, _ = _ok(
            tournament_team_service.create_team(
                duo.id, f'Seats {first.screen_name}', first.id
            )
        )
        participant = next(
            p
            for p in tournament_participant_service.get_participants_for_tournament(
                duo.id
            )
            if p.user_id == second.id
        )
        _ok(tournament_team_service.join_team(participant.id, team.id))
        teams.append(team)
    _status(duo, TournamentStatus.REGISTRATION_CLOSED)
    _generate(duo, captain)
    _status(duo, TournamentStatus.ONGOING)

    ffa = _create(
        gv_party,
        'Seats FFA',
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
        group_size_min=2,
        group_size_max=3,
        advancement_count=1,
        point_table=[10, 6, 3],
    )
    _fill(ffa, players)
    _generate(ffa, captain)
    _status(ffa, TournamentStatus.ONGOING)
    lobby = _matches(ffa)[0]
    _ok(
        tournament_match_service.set_ffa_placements(
            lobby.id,
            {
                str(c.participant_id): place
                for place, c in enumerate(
                    tournament_match_service.get_contestants_for_match(
                        lobby.id
                    ),
                    start=1,
                )
            },
        )
    )
    _ok(tournament_match_service.confirm_ffa_match(lobby.id, captain.id))

    tournaments = [solo, duo, ffa]
    for tournament in tournaments:
        _ok(
            tournament_orga_service.assign_orga(tournament.id, orga.id, orga.id)
        )

    player_client = make_client(gv_app, user_id=captain.id)
    anonymous_client = make_client(gv_app)
    for client in (player_client, anonymous_client):
        client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'

    yield SimpleNamespace(
        clients={'player': player_client, 'anonymous': anonymous_client},
        labels=[labels[u.id] for u in players],
        solo=solo,
        duo=duo,
        ffa=ffa,
        team=teams[0],
        solo_match=next(
            m for m in _matches(solo) if len(_match_contestants(m)) == 2
        ),
        duo_match=next(
            m for m in _matches(duo) if len(_match_contestants(m)) == 2
        ),
    )

    for tournament in tournaments:
        tournament_service.delete_tournament(tournament.id)
    for ticket, user in tickets:
        _ok(ticket_seat_management_service.release_seat(ticket.id, user))
        ticket_revocation_service.revoke_ticket(ticket.id, orga)
    for seat in seats:
        seat_service.delete_seat(seat.id)
    seating_area_service.delete_area(area.id)


def _match_contestants(match):
    return tournament_match_service.get_contestants_for_match(match.id)


def _get(seated, path, who='player'):
    url = f'{BASE}{path}'
    return assert_page(seated.clients[who].get(url), url)


def _block(html, pattern):
    return re.search(pattern, html, re.DOTALL)[0]


def _hover(html):
    payload = re.search(
        r"<script type='application/json' id='bracket-data'>(.*?)</script>",
        html,
        re.DOTALL,
    )[1]
    return json.loads(payload)['hover_data']


def test_solo_bracket_payload_has_the_seats(seated):
    html = _get(seated, f'/{seated.solo.id}/bracket')

    assert sorted(_hover(html)['seats'].values()) == seated.labels[:4]


def test_team_bracket_payload_has_member_seats(seated):
    html = _get(seated, f'/{seated.duo.id}/bracket')

    members = _hover(html)['team_members'].values()
    assert (
        sorted(seat for rows in members for _, seat in rows)
        == (seated.labels[:4])
    )


def test_solo_match_hero_shows_both_seats(seated):
    html = _get(seated, f'/matches/{seated.solo_match.id}')

    hero = _block(html, r'<div class="gv-duel">.*')
    hero = hero.split('</main>')[0]
    assert len(set(re.findall(r'Q-1\d', hero))) == 2
    assert 'Sitzplatz <b>–</b>' not in hero


def test_team_match_lineups_show_seats(seated):
    html = _get(seated, f'/matches/{seated.duo_match.id}')

    lineups = ''.join(
        re.findall(r'<section class="gv-lineups.*?</section>', html, re.DOTALL)
    )
    assert sorted(set(re.findall(r'Q-1\d', lineups))) == seated.labels[:4]


def test_free_for_all_ranking_and_start_list_show_seats(seated):
    html = _get(seated, f'/{seated.ffa.id}/bracket', 'anonymous')

    rows = re.findall(r'<li class="gv-st-row">.*?</li>', html, re.DOTALL)
    assert sorted(re.findall(r'Q-1\d', ''.join(rows))) == seated.labels
    unplaced = [r for r in rows if 'Pkt.' not in r]
    assert len(unplaced) == 3
    assert all('gv-st-rank">–<' in r for r in unplaced)


def test_overview_shows_player_and_own_seats(seated):
    html = _get(seated, f'/{seated.solo.id}')

    mine = _block(html, r'<section class="gv-panel gv-panel-me">.*?</section>')
    roster = _block(
        html, r'<section class="gv-panel gv-panel-roster">.*?</section>'
    )
    assert seated.labels[0] in mine
    assert all(label in roster for label in seated.labels[:4])


@pytest.mark.parametrize(
    ('who', 'visible'), [('player', True), ('anonymous', False)]
)
def test_leadership_seat_only_when_logged_in(seated, who, visible):
    html = _get(seated, f'/{seated.solo.id}', who)

    assert ('class="gv-orga">GvSeatOrga' in html) is True
    assert (ORGA_SEAT in html) is visible


def test_team_page_shows_member_seats(seated):
    html = _get(seated, f'/teams/{seated.team.id}')

    lineup = _block(html, r'Aufstellung</h3>.*?</section>')
    assert re.findall(r'Q-1\d', lineup) == seated.labels[:2]
