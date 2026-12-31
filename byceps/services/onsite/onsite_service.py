"""
byceps.services.onsite.onsite_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Read and change the on-site page of a party. All times are naive UTC.
The writers check no right; the routes do.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from uuid import UUID

from byceps.database import db
from byceps.services.announcement import announcement_domain_service
from byceps.services.party import party_service
from byceps.services.party.models import Party, PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import onsite_domain_service, onsite_repository, tournament_link_service
from .models import (
    LinkedTournament,
    Note,
    NoteID,
    OnsiteMode,
    OnsiteSettings,
    ScheduleEntry,
    ScheduleEntryID,
    Server,
    ServerID,
    ServerKind,
    Timetable,
)


MAX_NAME_LENGTH = 90
MAX_NOTE_LENGTH = 650

UNKNOWN_ENTRY_ERROR = 'The timetable entry does not exist.'
UNKNOWN_SERVER_ERROR = 'The address does not exist.'
UNKNOWN_NOTE_ERROR = 'The note does not exist.'
STALE_ENTRY_ERROR = 'The entry has been changed in the meantime.'
STALE_SERVER_ERROR = 'The address has been changed in the meantime.'
STALE_NOTE_ERROR = 'The note has been changed in the meantime.'
UNKNOWN_TOURNAMENT_ERROR = 'The tournament does not exist.'
LINKED_ENTRY_ERROR = 'The time of this entry comes from the tournament.'
NOT_LINKED_ERROR = 'This entry has no tournament.'
REQUIRED_TEXT_ERROR = 'Fill in every field.'
TEXT_TOO_LONG_ERROR = 'The text is too long.'
MISSING_TIMES_ERROR = 'Enter a start and an end.'
END_BEFORE_START_ERROR = 'The end must be later than the start.'
CLOSING_BEFORE_OPENING_ERROR = (
    'The closing time must be after the opening time.'
)
ENTRY_WITHOUT_END_ERROR = 'The entry has no end time.'
ENTRY_NOT_RUNNING_ERROR = 'The entry is not running.'
PARTY_OVER_ERROR = 'The party is over.'


# -------------------------------------------------------------------- #
# readers


def find_settings(party_id: PartyID) -> OnsiteSettings | None:
    """Return the party's settings, or `None` if the defaults apply."""
    return onsite_repository.find_settings(party_id)


def get_entries(party_id: PartyID) -> list[ScheduleEntry]:
    """Return the party's timetable entries."""
    return onsite_repository.get_entries(party_id)


def find_entry(
    party_id: PartyID, entry_id: ScheduleEntryID
) -> ScheduleEntry | None:
    """Return the party's entry with that ID."""
    return onsite_repository.find_entry(party_id, entry_id)


def get_timetable(party: Party, now: datetime) -> Timetable:
    """Return the party's timetable as of `now`, hidden entries included."""
    return onsite_domain_service.build_timetable(
        onsite_repository.get_entries(party.id),
        tournament_link_service.get_tournaments(party.id),
        party,
        now,
    )


def get_servers(party_id: PartyID) -> list[Server]:
    """Return the party's servers, hidden ones included."""
    return onsite_repository.get_servers(party_id)


def find_server(party_id: PartyID, server_id: ServerID) -> Server | None:
    """Return the party's server with that ID."""
    return onsite_repository.find_server(party_id, server_id)


def get_notes(party_id: PartyID) -> list[Note]:
    """Return the party's notes."""
    return onsite_repository.get_notes(party_id)


def find_note(party_id: PartyID, note_id: NoteID) -> Note | None:
    """Return the party's note with that ID."""
    return onsite_repository.find_note(party_id, note_id)


# -------------------------------------------------------------------- #
# settings


def set_settings(
    party_id: PartyID,
    *,
    mode: OnsiteMode,
    opens_at: datetime | None,
    closes_at: datetime | None,
    initiator_id: UserID,
) -> Result[OnsiteSettings, str]:
    """Set the opening mode and window of the party's on-site page."""

    def change() -> Result[OnsiteSettings, str]:
        if opens_at and closes_at and closes_at <= opens_at:
            return Err(CLOSING_BEFORE_OPENING_ERROR)

        settings = OnsiteSettings(
            party_id=party_id,
            mode=mode,
            opens_at=opens_at,
            closes_at=closes_at,
        )
        onsite_repository.save_settings(settings)
        return Ok(settings)

    return _write(party_id, initiator_id, change)


# -------------------------------------------------------------------- #
# timetable entries


def create_entry(
    party_id: PartyID,
    *,
    title: str,
    place: str,
    starts_at: datetime | None,
    ends_at: datetime | None,
    tournament_id: UUID | None = None,
    initiator_id: UserID,
) -> Result[ScheduleEntry, str]:
    """Add a timetable entry.

    With a tournament, the times come from it and the given ones are
    ignored.
    """

    def change() -> Result[ScheduleEntry, str]:
        texts = _clean_names(title, place)
        if texts.is_err():
            return Err(texts.unwrap_err())
        clean_title, clean_place = texts.unwrap()

        entry = ScheduleEntry(
            id=ScheduleEntryID(generate_uuid7()),
            party_id=party_id,
            title=clean_title,
            place=clean_place,
            starts_at=None,
            ends_at=None,
            original_starts_at=None,
            original_ends_at=None,
            tournament_id=None,
        )
        timed = _set_times(entry, starts_at, ends_at, tournament_id)
        if timed.is_err():
            return timed

        onsite_repository.add_entry(timed.unwrap())
        return timed

    return _write(party_id, initiator_id, change)


def update_entry(
    party_id: PartyID,
    entry_id: ScheduleEntryID,
    *,
    title: str,
    place: str,
    starts_at: datetime | None,
    ends_at: datetime | None,
    tournament_id: UUID | None = None,
    expected_revision: int | None,
    initiator_id: UserID,
) -> Result[ScheduleEntry, str]:
    """Change a timetable entry.

    With a tournament, the given times are ignored; keeping the same
    tournament keeps the announced time.
    """

    def change(entry: ScheduleEntry) -> Result[ScheduleEntry, str]:
        if entry.revision != expected_revision:
            return Err(STALE_ENTRY_ERROR)

        texts = _clean_names(title, place)
        if texts.is_err():
            return Err(texts.unwrap_err())
        clean_title, clean_place = texts.unwrap()

        renamed = replace(entry, title=clean_title, place=clean_place)
        timed = _set_times(renamed, starts_at, ends_at, tournament_id)
        if timed.is_err():
            return timed

        return Ok(_store_entry(timed.unwrap()))

    return _change_entry(party_id, entry_id, initiator_id, change)


def delete_entry(
    party_id: PartyID, entry_id: ScheduleEntryID, *, initiator_id: UserID
) -> Result[ScheduleEntry, str]:
    """Delete a timetable entry and return what it was."""

    def change(entry: ScheduleEntry) -> Result[ScheduleEntry, str]:
        onsite_repository.delete_entry(entry.id)
        return Ok(entry)

    return _change_entry(party_id, entry_id, initiator_id, change)


def start_entry_now(
    party_id: PartyID, entry_id: ScheduleEntryID, *, initiator_id: UserID
) -> Result[ScheduleEntry, str]:
    """Start a manual entry now, keeping its duration.

    It ends at the end of the party at the latest.
    """

    def change(entry: ScheduleEntry) -> Result[ScheduleEntry, str]:
        if _is_linked(entry):
            return Err(LINKED_ENTRY_ERROR)

        if entry.starts_at is None or entry.ends_at is None:
            return Err(ENTRY_WITHOUT_END_ERROR)

        now = datetime.utcnow()
        party_end = party_service.get_party(party_id).ends_at
        if now >= party_end:
            return Err(PARTY_OVER_ERROR)

        duration = entry.ends_at - entry.starts_at
        started = replace(
            entry, starts_at=now, ends_at=min(now + duration, party_end)
        )
        return Ok(_store_entry(started))

    return _change_entry(party_id, entry_id, initiator_id, change)


def end_entry_now(
    party_id: PartyID, entry_id: ScheduleEntryID, *, initiator_id: UserID
) -> Result[ScheduleEntry, str]:
    """End a running manual entry now."""

    def change(entry: ScheduleEntry) -> Result[ScheduleEntry, str]:
        if _is_linked(entry):
            return Err(LINKED_ENTRY_ERROR)

        now = datetime.utcnow()
        if (
            entry.starts_at is None
            or entry.ends_at is None
            or not entry.starts_at < now < entry.ends_at
        ):
            return Err(ENTRY_NOT_RUNNING_ERROR)

        ended = replace(entry, ends_at=now)
        return Ok(_store_entry(ended))

    return _change_entry(party_id, entry_id, initiator_id, change)


def accept_moved_time(
    party_id: PartyID, entry_id: ScheduleEntryID, *, initiator_id: UserID
) -> Result[ScheduleEntry, str]:
    """Take the tournament's current start time as the announced one."""

    def change(entry: ScheduleEntry) -> Result[ScheduleEntry, str]:
        tournament = _find_tournament(party_id, entry.tournament_id)
        if tournament is None:
            return Err(NOT_LINKED_ERROR)

        accepted = replace(entry, starts_at=tournament.start_time)
        return Ok(_store_entry(accepted))

    return _change_entry(party_id, entry_id, initiator_id, change)


# -------------------------------------------------------------------- #
# servers


def create_server(
    party_id: PartyID,
    *,
    name: str,
    address: str,
    kind: ServerKind,
    hidden: bool,
    initiator_id: UserID,
) -> Result[Server, str]:
    """Add a server address at the end of the list."""

    def change() -> Result[Server, str]:
        texts = _clean_names(name, address)
        if texts.is_err():
            return Err(texts.unwrap_err())
        clean_name, clean_address = texts.unwrap()

        server = Server(
            id=ServerID(generate_uuid7()),
            party_id=party_id,
            name=clean_name,
            address=clean_address,
            kind=kind,
            hidden=hidden,
            position=onsite_repository.next_server_position(party_id),
        )
        onsite_repository.add_server(server)
        return Ok(server)

    return _write(party_id, initiator_id, change)


def update_server(
    party_id: PartyID,
    server_id: ServerID,
    *,
    name: str,
    address: str,
    kind: ServerKind,
    expected_revision: int | None,
    initiator_id: UserID,
) -> Result[Server, str]:
    """Change a server address."""

    def change(server: Server) -> Result[Server, str]:
        if server.revision != expected_revision:
            return Err(STALE_SERVER_ERROR)

        texts = _clean_names(name, address)
        if texts.is_err():
            return Err(texts.unwrap_err())
        clean_name, clean_address = texts.unwrap()

        changed = replace(
            server, name=clean_name, address=clean_address, kind=kind
        )
        return Ok(_store_server(changed))

    return _change_server(party_id, server_id, initiator_id, change)


def set_server_visibility(
    party_id: PartyID,
    server_id: ServerID,
    *,
    hidden: bool,
    initiator_id: UserID,
) -> Result[Server, str]:
    """Show or hide a server address."""

    def change(server: Server) -> Result[Server, str]:
        return Ok(_store_server(replace(server, hidden=hidden)))

    return _change_server(party_id, server_id, initiator_id, change)


def delete_server(
    party_id: PartyID, server_id: ServerID, *, initiator_id: UserID
) -> Result[Server, str]:
    """Delete a server address and return what it was."""

    def change(server: Server) -> Result[Server, str]:
        onsite_repository.delete_server(server.id)
        return Ok(server)

    return _change_server(party_id, server_id, initiator_id, change)


# -------------------------------------------------------------------- #
# notes


def create_note(
    party_id: PartyID, *, title: str, body: str, initiator_id: UserID
) -> Result[Note, str]:
    """Add a piece of venue information at the end of the list."""

    def change() -> Result[Note, str]:
        texts = _clean_note(title, body)
        if texts.is_err():
            return Err(texts.unwrap_err())
        clean_title, clean_body = texts.unwrap()

        note = Note(
            id=NoteID(generate_uuid7()),
            party_id=party_id,
            title=clean_title,
            body=clean_body,
            position=onsite_repository.next_note_position(party_id),
        )
        onsite_repository.add_note(note)
        return Ok(note)

    return _write(party_id, initiator_id, change)


def update_note(
    party_id: PartyID,
    note_id: NoteID,
    *,
    title: str,
    body: str,
    expected_revision: int | None,
    initiator_id: UserID,
) -> Result[Note, str]:
    """Change a piece of venue information."""

    def change(note: Note) -> Result[Note, str]:
        if note.revision != expected_revision:
            return Err(STALE_NOTE_ERROR)

        texts = _clean_note(title, body)
        if texts.is_err():
            return Err(texts.unwrap_err())
        clean_title, clean_body = texts.unwrap()

        changed = replace(
            note,
            title=clean_title,
            body=clean_body,
            revision=note.revision + 1,
        )
        onsite_repository.update_note(changed)
        return Ok(changed)

    return _change_note(party_id, note_id, initiator_id, change)


def delete_note(
    party_id: PartyID, note_id: NoteID, *, initiator_id: UserID
) -> Result[Note, str]:
    """Delete a piece of venue information and return what it was."""

    def change(note: Note) -> Result[Note, str]:
        onsite_repository.delete_note(note.id)
        return Ok(note)

    return _change_note(party_id, note_id, initiator_id, change)


# -------------------------------------------------------------------- #
# helpers


def _write[T](
    party_id: PartyID,
    initiator_id: UserID,
    change: Callable[[], Result[T, str]],
) -> Result[T, str]:
    """Run the change; commit it, or roll back on refusal."""
    try:
        result = change()
        if result.is_err():
            db.session.rollback()
        else:
            db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return result


def _store_entry(entry: ScheduleEntry) -> ScheduleEntry:
    stored = replace(entry, revision=entry.revision + 1)
    onsite_repository.update_entry(stored)
    return stored


def _store_server(server: Server) -> Server:
    stored = replace(server, revision=server.revision + 1)
    onsite_repository.update_server(stored)
    return stored


def _change_entry(
    party_id: PartyID,
    entry_id: ScheduleEntryID,
    initiator_id: UserID,
    change: Callable[[ScheduleEntry], Result[ScheduleEntry, str]],
) -> Result[ScheduleEntry, str]:
    def locked() -> Result[ScheduleEntry, str]:
        entry = onsite_repository.find_entry(party_id, entry_id, lock=True)
        return change(entry) if entry else Err(UNKNOWN_ENTRY_ERROR)

    return _write(party_id, initiator_id, locked)


def _change_server(
    party_id: PartyID,
    server_id: ServerID,
    initiator_id: UserID,
    change: Callable[[Server], Result[Server, str]],
) -> Result[Server, str]:
    def locked() -> Result[Server, str]:
        server = onsite_repository.find_server(party_id, server_id, lock=True)
        return change(server) if server else Err(UNKNOWN_SERVER_ERROR)

    return _write(party_id, initiator_id, locked)


def _change_note(
    party_id: PartyID,
    note_id: NoteID,
    initiator_id: UserID,
    change: Callable[[Note], Result[Note, str]],
) -> Result[Note, str]:
    def locked() -> Result[Note, str]:
        note = onsite_repository.find_note(party_id, note_id, lock=True)
        return change(note) if note else Err(UNKNOWN_NOTE_ERROR)

    return _write(party_id, initiator_id, locked)


def _find_tournament(
    party_id: PartyID, tournament_id: UUID | None
) -> LinkedTournament | None:
    if tournament_id is None:
        return None

    return tournament_link_service.get_tournaments(party_id).get(tournament_id)


def _is_linked(entry: ScheduleEntry) -> bool:
    # An entry whose tournament is gone behaves as a manual one.
    return _find_tournament(entry.party_id, entry.tournament_id) is not None


def _set_times(
    entry: ScheduleEntry,
    starts_at: datetime | None,
    ends_at: datetime | None,
    tournament_id: UUID | None,
) -> Result[ScheduleEntry, str]:
    if tournament_id is not None:
        tournament = _find_tournament(entry.party_id, tournament_id)
        if tournament is None:
            return Err(UNKNOWN_TOURNAMENT_ERROR)

        if tournament_id == entry.tournament_id:
            return Ok(entry)

        return Ok(
            replace(
                entry,
                starts_at=tournament.start_time,
                ends_at=None,
                tournament_id=tournament_id,
            )
        )

    if starts_at is None or ends_at is None:
        return Err(MISSING_TIMES_ERROR)

    if ends_at <= starts_at:
        return Err(END_BEFORE_START_ERROR)

    return Ok(
        replace(
            entry,
            starts_at=starts_at,
            ends_at=ends_at,
            # The first times of a manual entry stay.
            original_starts_at=entry.original_starts_at or starts_at,
            original_ends_at=entry.original_ends_at or ends_at,
            tournament_id=None,
        )
    )


def _clean_names(first: str, second: str) -> Result[tuple[str, str], str]:
    return _clean_texts((first, MAX_NAME_LENGTH), (second, MAX_NAME_LENGTH))


def _clean_note(title: str, body: str) -> Result[tuple[str, str], str]:
    # Browsers submit line breaks as CR LF, which would count twice.
    body = body.replace('\r\n', '\n').replace('\t', ' ')
    return _clean_texts((title, MAX_NAME_LENGTH), (body, MAX_NOTE_LENGTH))


def _clean_texts(
    first: tuple[str, int], second: tuple[str, int]
) -> Result[tuple[str, str], str]:
    cleaned = []
    for raw_text, max_length in (first, second):
        text = raw_text.strip()
        if not text:
            return Err(REQUIRED_TEXT_ERROR)

        if len(text) > max_length:
            return Err(TEXT_TOO_LONG_ERROR)

        if announcement_domain_service.has_forbidden_character(
            text, allow_newline=True
        ):
            return Err(announcement_domain_service.FORBIDDEN_CHARACTER_ERROR)

        cleaned.append(text)

    return Ok((cleaned[0], cleaned[1]))
