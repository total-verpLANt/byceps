from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from byceps.services.lan_tournament.models.contestant_type import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_personal_service import (
    evaluate_participation,
    find_own_match,
    find_own_tasks,
)

from .test_tournament_personal_service import (
    evaluate,
    match,
    participant,
    side,
    tournament,
)


def entry_with_match(*, opponents=1, confirmed=False, **tournament_kwargs):
    t = tournament(**tournament_kwargs)
    p = participant(t)
    m = match(t, confirmed_by='orga' if confirmed else None)
    others = [side(m) for _ in range(opponents)]
    return evaluate(t, p, (m, [side(m, p), *others])), others


def overview(*entries, participants=None, teams=None):
    return {
        'entries': list(entries),
        'participants_by_id': participants or {},
        'teams_by_id': teams or {},
    }


def test_find_own_match_returns_first_open_match_by_position():
    done, _ = entry_with_match(confirmed=True)
    first, [opponent] = entry_with_match()
    second, _ = entry_with_match()
    names = {opponent.participant_id: SimpleNamespace(screen_name='Rival')}

    found = find_own_match(
        overview(done, first, second, participants=names), 'Me'
    )

    assert found.tournament == first.tournament
    assert found.match == first.ready_matches[0].match
    assert found.own_name == 'Me'
    assert found.opponent_name == 'Rival'
    assert found.opponent_count == 1


def test_find_own_match_skips_paused_and_needs_attention():
    paused, _ = entry_with_match(tournament_status=TournamentStatus.PAUSED)
    closed, _ = entry_with_match(
        tournament_status=TournamentStatus.REGISTRATION_CLOSED
    )
    flagged, _ = entry_with_match()
    flagged = replace(flagged, needs_attention=True)
    running, _ = entry_with_match()

    found = find_own_match(overview(paused, closed, flagged, running), 'Me')

    assert found.tournament == running.tournament
    assert found.opponent_name is None


def test_find_own_match_limits_to_tournament():
    first, _ = entry_with_match()
    second, _ = entry_with_match()
    view = overview(first, second)

    found = find_own_match(view, 'Me', second.tournament.id)

    assert found.tournament == second.tournament
    assert find_own_match(view, 'Me', tournament().id) is None


def test_find_own_match_counts_several_opponents():
    entry, others = entry_with_match(opponents=3)
    names = {
        o.participant_id: SimpleNamespace(screen_name='Rival') for o in others
    }

    found = find_own_match(overview(entry, participants=names), 'Me')

    assert found.opponent_count == 3
    assert found.opponent_name is None


def test_find_own_match_returns_none_without_open_match():
    done, _ = entry_with_match(confirmed=True)
    alone, _ = entry_with_match(opponents=0)

    assert find_own_match(overview(done, alone), 'Me') is None
    assert find_own_match(overview(), 'Me') is None


def test_find_own_match_names_teams():
    t = tournament(contestant_type=ContestantType.TEAM)
    own_id, other_id = uuid4(), uuid4()
    p = replace(participant(t), team_id=own_id)
    m = match(t)
    sides = [
        side(m, participant_id=None, team_id=own_id),
        side(m, participant_id=None, team_id=other_id),
    ]
    teams = {
        own_id: SimpleNamespace(name='Our Team'),
        other_id: SimpleNamespace(name='Their Team'),
    }

    found = find_own_match(
        overview(evaluate(t, p, (m, sides)), teams=teams), 'Me'
    )

    assert found.own_name == 'Our Team'
    assert found.opponent_name == 'Their Team'


def test_find_own_tasks_lists_every_open_match_then_highscores():
    t = tournament()
    p = participant(t)
    m1, m2 = match(t, match_order=0), match(t, match_order=1)
    two = evaluate(
        t, p, (m1, [side(m1, p), side(m1)]), (m2, [side(m2, p), side(m2)])
    )
    score_t = tournament(
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
    )
    score = evaluate(score_t, participant(score_t))

    tasks = find_own_tasks(overview(score, two), 'Me')

    assert [t.match and t.match.match for t in tasks] == [m1, m2, None]
    assert tasks[-1].tournament == score_t


def test_find_own_tasks_skips_what_is_not_up_now():
    paused, _ = entry_with_match(tournament_status=TournamentStatus.PAUSED)
    done, _ = entry_with_match(confirmed=True)
    alone, _ = entry_with_match(opponents=0)
    score_t = tournament(
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
    )
    complete = evaluate_participation(
        score_t,
        participant(score_t),
        [],
        {},
        highscore_results_complete=True,
    )

    assert find_own_tasks(overview(paused, done, alone, complete), 'Me') == []
