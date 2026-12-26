"""
tests.integration.blueprints.site.genial_verplant.test_tournament_draft_bracket
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import json
import re
from types import SimpleNamespace

import pytest

from byceps.database import db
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
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
)

from tests.helpers import log_in_user

from .conftest import (
    _contestants,
    _create,
    _fill,
    _generate,
    _german,
    _matches,
    _ok,
    _status,
    BASE,
)


TEAM_SIZE = 5


def _win(match, initiator, *, bottom=False):
    first, second = _contestants(match)
    scores = (1, 3) if bottom else (3, 1)
    _ok(
        tournament_match_service.admin_set_and_confirm_match(
            match.id,
            initiator.id,
            {
                first.team_id or first.participant_id: scores[0],
                second.team_id or second.participant_id: scores[1],
            },
        )
    )


def _open_matches(tournament):
    db.session.rollback()
    return [
        m
        for m in _matches(tournament)
        if m.confirmed_by is None and len(_contestants(m)) == 2
    ]


@pytest.fixture(scope='module')
def brackets(gv_app, gv_party, make_user, make_ticket_category, make_client):
    category = make_ticket_category(gv_party.id, 'Entry GV Draft Bracket')
    players = [make_user(f'GvDraft{i:02d}') for i in range(4 * TEAM_SIZE)]
    tickets = [
        ticket_creation_service.create_ticket(category, user, user=user)
        for user in players
    ]
    for user in players:
        log_in_user(user.id)
    admin = players[0]
    created = []

    def solo(name, count, mode):
        tournament = _create(
            gv_party,
            name,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=mode,
            max_players=8,
        )
        _fill(tournament, players[:count])
        _generate(tournament, admin)
        _status(tournament, TournamentStatus.ONGOING)
        created.append(tournament)
        return tournament

    double = EliminationMode.DOUBLE_ELIMINATION

    # five entrants leave a losers match that nobody can reach
    five = solo('Draft Five', 5, double)
    for match in _open_matches(five):
        _win(match, admin)

    # nothing played: the reset game is only a possibility
    fresh = solo('Draft Fresh', 4, double)

    # the losers-bracket winner takes the first grand final
    reset = solo('Draft Reset', 4, double)
    while open_ := _open_matches(reset):
        match = open_[0]
        if match.bracket == Bracket.GRAND_FINAL:
            _win(match, admin, bottom=True)
            break
        _win(match, admin)

    # completed, third place never played
    done = solo('Draft Done', 4, EliminationMode.SINGLE_ELIMINATION)
    while open_ := [
        m for m in _open_matches(done) if m.bracket != Bracket.THIRD_PLACE
    ]:
        _win(open_[0], admin)

    teams = _create(
        gv_party,
        'Draft Teams',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=double,
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=TEAM_SIZE,
    )
    created.append(teams)
    _status(teams, TournamentStatus.REGISTRATION_OPEN)
    for index in range(4):
        captain, *members = players[index * TEAM_SIZE :][:TEAM_SIZE]
        _ok(
            tournament_participant_service.join_tournament(teams.id, captain.id)
        )
        team, _ = _ok(
            tournament_team_service.create_team(
                teams.id, f'Draft Team {index} <gv-x>', captain.id
            )
        )
        for member in members:
            participant, _ = _ok(
                tournament_participant_service.join_tournament(
                    teams.id, member.id
                )
            )
            _ok(tournament_team_service.join_team(participant.id, team.id))
    _status(teams, TournamentStatus.REGISTRATION_CLOSED)
    _generate(teams, admin)
    _status(teams, TournamentStatus.ONGOING)

    client = _german(make_client(gv_app))

    yield SimpleNamespace(
        client=client,
        five=five,
        fresh=fresh,
        reset=reset,
        done=done,
        teams=teams,
    )

    db.session.rollback()
    for tournament in created:
        tournament_service.delete_tournament(tournament.id)
    for ticket in tickets:
        ticket_revocation_service.revoke_ticket(ticket.id, admin)


def _payload(brackets, name):
    tournament = getattr(brackets, name)
    response = brackets.client.get(f'{BASE}/{tournament.id}/bracket')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    island = re.search(
        r"<script type='application/json' id='bracket-data'>(.*?)</script>",
        html,
        re.DOTALL,
    )
    return json.loads(island.group(1))


@pytest.mark.parametrize('name', ['five', 'fresh', 'reset', 'done', 'teams'])
def test_payload_tells_the_renderer_about_the_reset_game(brackets, name):
    payload = _payload(brackets, name)

    assert payload['tournament']['use_bracket_reset'] is True


def test_payload_has_the_reset_game_only_once_it_is_due(brackets):
    def finals(name):
        return [
            m
            for m in _payload(brackets, name)['matches']
            if m['bracket'] == 'GF'
        ]

    assert len(finals('fresh')) == 1
    assert len(finals('reset')) == 2


def test_payload_of_a_completed_tournament_keeps_the_unplayed_match(brackets):
    payload = _payload(brackets, 'done')

    third = next(m for m in payload['matches'] if m['bracket'] == 'P3')
    assert payload['tournament']['status'] == 'COMPLETED'
    assert third['confirmed'] is False


def test_payload_names_the_members_of_each_team(brackets):
    members = _payload(brackets, 'teams')['hover_data']['team_members']

    assert sorted(len(rows) for rows in members.values()) == [TEAM_SIZE] * 4
