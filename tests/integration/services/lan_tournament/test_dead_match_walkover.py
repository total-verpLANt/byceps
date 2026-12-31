"""
tests.integration.services.lan_tournament.test_dead_match_walkover
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A match no second contestant can reach any more is a walkover, and it
can be taken back with the result that caused it.
"""

from itertools import count

import pytest

from byceps.services.lan_tournament import (
    signals,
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
from byceps.services.lan_tournament.models.tournament_match import (
    CorrectionCase,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service


PARTY_ID = PartyID('lan-party-2026-dead-matches')

SE = EliminationMode.SINGLE_ELIMINATION
DE = EliminationMode.DOUBLE_ELIMINATION

_names = count()


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Dead Matches')


@pytest.fixture(scope='module')
def ticketed(make_user, make_ticket_category, party):
    category = make_ticket_category(party.id, 'Dead Matches Entry')
    users = [make_user(f'DeadMatch{i:02d}') for i in range(8)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    return users


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('DeadMatchAdmin')


@pytest.fixture
def completed_events():
    received = []

    def handler(sender, *, event=None, **kwargs):
        received.append(event)

    signals.tournament_completed.connect(handler)
    yield received
    signals.tournament_completed.disconnect(handler)


@pytest.fixture
def start(ticketed, admin):
    """Return a factory for started solo brackets."""

    def _start(size, mode=SE, *, reset=True):
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID,
            f'Dead match {next(_names)}',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=mode,
            contestant_type=ContestantType.SOLO,
            max_players=8,
            use_bracket_reset=reset and mode is DE,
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


class _Bracket:
    def __init__(self, tournament_id, admin):
        self.id = tournament_id
        self.admin = admin

    @property
    def tournament(self):
        return tournament_service.get_tournament(self.id)

    @property
    def is_completed(self):
        return self.tournament.tournament_status is TournamentStatus.COMPLETED

    @property
    def champion(self):
        return self.tournament.winner_participant_id

    @property
    def matches(self):
        return sorted(
            tournament_match_service.get_matches_for_tournament_ordered(
                self.id
            ),
            key=lambda m: (str(m.bracket), m.round, m.match_order),
        )

    def match(self, round_, order, bracket=None):
        (found,) = [
            m
            for m in self.matches
            if (m.bracket, m.round, m.match_order) == (bracket, round_, order)
        ]
        return found

    def get(self, match_id):
        return tournament_match_service.get_match(match_id)

    def sides(self, match_id):
        return [
            c.participant_id
            for c in tournament_match_service.get_contestants_for_match(
                match_id
            )
        ]

    def confirmed(self, match_id):
        return self.get(match_id).confirmed_by is not None

    def play(self, match):
        """Let the first contestant win; return winner and loser."""
        winner, loser = self.sides(match.id)
        tournament_match_service.admin_set_and_confirm_match(
            match.id, self.admin.id, {winner: 10, loser: 1}
        ).unwrap()
        return winner, loser

    def win(self, match, winner):
        (loser,) = [p for p in self.sides(match.id) if p != winner]
        tournament_match_service.admin_set_and_confirm_match(
            match.id, self.admin.id, {winner: 10, loser: 1}
        ).unwrap()

    def next_open(self):
        return next(
            (
                m
                for m in self.matches
                if not self.confirmed(m.id) and len(self.sides(m.id)) == 2
            ),
            None,
        )

    def play_out(self):
        while (match := self.next_open()) is not None:
            self.play(match)

    def losses(self, participant_id):
        total = 0
        for m in self.matches:
            contestants = tournament_match_service.get_contestants_for_match(
                m.id
            )
            if self.confirmed(m.id) and len(contestants) == 2:
                total += any(
                    c.participant_id == participant_id and c.score == 1
                    for c in contestants
                )
        return total

    def remove(self, participant_id):
        tournament_participant_service.admin_remove_participant(
            self.id, participant_id, initiator=self.admin
        ).unwrap()

    def retract(self, match):
        tournament_match_service.unconfirm_match(
            match.id, self.admin.id
        ).unwrap()

    def swap_result(self, match):
        """Correct a played match so that the loser wins."""
        winner, loser = (
            c.participant_id
            for c in sorted(
                tournament_match_service.get_contestants_for_match(match.id),
                key=lambda c: -c.score,
            )
        )
        case, affected = tournament_match_service.classify_result_correction(
            match.id
        ).unwrap()
        tournament_match_service.correct_match_result(
            match.id,
            self.admin.id,
            reason='swapped',
            corrected_scores={winner: 1, loser: 10},
            ack_critical=True,
            acknowledged_match_ids=affected,
        ).unwrap()
        return case, affected


def _finalist_removed_before_the_other_semi(b):
    """Return the other semi-final and its two contestants."""
    finalist, _ = b.play(b.match(0, 0))
    b.remove(finalist)
    other = b.match(0, 1)
    winner, loser = b.play(other)
    return other, winner, loser


def test_lone_finalist_wins_by_walkover(start, completed_events):
    b = start(4)

    _, winner, _ = _finalist_removed_before_the_other_semi(b)

    final = b.match(1, 0)
    assert b.confirmed(final.id)
    assert b.sides(final.id) == [winner]
    assert b.is_completed
    assert b.champion == winner
    (event,) = completed_events
    assert event.winner_participant_id == winner


def test_three_players_with_the_bye_removed_first(start):
    b = start(3)
    final = b.match(1, 0)
    (seeded,) = b.sides(final.id)
    b.remove(seeded)
    (first,) = [
        m for m in b.matches if m.round == 0 and len(b.sides(m.id)) == 2
    ]
    (last,) = [m for m in b.matches if m.bracket == Bracket.THIRD_PLACE]

    winner, loser = b.play(first)

    assert b.is_completed
    assert b.champion == winner
    assert b.confirmed(final.id)
    assert b.confirmed(last.id)
    assert b.sides(last.id) == [loser]


def test_walkover_in_the_middle_of_the_bracket(start):
    b = start(8)
    finalist, _ = b.play(b.match(0, 0))
    b.remove(finalist)

    winner, _ = b.play(b.match(0, 1))

    semi, final = b.match(1, 0), b.match(2, 0)
    assert b.confirmed(semi.id)
    assert b.sides(final.id) == [winner]
    assert not b.confirmed(final.id)
    assert not b.is_completed


@pytest.mark.parametrize('other_semi_first', [True, False])
def test_both_contestants_of_a_semi_removed(start, other_semi_first):
    b = start(4)
    first, second = b.sides(b.match(0, 0).id)
    if other_semi_first:
        finalist, _ = b.play(b.match(0, 1))

    b.remove(first)
    b.remove(second)
    if not other_semi_first:
        finalist, _ = b.play(b.match(0, 1))

    assert b.is_completed
    assert b.champion == finalist


@pytest.mark.parametrize('mode', [SE, DE])
@pytest.mark.parametrize('size', [5, 6, 7])
def test_open_feeder_gets_no_early_walkover(start, mode, size):
    b = start(size, mode)
    played = []

    while not b.is_completed:
        match = next(
            m
            for m in b.matches
            if not b.confirmed(m.id) and len(b.sides(m.id)) == 2
        )
        b.play(match)
        played.append(match.id)

    # Every contestant but the champion loses once, twice in DE; SE has
    # the game for third place on top.
    assert len(played) == (2 * size - 2 if mode is DE else size)
    for m in b.matches:
        if b.confirmed(m.id) and m.id not in played:
            assert len(b.sides(m.id)) == 1


def test_retracting_the_source_takes_the_final_walkover_back(start):
    b = start(4)
    other, _, _ = _finalist_removed_before_the_other_semi(b)
    final = b.match(1, 0)

    case, affected = tournament_match_service.classify_result_correction(
        other.id
    ).unwrap()
    assert case is CorrectionCase.CONFIRMED_DOWNSTREAM
    assert final.id in affected

    b.retract(other)

    assert not b.confirmed(final.id)
    assert b.sides(final.id) == []
    assert not b.is_completed
    assert b.champion is None


def test_correcting_the_source_changes_the_champion(start):
    b = start(4)
    other, _, loser = _finalist_removed_before_the_other_semi(b)

    b.swap_result(other)

    assert b.sides(b.match(1, 0).id) == [loser]
    assert b.is_completed
    assert b.champion == loser


def _mid_bracket_walkover(start):
    b = start(8)
    finalist, _ = b.play(b.match(0, 0))
    b.remove(finalist)
    source = b.match(0, 1)
    winner, loser = b.play(source)
    return b, source, winner, loser


def test_retracting_the_source_takes_a_mid_walkover_back(start):
    b, source, _, _ = _mid_bracket_walkover(start)
    semi, final = b.match(1, 0), b.match(2, 0)

    _, affected = tournament_match_service.classify_result_correction(
        source.id
    ).unwrap()
    assert affected == [semi.id, final.id]

    b.retract(source)

    assert not b.confirmed(semi.id)
    assert b.sides(semi.id) == []
    assert b.sides(final.id) == []


def test_correcting_the_source_replaces_a_mid_walkover(start):
    b, source, _, loser = _mid_bracket_walkover(start)

    b.swap_result(source)

    semi, final = b.match(1, 0), b.match(2, 0)
    assert b.confirmed(semi.id)
    assert b.sides(semi.id) == [loser]
    assert b.sides(final.id) == [loser]


def test_correcting_past_a_removal_walkover(start):
    b = start(8)
    first_winner, _ = b.play(b.match(0, 0))
    source = b.match(0, 1)
    second_winner, second_loser = b.play(source)
    semi, final = b.match(1, 0), b.match(2, 0)
    b.remove(first_winner)
    assert b.confirmed(semi.id)
    assert b.sides(final.id) == [second_winner]

    b.swap_result(source)

    assert b.sides(final.id) == [second_loser]


def test_correcting_a_result_behind_a_losers_bracket_bye(start):
    b = start(5, DE)
    (source,) = [
        m
        for m in b.matches
        if m.bracket == Bracket.WINNERS
        and m.round == 0
        and len(b.sides(m.id)) == 2
    ]
    winner, loser = b.play(source)
    bye = b.get(source.loser_next_match_id)
    assert b.confirmed(bye.id)
    after_bye = b.get(bye.next_match_id)
    # Bring the other loser down and play the match behind the bye.
    (feeder,) = [
        m
        for m in b.matches
        if m.loser_next_match_id == after_bye.id and winner not in b.sides(m.id)
    ]
    b.play(feeder)
    if b.sides(after_bye.id)[0] != loser:
        first, second = b.sides(after_bye.id)
        tournament_match_service.admin_set_and_confirm_match(
            after_bye.id, b.admin.id, {second: 10, first: 1}
        ).unwrap()
    else:
        b.play(after_bye)
    onward = after_bye.next_match_id
    assert loser in b.sides(onward)

    b.swap_result(source)

    assert b.sides(bye.id) == [winner]
    assert b.confirmed(bye.id)
    assert not b.confirmed(after_bye.id)
    assert winner in b.sides(after_bye.id)
    assert loser not in b.sides(after_bye.id)
    assert loser not in b.sides(onward)


def _walkover_lb_final_by_dead_match(b):
    """Return WB and LB champion, who meet in grand final 1."""
    w, l1 = b.play(b.match(0, 1, Bracket.WINNERS))
    b.remove(w)
    champion, l2 = b.play(b.match(0, 0, Bracket.WINNERS))
    (lb,) = [
        m
        for m in b.matches
        if m.bracket == Bracket.LOSERS and set(b.sides(m.id)) == {l1, l2}
    ]
    b.win(lb, l1)
    return champion, l1


def _walkover_lb_final_by_removal(b):
    """Return WB and LB champion, who meet in grand final 1."""
    b.play(b.match(0, 0, Bracket.WINNERS))
    b.play(b.match(0, 1, Bracket.WINNERS))
    champion, dropped = b.play(b.match(1, 0, Bracket.WINNERS))
    survivor, _ = b.play(b.next_open())
    b.remove(dropped)
    return champion, survivor


LB_FINAL_WALKOVERS = [
    _walkover_lb_final_by_dead_match,
    _walkover_lb_final_by_removal,
]


@pytest.mark.parametrize('setup', LB_FINAL_WALKOVERS)
def test_walkover_lb_champion_gets_the_bracket_reset(start, setup):
    b = start(4, DE)
    wb_champion, lb_champion = setup(b)

    b.win(b.match(0, 0, Bracket.GRAND_FINAL), lb_champion)

    assert not b.is_completed
    reset = b.match(0, 1, Bracket.GRAND_FINAL)
    assert set(b.sides(reset.id)) == {wb_champion, lb_champion}
    b.win(reset, wb_champion)
    assert b.is_completed
    assert b.champion == wb_champion


@pytest.mark.parametrize('setup', LB_FINAL_WALKOVERS)
def test_walkover_lb_champion_without_bracket_reset(start, setup):
    b = start(4, DE, reset=False)
    _, lb_champion = setup(b)

    b.win(b.match(0, 0, Bracket.GRAND_FINAL), lb_champion)

    assert b.is_completed
    assert b.champion == lb_champion


def _walkover_with_loser_edge(start, *, cheat_order=1):
    """Walk over WB1-0 and the losers bracket match behind its loser edge."""
    b = start(8, DE)
    for order in {0, 1, 2, 3} - {cheat_order}:
        b.play(b.match(0, order, Bracket.WINNERS))
    first = b.match(0, cheat_order, Bracket.WINNERS)
    cheat, honest = b.play(first)
    b.remove(cheat)
    walkover = b.match(1, 0, Bracket.WINNERS)
    behind = walkover.loser_next_match_id
    (feeder,) = [
        m
        for m in b.matches
        if m.bracket == Bracket.LOSERS and m.next_match_id == behind
    ]
    return b, first, honest, walkover, behind, feeder


def test_correction_reopens_the_match_behind_the_loser_edge(start):
    b, first, honest, walkover, behind, feeder = _walkover_with_loser_edge(
        start
    )
    b.play(feeder)
    assert b.confirmed(behind)

    _, affected = b.swap_result(first)

    assert behind in affected
    assert not b.confirmed(behind)
    semi = b.get(walkover.id)
    (opponent,) = [p for p in b.sides(semi.id) if p != honest]
    b.win(semi, opponent)
    assert honest in b.sides(behind)
    assert len(b.sides(behind)) == 2
    b.play_out()
    assert b.is_completed


def test_every_player_leaves_with_two_losses_after_a_correction(start):
    b, first, _, walkover, _, feeder = _walkover_with_loser_edge(start)
    everybody = [
        p
        for m in b.matches
        if m.bracket == Bracket.WINNERS and m.round == 0
        for p in b.sides(m.id)
    ]
    (cheat,) = [
        p.id
        for p in tournament_repository.get_participants_for_tournament(
            b.id, include_removed=True
        )
        if p.removed_at is not None
    ]
    b.play(feeder)
    b.swap_result(first)

    b.play_out()

    assert b.is_completed
    for participant_id in set(everybody) - {b.champion, cheat}:
        assert b.losses(participant_id) == 2


def test_correction_that_keeps_the_walkover_confirms_behind_it_again(start):
    b, _, _, walkover, behind, feeder = _walkover_with_loser_edge(
        start, cheat_order=0
    )
    # Its loser does not reach the losers bracket match behind the walkover.
    source = b.match(0, 1, Bracket.WINNERS)
    b.play(feeder)
    survivor = b.sides(behind)

    _, affected = b.swap_result(source)

    assert behind in affected
    assert b.confirmed(walkover.id)
    assert b.confirmed(behind)
    assert b.sides(behind) == survivor
    b.play_out()
    assert b.is_completed


def test_retraction_walks_through_an_empty_match(start):
    b = start(8, DE)
    for order in (0, 2):
        b.remove(b.sides(b.match(0, order, Bracket.WINNERS).id)[1])
    source = b.match(0, 1, Bracket.WINNERS)
    cheat, honest = b.play(source)
    b.remove(cheat)
    empty = b.get(source.next_match_id).loser_next_match_id
    beyond = b.get(empty).next_match_id
    while not b.confirmed(beyond):
        b.play(b.next_open())
    assert not b.confirmed(empty)
    assert b.sides(empty) == []
    behind = tournament_match_service._find_walkovers_behind(
        empty, tournament_repository.find_match
    )
    assert [m.id for m in behind] == [beyond]

    _, affected = tournament_match_service.classify_result_correction(
        source.id
    ).unwrap()
    b.retract(source)

    assert beyond in affected
    assert empty not in affected
    assert not b.confirmed(beyond)
    # The removed winner leaves the reopened match to the other side.
    assert b.sides(source.id) == [honest]
    assert b.confirmed(source.id)
    b.play_out()
    assert b.is_completed


@pytest.mark.parametrize('size', [5, 8])
def test_third_place_is_played_after_a_correction(start, size):
    b = start(size)
    first_round = [
        m for m in b.matches if m.round == 0 and len(b.sides(m.id)) == 2
    ]
    first = first_round[0]
    cheat, honest = b.play(first)
    for match in first_round[1:]:
        b.play(match)
    b.remove(cheat)
    semi = b.get(first.next_match_id)
    assert b.confirmed(semi.id)
    b.play(b.next_open())
    (third,) = [m for m in b.matches if m.bracket == Bracket.THIRD_PLACE]
    assert b.confirmed(third.id)

    _, affected = b.swap_result(first)

    assert third.id in affected
    (opponent,) = [p for p in b.sides(semi.id) if p != honest]
    b.win(semi, opponent)
    assert not b.confirmed(third.id)
    assert honest in b.sides(third.id)
    b.win(b.get(third.id), honest)
    b.play_out()
    assert b.is_completed
    podium = tournament_service.resolve_podium_display_names(b.tournament)
    assert podium['bronze']


def test_advancing_into_a_confirmed_match_is_refused(start, admin):
    b = start(4)
    source, final = b.match(0, 0), b.match(1, 0)
    tournament_repository.confirm_match(final.id, admin.id)
    tournament_repository.commit_session()
    winner, loser = b.sides(source.id)

    result = tournament_match_service.admin_set_and_confirm_match(
        source.id, admin.id, {winner: 10, loser: 1}
    )

    assert result.unwrap_err() == 'Match is already confirmed.'
    assert b.sides(final.id) == []
    assert not b.confirmed(source.id)


def test_correcting_a_removed_winner_reopens_the_third_place(start):
    b = start(8)
    sources = [b.match(0, order) for order in range(4)]
    cheat, _ = b.play(sources[3])
    b.play(sources[1])
    b.play(sources[0])
    b.remove(cheat)
    semi = b.get(sources[0].next_match_id)
    b.play(semi)
    (third,) = [m for m in b.matches if m.bracket == Bracket.THIRD_PLACE]
    assert b.confirmed(third.id)

    _, affected = b.swap_result(sources[3])

    assert third.id in affected
    assert not b.confirmed(third.id)
    b.play_out()
    assert b.is_completed
    assert len(b.sides(third.id)) == 2
    assert b.confirmed(third.id)
