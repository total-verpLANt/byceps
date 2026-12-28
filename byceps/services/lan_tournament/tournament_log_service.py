"""
byceps.services.lan_tournament.tournament_log_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    case,
    cast,
    ColumnElement,
    exists,
    func,
    or_,
    select,
    union,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import InstrumentedAttribute

from byceps.database import db, paginate, Pagination
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament import tournament_repository
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_log_entry import (
    TournamentLogEntry,
    TournamentLogEntryID,
)
from byceps.services.user.dbmodels import DbUser
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7


_UUID_PATTERN = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'

# The label of an entry depends on these values only.
_LABEL_KEY = cast(
    func.jsonb_build_array(
        DbTournamentLogEntry.event_type,
        DbTournamentLogEntry.data['old_status'],
        DbTournamentLogEntry.data['new_status'],
        DbTournamentLogEntry.data['kind'],
        func.jsonb_typeof(DbTournamentLogEntry.data['user_ids']),
        func.coalesce(DbTournamentLogEntry.data['team_name'].astext, '') != '',
    ),
    db.UnicodeText,
)


def create_log_entry(
    event_type: str,
    tournament_id: TournamentID | None,
    initiator_id: UserID | None,
    *,
    data: dict[str, Any] | None = None,
    commit: bool = True,
) -> None:
    """Create and persist a log entry.

    With `commit=False`, only flush; the caller commits.
    """
    entry = TournamentLogEntry(
        id=TournamentLogEntryID(generate_uuid7()),
        occurred_at=datetime.now(UTC),
        event_type=event_type,
        tournament_id=tournament_id,
        initiator_id=initiator_id,
        data=data if data is not None else {},
    )

    persist_log_entry(entry, commit=commit)


def persist_log_entry(
    entry: TournamentLogEntry, *, commit: bool = True
) -> None:
    """Store a log entry."""
    db_entry = _to_db_entry(entry)

    db.session.add(db_entry)

    if commit:
        db.session.commit()
    else:
        db.session.flush()


def has_skip_entry(
    tournament_id: TournamentID,
    event_type: str,
    entry_id: UUID,
    reason: str,
) -> bool:
    """Tell if the waitlist entry was skipped for this reason before."""
    return bool(
        db.session.scalar(
            select(
                exists().where(
                    DbTournamentLogEntry.tournament_id == tournament_id,
                    DbTournamentLogEntry.event_type == event_type,
                    DbTournamentLogEntry.data['entry_id'].astext
                    == str(entry_id),
                    DbTournamentLogEntry.data['reason'].astext == reason,
                )
            )
        )
    )


def get_entries_for_tournament(
    tournament_id: TournamentID,
) -> list[TournamentLogEntry]:
    """Return the log entries for that tournament, oldest first."""
    db_entries = db.session.scalars(
        select(DbTournamentLogEntry)
        .filter_by(tournament_id=tournament_id)
        .order_by(DbTournamentLogEntry.occurred_at)
    ).all()

    return [_db_entity_to_entry(db_entry) for db_entry in db_entries]


def get_recent_entries_for_tournament(
    tournament_id: TournamentID,
    prefixes: Sequence[str],
    *,
    limit: int,
    registration_statuses: Sequence[str] = (),
) -> list[TournamentLogEntry]:
    """Return the bounded matching audit entries, newest first."""
    return tournament_repository.get_log_entries_with_prefixes(
        tournament_id,
        prefixes,
        limit,
        registration_statuses=registration_statuses,
    )


def get_page_for_tournament(
    tournament_id: TournamentID,
    *,
    prefixes: Sequence[str],
    page: int,
    per_page: int,
    person: str = '',
    person_ids: Collection[UserID] = (),
    sort: str = 'time',
    descending: bool = True,
    ranks: Mapping[str, int] | None = None,
) -> Pagination:
    """Return one page of the log entries, by default newest first.

    With empty `prefixes`, entries of every type are included. `person`
    is a part of a screen name: only entries by or about such a user are
    included, or about the `person_ids` if given. The sorts `area` and
    `action` need the `ranks` of the event types or of the label keys.
    Equal entries are newest first.
    """
    stmt = select(DbTournamentLogEntry).where(
        DbTournamentLogEntry.tournament_id == tournament_id
    )

    column: ColumnElement[Any] | InstrumentedAttribute[Any]
    match sort:
        case 'time':
            column = DbTournamentLogEntry.occurred_at
        case 'area':
            column = _rank(ranks, DbTournamentLogEntry.event_type)
        case 'action':
            column = _rank(ranks, _LABEL_KEY)
        case 'person':
            stmt = stmt.outerjoin(
                DbUser, DbTournamentLogEntry.initiator_id == DbUser.id
            )
            column = func.lower(DbUser.screen_name)
        case _:
            raise ValueError(f'Unknown sort: {sort}')

    stmt = stmt.order_by(
        (column.desc() if descending else column.asc()).nulls_last(),
        DbTournamentLogEntry.occurred_at.desc(),
        DbTournamentLogEntry.id.desc(),
    )

    if person:
        stmt = stmt.where(_concerns_person(tournament_id, person, person_ids))
    if prefixes:
        stmt = stmt.where(
            or_(
                *(
                    DbTournamentLogEntry.event_type.startswith(
                        prefix, autoescape=True
                    )
                    for prefix in prefixes
                )
            )
        )

    return paginate(stmt, page, per_page, item_mapper=_db_entity_to_entry)


def get_label_samples(
    tournament_id: TournamentID,
) -> dict[str, TournamentLogEntry]:
    """Return one entry for each label key that occurs in the log."""
    rows = db.session.execute(
        select(_LABEL_KEY, DbTournamentLogEntry)
        .distinct(_LABEL_KEY)
        .where(DbTournamentLogEntry.tournament_id == tournament_id)
        .order_by(_LABEL_KEY)
    ).all()
    return {key: _db_entity_to_entry(db_entry) for key, db_entry in rows}


def get_persons(
    tournament_id: TournamentID,
) -> list[tuple[UserID, str, int]]:
    """Return the users a search of the tournament's log can find, each
    with screen name and number of entries.

    These are the initiators and the users an entry names, by the rule of
    `_concerns_person`. An entry counts once per user.
    """
    of_tournament = DbTournamentLogEntry.tournament_id == tournament_id
    matches = (
        select(
            DbTournamentLogEntry.id.label('entry_id'),
            _uuid_matches().label('found'),
        )
        .where(of_tournament)
        .subquery()
    )
    named = select(
        matches.c.entry_id,
        cast(matches.c.found[1], db.Uuid).label('id'),
    ).cte('named')
    participants = (
        select(named.c.entry_id, DbTournamentParticipant.user_id)
        .select_from(named)
        .where(DbTournamentParticipant.tournament_id == tournament_id)
    )
    # The union drops repeated pairs of entry and user.
    pairs = union(
        select(
            DbTournamentLogEntry.id.label('entry_id'),
            DbTournamentLogEntry.initiator_id.label('user_id'),
        ).where(of_tournament),
        select(named.c.entry_id, named.c.id),
        participants.join(
            DbTournamentParticipant,
            DbTournamentParticipant.id == named.c.id,
        ),
        participants.join(
            DbTournamentMatchToContestant,
            DbTournamentMatchToContestant.tournament_match_id == named.c.id,
        ).join(
            DbTournamentParticipant,
            DbTournamentParticipant.id
            == DbTournamentMatchToContestant.participant_id,
        ),
    ).subquery()
    rows = db.session.execute(
        select(DbUser.id, DbUser.screen_name, func.count())
        .join(pairs, pairs.c.user_id == DbUser.id)
        .where(DbUser.screen_name.is_not(None))
        .group_by(DbUser.id, DbUser.screen_name)
    )
    return [(user_id, name, count) for user_id, name, count in rows]


def _uuid_matches():
    """Return one row for each UUID in the data of an entry."""
    return func.regexp_matches(
        cast(DbTournamentLogEntry.data, db.UnicodeText),
        _UUID_PATTERN,
        'g',
        type_=ARRAY(db.UnicodeText),
    )


def _rank(ranks: Mapping[str, int] | None, value):
    # `CASE` without a branch is no valid SQL.
    return case(dict(ranks or {'': 0}), value=value)


def _concerns_person(
    tournament_id: TournamentID,
    person: str,
    person_ids: Collection[UserID] = (),
):
    """Match entries that such a user caused or that name them.

    An entry names a user by the ID of the user, of their participation
    or of a match they play in as a single player.
    """
    user_ids = select(DbUser.id).where(
        DbUser.id.in_(person_ids)
        if person_ids
        else DbUser.screen_name.icontains(person, autoescape=True)
    )
    participant_ids = select(DbTournamentParticipant.id).where(
        DbTournamentParticipant.tournament_id == tournament_id,
        DbTournamentParticipant.user_id.in_(user_ids),
    )
    match_ids = select(DbTournamentMatchToContestant.tournament_match_id).where(
        DbTournamentMatchToContestant.participant_id.in_(participant_ids)
    )
    found = _uuid_matches().column_valued('found')
    found_id = cast(found[1], db.Uuid)
    return or_(
        DbTournamentLogEntry.initiator_id.in_(user_ids),
        select(found)
        .where(
            or_(
                found_id.in_(user_ids),
                found_id.in_(participant_ids),
                found_id.in_(match_ids),
            )
        )
        .correlate(DbTournamentLogEntry)
        .exists(),
    )


def get_captain_invitation_history(
    tournament_id: TournamentID, captain_id: UserID, user_id: UserID
) -> tuple[int, bool]:
    """Return how often the captain invited the player, and whether the
    player declined one of those teams.

    The audit entries outlive the team and its invitations.
    """
    invited_user_id = DbTournamentLogEntry.data['user_id'].astext
    team_id = DbTournamentLogEntry.data['team_id'].astext
    invited_team_ids = db.session.scalars(
        select(team_id).where(
            DbTournamentLogEntry.tournament_id == tournament_id,
            DbTournamentLogEntry.event_type == 'team-invitation-sent',
            DbTournamentLogEntry.initiator_id == captain_id,
            invited_user_id == str(user_id),
        )
    ).all()
    if not invited_team_ids:
        return 0, False

    declined = db.session.scalar(
        select(
            exists().where(
                DbTournamentLogEntry.tournament_id == tournament_id,
                DbTournamentLogEntry.event_type == 'team-invitation-declined',
                invited_user_id == str(user_id),
                team_id.in_(invited_team_ids),
            )
        )
    )
    return len(invited_team_ids), bool(declined)


def purge_entries_older_than(occurred_before: datetime) -> Result[int, str]:
    """Delete log entries older than the cutoff; return their number.

    Commit, unlike other services; call this only from the CLI.
    """
    try:
        num_deleted = tournament_repository.delete_log_entries_older_than(
            occurred_before
        )
    except Exception as exc:
        # Do not hand a failed session back to the caller.
        tournament_repository.rollback_session()
        return Err(f'failed to purge log entries: {exc}')
    return Ok(num_deleted)


def _to_db_entry(entry: TournamentLogEntry) -> DbTournamentLogEntry:
    return DbTournamentLogEntry(
        entry.id,
        entry.occurred_at,
        entry.event_type,
        entry.tournament_id,
        entry.initiator_id,
        entry.data,
    )


def _db_entity_to_entry(
    db_entry: DbTournamentLogEntry,
) -> TournamentLogEntry:
    return TournamentLogEntry(
        id=db_entry.id,
        occurred_at=db_entry.occurred_at,
        event_type=db_entry.event_type,
        tournament_id=db_entry.tournament_id,
        initiator_id=db_entry.initiator_id,
        data=db_entry.data.copy(),
    )
