from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.tournament import (
    TournamentID,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder
from byceps.util.uuid import generate_uuid7


class DbTournament(db.Model):
    """A LAN tournament."""

    __tablename__ = 'lan_tournaments'
    __table_args__ = (
        db.CheckConstraint(
            "category IN ('MAIN', 'FUN', 'STAGE', 'USER_ORGANIZED')",
            name='ck_lan_tournaments_category',
        ),
        db.Index(
            'uq_lan_tournaments_created_from_request_id',
            'created_from_request_id',
            unique=True,
            postgresql_where=text('created_from_request_id IS NOT NULL'),
        ),
        db.Index('ix_lan_tournaments_image_id', 'image_id'),
        db.CheckConstraint(
            '('
            'playoff_game_format IS NULL'
            ' AND playoff_elimination_mode IS NULL'
            ' AND playoff_group_count IS NULL'
            ' AND playoff_qualifiers_per_group IS NULL'
            ' AND playoff_qualifier_count IS NULL'
            ' AND playoff_release_mode IS NULL'
            ') OR COALESCE(('
            "game_format = 'ONE_V_ONE'"
            " AND elimination_mode = 'ROUND_ROBIN'"
            " AND playoff_game_format = 'ONE_V_ONE'"
            " AND playoff_elimination_mode IN"
            " ('SINGLE_ELIMINATION', 'DOUBLE_ELIMINATION')"
            ' AND playoff_group_count >= 1'
            ' AND playoff_qualifiers_per_group >= 1'
            ' AND playoff_qualifier_count IS NULL'
            ' AND playoff_release_mode IS NOT NULL'
            '), FALSE) OR COALESCE(('
            "game_format = 'HIGHSCORE'"
            " AND playoff_game_format = 'FREE_FOR_ALL'"
            " AND playoff_elimination_mode IN"
            " ('SINGLE_ELIMINATION', 'DOUBLE_ELIMINATION')"
            ' AND playoff_qualifier_count >= 2'
            ' AND playoff_group_count IS NULL'
            ' AND playoff_qualifiers_per_group IS NULL'
            ' AND playoff_release_mode IS NOT NULL'
            '), FALSE)',
            name='ck_lan_tournaments_playoff_config',
        ),
        db.Index(
            'uq_lan_tournaments_creation_token',
            'creation_token',
            unique=True,
            postgresql_where=text('creation_token IS NOT NULL'),
        ),
        db.CheckConstraint(
            'operational_clock_elapsed_us >= 0',
            name='ck_lan_tournaments_operational_clock_elapsed_us',
        ),
        db.CheckConstraint(
            'coin_cost BETWEEN 0 AND 10000',
            name='ck_lan_tournaments_coin_cost_range',
        ),
        db.CheckConstraint(
            "jsonb_typeof(details) = 'object'",
            name='ck_lan_tournaments_details_object',
        ),
    )

    id: Mapped[TournamentID] = mapped_column(
        db.Uuid, default=generate_uuid7, primary_key=True
    )
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText,
        db.ForeignKey('parties.id'),
        index=True,
    )
    name: Mapped[str] = mapped_column(db.UnicodeText)
    category: Mapped[str] = mapped_column(
        db.UnicodeText, nullable=False, default='MAIN', server_default='MAIN',
    )
    game: Mapped[str | None] = mapped_column(db.UnicodeText)
    description: Mapped[str | None] = mapped_column(db.UnicodeText)
    image_url: Mapped[str | None] = mapped_column(db.UnicodeText)
    ruleset: Mapped[str | None] = mapped_column(db.UnicodeText)
    start_time: Mapped[datetime | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime | None]
    min_players: Mapped[int | None]
    max_players: Mapped[int | None]
    min_teams: Mapped[int | None]
    max_teams: Mapped[int | None]
    min_players_in_team: Mapped[int | None]
    max_players_in_team: Mapped[int | None]
    contestant_type: Mapped[str | None] = mapped_column(db.UnicodeText)
    tournament_status: Mapped[str | None] = mapped_column(db.UnicodeText)
    game_format: Mapped[str | None] = mapped_column(db.UnicodeText)
    elimination_mode: Mapped[str | None] = mapped_column(db.UnicodeText)
    score_ordering: Mapped[str | None] = mapped_column(db.UnicodeText)
    point_table: Mapped[str | None] = mapped_column(db.UnicodeText)  # JSON
    advancement_count: Mapped[int | None]
    group_size_min: Mapped[int | None]
    group_size_max: Mapped[int | None]
    points_carry_to_losers: Mapped[bool | None]
    position: Mapped[int] = mapped_column(
        db.Integer, nullable=False, default=0, server_default='0',
    )
    use_bracket_reset: Mapped[bool] = mapped_column(
        db.Boolean, server_default=db.text('true'),
    )
    winner_team_id: Mapped[TournamentTeamID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournament_teams.id',
            use_alter=True,
            name='lan_tournaments_winner_team_id_fkey',
        ),
    )
    winner_participant_id: Mapped[TournamentParticipantID | None] = (
        mapped_column(
            db.Uuid,
            db.ForeignKey(
                'lan_tournament_participants.id',
                use_alter=True,
                name='lan_tournaments_winner_participant_id_fkey',
            ),
        )
    )
    created_from_request_id: Mapped[UUID | None] = mapped_column(db.Uuid)
    image_id: Mapped[UUID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournament_images.id', name='fk_lan_tournaments_image_id'
        ),
    )
    image_alt_text: Mapped[str | None] = mapped_column(db.UnicodeText)
    creation_token: Mapped[UUID | None] = mapped_column(db.Uuid)
    playoff_game_format: Mapped[str | None] = mapped_column(db.UnicodeText)
    playoff_elimination_mode: Mapped[str | None] = mapped_column(
        db.UnicodeText
    )
    playoff_group_count: Mapped[int | None]
    playoff_qualifiers_per_group: Mapped[int | None]
    playoff_qualifier_count: Mapped[int | None]
    playoff_release_mode: Mapped[str | None] = mapped_column(db.UnicodeText)
    playoff_auto_release_suspended: Mapped[bool] = mapped_column(
        db.Boolean, nullable=False, default=False, server_default=db.false()
    )
    playoff_released_at: Mapped[datetime | None]
    playoff_released_by: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournaments_playoff_released_by'
        ),
    )
    leaderboard_closed_at: Mapped[datetime | None]
    operational_clock_elapsed_us: Mapped[int] = mapped_column(
        db.BigInteger, nullable=False, default=0, server_default='0'
    )
    operational_clock_running_since: Mapped[datetime | None]
    operational_clock_activated_at: Mapped[datetime | None]
    coin_cost: Mapped[int] = mapped_column(
        db.Integer, nullable=False, default=0, server_default='0'
    )
    details: Mapped[dict[str, Any] | None] = mapped_column(
        db.JSONB(none_as_null=True)
    )

    def __init__(
        self,
        tournament_id: TournamentID,
        party_id: PartyID,
        name: str,
        created_at: datetime,
        *,
        game: str | None = None,
        category: str = 'MAIN',
        description: str | None = None,
        image_url: str | None = None,
        ruleset: str | None = None,
        start_time: datetime | None = None,
        min_players: int | None = None,
        max_players: int | None = None,
        min_teams: int | None = None,
        max_teams: int | None = None,
        min_players_in_team: int | None = None,
        max_players_in_team: int | None = None,
        contestant_type: str | None = None,
        tournament_status: str | None = None,
        game_format: str | None = None,
        elimination_mode: str | None = None,
        score_ordering: str | None = None,
        point_table: str | None = None,
        advancement_count: int | None = None,
        group_size_min: int | None = None,
        group_size_max: int | None = None,
        points_carry_to_losers: bool | None = None,
        winner_team_id: TournamentTeamID | None = None,
        winner_participant_id: TournamentParticipantID | None = None,
        created_from_request_id: UUID | None = None,
        image_id: UUID | None = None,
        image_alt_text: str | None = None,
        creation_token: UUID | None = None,
        playoff_game_format: str | None = None,
        playoff_elimination_mode: str | None = None,
        playoff_group_count: int | None = None,
        playoff_qualifiers_per_group: int | None = None,
        playoff_qualifier_count: int | None = None,
        playoff_release_mode: str | None = None,
        coin_cost: int = 0,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.id = tournament_id
        self.party_id = party_id
        self.name = name
        self.category = category
        self.created_at = created_at
        self.updated_at = None
        self.game = game
        self.description = description
        self.image_url = image_url
        self.ruleset = ruleset
        self.start_time = start_time
        self.min_players = min_players
        self.max_players = max_players
        self.min_teams = min_teams
        self.max_teams = max_teams
        self.min_players_in_team = min_players_in_team
        self.max_players_in_team = max_players_in_team
        self.contestant_type = contestant_type
        self.tournament_status = tournament_status
        self.game_format = game_format
        self.elimination_mode = elimination_mode
        self.score_ordering = score_ordering
        self.point_table = point_table
        self.advancement_count = advancement_count
        self.group_size_min = group_size_min
        self.group_size_max = group_size_max
        self.points_carry_to_losers = points_carry_to_losers
        self.winner_team_id = winner_team_id
        self.winner_participant_id = winner_participant_id
        self.created_from_request_id = created_from_request_id
        self.image_id = image_id
        self.image_alt_text = image_alt_text
        self.creation_token = creation_token
        self.playoff_game_format = playoff_game_format
        self.playoff_elimination_mode = playoff_elimination_mode
        self.playoff_group_count = playoff_group_count
        self.playoff_qualifiers_per_group = playoff_qualifiers_per_group
        self.playoff_qualifier_count = playoff_qualifier_count
        self.playoff_release_mode = playoff_release_mode
        self.playoff_auto_release_suspended = False
        self.operational_clock_elapsed_us = 0
        self.coin_cost = coin_cost
        self.details = details

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('name')
            .build()
        )
