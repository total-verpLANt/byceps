"""
tests.integration.blueprints.site.genial_verplant.test_tournament_draft_context
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from contextlib import contextmanager
from types import SimpleNamespace

from flask import template_rendered

from byceps.services.lan_tournament import (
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

from .conftest import (
    BASE,
    _confirm,
    _contestants,
    _create,
    _elimination,
    _generate,
    _matches,
    _ok,
    _playable,
    _status,
)


@contextmanager
def _rendered(app):
    contexts = []

    def keep(sender, template, context, **extra):
        contexts.append(context)

    template_rendered.connect(keep, app)
    try:
        yield contexts
    finally:
        template_rendered.disconnect(keep, app)


def _context(app, client, url):
    with _rendered(app) as contexts:
        response = client.get(url)

    assert response.status_code == 200, url
    # The page template renders first; includes do not send the signal.
    return contexts[0]


def _final(tournament):
    # The third-place match shares round and order with the final.
    return max(
        (m for m in _matches(tournament) if m.bracket != Bracket.THIRD_PLACE),
        key=lambda m: m.round,
    )


def test_overviews_name_the_own_entries(gv_app, lan):
    player = lan.clients['player']
    index = _context(gv_app, player, f'{BASE}/')
    mine = _context(gv_app, player, f'{BASE}/mine')
    anonymous = _context(gv_app, lan.clients['anonymous'], f'{BASE}/')

    for context in (index, mine):
        own = context['own_entries_by_tournament_id']
        assert own[lan.teams.id] == 'Team <gv-x>'
        assert own[lan.single.id].startswith('GvMatrix0')

    assert anonymous['own_entries_by_tournament_id'] == {}
    assert mine['participant_counts'][lan.single.id] == 4
    assert mine['team_counts'][lan.teams.id] == 1


def test_orga_seats_only_for_logged_in_users(gv_app, lan):
    url = f'{BASE}/{lan.single.id}'
    anonymous = _context(gv_app, lan.clients['anonymous'], url)

    assert anonymous['orga_seats_by_user_id'] == {}
    assert anonymous['final_match_id'] is None


def test_team_pages_mark_the_own_team(gv_app, lan):
    player = lan.clients['player']
    teams = _context(gv_app, player, f'{BASE}/{lan.teams.id}/teams')
    team = _context(gv_app, player, f'{BASE}/teams/{lan.team.id}')
    anonymous = _context(
        gv_app, lan.clients['anonymous'], f'{BASE}/{lan.teams.id}/teams'
    )

    assert teams['own_team_id'] == lan.team.id
    assert anonymous['own_team_id'] is None
    # Registration is still open, so there is no bracket yet.
    assert team['is_own_team_bracket'] is False


def test_match_pages_name_open_slots_and_next_matches(gv_app, lan):
    anonymous = lan.clients['anonymous']
    listed = _context(gv_app, anonymous, f'{BASE}/{lan.single.id}/matches')
    final = _final(lan.single)
    labels = listed['open_slot_labels'][str(final.id)]

    assert labels == ['Sieger Runde 1, Partie 2']
    assert listed['unplayed_match_ids'] == set()

    on_final = _context(gv_app, anonymous, f'{BASE}/matches/{final.id}')
    assert on_final['open_slot_labels'] == labels
    assert on_final['has_bracket'] is True
    assert on_final['is_unplayed'] is False
    assert on_final['next_match_labels'] == {'winner': None, 'loser': None}
    assert on_final['match_long_label'] == 'Runde 2, Partie 1'

    on_waiting = _context(gv_app, anonymous, f'{BASE}/matches/{lan.waiting.id}')
    assert on_waiting['next_match_labels'] == {
        'winner': 'Runde 2, Partie 1',
        'loser': 'Spiel um Platz 3',
    }
    lineups = on_waiting['lineups']
    assert set(lineups) == {c.id for c in _contestants(lan.waiting)}
    for rows in lineups.values():
        ((name, seat),) = rows
        assert name.startswith('GvMatrix')
        assert seat is None


def test_match_and_bracket_agree_on_the_own_entrant(gv_app, lan):
    for client in ('player', 'anonymous'):
        bracket = _context(
            gv_app, lan.clients[client], f'{BASE}/{lan.single.id}/bracket'
        )
        match = _context(
            gv_app, lan.clients[client], f'{BASE}/matches/{lan.waiting.id}'
        )

        assert match['own_entrant_id'] == bracket['own_entrant_id']
        if client == 'anonymous':
            assert match['own_entrant_id'] is None
        else:
            assert match['own_entrant_id'] in {
                e['id'] for e in bracket['entrants']
            }


def test_bracket_lists_all_entrants(gv_app, lan):
    anonymous = lan.clients['anonymous']
    solo = _context(gv_app, anonymous, f'{BASE}/{lan.single.id}/bracket')
    team = _context(gv_app, anonymous, f'{BASE}/{lan.teams.id}/bracket')

    assert [e['name'][:9] for e in solo['entrants']] == [
        f'GvMatrix{i}' for i in range(4)
    ]
    assert team['entrants'] == [
        {'id': str(lan.team.id), 'name': 'Team <gv-x>', 'seat': None}
    ]


def test_finished_and_cancelled_brackets(gv_app, gv_party, lan):
    # The matrix players hold the tickets that joining requires.
    users = [
        SimpleNamespace(id=p.user_id)
        for p in tournament_participant_service.get_participants_for_tournament(
            lan.single.id
        )
    ]
    anonymous = lan.clients['anonymous']
    done = _elimination(
        gv_party,
        'Context Done',
        users,
        EliminationMode.SINGLE_ELIMINATION,
    )
    cancelled = _elimination(
        gv_party,
        'Context Cancelled',
        users,
        EliminationMode.DOUBLE_ELIMINATION,
    )
    try:
        for match in _playable(done):
            _confirm(match, users[0])
        final = _final(done)
        _confirm(final, users[0])

        view = _context(gv_app, anonymous, f'{BASE}/{done.id}')
        assert view['final_match_id'] == final.id

        _status(cancelled, TournamentStatus.CANCELLED)
        listed = _context(gv_app, anonymous, f'{BASE}/{cancelled.id}/matches')
        first = _playable(cancelled)[0]
        assert first.id in listed['unplayed_match_ids']
        on_match = _context(gv_app, anonymous, f'{BASE}/matches/{first.id}')
        assert on_match['is_unplayed'] is True
        assert None not in on_match['next_match_labels'].values()
    finally:
        for tournament in (done, cancelled):
            tournament_service.delete_tournament(tournament.id)


def test_member_sees_the_own_team_bracket(gv_app, gv_party, lan):
    users = [
        SimpleNamespace(id=p.user_id)
        for p in tournament_participant_service.get_participants_for_tournament(
            lan.single.id
        )
    ][:2]
    tournament = _create(
        gv_party,
        'Context Teams',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=3,
    )
    try:
        _status(tournament, TournamentStatus.REGISTRATION_OPEN)
        teams = []
        for number, user in enumerate(users):
            _ok(
                tournament_participant_service.join_tournament(
                    tournament.id, user.id
                )
            )
            team, _ = _ok(
                tournament_team_service.create_team(
                    tournament.id, f'Context {number}', user.id
                )
            )
            teams.append(team)
        _status(tournament, TournamentStatus.REGISTRATION_CLOSED)
        _generate(tournament, users[0])

        # The player client is the captain of the first team.
        player = lan.clients['player']
        own = _context(gv_app, player, f'{BASE}/teams/{teams[0].id}')
        other = _context(gv_app, player, f'{BASE}/teams/{teams[1].id}')

        assert own['is_own_team_bracket'] is True
        assert other['is_own_team_bracket'] is False
    finally:
        tournament_service.delete_tournament(tournament.id)
