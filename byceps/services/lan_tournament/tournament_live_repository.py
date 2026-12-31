"""
byceps.services.lan_tournament.tournament_live_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from sqlalchemy import (
    and_,
    cast,
    CompoundSelect,
    null,
    or_,
    Select,
    select,
    union_all,
)

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from .dbmodels.match import DbTournamentMatch
from .dbmodels.match_comment import DbTournamentMatchComment
from .dbmodels.match_contestant import DbTournamentMatchToContestant
from .dbmodels.match_ruling import (
    DbMatchRuling,
    DbTournamentDisqualification,
)
from .dbmodels.participant import DbTournamentParticipant
from .dbmodels.qualification_decision import DbQualificationDecision
from .dbmodels.score_submission import DbScoreSubmission
from .dbmodels.team import DbTournamentTeam
from .dbmodels.tmt2 import DbTmt2Session
from .dbmodels.tournament import DbTournament
from .models.game_format import GameFormat
from .models.match_ruling import RulingKind
from .models.tmt2 import Tmt2State
from .models.tournament import TournamentID
from .models.tournament_match import TournamentMatchID
from .models.tournament_status import TournamentStatus


# Columns only, never ORM objects. Internal notes, ruling texts and user
# IDs are not selected, so they cannot reach a state value.
_MATCH_COLUMNS = (
    DbTournamentMatch.id,
    DbTournamentMatch.next_match_id,
    DbTournamentMatch.confirmed_at,
    DbTournamentMatch.reported_by_side_id,
    DbTournamentMatch.occupied_since,
    DbTournamentMatch.ready_at_a,
    DbTournamentMatch.ready_at_b,
    DbTournamentMatch.pairing_generation,
    DbTournamentMatch.readiness_revision,
)
_CONTESTANT_COLUMNS = (
    DbTournamentMatchToContestant.id,
    DbTournamentMatchToContestant.tournament_match_id,
    DbTournamentMatchToContestant.team_id,
    DbTournamentMatchToContestant.participant_id,
    DbTournamentMatchToContestant.score,
    DbTournamentMatchToContestant.placement,
    DbTournamentMatchToContestant.points,
    DbTournamentMatchToContestant.contestant_status,
)
_COMMENT_COLUMNS = (
    DbTournamentMatchComment.id,
    DbTournamentMatchComment.comment,
    DbTournamentMatchComment.context,
)
_RULING_COLUMNS = (
    DbMatchRuling.id,
    DbMatchRuling.match_id,
    DbMatchRuling.kind,
    DbMatchRuling.created_at,
    DbMatchRuling.closed_at,
    DbMatchRuling.resolution,
)
_SUBMISSION_COLUMNS = (
    DbScoreSubmission.id,
    DbScoreSubmission.participant_id,
    DbScoreSubmission.team_id,
    DbScoreSubmission.score,
)

_IS_OPEN_DISPUTE = and_(
    DbMatchRuling.kind == RulingKind.DISPUTE.value,
    DbMatchRuling.closed_at.is_(None),
)


def get_tournament_rows(tournament_id: TournamentID) -> list[list[tuple]]:
    """Return the matches, contestants, rulings, scores, decisions,
    disqualifications and server sessions.
    """
    return [
        _rows(
            select(*_MATCH_COLUMNS)
            .where(DbTournamentMatch.tournament_id == tournament_id)
            .order_by(DbTournamentMatch.id)
        ),
        _rows(
            select(*_CONTESTANT_COLUMNS)
            .join(
                DbTournamentMatch,
                DbTournamentMatch.id
                == DbTournamentMatchToContestant.tournament_match_id,
            )
            .where(DbTournamentMatch.tournament_id == tournament_id)
            .order_by(DbTournamentMatchToContestant.id)
        ),
        _rows(
            select(*_RULING_COLUMNS)
            .where(DbMatchRuling.tournament_id == tournament_id)
            .order_by(DbMatchRuling.id)
        ),
        _rows(
            select(*_SUBMISSION_COLUMNS)
            .where(
                DbScoreSubmission.tournament_id == tournament_id,
                DbScoreSubmission.is_official.is_(True),
            )
            .order_by(DbScoreSubmission.id)
        ),
        # Decisions and disqualifications in one statement, to keep the
        # check cheap.
        _rows(
            union_all(
                select(
                    DbQualificationDecision.scope.label('key'),
                    DbQualificationDecision.decided_at.label('at'),
                ).where(DbQualificationDecision.tournament_id == tournament_id),
                select(
                    cast(DbTournamentDisqualification.id, db.UnicodeText),
                    DbTournamentDisqualification.lifted_at,
                ).where(
                    DbTournamentDisqualification.tournament_id == tournament_id
                ),
            ).order_by('key', 'at')
        ),
        _rows(_session_revisions(DbTmt2Session.tournament_id == tournament_id)),
    ]


def get_match_rows(
    tournament_id: TournamentID, match_id: TournamentMatchID
) -> list[list[tuple]]:
    """Return the match, its contestants, comments, rulings and server
    session.

    The open disputes of other matches are included, as they can lock
    this one. The session row also tells if that session is open.
    """
    return [
        _rows(
            select(*_MATCH_COLUMNS).where(
                DbTournamentMatch.id == match_id,
                DbTournamentMatch.tournament_id == tournament_id,
            )
        ),
        _rows(
            select(*_CONTESTANT_COLUMNS)
            .where(
                DbTournamentMatchToContestant.tournament_match_id == match_id
            )
            .order_by(DbTournamentMatchToContestant.id)
        ),
        _rows(
            select(*_COMMENT_COLUMNS)
            .where(DbTournamentMatchComment.tournament_match_id == match_id)
            .order_by(DbTournamentMatchComment.id)
        ),
        _rows(
            select(*_RULING_COLUMNS)
            .where(
                DbMatchRuling.tournament_id == tournament_id,
                or_(DbMatchRuling.match_id == match_id, _IS_OPEN_DISPUTE),
            )
            .order_by(DbMatchRuling.id)
        ),
        _rows(
            _session_revisions(
                DbTmt2Session.tournament_id == tournament_id,
                DbTmt2Session.match_id == match_id,
            ).add_columns(DbTmt2Session.state != Tmt2State.CLOSED.value)
        ),
    ]


def get_own_rows(
    party_id: PartyID,
    user_id: UserID,
    tournament_id: TournamentID | None = None,
) -> list[list[tuple]]:
    """Return the shown tournaments, the user's participations and what
    concerns their sides.

    Matches, contestants, open disputes and scores come from ongoing
    tournaments only.
    """
    is_shown = [
        DbTournament.party_id == party_id,
        DbTournament.tournament_status != TournamentStatus.DRAFT.name,
    ]
    if tournament_id is not None:
        is_shown.append(DbTournament.id == tournament_id)

    def participations(*columns) -> Select:
        return (
            select(*columns)
            .select_from(DbTournamentParticipant)
            .join(
                DbTournament,
                DbTournament.id == DbTournamentParticipant.tournament_id,
            )
            .outerjoin(
                DbTournamentTeam,
                and_(
                    DbTournamentTeam.id == DbTournamentParticipant.team_id,
                    DbTournamentTeam.tournament_id == DbTournament.id,
                    DbTournamentTeam.removed_at.is_(None),
                ),
            )
            .where(
                *is_shown,
                DbTournamentParticipant.user_id == user_id,
                DbTournamentParticipant.removed_at.is_(None),
                or_(
                    DbTournamentParticipant.team_id.is_(None),
                    DbTournamentTeam.id.is_not(None),
                ),
            )
        )

    is_ongoing = DbTournament.tournament_status == TournamentStatus.ONGOING.name
    own_match_ids = (
        participations(DbTournamentMatchToContestant.tournament_match_id)
        .join(
            DbTournamentMatch,
            DbTournamentMatch.tournament_id == DbTournament.id,
        )
        .join(
            DbTournamentMatchToContestant,
            and_(
                DbTournamentMatchToContestant.tournament_match_id
                == DbTournamentMatch.id,
                or_(
                    DbTournamentMatchToContestant.participant_id
                    == DbTournamentParticipant.id,
                    DbTournamentMatchToContestant.team_id
                    == DbTournamentParticipant.team_id,
                ),
            ),
        )
        .where(is_ongoing)
    )
    # FFA: the own status also depends on the other lobbies of the round.
    ffa_ids = participations(DbTournament.id).where(
        is_ongoing,
        or_(
            DbTournament.game_format == GameFormat.FREE_FOR_ALL.name,
            DbTournament.playoff_game_format == GameFormat.FREE_FOR_ALL.name,
        ),
    )
    # Highscore: it depends on whether all scores are in.
    highscore_ids = participations(DbTournament.id).where(
        is_ongoing,
        DbTournament.game_format == GameFormat.HIGHSCORE.name,
    )

    return [
        _rows(
            select(DbTournament.id, DbTournament.tournament_status)
            .where(*is_shown)
            .order_by(DbTournament.id)
        ),
        _rows(
            participations(
                DbTournamentParticipant.id,
                DbTournament.id,
                DbTournamentParticipant.team_id,
                DbTournament.tournament_status,
            ).order_by(DbTournamentParticipant.id)
        ),
        _rows(
            select(*_MATCH_COLUMNS, *_CONTESTANT_COLUMNS)
            .join(
                DbTournamentMatchToContestant,
                DbTournamentMatchToContestant.tournament_match_id
                == DbTournamentMatch.id,
            )
            .where(DbTournamentMatch.id.in_(own_match_ids))
            .order_by(DbTournamentMatch.id, DbTournamentMatchToContestant.id)
        ),
        _rows(
            select(*_RULING_COLUMNS)
            .where(
                DbMatchRuling.tournament_id.in_(
                    participations(DbTournament.id).where(is_ongoing)
                ),
                _IS_OPEN_DISPUTE,
            )
            .order_by(DbMatchRuling.id)
        ),
        # One statement for both, to keep the check cheap.
        _rows(
            union_all(
                select(
                    DbTournamentMatch.id, DbTournamentMatch.confirmed_at
                ).where(DbTournamentMatch.tournament_id.in_(ffa_ids)),
                select(DbScoreSubmission.id, null()).where(
                    DbScoreSubmission.tournament_id.in_(highscore_ids),
                    DbScoreSubmission.is_official.is_(True),
                ),
            ).order_by('id')
        ),
    ]


def _session_revisions(*criteria) -> Select:
    """Select ID and revision of the open, or else latest, session of each
    match. The other columns hold secrets and stay out.
    """
    return (
        select(DbTmt2Session.id, DbTmt2Session.revision)
        .where(*criteria)
        .distinct(DbTmt2Session.match_id)
        .order_by(
            DbTmt2Session.match_id,
            (DbTmt2Session.state != Tmt2State.CLOSED.value).desc(),
            DbTmt2Session.created_at.desc(),
            DbTmt2Session.id.desc(),
        )
    )


def _rows(statement: Select | CompoundSelect) -> list[tuple]:
    return [tuple(row) for row in db.session.execute(statement)]
