"""
tests.integration.services.lan_tournament.test_manual_completion_champion
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A bracket ended by hand keeps its champion, the podium names the walkover
winner, and a waitlist with entries cannot be switched off.
"""

from datetime import datetime, UTC
from itertools import count
from uuid import UUID

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_participant_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_seeding_service,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


PARTY_ID = PartyID('lan-party-2026-manual-champion')
WAITLIST_OFF_ERROR = 'The waitlist cannot be switched off while it has entries.'

_names = count()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('manualchampionbrand', 'Manual Champion Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Manual Champion')


@pytest.fixture(scope='module')
def ticketed(make_user, make_ticket_category, party):
    category = make_ticket_category(party.id, 'Manual Champion Entry')
    users = [make_user(f'ManualChamp{i:02d}') for i in range(4)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    return users


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('ManualChampAdmin')


def _sides(match):
    return [
        c.participant_id or c.team_id
        for c in tournament_match_service.get_contestants_for_match(match.id)
    ]


class _Bracket:
    def __init__(self, tournament_id, admin):
        self.id = tournament_id
        self.admin = admin

    @property
    def tournament(self):
        return tournament_service.get_tournament(self.id)

    @property
    def champion(self):
        t = self.tournament
        return t.winner_participant_id or t.winner_team_id

    @property
    def champion_name(self):
        return tournament_service.resolve_winner_display_name(self.tournament)

    @property
    def podium(self):
        return tournament_service.resolve_podium_display_names(self.tournament)

    def matches(self, phase=None):
        return [
            m
            for m in tournament_match_service.get_matches_for_tournament_ordered(
                self.id
            )
            if phase is None or m.phase == phase
        ]

    def three(self, phase=None):
        """Return the first game, the final and the third game."""
        matches = self.matches(phase)
        (third,) = [m for m in matches if m.bracket == Bracket.THIRD_PLACE]
        main = [m for m in matches if m.bracket != Bracket.THIRD_PLACE]
        (final,) = [m for m in main if m.next_match_id is None]
        (first,) = [m for m in main if m.loser_next_match_id and m != final]
        return first, final, third

    def play(self, match):
        """Let the first contestant win; return winner and loser."""
        winner, loser = _sides(match)
        tournament_match_service.admin_set_and_confirm_match(
            match.id, self.admin.id, {winner: 10, loser: 1}
        ).unwrap()
        return winner, loser

    def name(self, contestant_id):
        return tournament_service._resolve_contestant_name(
            self.tournament, str(contestant_id)
        )

    def change_status(self, status, **kwargs):
        tournament_service.change_status(
            self.id, status, self.admin.id, **kwargs
        ).unwrap()

    def complete(self):
        self.change_status(TournamentStatus.COMPLETED, ack_open_matches=True)

    def reopen(self):
        self.change_status(
            TournamentStatus.ONGOING, allow_completed_reopen=True
        )


@pytest.fixture
def start(ticketed, admin):
    """Return a factory for started brackets."""

    def _start(size, *, teams=False):
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID,
            f'Manual champion {next(_names)}',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            contestant_type=(
                ContestantType.TEAM if teams else ContestantType.SOLO
            ),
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
        for user in ticketed[:size]:
            if teams:
                tournament_team_service.create_team(
                    tournament.id,
                    f'Champ {user.screen_name}',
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

    return _start


@pytest.mark.parametrize('teams', [False, True])
def test_completion_by_hand_stores_the_winner_of_the_final(start, teams):
    b = start(3, teams=teams)
    first, final, _ = b.three()
    b.play(first)
    champion, _ = b.play(final)
    assert b.champion is None

    b.complete()

    assert b.champion == champion
    assert b.champion_name == b.name(champion)


def test_playoffs_of_three_keep_their_champion(party, ticketed, admin):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Manual champion {next(_names)}',
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=1,
        playoff_qualifiers_per_group=3,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    ).unwrap()
    for user in ticketed:
        tournament_repository.create_participant(
            TournamentParticipant(
                id=TournamentParticipantID(generate_uuid7()),
                user_id=user.id,
                tournament_id=tournament.id,
                substitute_player=False,
                team_id=None,
                created_at=datetime.now(UTC),
            )
        )
    db.session.commit()
    b = _Bracket(tournament.id, admin)
    board = tournament_seeding_service.get_board(
        b.id, initiator_id=admin.id
    ).unwrap()
    tournament_seeding_service.generate_from_seeding(
        b.id, expected_version=board.version, initiator_id=admin.id
    ).unwrap()
    b.change_status(TournamentStatus.ONGOING)
    for match in b.matches(1):
        stronger, weaker = sorted(str(i) for i in _sides(match))
        tournament_match_service.admin_set_and_confirm_match(
            match.id, admin.id, {UUID(stronger): 2, UUID(weaker): 0}
        ).unwrap()
    draft = tournament_seeding_service.ensure_playoff_draft(b.id).unwrap()
    tournament_qualification_service.release_playoffs(
        b.id, expected_version=draft.version, initiator_id=admin.id
    ).unwrap()
    first, final, _ = b.three(2)
    b.play(first)
    champion, _ = b.play(final)

    b.complete()

    assert b.champion == champion
    assert b.champion_name == b.name(champion)


def test_four_players_have_a_champion_with_the_third_game_open(start):
    b = start(4)
    matches = [m for m in b.matches() if m.bracket != Bracket.THIRD_PLACE]
    (final,) = [m for m in matches if m.next_match_id is None]
    for match in matches:
        if match != final:
            b.play(match)
    champion, _ = b.play(final)

    if b.tournament.tournament_status is not TournamentStatus.COMPLETED:
        b.complete()

    assert b.champion == champion


def test_walkover_winner_is_second_after_the_loser_of_the_final_left(start):
    b = start(3)
    first, final, _ = b.three()
    _, first_loser = b.play(first)
    champion, final_loser = b.play(final)

    tournament_participant_service.admin_remove_participant(
        b.id, final_loser, initiator=b.admin
    ).unwrap()

    assert b.tournament.tournament_status is TournamentStatus.COMPLETED
    assert b.champion == champion
    assert b.podium == {'runner_up': b.name(first_loser), 'bronze': None}


def test_open_final_stores_no_winner_and_a_reopen_clears_it(start):
    b = start(3)
    first, final, _ = b.three()
    b.play(first)

    b.complete()
    assert b.champion is None

    b.reopen()
    champion, _ = b.play(final)
    b.complete()
    assert b.champion == champion

    b.reopen()
    assert b.champion is None

    b.complete()
    assert b.champion == champion


@pytest.fixture(params=[ContestantType.SOLO, ContestantType.TEAM])
def queue(request, ticketed, admin):
    """An open tournament with one place taken and one entry waiting."""
    teams = request.param is ContestantType.TEAM
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Manual champion {next(_names)}',
        contestant_type=request.param,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        details=TournamentDetails(
            waitlist_enabled=True, waitlist_auto_promote=False
        ),
        **(
            {
                'max_teams': 1,
                'min_players_in_team': 1,
                'max_players_in_team': 4,
            }
            if teams
            else {'max_players': 1}
        ),
    ).unwrap()

    def sign_up(user, number):
        if teams:
            tournament_participant_service.admin_add_participant(
                tournament.id, user.id
            ).unwrap()
            return tournament_team_service.create_team(
                tournament.id, f'Queue {number}', user.id, by_player=True
            )
        return tournament_participant_service.join_tournament(
            tournament.id, user.id
        )

    sign_up(ticketed[0], 0).unwrap()
    if teams:
        sign_up(ticketed[1], 1).unwrap()
    else:
        tournament_waitlist_service.join_waitlist(
            tournament.id, ticketed[1].id
        ).unwrap()

    return tournament.id, teams, sign_up


def _switch_waitlist_off(tournament_id):
    t = tournament_repository.get_tournament(tournament_id, fresh=True)
    return tournament_service.update_tournament(
        tournament_id,
        name=t.name,
        contestant_type=t.contestant_type,
        max_players=t.max_players,
        min_players_in_team=t.min_players_in_team,
        max_players_in_team=t.max_players_in_team,
        max_teams=t.max_teams,
        game_format=t.game_format,
        elimination_mode=t.elimination_mode,
        details=TournamentDetails(waitlist_enabled=False),
    )


def _open_entries(tournament_id):
    return tournament_waitlist_repository.get_open_entries(tournament_id)


def test_waitlist_with_entries_cannot_be_switched_off(queue):
    tournament_id, _, _ = queue
    entries = _open_entries(tournament_id)
    assert entries

    result = _switch_waitlist_off(tournament_id)

    assert result.is_err()
    assert result.unwrap_err() == WAITLIST_OFF_ERROR
    db.session.rollback()
    stored = tournament_repository.get_tournament(tournament_id, fresh=True)
    assert stored.details.waitlist_enabled
    assert _open_entries(tournament_id) == entries


def test_empty_waitlist_can_be_switched_off(queue, ticketed, admin):
    tournament_id, teams, sign_up = queue
    if teams:
        (entry,) = _open_entries(tournament_id)
        tournament_team_service.delete_team(entry.team_id).unwrap()
    else:
        tournament_waitlist_service.leave_waitlist(
            tournament_id, ticketed[1].id
        ).unwrap()

    result = _switch_waitlist_off(tournament_id)

    assert result.is_ok(), result.unwrap_err()
    assert not result.unwrap().details.waitlist_enabled

    # The free place can be taken.
    if teams:
        (team,) = tournament_repository.get_teams_for_tournament(tournament_id)
        tournament_team_service.delete_team(team.id).unwrap()
    else:
        (player,) = tournament_repository.get_participants_for_tournament(
            tournament_id
        )
        tournament_participant_service.leave_tournament(
            tournament_id, player.id
        ).unwrap()
    sign_up(ticketed[2], 2).unwrap()
