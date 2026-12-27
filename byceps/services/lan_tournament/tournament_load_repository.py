"""
byceps.services.lan_tournament.tournament_load_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Bulk queries for the load overview, and its thresholds of a party.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.sql.base import Executable

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.dbmodels import DbUser
from byceps.services.user.models import UserID

from . import tournament_qualification_repository, tournament_repository
from .dbmodels.load_thresholds import DbLoadPartyThresholds
from .dbmodels.participant import DbTournamentParticipant
from .dbmodels.qualification_decision import DbQualificationDecision
from .dbmodels.team import DbTournamentTeam
from .dbmodels.tournament import DbTournament
from .dbmodels.waitlist_entry import DbTournamentWaitlistEntry
from .models.tournament import Tournament, TournamentID
from .models.tournament_load import PartyLoadThresholds
from .models.tournament_participant import TournamentParticipant


@dataclass(frozen=True)
class LoadParticipation:
    tournament: Tournament
    participant: TournamentParticipant
    screen_name: str | None


def get_participations(party_id: PartyID) -> list[LoadParticipation]:
    """Return the current participants of the party, with one query.

    A removed participant, such as a substituted-out member, and a member
    of a removed or waiting team are left out.
    """
    is_waiting = (
        select(DbTournamentWaitlistEntry.id)
        .where(
            DbTournamentWaitlistEntry.team_id
            == DbTournamentParticipant.team_id,
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
        .exists()
    )
    rows = db.session.execute(
        select(DbTournamentParticipant, DbTournament, DbUser.screen_name)
        .join(
            DbTournament,
            DbTournamentParticipant.tournament_id == DbTournament.id,
        )
        .join(DbUser, DbTournamentParticipant.user_id == DbUser.id)
        .outerjoin(
            DbTournamentTeam,
            DbTournamentParticipant.team_id == DbTournamentTeam.id,
        )
        .where(
            DbTournament.party_id == party_id,
            DbTournamentParticipant.removed_at.is_(None),
            DbTournamentTeam.removed_at.is_(None),
            ~is_waiting,
        )
    ).all()

    tournaments: dict[TournamentID, Tournament] = {}
    participations = []
    for db_participant, db_tournament, screen_name in rows:
        tournament = tournaments.get(db_tournament.id)
        if tournament is None:
            tournament = tournament_repository._db_tournament_to_tournament(
                db_tournament
            )
            tournaments[db_tournament.id] = tournament
        participations.append(
            LoadParticipation(
                tournament,
                tournament_repository._db_participant_to_participant(
                    db_participant
                ),
                screen_name,
            )
        )
    return participations


def get_ffa_decision_orders(
    party_id: PartyID,
) -> dict[TournamentID, dict[str, tuple[tuple[str, ...], ...]]]:
    """Return the FFA tie decision orders of the party, by scope."""
    db_decisions = db.session.scalars(
        select(DbQualificationDecision)
        .join(
            DbTournament,
            DbQualificationDecision.tournament_id == DbTournament.id,
        )
        .where(
            DbTournament.party_id == party_id,
            DbQualificationDecision.scope.startswith('ffa:'),
        )
        .execution_options(populate_existing=True)
    ).all()

    orders: dict[TournamentID, dict[str, tuple[tuple[str, ...], ...]]] = (
        defaultdict(dict)
    )
    for db_decision in db_decisions:
        decision = tournament_qualification_repository._db_entity_to_decision(
            db_decision
        )
        orders[decision.tournament_id][decision.scope] = decision.orders
    return dict(orders)


# -- thresholds --


def find_party_load_thresholds(party_id: PartyID) -> PartyLoadThresholds | None:
    """Return the freshly loaded party override, or `None` if unset."""
    row = db.session.scalars(
        select(DbLoadPartyThresholds)
        .filter_by(party_id=party_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    return _db_thresholds_to_thresholds(row) if row is not None else None


def set_party_load_thresholds_flush(
    party_id: PartyID,
    *,
    yellow_count: int,
    red_count: int,
    expected_revision: int,
    expected_updated_at: datetime | None,
    updated_at: datetime,
    updated_by: UserID,
) -> PartyLoadThresholds | None:
    """Store the party override if it is the one that was read.

    Revision 0 means no override yet. Return the new row, or `None` if
    another writer got there first (flush only).
    """
    values = {
        'yellow_count': yellow_count,
        'red_count': red_count,
        'updated_at': updated_at,
        'updated_by': updated_by,
    }
    statement: Executable
    if expected_revision == 0:
        statement = (
            pg_insert(DbLoadPartyThresholds)
            .values(party_id=party_id, revision=1, **values)
            .on_conflict_do_nothing(index_elements=['party_id'])
            .returning(DbLoadPartyThresholds)
        )
    else:
        statement = (
            update(DbLoadPartyThresholds)
            .where(
                DbLoadPartyThresholds.party_id == party_id,
                DbLoadPartyThresholds.revision == expected_revision,
                DbLoadPartyThresholds.updated_at == expected_updated_at,
            )
            .values(revision=DbLoadPartyThresholds.revision + 1, **values)
            .returning(DbLoadPartyThresholds)
        )
    row = db.session.scalars(
        statement, execution_options={'populate_existing': True}
    ).one_or_none()
    db.session.flush()
    return _db_thresholds_to_thresholds(row) if row is not None else None


def delete_party_load_thresholds_flush(
    party_id: PartyID, *, expected_revision: int, expected_updated_at: datetime
) -> bool:
    """Delete the party override if it is the one that was read.

    Return whether a row was deleted (flush only).
    """
    deleted = db.session.execute(
        delete(DbLoadPartyThresholds)
        .where(
            DbLoadPartyThresholds.party_id == party_id,
            DbLoadPartyThresholds.revision == expected_revision,
            DbLoadPartyThresholds.updated_at == expected_updated_at,
        )
        .returning(DbLoadPartyThresholds.party_id)
    ).one_or_none()
    db.session.flush()
    return deleted is not None


def _db_thresholds_to_thresholds(
    row: DbLoadPartyThresholds,
) -> PartyLoadThresholds:
    return PartyLoadThresholds(
        yellow_count=row.yellow_count,
        red_count=row.red_count,
        revision=row.revision,
        updated_at=row.updated_at,
        updated_by=row.updated_by,
    )
