"""
tests.integration.services.lan_tournament.test_removed_side_results
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A removed side takes no title, leaves a reopened match and wins no
walkover; completing by hand restores the winner.
"""

from itertools import count

import pytest

from byceps.services.lan_tournament import (
    signals,
    tournament_disqualification_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from .match_ops import build_ffa_round
from .test_dead_match_walkover import _Bracket, DE, SE


PARTY_ID = PartyID('lan-party-2026-removed-sides')

_names = count()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('removedsidesbrand', 'Removed Sides Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Removed Sides')


@pytest.fixture(scope='module')
def ticketed(make_user, make_ticket_category, party):
    category = make_ticket_category(party.id, 'Removed Sides Entry')
    users = [make_user(f'RemovedSide{i:02d}') for i in range(8)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    return users


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('RemovedSideAdmin')


def _create(ticketed, size, game_format, mode, **settings):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Removed side {next(_names)}',
        game_format=game_format,
        elimination_mode=mode,
        contestant_type=ContestantType.SOLO,
        max_players=8,
        **settings,
    ).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_OPEN
    ).unwrap()
    for user in ticketed[:size]:
        tournament_participant_service.join_tournament(
            tournament.id, user.id
        ).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_CLOSED
    ).unwrap()
    return tournament


@pytest.fixture
def start(ticketed, admin):
    def _start(size, mode=SE):
        tournament = _create(
            ticketed,
            size,
            GameFormat.ONE_V_ONE,
            mode,
            use_bracket_reset=mode is DE,
        )
        generate = (
            tournament_match_service.generate_double_elimination_bracket
            if mode is DE
            else tournament_match_service.generate_single_elimination_bracket
        )
        generate(tournament.id, initiator_id=admin.id).unwrap()
        tournament_service.change_status(
            tournament.id, TournamentStatus.ONGOING
        ).unwrap()
        return _Bracket(tournament.id, admin)

    return _start


def _disqualify(b, participant_id):
    return tournament_disqualification_service.disqualify(
        b.id, participant_id=participant_id, public_text='x', initiator=b.admin
    )


def _reopen(b):
    tournament_service.change_status(
        b.id,
        TournamentStatus.ONGOING,
        b.admin.id,
        allow_completed_reopen=True,
    ).unwrap()


def _complete(b):
    tournament_service.change_status(
        b.id, TournamentStatus.COMPLETED, b.admin.id, ack_open_matches=True
    ).unwrap()


def test_disqualified_winner_of_three_way_final_is_no_champion(start):
    b = start(3)
    b.play(b.next_open())
    champion, runner_up = b.play(b.next_open())
    _disqualify(b, champion).unwrap()

    b.play_out()

    assert b.is_completed
    assert b.champion == runner_up


@pytest.mark.parametrize('mode', [SE, DE])
def test_disqualified_champion_is_not_restored_by_hand(start, mode):
    b = start(4, mode)
    b.play_out()
    champion = b.champion
    _reopen(b)
    _disqualify(b, champion).unwrap()

    if not b.is_completed:
        _complete(b)

    assert b.champion is not None
    assert b.champion != champion


def test_no_champion_if_both_finalists_are_disqualified(start):
    b = start(4)
    b.play_out()
    champion = b.champion
    (runner_up,) = [p for p in b.sides(b.match(1, 0).id) if p != champion]
    _reopen(b)
    _disqualify(b, champion).unwrap()
    _disqualify(b, runner_up).unwrap()

    _complete(b)

    assert b.champion is None


def _finished_semifinal(start):
    b = start(4)
    semi = b.match(0, 0)
    winner, loser = b.play(semi)
    return b, semi, winner, loser


def test_retraction_drops_the_removed_side_and_walks_over(start):
    b, semi, winner, loser = _finished_semifinal(start)
    b.remove(loser)

    b.retract(b.get(semi.id))

    assert b.sides(semi.id) == [winner]
    assert b.confirmed(semi.id)
    assert b.sides(b.match(1, 0).id) == [winner]


def test_removed_runner_up_never_takes_the_title(start):
    b = start(4)
    b.play(b.match(0, 0))
    b.play(b.match(0, 1))
    final = b.match(1, 0)
    winner, runner_up = b.play(final)
    _reopen(b)
    _disqualify(b, runner_up).unwrap()

    b.retract(b.get(final.id))

    assert b.sides(final.id) == [winner]
    assert b.is_completed
    assert b.champion == winner


def test_correction_of_an_earlier_match_drops_the_removed_side(start):
    b = start(8)
    b.play(b.match(0, 0))
    first = b.match(0, 0)
    a, z = b.sides(first.id)
    b.play(b.match(0, 1))
    semi = b.match(1, 0)
    kept, gone = b.play(semi)
    b.remove(gone)
    assert gone != a

    b.swap_result(first)

    assert gone not in b.sides(semi.id)
    assert z in b.sides(semi.id)
    assert b.confirmed(semi.id)
    assert b.sides(b.match(2, 0).id) == [z]


def test_retraction_with_both_sides_removed_still_finishes(start):
    b, semi, a, z = _finished_semifinal(start)
    b.remove(z)
    b.remove(a)
    survivor, _ = b.play(b.match(0, 1))
    assert b.is_completed

    b.retract(b.get(semi.id))

    assert b.sides(semi.id) == []
    assert b.is_completed
    assert b.champion == survivor


def test_stale_removed_side_wins_no_walkover(start):
    b, semi, winner, loser = _finished_semifinal(start)
    b.remove(loser)
    # A removed side left in an open match, as older data may have it.
    tournament_repository.unconfirm_match(semi.id)
    tournament_repository.delete_contestant_from_match(
        b.match(1, 0).id, participant_id=winner
    )
    tournament_repository.commit_session()

    b.remove(winner)

    assert loser not in b.sides(b.match(1, 0).id)
    assert b.champion != loser


def _round_robin_or_ffa(ticketed, admin, game_format):
    if game_format is GameFormat.ONE_V_ONE:
        tournament = _create(
            ticketed, 3, game_format, EliminationMode.ROUND_ROBIN
        )
        tournament_match_service.generate_round_robin_bracket(
            tournament.id
        ).unwrap()
    else:
        tournament = _create(
            ticketed,
            3,
            game_format,
            SE,
            group_size_min=2,
            group_size_max=4,
            advancement_count=1,
            point_table=[10, 6, 3],
        )
        build_ffa_round(tournament.id, initiator_id=admin.id).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING
    ).unwrap()
    return _Bracket(tournament.id, admin)


@pytest.mark.parametrize(
    'game_format', [GameFormat.ONE_V_ONE, GameFormat.FREE_FOR_ALL]
)
def test_completion_by_hand_restores_the_winner(ticketed, admin, game_format):
    b = _round_robin_or_ffa(ticketed, admin, game_format)
    if game_format is GameFormat.ONE_V_ONE:
        order = sorted({p for m in b.matches for p in b.sides(m.id)}, key=str)
        for m in b.matches:
            b.win(m, min(b.sides(m.id), key=order.index))
    else:
        (lobby,) = b.matches
        tournament_match_service.set_and_confirm_ffa_match(
            lobby.id,
            {str(p): place for place, p in enumerate(b.sides(lobby.id), 1)},
            admin.id,
        ).unwrap()
    champion = b.champion
    assert champion is not None

    _reopen(b)
    assert b.champion is None
    _complete(b)

    assert b.champion == champion


def test_retraction_reaching_a_match_over_both_feeders_walks_through(start):
    b = start(5, DE)
    wb = Bracket.WINNERS
    first = b.match(0, 1, wb)
    low, third = b.sides(first.id)
    b.win(first, third)
    top = next(p for p in b.sides(b.match(1, 0, wb).id) if p != third)
    b.win(b.match(1, 0, wb), top)
    semi = b.match(1, 1, wb)
    fourth, survivor = b.sides(semi.id)
    b.win(semi, survivor)
    b.remove(top)
    _disqualify(b, third).unwrap()
    _disqualify(b, fourth).unwrap()

    confirmed = []

    def record(sender, *, event):
        confirmed.append(event.match_id)

    with signals.match_confirmed.connected_to(record):
        b.retract(b.get(semi.id))

    assert confirmed
    assert len(confirmed) == len(set(confirmed))
    last_losers_match = b.match(4, 0, Bracket.LOSERS)
    assert b.sides(last_losers_match.id) == [low]
    assert b.confirmed(last_losers_match.id)
    final = b.match(0, 0, Bracket.GRAND_FINAL)
    assert sorted(b.sides(final.id)) == sorted([survivor, low])
    b.win(final, survivor)
    assert b.is_completed
    assert b.champion == survivor
