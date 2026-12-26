"""
tests.integration.services.lan_tournament.test_three_player_bracket
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

With three contestants, the loser of the final plays the loser of the
first game for places 2 and 3, and that game completes the tournament.
"""

from uuid import UUID

import pytest

from byceps.services.authn.session.models import CurrentUser
from byceps.services.lan_tournament import (
    signals,
    tournament_dashboard_service,
    tournament_dashboard_settings_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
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
from byceps.services.lan_tournament.models.tournament_dashboard import (
    DashboardQuery,
)
from byceps.services.lan_tournament.models.tournament_match import (
    CorrectionCase,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service


PARTY_ID = PartyID('lan-party-2026-three-players')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Three Players')


@pytest.fixture(scope='module')
def ticketed(make_user, make_ticket_category, party):
    category = make_ticket_category(party.id, 'Three Players Entry')
    users = [make_user(f'ThreeWay{i:02d}') for i in range(3)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    return users


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('ThreeWayAdmin')


@pytest.fixture
def completed_events():
    received = []

    def handler(sender, *, event=None, **kwargs):
        received.append(event)

    signals.tournament_completed.connect(handler)
    yield received
    signals.tournament_completed.disconnect(handler)


@pytest.fixture
def bracket(request, ticketed, admin):
    """A started solo bracket of three."""
    return _start(request.node.name, ticketed, admin)


class _Bracket:
    def __init__(self, tournament_id, admin):
        self.id = tournament_id
        self.admin = admin
        matches = tournament_match_service.get_matches_for_tournament_ordered(
            tournament_id
        )
        (self.p3,) = [m for m in matches if m.bracket == Bracket.THIRD_PLACE]
        main = [m for m in matches if m.bracket != Bracket.THIRD_PLACE]
        (self.final,) = [m for m in main if m.round == 1]
        self.bye, self.first = sorted(
            (m for m in main if m.round == 0),
            key=lambda m: len(_sides(m)),
        )

    @property
    def tournament(self):
        return tournament_service.get_tournament(self.id)

    @property
    def is_completed(self):
        return self.tournament.tournament_status is TournamentStatus.COMPLETED

    @property
    def champion(self):
        t = self.tournament
        return t.winner_participant_id or t.winner_team_id

    def play(self, match, winner=None):
        """Confirm a match and return the winner's and the loser's ID."""
        ids = _sides(match)
        assert len(ids) == 2
        winner = winner or ids[0]
        (loser,) = [i for i in ids if i != winner]
        tournament_match_service.admin_set_and_confirm_match(
            match.id, self.admin.id, {winner: 10, loser: 1}
        ).unwrap()
        return winner, loser

    def remove(self, participant_id):
        tournament_participant_service.admin_remove_participant(
            self.id, participant_id, initiator=self.admin
        ).unwrap()

    def confirmed(self, match):
        return tournament_match_service.get_match(match.id).confirmed_by


def _sides(match):
    return [
        c.participant_id or c.team_id
        for c in tournament_match_service.get_contestants_for_match(match.id)
    ]


def _start(name, users, admin, *, teams=False):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        name,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        contestant_type=ContestantType.TEAM if teams else ContestantType.SOLO,
        **(
            {
                'max_teams': 8,
                'min_players_in_team': 1,
                'max_players_in_team': 1,
            }
            if teams
            else {'max_players': 8}
        ),
    ).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_OPEN
    ).unwrap()
    for user in users:
        if teams:
            tournament_team_service.create_team(
                tournament.id,
                f'Team {user.screen_name}',
                user.id,
                by_player=True,
            ).unwrap()
        else:
            tournament_participant_service.join_tournament(
                tournament.id, user.id
            ).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_CLOSED
    ).unwrap()
    tournament_match_service.generate_single_elimination_bracket(
        tournament.id, initiator_id=admin.id
    ).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING
    ).unwrap()
    return _Bracket(tournament.id, admin)


def _name(bracket, contestant_id):
    contestants = tournament_repository.get_contestants_for_tournament(
        bracket.id
    )
    return next(
        tournament_service._resolve_contestant_name(
            bracket.tournament, str(contestant_id)
        )
        for sides in contestants.values()
        for c in sides
        if contestant_id in (c.participant_id, c.team_id)
    )


def test_wiring(bracket):
    assert bracket.bye.loser_next_match_id is None
    assert bracket.first.loser_next_match_id == bracket.p3.id
    assert bracket.final.loser_next_match_id == bracket.p3.id
    assert bracket.final.next_match_id is None
    assert tournament_match_service.decides_second_place(bracket.p3)
    assert not tournament_match_service.decides_second_place(bracket.final)


@pytest.mark.parametrize('teams', [False, True])
def test_third_game_decides_places_two_and_three(
    ticketed, admin, completed_events, teams
):
    b = _start(f'Three games {teams}', ticketed, admin, teams=teams)

    _, first_loser = b.play(b.first)
    champion, final_loser = b.play(b.final)

    assert not b.is_completed
    assert b.champion is None
    assert set(_sides(b.p3)) == {first_loser, final_loser}
    assert completed_events == []

    b.play(b.p3, winner=first_loser)

    assert b.is_completed
    assert b.champion == champion
    assert tournament_service.resolve_podium_display_names(b.tournament) == {
        'runner_up': _name(b, first_loser),
        'bronze': _name(b, final_loser),
    }
    (event,) = completed_events
    assert (event.winner_team_id or event.winner_participant_id) == champion


def test_retracting_the_third_game_reopens(bracket):
    b = bracket
    b.play(b.first)
    champion, _ = b.play(b.final)
    b.play(b.p3)

    tournament_match_service.unconfirm_match(b.p3.id, b.admin.id).unwrap()

    assert not b.is_completed
    assert b.champion is None
    assert b.confirmed(b.final)

    b.play(b.p3)
    assert b.champion == champion


def test_correcting_the_final_replays_the_third_game(bracket):
    b = bracket
    _, first_loser = b.play(b.first)
    old_champion, new_champion = b.play(b.final)
    b.play(b.p3)

    case, affected = tournament_match_service.classify_result_correction(
        b.final.id
    ).unwrap()
    assert case is CorrectionCase.CONFIRMED_DOWNSTREAM
    assert affected == [b.p3.id]

    tournament_match_service.correct_match_result(
        b.final.id,
        b.admin.id,
        reason='swapped',
        corrected_scores={old_champion: 1, new_champion: 10},
        ack_critical=True,
        acknowledged_match_ids=affected,
    ).unwrap()

    assert not b.is_completed
    assert not b.confirmed(b.p3)
    assert set(_sides(b.p3)) == {first_loser, old_champion}

    b.play(b.p3)
    assert b.is_completed
    assert b.champion == new_champion


def test_correcting_the_first_game_reopens_everything(bracket):
    b = bracket
    first_winner, first_loser = b.play(b.first)
    b.play(b.final)
    b.play(b.p3)

    _, affected = tournament_match_service.classify_result_correction(
        b.first.id
    ).unwrap()
    tournament_match_service.correct_match_result(
        b.first.id,
        b.admin.id,
        reason='swapped',
        corrected_scores={first_winner: 1, first_loser: 10},
        ack_critical=True,
        acknowledged_match_ids=affected,
    ).unwrap()

    assert not b.is_completed
    assert not b.confirmed(b.final)
    assert first_loser in _sides(b.final)
    assert _sides(b.p3) == [first_winner]


def test_first_loser_removed_before_the_final(bracket, completed_events):
    b = bracket
    _, first_loser = b.play(b.first)
    b.remove(first_loser)

    champion, final_loser = b.play(b.final)

    assert b.is_completed
    assert b.champion == champion
    assert b.confirmed(b.p3)
    assert len(completed_events) == 1
    podium = tournament_service.resolve_podium_display_names(b.tournament)
    assert podium == {'runner_up': _name(b, final_loser), 'bronze': None}

    tournament_match_service.unconfirm_match(b.final.id, b.admin.id).unwrap()
    assert not b.is_completed
    assert not b.confirmed(b.p3)
    assert _sides(b.p3) == []


def test_first_loser_removed_after_the_final(bracket, completed_events):
    b = bracket
    _, first_loser = b.play(b.first)
    champion, _ = b.play(b.final)

    b.remove(first_loser)

    assert b.is_completed
    assert b.champion == champion
    (event,) = completed_events
    assert event.winner_participant_id == champion


def test_finalist_removed_before_the_final(bracket):
    b = bracket
    first_winner, first_loser = b.play(b.first)
    (other,) = [i for i in _sides(b.final) if i != first_winner]

    b.remove(first_winner)

    assert b.is_completed
    assert b.champion == other
    podium = tournament_service.resolve_podium_display_names(b.tournament)
    assert podium == {'runner_up': _name(b, first_loser), 'bronze': None}

    # The walkovers can be taken back.
    tournament_match_service.unconfirm_match(b.final.id, b.admin.id).unwrap()
    assert not b.is_completed
    assert b.champion is None
    assert not b.confirmed(b.p3)


def test_player_removed_before_the_first_game(bracket):
    b = bracket
    b.remove(_sides(b.first)[0])
    assert len(_sides(b.final)) == 2

    champion, _ = b.play(b.final)

    assert b.is_completed
    assert b.champion == champion


def test_two_players_removed_leave_a_champion(bracket):
    b = bracket
    (seeded,) = _sides(b.bye)
    for participant_id in _sides(b.first):
        b.remove(participant_id)

    assert b.is_completed
    assert b.champion == seeded


def test_dashboard_names_the_places(bracket, party, make_admin):
    b = bracket
    b.play(b.first)
    b.play(b.final)

    permissions = {'lan_tournament.administrate'}
    viewer = CurrentUser.create_authenticated(
        make_admin(permissions), None, frozenset(permissions)
    )
    page = tournament_dashboard_service.get_dashboard_page(
        viewer,
        party.id,
        DashboardQuery(scope='all', per_page=50, tournament_id=b.id),
        settings=tournament_dashboard_settings_service.get_effective_dashboard_settings(
            party.id
        ).unwrap(),
    ).unwrap()
    (row,) = [r for r in page.rows if r.match_id == b.p3.id]
    assert row.location.decides_second_place


def test_final_marker_stays_on_the_final(bracket):
    b = bracket
    b.play(b.first)
    b.play(b.final)
    b.play(b.p3)

    final = tournament_match_service.get_match(b.final.id)
    p3 = tournament_match_service.get_match(b.p3.id)
    assert tournament_match_service.is_final_match(final, b.tournament)
    assert not tournament_match_service.is_final_match(p3, b.tournament)
    assert tournament_match_service.is_deciding_match(p3, b.tournament)
    assert not tournament_match_service.is_deciding_match(final, b.tournament)
    assert isinstance(b.champion, UUID)
