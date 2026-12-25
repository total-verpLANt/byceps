"""
tests.integration.services.lan_tournament.test_start_complete_guards
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Refuse incomplete teams, early completions and late scores.
"""

# Fixtures imported from the waitlist tests are also parameter names.
# ruff: noqa: F401, F811

import pytest

from byceps.services.lan_tournament import (
    tournament_participant_service,
    tournament_repository,
    tournament_score_service,
    tournament_seeding_service,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
)
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus as S,
)

from tests.integration.services.lan_tournament.test_team_waitlist_routes import (
    _new_team,
    _queue,
    _register,
    _waiting_team_ids,
)
from tests.integration.services.lan_tournament.test_waitlist_routes import (
    _assign_orga,
    _get,
    _open_tournament,
    _post,
    _set_status,
    administrator,
    any_site_app,
    german,
    german_translations,
    gv_app,
    gv_site,
    make_player,
    SITE,
    ticket_category,
    tv36_app,
    tv36_site,
)


ADMIN = 'http://admin.acmecon.test/lan-tournaments/tournaments'
WARNING = 'data-team-incomplete'


def _knockout(party, *, team=False, max_teams=4):
    size = {'min_players_in_team': 2, 'max_players_in_team': 2}
    return _open_tournament(
        party,
        max_players=None if team else 8,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        max_teams=max_teams if team else None,
        details=TournamentDetails(
            waitlist_enabled=team,
            waitlist_auto_promote=True,
            individual_signup=True,
        ),
        **(size if team else {}),
    )


def _highscore(party, **kwargs):
    return _open_tournament(
        party,
        max_players=None,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        **kwargs,
    )


def _add_member(tournament, team, make_player):
    member = make_player('Member')
    participant = _register(tournament, member)
    joined = tournament_team_service.join_team(
        participant.id, team.id, by_player=True
    )
    assert joined.is_ok(), joined.unwrap_err()
    return member


def _generate(tournament, user):
    target = tournament_seeding_service.INITIAL_TARGET
    board = tournament_seeding_service.get_board(
        tournament.id, target, initiator_id=user.id
    ).unwrap()
    generated = tournament_seeding_service.generate_from_seeding(
        tournament.id,
        target,
        expected_version=board.version,
        initiator_id=user.id,
    )
    assert generated.is_ok(), generated.unwrap_err()


def _status(tournament):
    return tournament_service.get_tournament(tournament.id).tournament_status


def test_incomplete_team_blocks_the_start(any_site_app, party, make_player):
    tournament = _knockout(party, team=True)
    full = _new_team(tournament, make_player, 'Full')
    _add_member(tournament, full, make_player)
    short = _new_team(tournament, make_player, 'Short')
    _set_status(tournament, S.REGISTRATION_CLOSED)
    orga = _assign_orga(make_player, tournament)
    _generate(tournament, orga)

    page = _get(any_site_app, f'{SITE}/{tournament.id}', orga)
    assert 'data-lt-start-gate="blocked"' in page
    assert f'{short.name} (1/2)' in page
    assert f'{full.name} (' not in page

    _, flashes = _post(
        any_site_app, orga, f'{SITE}/orga/tournaments/{tournament.id}/start'
    )
    assert [category for category, _ in flashes] == ['danger']
    assert _status(tournament) is S.REGISTRATION_CLOSED

    added = tournament_team_service.join_team(
        _register_late(tournament, make_player).id, short.id
    )
    assert added.is_ok(), added.unwrap_err()
    _generate(tournament, orga)
    _set_status(tournament, S.ONGOING)


def _register_late(tournament, make_player):
    result = tournament_participant_service.admin_add_participant(
        tournament.id, make_player('Late').id
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()[0]


def test_team_without_minimum_starts(site_app, party, make_player):
    tournament = _highscore(
        party, contestant_type=ContestantType.TEAM, max_players_in_team=3
    )
    _new_team(tournament, make_player, 'Any')
    _set_status(tournament, S.REGISTRATION_CLOSED)
    _set_status(tournament, S.ONGOING)


def test_incomplete_team_is_warned_and_skipped(
    any_site_app, party, make_player
):
    tournament = _knockout(party, team=True, max_teams=1)
    regular = _new_team(tournament, make_player, 'Regular')
    first = _new_team(tournament, make_player, 'First')
    second = _new_team(tournament, make_player, 'Second')
    member = _add_member(tournament, second, make_player)

    # The warning stands before any place is free.
    for path in (f'{SITE}/{tournament.id}', f'{SITE}/teams/{first.id}'):
        assert WARNING in _get(any_site_app, path, first.captain)
    for path in (f'{SITE}/{tournament.id}', f'{SITE}/teams/{second.id}'):
        assert WARNING not in _get(any_site_app, path, member)

    left = tournament_participant_service.leave_tournament(
        tournament.id, regular.participant_id
    )
    assert left.is_ok(), left.unwrap_err()

    # The complete second team overtakes, the first one keeps its entry.
    assert _waiting_team_ids(tournament) == [first.id]
    (entry,) = _queue(tournament)
    assert entry.last_skip_reason == (
        tournament_waitlist_service.TEAM_SKIP_INCOMPLETE
    )


def test_completed_team_moves_up_at_once(site_app, party, make_player):
    tournament = _knockout(party, team=True, max_teams=1)
    regular = _new_team(tournament, make_player, 'Regular')
    waiting = _new_team(tournament, make_player, 'Waiting')
    tournament_participant_service.leave_tournament(
        tournament.id, regular.participant_id
    )
    assert _waiting_team_ids(tournament) == [waiting.id]

    _add_member(tournament, waiting, make_player)

    assert _waiting_team_ids(tournament) == []


def test_completion_with_open_matches_needs_consent(
    any_site_app, party, make_player
):
    tournament = _knockout(party)
    for index in range(3):
        _register(tournament, make_player(f'P{index}'))
    _set_status(tournament, S.REGISTRATION_CLOSED)
    orga = _assign_orga(make_player, tournament)
    _generate(tournament, orga)
    _set_status(tournament, S.ONGOING)

    page = _get(any_site_app, f'{SITE}/{tournament.id}', orga)
    assert '3 matches have no confirmed result yet.' in page
    assert 'name="ack_open_matches"' in page

    url = f'{SITE}/orga/tournaments/{tournament.id}/complete'
    _, flashes = _post(any_site_app, orga, url)
    assert [category for category, _ in flashes] == ['danger']
    assert _status(tournament) is S.ONGOING

    _post(any_site_app, orga, url, ack_open_matches='1')
    assert _status(tournament) is S.COMPLETED


def test_scores_are_final_after_completion(site_app, party, make_player):
    tournament = _highscore(party, contestant_type=ContestantType.SOLO)
    first, second = (
        _register(tournament, make_player(f'H{index}')).id for index in range(2)
    )
    _set_status(tournament, S.REGISTRATION_CLOSED)
    _set_status(tournament, S.ONGOING)
    submit = tournament_score_service.submit_score
    assert submit(tournament.id, 100, participant_id=first).is_ok()
    assert submit(tournament.id, 90, participant_id=second).is_ok()
    _set_status(tournament, S.COMPLETED)

    error = tournament_score_service.SCORES_FINAL_ERROR
    late = submit(tournament.id, 120, participant_id=second)
    assert late.unwrap_err() == error
    deleted = tournament_score_service.delete_scores_for_tournament(
        tournament.id
    )
    assert deleted.unwrap_err() == error
    board = tournament_score_service.get_leaderboard(tournament.id).unwrap()
    assert [entry.score for entry in board] == [100, 90]

    reopened = tournament_service.change_status(
        tournament.id, S.ONGOING, allow_completed_reopen=True
    )
    assert reopened.is_ok(), reopened.unwrap_err()
    assert submit(tournament.id, 120, participant_id=second).is_ok()


def test_waiting_team_cannot_score(site_app, party, make_player):
    tournament = _highscore(
        party,
        contestant_type=ContestantType.TEAM,
        max_players_in_team=2,
        max_teams=1,
        details=TournamentDetails(
            waitlist_enabled=True, individual_signup=True
        ),
    )
    regular = _new_team(tournament, make_player, 'Regular')
    waiting = _new_team(tournament, make_player, 'Waiting')
    url = f'{SITE}/{tournament.id}/highscore/submit'

    _, flashes = _post(site_app, waiting.captain, url, score='50')
    assert flashes == [
        ('danger', tournament_score_service.TEAM_WAITING_ERROR)
    ]
    _, flashes = _post(site_app, regular.captain, url, score='40')
    assert [category for category, _ in flashes] == ['success']

    (entry,) = tournament_score_service.get_leaderboard(tournament.id).unwrap()
    assert entry.team_id == regular.id
    tournament = tournament_repository.get_tournament(tournament.id)
    assert not tournament_score_service.can_submit_score(
        tournament, waiting.captain.id
    )


def test_team_page_names_the_missing_ticket(any_site_app, party, make_player):
    tournament = _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        max_players_in_team=3,
        details=TournamentDetails(individual_signup=False),
    )
    captain = make_player('Captain')
    team = tournament_team_service.create_team(
        tournament.id, f'T{captain.screen_name}', captain.id, by_player=True
    ).unwrap()[0]
    url = f'{SITE}/teams/{team.id}'
    notice = 'You need a ticket for this party to take part.'

    without = _get(any_site_app, url, make_player('NoTicket', ticket=False))
    assert notice in without
    assert f'{url}/join' not in without
    assert notice not in _get(any_site_app, url, make_player('Ticket'))
