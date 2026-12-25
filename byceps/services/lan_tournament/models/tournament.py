from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, NewType
from uuid import UUID

from byceps.services.party.models import PartyID
from .contestant_type import ContestantType
from .tournament_status import TournamentStatus
from .tournament_category import TournamentCategory
from .score_ordering import ScoreOrdering
from .game_format import GameFormat
from .elimination_mode import EliminationMode
from .playoff import PlayoffReleaseMode
from .tournament_details import TournamentDetails

if TYPE_CHECKING:
    from byceps.services.user.models import UserID
    from .tournament_participant import TournamentParticipantID
    from .tournament_team import TournamentTeamID
    from .tournament_image import TournamentImageID
    from .tournament_request import TournamentRequestID

TournamentID = NewType('TournamentID', UUID)


@dataclass(frozen=True, kw_only=True)
class Tournament:
    id: TournamentID
    party_id: PartyID
    name: str
    game: str | None
    description: str | None
    image_url: str | None
    ruleset: str | None
    start_time: datetime | None
    created_at: datetime
    updated_at: datetime | None = None
    min_players: int | None
    max_players: int | None
    min_teams: int | None
    max_teams: int | None
    min_players_in_team: int | None
    max_players_in_team: int | None
    contestant_type: ContestantType | None
    tournament_status: TournamentStatus | None
    game_format: GameFormat | None
    elimination_mode: EliminationMode | None
    score_ordering: ScoreOrdering | None = None
    point_table: list[int] | None = None
    advancement_count: int | None = None
    group_size_min: int | None = None
    group_size_max: int | None = None
    points_carry_to_losers: bool | None = None
    position: int = 0
    category: TournamentCategory = TournamentCategory.MAIN
    use_bracket_reset: bool = True
    winner_team_id: 'TournamentTeamID | None' = None
    winner_participant_id: 'TournamentParticipantID | None' = None
    created_from_request_id: 'TournamentRequestID | None' = None
    image_id: 'TournamentImageID | None' = None
    image_alt_text: str | None = None
    creation_token: UUID | None = None
    playoff_game_format: GameFormat | None = None
    playoff_elimination_mode: EliminationMode | None = None
    playoff_group_count: int | None = None
    playoff_qualifiers_per_group: int | None = None
    playoff_qualifier_count: int | None = None
    playoff_release_mode: PlayoffReleaseMode | None = None
    playoff_auto_release_suspended: bool = False
    playoff_released_at: datetime | None = None
    playoff_released_by: 'UserID | None' = None
    leaderboard_closed_at: datetime | None = None
    operational_clock_elapsed_us: int = 0
    operational_clock_running_since: datetime | None = None
    operational_clock_activated_at: datetime | None = None
    coin_cost: int = 0
    details: TournamentDetails = field(default_factory=TournamentDetails)

    @property
    def has_playoffs(self) -> bool:
        return self.playoff_game_format is not None

    @property
    def max_team_roster(self) -> int | None:
        """Return the active places plus substitutes, or `None`."""
        if self.max_players_in_team is None:
            return None

        return self.max_players_in_team + (self.details.max_substitutes or 0)

    @property
    def is_user_organized(self) -> bool:
        return self.category == TournamentCategory.USER_ORGANIZED
