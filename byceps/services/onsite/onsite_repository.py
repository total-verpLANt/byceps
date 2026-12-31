"""
byceps.services.onsite.onsite_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Database access of the on-site page. The caller commits.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, select, update

from byceps.database import db, execute_upsert
from byceps.services.party.models import PartyID

from .dbmodels import DbNote, DbOnsiteSettings, DbScheduleEntry, DbServer
from .models import (
    Note,
    NoteID,
    OnsiteMode,
    OnsiteSettings,
    ScheduleEntry,
    ScheduleEntryID,
    Server,
    ServerID,
    ServerKind,
)


# -------------------------------------------------------------------- #
# settings


def find_settings(party_id: PartyID) -> OnsiteSettings | None:
    """Return the party's settings, or `None` without any."""
    db_settings = db.session.scalars(
        select(DbOnsiteSettings)
        .filter_by(party_id=party_id)
        .execution_options(populate_existing=True)
    ).one_or_none()

    if db_settings is None:
        return None

    return OnsiteSettings(
        party_id=db_settings.party_id,
        mode=OnsiteMode(db_settings.mode),
        opens_at=db_settings.opens_at,
        closes_at=db_settings.closes_at,
    )


def save_settings(settings: OnsiteSettings) -> None:
    """Insert or replace the party's settings."""
    execute_upsert(
        DbOnsiteSettings.__table__,
        {'party_id': settings.party_id},
        {
            'mode': settings.mode.value,
            'opens_at': settings.opens_at,
            'closes_at': settings.closes_at,
        },
    )


# -------------------------------------------------------------------- #
# timetable entries


def get_entries(party_id: PartyID) -> list[ScheduleEntry]:
    """Return the party's entries, those without a start time last."""
    db_entries = db.session.scalars(
        select(DbScheduleEntry)
        .filter_by(party_id=party_id)
        .order_by(DbScheduleEntry.starts_at.nulls_last(), DbScheduleEntry.id)
    )
    return [_to_entry(db_entry) for db_entry in db_entries]


def find_entry(
    party_id: PartyID, entry_id: ScheduleEntryID, *, lock: bool = False
) -> ScheduleEntry | None:
    """Return the party's entry with that ID, optionally locking it."""
    db_entry = _find_db(DbScheduleEntry, party_id, entry_id, lock)
    return _to_entry(db_entry) if db_entry else None


def add_entry(entry: ScheduleEntry) -> None:
    """Add a timetable entry."""
    db.session.add(
        DbScheduleEntry(
            entry.id,
            entry.party_id,
            entry.title,
            entry.place,
            entry.starts_at,
            entry.ends_at,
            entry.original_starts_at,
            entry.original_ends_at,
            entry.tournament_id,
        )
    )
    db.session.flush()


def update_entry(entry: ScheduleEntry) -> None:
    """Replace the fields of a timetable entry."""
    _update(
        DbScheduleEntry,
        entry.id,
        title=entry.title,
        place=entry.place,
        starts_at=entry.starts_at,
        ends_at=entry.ends_at,
        original_starts_at=entry.original_starts_at,
        original_ends_at=entry.original_ends_at,
        tournament_id=entry.tournament_id,
        revision=entry.revision,
    )


def delete_entry(entry_id: ScheduleEntryID) -> None:
    """Delete a timetable entry."""
    _delete(DbScheduleEntry, entry_id)


# -------------------------------------------------------------------- #
# servers


def get_servers(party_id: PartyID) -> list[Server]:
    """Return the party's servers, hidden ones included, in order."""
    db_servers = db.session.scalars(
        select(DbServer)
        .filter_by(party_id=party_id)
        .order_by(DbServer.position, DbServer.id)
    )
    return [_to_server(db_server) for db_server in db_servers]


def find_server(
    party_id: PartyID, server_id: ServerID, *, lock: bool = False
) -> Server | None:
    """Return the party's server with that ID, optionally locking it."""
    db_server = _find_db(DbServer, party_id, server_id, lock)
    return _to_server(db_server) if db_server else None


def add_server(server: Server) -> None:
    """Add a server."""
    db.session.add(
        DbServer(
            server.id,
            server.party_id,
            server.name,
            server.address,
            server.kind.value,
            server.hidden,
            server.position,
        )
    )
    db.session.flush()


def update_server(server: Server) -> None:
    """Replace the fields of a server."""
    _update(
        DbServer,
        server.id,
        name=server.name,
        address=server.address,
        kind=server.kind.value,
        hidden=server.hidden,
        revision=server.revision,
    )


def delete_server(server_id: ServerID) -> None:
    """Delete a server."""
    _delete(DbServer, server_id)


def next_server_position(party_id: PartyID) -> int:
    """Return the position after the party's last server."""
    return _next_position(DbServer, party_id)


# -------------------------------------------------------------------- #
# notes


def get_notes(party_id: PartyID) -> list[Note]:
    """Return the party's notes in order."""
    db_notes = db.session.scalars(
        select(DbNote)
        .filter_by(party_id=party_id)
        .order_by(DbNote.position, DbNote.id)
    )
    return [_to_note(db_note) for db_note in db_notes]


def find_note(
    party_id: PartyID, note_id: NoteID, *, lock: bool = False
) -> Note | None:
    """Return the party's note with that ID, optionally locking it."""
    db_note = _find_db(DbNote, party_id, note_id, lock)
    return _to_note(db_note) if db_note else None


def add_note(note: Note) -> None:
    """Add a note."""
    db.session.add(
        DbNote(note.id, note.party_id, note.title, note.body, note.position)
    )
    db.session.flush()


def update_note(note: Note) -> None:
    """Replace the texts of a note."""
    _update(
        DbNote,
        note.id,
        title=note.title,
        body=note.body,
        revision=note.revision,
    )


def delete_note(note_id: NoteID) -> None:
    """Delete a note."""
    _delete(DbNote, note_id)


def next_note_position(party_id: PartyID) -> int:
    """Return the position after the party's last note."""
    return _next_position(DbNote, party_id)


# -------------------------------------------------------------------- #
# helpers


def _find_db(model, party_id: PartyID, object_id: UUID, lock: bool):
    stmt = (
        select(model)
        .filter_by(id=object_id, party_id=party_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()

    return db.session.scalars(stmt).one_or_none()


def _update(
    model, object_id: UUID, **values: str | bool | int | datetime | UUID | None
):
    db.session.execute(update(model).filter_by(id=object_id).values(**values))


def _delete(model, object_id: UUID) -> None:
    db.session.execute(delete(model).filter_by(id=object_id))


def _next_position(model, party_id: PartyID) -> int:
    last = db.session.scalar(
        select(db.func.max(model.position)).filter_by(party_id=party_id)
    )
    return 0 if last is None else last + 1


def _to_entry(db_entry: DbScheduleEntry) -> ScheduleEntry:
    return ScheduleEntry(
        id=db_entry.id,
        party_id=db_entry.party_id,
        title=db_entry.title,
        place=db_entry.place,
        starts_at=db_entry.starts_at,
        ends_at=db_entry.ends_at,
        original_starts_at=db_entry.original_starts_at,
        original_ends_at=db_entry.original_ends_at,
        tournament_id=db_entry.tournament_id,
        revision=db_entry.revision,
    )


def _to_server(db_server: DbServer) -> Server:
    return Server(
        id=db_server.id,
        party_id=db_server.party_id,
        name=db_server.name,
        address=db_server.address,
        kind=ServerKind(db_server.kind),
        hidden=db_server.hidden,
        position=db_server.position,
        revision=db_server.revision,
    )


def _to_note(db_note: DbNote) -> Note:
    return Note(
        id=db_note.id,
        party_id=db_note.party_id,
        title=db_note.title,
        body=db_note.body,
        position=db_note.position,
        revision=db_note.revision,
    )
