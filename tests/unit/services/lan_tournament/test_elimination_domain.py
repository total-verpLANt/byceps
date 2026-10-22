from dataclasses import replace
from datetime import datetime, timedelta, UTC
from uuid import uuid4

import pytest

from byceps.services.lan_tournament import (
    tournament_domain_service,
    tournament_qualification_domain_service as qualification_domain,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.contestant_type import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatch,
)
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    contestant_out_reason,
    FfaLobbyView,
    OutReason,
    participant_out_reason,
)


NOT_OUT = OutReason.NOT_OUT
BRACKET_LOSS = OutReason.BRACKET_LOSS
FFA_CUT = OutReason.FFA_CUT
NOT_QUALIFIED = OutReason.NOT_QUALIFIED
NOT_ON_ROSTER = OutReason.NOT_ON_ROSTER

BASE = datetime(2026, 1, 1, tzinfo=UTC)

IDS = {name: str(uuid4()) for name in 'abcdefgh'}


def tournament(**kwargs):
    return tournament_domain_service.create_tournament(
        'party',
        'Cup',
        **{
            'tournament_status': TournamentStatus.ONGOING,
            'game_format': GameFormat.ONE_V_ONE,
            'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
            **kwargs,
        },
    )[0]


def ffa_tournament(mode=EliminationMode.SINGLE_ELIMINATION, **kwargs):
    return tournament(
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=mode,
        **{'advancement_count': 2, **kwargs},
    )


def rr_with_playoffs(**kwargs):
    return tournament(
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        **kwargs,
    )


def highscore_with_playoffs(**kwargs):
    return tournament(
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        playoff_game_format=GameFormat.FREE_FOR_ALL,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        **kwargs,
    )


def release(t):
    return replace(t, playoff_released_at=BASE)


def participant(t, **kwargs):
    return TournamentParticipant(
        id=uuid4(),
        user_id=uuid4(),
        tournament_id=t.id,
        substitute_player=False,
        team_id=None,
        created_at=BASE,
        **kwargs,
    )


def match(t, **kwargs):
    return TournamentMatch(
        **{
            'id': uuid4(),
            'tournament_id': t.id,
            'group_order': None,
            'match_order': 0,
            'round': 0,
            'next_match_id': None,
            'confirmed_by': None,
            'created_at': BASE,
            **kwargs,
        }
    )


def side(m, who, score=None):
    return TournamentMatchToContestant(
        id=uuid4(),
        tournament_match_id=m.id,
        team_id=None,
        participant_id=who,
        score=score,
        created_at=BASE,
    )


def played(t, a, b, score_a, score_b, **kwargs):
    m = match(t, confirmed_by=uuid4(), **kwargs)
    return m, [side(m, a, score_a), side(m, b, score_b)]


def pending(t, a, b, **kwargs):
    m = match(t, **kwargs)
    return m, [side(m, a), side(m, b)]


def verdict(t, who, *entries, **kwargs):
    return contestant_out_reason(
        t,
        str(who),
        [m for m, _ in entries],
        {m.id: cs for m, cs in entries},
        **kwargs,
    )


def view(
    ranking,
    cut,
    *,
    bracket=None,
    confirmed=True,
    phase=1,
    minutes=0,
    round_number=0,
):
    lobby_match = TournamentMatch(
        id=uuid4(),
        tournament_id=uuid4(),
        group_order=0,
        match_order=0,
        round=round_number,
        next_match_id=None,
        confirmed_by=uuid4() if confirmed else None,
        created_at=BASE + timedelta(minutes=minutes),
        bracket=bracket,
        phase=phase,
    )
    return FfaLobbyView(
        match=lobby_match, ranking=ranking, cut=cut, round_confirmed=confirmed
    )


def lobby(points, cut, *, orders=(), **kwargs):
    ranking = qualification_domain.classify_ties(
        qualification_domain.rank_by_value(
            'ffa:SE:0:0',
            {IDS[name]: value for name, value in points.items()},
            higher_is_better=True,
            orders=[tuple(IDS[name] for name in o) for o in orders],
        ),
        cut=cut,
        plain_winner=False,
    )
    return view(ranking, cut, **kwargs)


def ffa_verdict(t, name, *lobbies):
    return contestant_out_reason(
        t, IDS[name], [], {}, ffa_lobbies=list(lobbies)
    )


# -------------------------------------------------------------------- #
# 1v1 brackets


# fmt: off
@pytest.mark.parametrize(
    'kwargs',
    [
        pytest.param({'bracket': None, 'round': 1}, id='final'),
        pytest.param({'bracket': Bracket.THIRD_PLACE, 'round': 1}, id='third_place'),
        pytest.param({'bracket': None, 'round': 0, 'next_match_id': uuid4()}, id='early_round_without_p3'),
    ],
)
# fmt: on
def test_se_terminal_loss_is_out(kwargs):
    t = tournament()
    a, b = uuid4(), uuid4()
    entry = played(t, a, b, 2, 1, **kwargs)

    assert verdict(t, b, entry) == BRACKET_LOSS
    assert verdict(t, a, entry) == NOT_OUT


# fmt: off
@pytest.mark.parametrize(
    'p3_scores,expected',
    [
        pytest.param(None,   NOT_OUT,      id='p3_pending'),
        pytest.param((1, 2), BRACKET_LOSS, id='p3_lost'),
        pytest.param((2, 1), NOT_OUT,      id='p3_won'),
    ],
)
# fmt: on
def test_se_semifinal_loser_waits_for_p3(p3_scores, expected):
    t = tournament()
    a, b, c = uuid4(), uuid4(), uuid4()
    p3_id = uuid4()
    semifinal = played(
        t, a, b, 2, 1, next_match_id=uuid4(), loser_next_match_id=p3_id
    )
    p3_kwargs = {'id': p3_id, 'bracket': Bracket.THIRD_PLACE, 'round': 1}
    if p3_scores is None:
        p3 = pending(t, b, c, **p3_kwargs)
    else:
        p3 = played(t, b, c, *p3_scores, **p3_kwargs)

    assert verdict(t, b, semifinal, p3) == expected
    assert verdict(t, a, semifinal, p3) == NOT_OUT


# fmt: off
@pytest.mark.parametrize(
    'lb_scores,expected',
    [
        pytest.param(None,   NOT_OUT,      id='first_loss_lb_pending'),
        pytest.param((2, 1), NOT_OUT,      id='lb_won'),
        pytest.param((1, 2), BRACKET_LOSS, id='second_loss'),
    ],
)
# fmt: on
def test_de_first_loss_not_out_second_loss_out(lb_scores, expected):
    t = tournament(elimination_mode=EliminationMode.DOUBLE_ELIMINATION)
    a, b, c = uuid4(), uuid4(), uuid4()
    lb_id = uuid4()
    winners = played(
        t,
        a,
        b,
        2,
        1,
        bracket=Bracket.WINNERS,
        next_match_id=uuid4(),
        loser_next_match_id=lb_id,
    )
    lb_kwargs = {'id': lb_id, 'bracket': Bracket.LOSERS}
    if lb_scores is None:
        losers = pending(t, b, c, **lb_kwargs)
    else:
        losers = played(t, b, c, *lb_scores, **lb_kwargs)

    assert verdict(t, b, winners, losers) == expected
    assert verdict(t, a, winners, losers) == NOT_OUT


# fmt: off
@pytest.mark.parametrize(
    'first_scores,reset,reset_scores,expected_wb,expected_lb',
    [
        pytest.param((1, 2), True,  None,   NOT_OUT, NOT_OUT,      id='reset_pending'),
        pytest.param((1, 2), True,  (2, 1), NOT_OUT, BRACKET_LOSS,  id='reset_won_by_wb_champion'),
        pytest.param((1, 2), True,  (1, 2), BRACKET_LOSS, NOT_OUT,  id='reset_won_by_lb_champion'),
        pytest.param((2, 1), False, None,   NOT_OUT, BRACKET_LOSS,  id='wb_champion_wins_without_reset'),
    ],
)
# fmt: on
def test_de_grand_final_reset_pending_not_out(
    first_scores, reset, reset_scores, expected_wb, expected_lb
):
    t = tournament(elimination_mode=EliminationMode.DOUBLE_ELIMINATION)
    wb, lb = uuid4(), uuid4()
    reset_id = uuid4()
    first = played(
        t,
        wb,
        lb,
        *first_scores,
        bracket=Bracket.GRAND_FINAL,
        next_match_id=reset_id if reset else None,
    )
    entries = [first]
    if reset and reset_scores is None:
        entries.append(
            pending(t, wb, lb, id=reset_id, bracket=Bracket.GRAND_FINAL)
        )
    elif reset:
        entries.append(
            played(
                t,
                wb,
                lb,
                *reset_scores,
                id=reset_id,
                bracket=Bracket.GRAND_FINAL,
            )
        )

    assert verdict(t, wb, *entries) == expected_wb
    assert verdict(t, lb, *entries) == expected_lb


# fmt: off
@pytest.mark.parametrize(
    'confirmed,scores',
    [
        pytest.param(False, (2, 1),    id='unconfirmed'),
        pytest.param(True,  (2, 2),    id='draw'),
        pytest.param(True,  (2, None), id='missing_score'),
    ],
)
# fmt: on
def test_bracket_loss_needs_a_confirmed_decided_result(confirmed, scores):
    t = tournament()
    a, b = uuid4(), uuid4()
    m = match(t, confirmed_by=uuid4() if confirmed else None)
    entry = (m, [side(m, a, scores[0]), side(m, b, scores[1])])

    assert verdict(t, b, entry) == NOT_OUT


def test_confirmed_bye_is_not_out():
    t = tournament()
    a = uuid4()
    m = match(t, confirmed_by=uuid4())

    assert verdict(t, a, (m, [side(m, a, None)])) == NOT_OUT


def test_empty_slot_is_not_a_contestant():
    t = tournament()
    a, b = uuid4(), uuid4()
    m = match(t, confirmed_by=uuid4())
    empty = TournamentMatchToContestant(
        id=uuid4(),
        tournament_match_id=m.id,
        team_id=None,
        participant_id=None,
        score=0,
        created_at=BASE,
    )
    entry = (m, [side(m, a, 2), side(m, b, 1), empty])

    assert verdict(t, b, entry) == BRACKET_LOSS


# -------------------------------------------------------------------- #
# free-for-all


# fmt: off
@pytest.mark.parametrize(
    'bracket,confirmed,name,expected',
    [
        pytest.param(None,           True,  'a', NOT_OUT, id='single_track_first'),
        pytest.param(None,           True,  'b', NOT_OUT, id='single_track_on_the_cut'),
        pytest.param(None,           True,  'c', FFA_CUT, id='single_track_below_cut'),
        pytest.param(None,           True,  'd', FFA_CUT, id='single_track_last'),
        pytest.param(None,           False, 'c', NOT_OUT, id='single_track_round_open'),
        pytest.param(None,           False, 'd', NOT_OUT, id='single_track_last_round_open'),
        pytest.param(Bracket.LOSERS, True,  'c', FFA_CUT, id='losers_below_cut'),
        pytest.param(Bracket.LOSERS, False, 'c', NOT_OUT, id='losers_round_open'),
    ],
)
# fmt: on
def test_ffa_below_cut_after_round_confirmed_is_out(
    bracket, confirmed, name, expected
):
    mode = (
        EliminationMode.DOUBLE_ELIMINATION
        if bracket is not None
        else EliminationMode.SINGLE_ELIMINATION
    )
    t = ffa_tournament(mode)
    points = {'a': 10, 'b': 8, 'c': 5, 'd': 1}

    assert (
        ffa_verdict(
            t, name, lobby(points, 2, bracket=bracket, confirmed=confirmed)
        )
        == expected
    )


def forced_open_tie():
    """Build a ranking `rank_by_value` cannot: a tied member below the cut."""
    ranking = qualification_domain.Ranking(
        scope='ffa:SE:0:0',
        entries=tuple(
            qualification_domain.RankedEntry(
                contestant_id=IDS[name],
                rank=rank,
                shared=shared,
                decided_by=None,
                row=None,
                value=value,
            )
            for name, rank, shared, value in (
                ('a', 1, False, 10),
                ('b', 2, True, 5),
                ('c', 3, True, 5),
            )
        ),
        ties=(
            qualification_domain.TieBlock(
                scope='ffa:SE:0:0',
                contestant_ids=(IDS['b'], IDS['c']),
                rank_from=2,
                rank_to=3,
                decided=False,
                kind=qualification_domain.TieKind.CUT,
            ),
        ),
        open_matches=0,
    )
    return view(ranking, 2)


# fmt: off
@pytest.mark.parametrize(
    'make_lobby,name,expected',
    [
        pytest.param(lambda: lobby({'a': 10, 'b': 5, 'c': 5, 'd': 1}, 2), 'a', NOT_OUT, id='open_tie_above'),
        pytest.param(lambda: lobby({'a': 10, 'b': 5, 'c': 5, 'd': 1}, 2), 'b', NOT_OUT, id='open_tie_member_b'),
        pytest.param(lambda: lobby({'a': 10, 'b': 5, 'c': 5, 'd': 1}, 2), 'c', NOT_OUT, id='open_tie_member_c'),
        pytest.param(lambda: lobby({'a': 10, 'b': 5, 'c': 5, 'd': 1}, 2), 'd', FFA_CUT, id='open_tie_below_stays_cut'),
        pytest.param(forced_open_tie,                                      'c', NOT_OUT, id='open_tie_member_ranked_below_cut'),
        pytest.param(lambda: lobby({'a': 10, 'b': 5, 'c': 5, 'd': 1}, 2, orders=[('b', 'c')]), 'b', NOT_OUT, id='decided_tie_winner'),
        pytest.param(lambda: lobby({'a': 10, 'b': 5, 'c': 5, 'd': 1}, 2, orders=[('b', 'c')]), 'c', FFA_CUT, id='decided_tie_loser'),
    ],
)
# fmt: on
def test_ffa_undecided_cut_tie_not_out(make_lobby, name, expected):
    t = ffa_tournament()

    assert ffa_verdict(t, name, make_lobby()) == expected


# fmt: off
@pytest.mark.parametrize(
    'bracket,cut,expected',
    [
        pytest.param(Bracket.WINNERS, 2, NOT_OUT, id='winners_lone_lobby_drops_to_losers'),
        pytest.param(Bracket.LOSERS,  2, FFA_CUT, id='same_ranking_in_losers_is_cut'),
        pytest.param(Bracket.LOSERS,  3, NOT_OUT, id='lobby_cut_not_advancement_count'),
    ],
)
# fmt: on
def test_ffa_winners_lobby_uses_lobby_cut(bracket, cut, expected):
    t = ffa_tournament(EliminationMode.DOUBLE_ELIMINATION, advancement_count=3)
    points = {'a': 9, 'b': 5, 'c': 1}

    assert (
        ffa_verdict(t, 'c', lobby(points, cut, bracket=bracket)) == expected
    )


# fmt: off
@pytest.mark.parametrize(
    'name',
    [
        pytest.param('c', id='third'),
        pytest.param('d', id='last'),
    ],
)
# fmt: on
def test_ffa_winners_lobby_below_cut_is_not_out(name):
    t = ffa_tournament(EliminationMode.DOUBLE_ELIMINATION)
    points = {'a': 10, 'b': 8, 'c': 5, 'd': 1}
    winners = lobby(points, 2, bracket=Bracket.WINNERS)

    assert ffa_verdict(t, name, winners) == NOT_OUT


# fmt: off
@pytest.mark.parametrize(
    'bracket,expected',
    [
        pytest.param(None,                 FFA_CUT, id='single_track'),
        pytest.param(Bracket.LOSERS,       FFA_CUT, id='losers'),
        pytest.param(Bracket.WINNERS,      NOT_OUT, id='winners'),
        pytest.param(Bracket.GRAND_FINAL,  NOT_OUT, id='grand_final'),
        pytest.param(Bracket.THIRD_PLACE,  NOT_OUT, id='third_place'),
    ],
)
# fmt: on
def test_ffa_only_losers_and_single_track_lobbies_cut(bracket, expected):
    t = ffa_tournament()
    points = {'a': 10, 'b': 8, 'c': 5, 'd': 1}

    assert (
        ffa_verdict(t, 'd', lobby(points, 2, bracket=bracket)) == expected
    )


# fmt: off
@pytest.mark.parametrize(
    'newer_confirmed,expected',
    [
        pytest.param(False, NOT_OUT, id='newer_lobby_still_open'),
        pytest.param(True,  FFA_CUT, id='newer_lobby_cuts'),
    ],
)
# fmt: on
def test_ffa_latest_lobby_decides(newer_confirmed, expected):
    t = ffa_tournament(EliminationMode.DOUBLE_ELIMINATION)
    dropped_from_winners = lobby(
        {'a': 10, 'b': 8, 'c': 1}, 2, bracket=Bracket.WINNERS, minutes=0
    )
    losers = lobby(
        {'c': 1, 'd': 7, 'e': 9},
        1,
        bracket=Bracket.LOSERS,
        confirmed=newer_confirmed,
        minutes=5,
    )

    assert ffa_verdict(t, 'c', dropped_from_winners, losers) == expected
    assert ffa_verdict(t, 'c', losers, dropped_from_winners) == expected


def test_ffa_contestant_missing_from_the_ranking_is_not_out():
    t = ffa_tournament()
    points = {'a': 10, 'b': 8, 'c': 5, 'd': 1}

    assert ffa_verdict(t, 'e', lobby(points, 2)) == NOT_OUT
    assert ffa_verdict(t, 'e') == NOT_OUT


# -------------------------------------------------------------------- #
# phases and playoffs


# fmt: off
@pytest.mark.parametrize(
    'make_tournament',
    [
        pytest.param(rr_with_playoffs,        id='round_robin_playoffs'),
        pytest.param(highscore_with_playoffs, id='highscore_playoffs'),
    ],
)
# fmt: on
def test_rr_with_playoffs_non_qualifier_out_after_release(make_tournament):
    t = release(make_tournament())
    a, b, c = uuid4(), uuid4(), uuid4()
    qualifiers = frozenset({str(a), str(b)})

    assert (
        verdict(t, c, playoff_contestant_ids=qualifiers) == NOT_QUALIFIED
    )
    assert verdict(t, a, playoff_contestant_ids=qualifiers) == NOT_OUT


# fmt: off
@pytest.mark.parametrize(
    'make_tournament,released_then_undone',
    [
        pytest.param(rr_with_playoffs,        False, id='round_robin_playoffs'),
        pytest.param(highscore_with_playoffs, False, id='highscore_playoffs'),
        pytest.param(rr_with_playoffs,        True,  id='unreleased_again'),
    ],
)
# fmt: on
def test_rr_with_playoffs_before_release_not_out(
    make_tournament, released_then_undone
):
    t = make_tournament()
    if released_then_undone:
        t = replace(release(t), playoff_released_at=None)
    a, c = uuid4(), uuid4()
    lost = played(t, a, c, 3, 0, group_order=0)

    assert (
        verdict(t, c, lost, playoff_contestant_ids=frozenset({str(a)}))
        == NOT_OUT
    )


def test_released_playoffs_without_qualifier_ids_judge_phase_two_only():
    t = release(rr_with_playoffs())
    c = uuid4()

    assert verdict(t, c) == NOT_OUT
    assert verdict(t, c, playoff_contestant_ids=None) == NOT_OUT


# fmt: off
@pytest.mark.parametrize(
    'make_tournament,status',
    [
        pytest.param(lambda **kw: tournament(elimination_mode=EliminationMode.ROUND_ROBIN, **kw), TournamentStatus.ONGOING,   id='round_robin_ongoing'),
        pytest.param(lambda **kw: tournament(elimination_mode=EliminationMode.ROUND_ROBIN, **kw), TournamentStatus.COMPLETED, id='round_robin_completed'),
        pytest.param(lambda **kw: tournament(game_format=GameFormat.HIGHSCORE, elimination_mode=EliminationMode.NONE, **kw), TournamentStatus.ONGOING,   id='highscore_ongoing'),
        pytest.param(lambda **kw: tournament(game_format=GameFormat.HIGHSCORE, elimination_mode=EliminationMode.NONE, **kw), TournamentStatus.COMPLETED, id='highscore_completed'),
    ],
)
# fmt: on
def test_plain_rr_and_highscore_never_out(make_tournament, status):
    t = make_tournament(tournament_status=status)
    a, c = uuid4(), uuid4()
    lost = played(t, a, c, 3, 0, group_order=0)

    assert verdict(t, c, lost) == NOT_OUT
    assert verdict(t, a, lost) == NOT_OUT


# fmt: off
@pytest.mark.parametrize(
    'phase_two_scores,expected',
    [
        pytest.param(None,   NOT_OUT,      id='phase_two_not_played'),
        pytest.param((2, 1), NOT_OUT,      id='phase_two_won'),
        pytest.param((1, 2), BRACKET_LOSS, id='phase_two_lost'),
    ],
)
# fmt: on
def test_phase_two_bracket_rule_applies_to_qualifiers(
    phase_two_scores, expected
):
    t = release(rr_with_playoffs())
    q, other = uuid4(), uuid4()
    qualifiers = frozenset({str(q), str(other)})
    group_loss = played(t, other, q, 3, 0, group_order=0, phase=1)
    entries = [group_loss]
    if phase_two_scores is not None:
        entries.append(played(t, q, other, *phase_two_scores, phase=2))

    assert (
        verdict(t, q, *entries, playoff_contestant_ids=qualifiers) == expected
    )


# fmt: off
@pytest.mark.parametrize(
    'phase,expected',
    [
        pytest.param(2, FFA_CUT, id='phase_two_lobby'),
        pytest.param(1, NOT_OUT, id='phase_one_lobby_ignored'),
    ],
)
# fmt: on
def test_phase_two_ffa_rule_applies_to_qualifiers(phase, expected):
    t = release(highscore_with_playoffs(advancement_count=2))
    qualifiers = frozenset(IDS[name] for name in 'abcd')
    points = {'a': 10, 'b': 8, 'c': 5, 'd': 1}

    assert (
        contestant_out_reason(
            t,
            IDS['d'],
            [],
            {},
            ffa_lobbies=[lobby(points, 2, phase=phase)],
            playoff_contestant_ids=qualifiers,
        )
        == expected
    )


# -------------------------------------------------------------------- #
# participants


# fmt: off
@pytest.mark.parametrize(
    'status',
    [
        pytest.param(TournamentStatus.ONGOING,   id='ongoing'),
        pytest.param(TournamentStatus.PAUSED,    id='paused'),
        pytest.param(TournamentStatus.COMPLETED, id='completed'),
    ],
)
@pytest.mark.parametrize('contestant_out', list(OutReason))
# fmt: on
def test_teamless_participant_out_once_started(status, contestant_out):
    t = tournament(
        tournament_status=status, contestant_type=ContestantType.TEAM
    )

    assert (
        participant_out_reason(t, participant(t), contestant_out)
        == NOT_ON_ROSTER
    )


# fmt: off
@pytest.mark.parametrize(
    'kwargs,with_team',
    [
        pytest.param({'tournament_status': TournamentStatus.DRAFT,               'contestant_type': ContestantType.TEAM}, False, id='team_draft'),
        pytest.param({'tournament_status': TournamentStatus.REGISTRATION_OPEN,   'contestant_type': ContestantType.TEAM}, False, id='team_registration_open'),
        pytest.param({'tournament_status': TournamentStatus.REGISTRATION_CLOSED, 'contestant_type': ContestantType.TEAM}, False, id='team_registration_closed'),
        pytest.param({'tournament_status': TournamentStatus.CANCELLED,           'contestant_type': ContestantType.TEAM}, False, id='team_cancelled'),
        pytest.param({'tournament_status': TournamentStatus.ONGOING,             'contestant_type': ContestantType.SOLO}, False, id='solo_ongoing'),
        pytest.param({'tournament_status': TournamentStatus.COMPLETED,           'contestant_type': ContestantType.SOLO}, False, id='solo_completed'),
        pytest.param({'tournament_status': TournamentStatus.ONGOING,             'contestant_type': None, 'max_players_in_team': 1}, False, id='solo_derived'),
        pytest.param({'tournament_status': TournamentStatus.ONGOING,             'contestant_type': ContestantType.TEAM}, True,  id='team_member_ongoing'),
    ],
)
@pytest.mark.parametrize('contestant_out', list(OutReason))
# fmt: on
def test_teamless_participant_live_before_start_and_in_solo(
    kwargs, with_team, contestant_out
):
    t = tournament(**kwargs)
    p = replace(participant(t), team_id=uuid4() if with_team else None)

    assert participant_out_reason(t, p, contestant_out) == contestant_out


def test_team_size_derives_a_team_tournament_without_contestant_type():
    t = tournament(contestant_type=None, max_players_in_team=3)

    assert participant_out_reason(t, participant(t), NOT_OUT) == NOT_ON_ROSTER


# fmt: off
@pytest.mark.parametrize(
    'make_lobbies,expected',
    [
        pytest.param(
            lambda: [
                lobby({'b': 8, 'c': 5, 'd': 1}, 3),
                lobby({'b': 8, 'c': 5}, 2, round_number=1, minutes=5, confirmed=False),
            ],
            FFA_CUT,
            id='single_track_later_round_without_them',
        ),
        pytest.param(
            lambda: [
                lobby({'b': 8, 'c': 5, 'd': 1}, 3),
                lobby({'b': 8, 'd': 5}, 1, round_number=1, minutes=5, confirmed=False),
            ],
            NOT_OUT,
            id='single_track_later_round_holds_them',
        ),
        pytest.param(
            lambda: [
                lobby({'b': 8, 'c': 5, 'd': 1}, 3, bracket=Bracket.LOSERS),
                lobby({'b': 8, 'c': 5}, 2, bracket=Bracket.LOSERS, round_number=1, minutes=5, confirmed=False),
            ],
            FFA_CUT,
            id='losers_later_round_without_them',
        ),
        pytest.param(
            lambda: [
                lobby({'b': 8, 'c': 5, 'd': 1}, 3, bracket=Bracket.WINNERS),
                lobby({'b': 8, 'c': 5}, 2, bracket=Bracket.WINNERS, round_number=1, minutes=5, confirmed=False),
            ],
            NOT_OUT,
            id='winners_later_round_never_cuts',
        ),
        pytest.param(
            lambda: [
                lobby({'b': 8, 'c': 5, 'd': 1}, 3),
                lobby({'b': 8, 'c': 5}, 2, phase=2, round_number=1, minutes=5, confirmed=False),
            ],
            NOT_OUT,
            id='later_round_of_another_phase_is_ignored',
        ),
        pytest.param(
            lambda: [
                lobby({'b': 8, 'c': 5, 'd': 1}, 3),
                lobby({'b': 8, 'c': 5}, 2, bracket=Bracket.GRAND_FINAL, round_number=1, minutes=5, confirmed=False),
            ],
            NOT_OUT,
            id='later_round_of_another_bracket_is_ignored',
        ),
        pytest.param(
            lambda: [
                lobby({'b': 8, 'c': 5, 'd': 1}, 3),
                lobby({'b': 8, 'c': 5}, 2, round_number=0, minutes=5, confirmed=False),
            ],
            NOT_OUT,
            id='same_round_is_not_a_later_round',
        ),
    ],
)
# fmt: on
def test_ffa_later_round_without_the_contestant_cuts_them(
    make_lobbies, expected
):
    t = ffa_tournament(EliminationMode.DOUBLE_ELIMINATION)

    assert ffa_verdict(t, 'd', *make_lobbies()) == expected


def test_ffa_contestant_without_a_lobby_ignores_later_rounds():
    t = ffa_tournament()
    later = lobby({'b': 8, 'c': 5}, 2, round_number=1, minutes=5)

    assert ffa_verdict(t, 'e', later) == NOT_OUT
