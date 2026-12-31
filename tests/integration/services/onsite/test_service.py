from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from byceps.services.announcement import (
    announcement_domain_service as announcement_rules,
)
from byceps.services.lan_tournament import tournament_service
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.onsite import onsite_service
from byceps.services.onsite.models import (
    OnsiteMode,
    ScheduleEntryID,
    ServerKind,
)
from byceps.services.orga_team import orga_team_service
from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import generate_token


HOUR = timedelta(hours=1)


@pytest.fixture()
def now():
    return datetime.utcnow().replace(microsecond=0)


@pytest.fixture()
def make_running_party(make_brand):
    def _wrapper(*, ends_in=48 * HOUR):
        now = datetime.utcnow().replace(microsecond=0)
        return party_service.create_party(
            PartyID(generate_token()),
            make_brand(),
            generate_token(),
            now - HOUR,
            now + ends_in,
        )

    return _wrapper


@pytest.fixture()
def party(make_running_party):
    return make_running_party()


@pytest.fixture()
def make_orga(make_user):
    def _wrapper(party):
        user = make_user()
        team = orga_team_service.create_team(party.id, generate_token())
        orga_team_service.create_membership(team.id, user.id, None)
        return user

    return _wrapper


@pytest.fixture()
def orga(party, make_orga):
    return make_orga(party)


def _create_entry(party, orga, **changes):
    fields = {
        'title': 'Quiz',
        'place': 'Stage',
        'starts_at': None,
        'ends_at': None,
    }
    return onsite_service.create_entry(
        party.id, initiator_id=orga.id, **(fields | changes)
    )


def _create_tournament(party, start_time):
    tournament, _ = tournament_service.create_tournament(
        party.id,
        generate_token(),
        start_time=start_time,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    ).unwrap()
    return tournament


def _move_tournament(tournament, start_time):
    tournament_service.update_tournament(
        tournament.id, name=tournament.name, start_time=start_time
    )


def _find(party, entry):
    return onsite_service.find_entry(party.id, entry.id)


def test_start_now_keeps_the_duration(admin_app, party, orga, now):
    entry = _create_entry(
        party, orga, starts_at=now + 5 * HOUR, ends_at=now + 7 * HOUR
    ).unwrap()

    before = datetime.utcnow()
    onsite_service.start_entry_now(
        party.id, entry.id, initiator_id=orga.id
    ).unwrap()

    started = _find(party, entry)
    assert before <= started.starts_at <= datetime.utcnow()
    assert started.ends_at - started.starts_at == 2 * HOUR
    assert (started.original_starts_at, started.original_ends_at) == (
        now + 5 * HOUR,
        now + 7 * HOUR,
    )


def test_start_now_ends_with_the_party(
    admin_app, make_running_party, make_orga, now
):
    party = make_running_party(ends_in=HOUR)
    orga = make_orga(party)
    entry = _create_entry(
        party, orga, starts_at=now + 5 * HOUR, ends_at=now + 9 * HOUR
    ).unwrap()

    started = onsite_service.start_entry_now(
        party.id, entry.id, initiator_id=orga.id
    ).unwrap()

    assert started.ends_at == party.ends_at


def test_end_now_ends_only_a_running_entry(admin_app, party, orga, now):
    running = _create_entry(
        party, orga, starts_at=now - HOUR, ends_at=now + HOUR
    ).unwrap()
    later = _create_entry(
        party, orga, starts_at=now + HOUR, ends_at=now + 2 * HOUR
    ).unwrap()

    onsite_service.end_entry_now(
        party.id, running.id, initiator_id=orga.id
    ).unwrap()
    refused = onsite_service.end_entry_now(
        party.id, later.id, initiator_id=orga.id
    )

    assert now <= _find(party, running).ends_at <= datetime.utcnow()
    assert refused.unwrap_err() == onsite_service.ENTRY_NOT_RUNNING_ERROR
    assert _find(party, later) == later


def test_linked_entry_refuses_a_time_change(admin_app, party, orga, now):
    tournament = _create_tournament(party, now + HOUR)
    entry = _create_entry(party, orga, tournament_id=tournament.id).unwrap()

    for write in (
        onsite_service.start_entry_now,
        onsite_service.end_entry_now,
    ):
        result = write(party.id, entry.id, initiator_id=orga.id)
        assert result.unwrap_err() == onsite_service.LINKED_ENTRY_ERROR

    # Times sent along with the same link change nothing.
    onsite_service.update_entry(
        party.id,
        entry.id,
        title='Finals',
        place='Stage',
        starts_at=now + 3 * HOUR,
        ends_at=now + 4 * HOUR,
        tournament_id=tournament.id,
        expected_revision=_find(party, entry).revision,
        initiator_id=orga.id,
    ).unwrap()

    changed = _find(party, entry)
    assert changed.title == 'Finals'
    assert (changed.starts_at, changed.ends_at) == (now + HOUR, None)


def test_accept_moved_time(admin_app, party, orga, now):
    tournament = _create_tournament(party, now + HOUR)
    entry = _create_entry(party, orga, tournament_id=tournament.id).unwrap()
    _move_tournament(tournament, now + 2 * HOUR)

    # Saving the entry again keeps the announced time.
    onsite_service.update_entry(
        party.id,
        entry.id,
        title='Quiz',
        place='Stage',
        starts_at=None,
        ends_at=None,
        tournament_id=tournament.id,
        expected_revision=entry.revision,
        initiator_id=orga.id,
    ).unwrap()
    (item,) = onsite_service.get_timetable(party, now).next
    assert (item.starts_at, item.moved_from) == (now + 2 * HOUR, now + HOUR)

    onsite_service.accept_moved_time(
        party.id, entry.id, initiator_id=orga.id
    ).unwrap()

    (item,) = onsite_service.get_timetable(party, now).next
    assert (item.starts_at, item.moved_from) == (now + 2 * HOUR, None)
    assert _find(party, entry).starts_at == now + 2 * HOUR


def test_deleted_tournament_leaves_a_manual_entry(admin_app, party, orga, now):
    tournament = _create_tournament(party, now + HOUR)
    entry = _create_entry(party, orga, tournament_id=tournament.id).unwrap()

    tournament_service.delete_tournament(tournament.id)

    (item,) = onsite_service.get_timetable(party, now).next
    assert (item.tournament, item.starts_at) == (None, now + HOUR)

    refused = onsite_service.accept_moved_time(
        party.id, entry.id, initiator_id=orga.id
    )
    assert refused.unwrap_err() == onsite_service.NOT_LINKED_ERROR

    # Not `LINKED_ENTRY_ERROR`: only the missing end stands in the way.
    refused = onsite_service.start_entry_now(
        party.id, entry.id, initiator_id=orga.id
    )
    assert refused.unwrap_err() == onsite_service.ENTRY_WITHOUT_END_ERROR

    changed = onsite_service.update_entry(
        party.id,
        entry.id,
        title='Quiz',
        place='Stage',
        starts_at=now + 2 * HOUR,
        ends_at=now + 3 * HOUR,
        expected_revision=entry.revision,
        initiator_id=orga.id,
    ).unwrap()
    assert changed.tournament_id is None
    assert changed.original_starts_at == now + 2 * HOUR

    # A later change keeps the first times.
    later = onsite_service.update_entry(
        party.id,
        entry.id,
        title='Quiz',
        place='Stage',
        starts_at=now + 4 * HOUR,
        ends_at=now + 5 * HOUR,
        expected_revision=changed.revision,
        initiator_id=orga.id,
    ).unwrap()
    assert (later.original_starts_at, later.original_ends_at) == (
        now + 2 * HOUR,
        now + 3 * HOUR,
    )


def test_tournament_of_another_party_is_refused(
    admin_app, party, orga, make_running_party, now
):
    foreign = _create_tournament(make_running_party(), now + HOUR)

    result = _create_entry(party, orga, tournament_id=foreign.id)

    assert result.unwrap_err() == onsite_service.UNKNOWN_TOURNAMENT_ERROR
    assert onsite_service.get_entries(party.id) == []


# fmt: off
@pytest.mark.parametrize(
    ('changes', 'error'),
    [
        ({'title': '  '},      onsite_service.REQUIRED_TEXT_ERROR),
        ({'place': 'x' * 91},  onsite_service.TEXT_TOO_LONG_ERROR),
        ({'title': 'a\x00'},  announcement_rules.FORBIDDEN_CHARACTER_ERROR),
        ({'ends_at': None},    onsite_service.MISSING_TIMES_ERROR),
        ({'ends_at': datetime(2030, 1, 1, 12)},
                               onsite_service.END_BEFORE_START_ERROR),
    ],
)
# fmt: on
def test_bad_entry_is_refused(admin_app, party, orga, changes, error):
    times = {
        'starts_at': datetime(2030, 1, 1, 12),
        'ends_at': datetime(2030, 1, 1, 13),
    }

    result = _create_entry(party, orga, **(times | changes))

    assert result.unwrap_err() == error
    assert onsite_service.get_entries(party.id) == []


def test_settings_are_replaced_and_checked(admin_app, party, orga, now):
    def save(mode, opens_at, closes_at):
        return onsite_service.set_settings(
            party.id,
            mode=mode,
            opens_at=opens_at,
            closes_at=closes_at,
            initiator_id=orga.id,
        )

    assert onsite_service.find_settings(party.id) is None
    save(OnsiteMode.auto, now, now + HOUR).unwrap()
    save(OnsiteMode.closed, None, None).unwrap()

    refused = save(OnsiteMode.open, now, now)

    assert refused.unwrap_err() == onsite_service.CLOSING_BEFORE_OPENING_ERROR
    assert onsite_service.find_settings(party.id).mode == OnsiteMode.closed


def test_new_servers_and_notes_go_to_the_end(admin_app, party, orga):
    for name in 'first', 'second':
        onsite_service.create_server(
            party.id,
            name=name,
            address=' 10.0.0.1:27015 ',
            kind=ServerKind.game,
            hidden=False,
            initiator_id=orga.id,
        ).unwrap()
        onsite_service.create_note(
            party.id, title=name, body='a\r\n' * 325, initiator_id=orga.id
        ).unwrap()

    servers = onsite_service.get_servers(party.id)
    notes = onsite_service.get_notes(party.id)
    assert [(s.name, s.position) for s in servers] == [
        ('first', 0),
        ('second', 1),
    ]
    assert servers[0].address == '10.0.0.1:27015'
    assert [(n.title, n.position) for n in notes] == [
        ('first', 0),
        ('second', 1),
    ]

    too_long = onsite_service.create_note(
        party.id, title='x', body='x' * 651, initiator_id=orga.id
    )
    assert too_long.unwrap_err() == onsite_service.TEXT_TOO_LONG_ERROR


def _writers(party_id, initiator_id, entry_id, server_id, note_id):
    """Call every writer once."""
    times = {
        'starts_at': datetime(2030, 1, 1, 12),
        'ends_at': datetime(2030, 1, 1, 13),
    }
    entry = {'title': 'x', 'place': 'x'} | times
    server = {
        'name': 'x',
        'address': 'x',
        'kind': ServerKind.voice,
        'hidden': True,
    }
    note = {'title': 'x', 'body': 'x'}
    edit = {'expected_revision': 1}
    by = {'initiator_id': initiator_id}
    s = onsite_service

    return {
        'set_settings': lambda: s.set_settings(
            party_id,
            mode=OnsiteMode.open,
            opens_at=None,
            closes_at=None,
            **by,
        ),
        'create_entry': lambda: s.create_entry(party_id, **entry, **by),
        'update_entry': lambda: s.update_entry(
            party_id, entry_id, **entry, **edit, **by
        ),
        'delete_entry': lambda: s.delete_entry(party_id, entry_id, **by),
        'start_entry_now': lambda: s.start_entry_now(party_id, entry_id, **by),
        'end_entry_now': lambda: s.end_entry_now(party_id, entry_id, **by),
        'accept_moved_time': lambda: s.accept_moved_time(
            party_id, entry_id, **by
        ),
        'create_server': lambda: s.create_server(party_id, **server, **by),
        'update_server': lambda: s.update_server(
            party_id,
            server_id,
            name='x',
            address='x',
            kind=ServerKind.voice,
            **edit,
            **by,
        ),
        'set_server_visibility': lambda: s.set_server_visibility(
            party_id, server_id, hidden=True, **by
        ),
        'delete_server': lambda: s.delete_server(party_id, server_id, **by),
        'create_note': lambda: s.create_note(party_id, **note, **by),
        'update_note': lambda: s.update_note(
            party_id, note_id, **note, **edit, **by
        ),
        'delete_note': lambda: s.delete_note(party_id, note_id, **by),
    }


def _create_one_of_each(party, orga, now):
    entry = _create_entry(
        party, orga, starts_at=now - HOUR, ends_at=now + HOUR
    ).unwrap()
    server = onsite_service.create_server(
        party.id,
        name='CS',
        address='10.0.0.1',
        kind=ServerKind.game,
        hidden=False,
        initiator_id=orga.id,
    ).unwrap()
    note = onsite_service.create_note(
        party.id, title='Food', body='Pizza', initiator_id=orga.id
    ).unwrap()
    return entry, server, note


def _snapshot(party):
    return (
        onsite_service.find_settings(party.id),
        onsite_service.get_entries(party.id),
        onsite_service.get_servers(party.id),
        onsite_service.get_notes(party.id),
    )


def test_objects_of_another_party_are_unknown(
    admin_app, party, orga, make_running_party, make_orga, now
):
    entry, server, note = _create_one_of_each(party, orga, now)
    other_party = make_running_party()
    other_orga = make_orga(other_party)
    before = _snapshot(party)

    writers = _writers(
        other_party.id, other_orga.id, entry.id, server.id, note.id
    )
    expected = {
        'entry': onsite_service.UNKNOWN_ENTRY_ERROR,
        'entry_now': onsite_service.UNKNOWN_ENTRY_ERROR,
        'moved_time': onsite_service.UNKNOWN_ENTRY_ERROR,
        'server': onsite_service.UNKNOWN_SERVER_ERROR,
        'server_visibility': onsite_service.UNKNOWN_SERVER_ERROR,
        'note': onsite_service.UNKNOWN_NOTE_ERROR,
    }
    for name, write in writers.items():
        if name.startswith('create_') or name == 'set_settings':
            continue
        suffix = name.split('_', 1)[1]
        assert write().unwrap_err() == expected[suffix], name

    assert _snapshot(party) == before

    unknown = onsite_service.delete_entry(
        party.id, ScheduleEntryID(generate_uuid7()), initiator_id=orga.id
    )
    assert unknown.unwrap_err() == onsite_service.UNKNOWN_ENTRY_ERROR


def test_stale_saves_are_refused(admin_app, party, orga, now):
    entry, server, note = _create_one_of_each(party, orga, now)
    by = {'initiator_id': orga.id}

    def save_entry(title, revision):
        return onsite_service.update_entry(
            party.id,
            entry.id,
            title=title,
            place='Stage',
            starts_at=now - HOUR,
            ends_at=now + HOUR,
            expected_revision=revision,
            **by,
        )

    def save_server(name, revision):
        return onsite_service.update_server(
            party.id,
            server.id,
            name=name,
            address='10.0.0.2',
            kind=ServerKind.game,
            expected_revision=revision,
            **by,
        )

    def save_note(title, revision):
        return onsite_service.update_note(
            party.id,
            note.id,
            title=title,
            body='Text',
            expected_revision=revision,
            **by,
        )

    for save, find, item, error in (
        (save_entry, onsite_service.find_entry, entry, 'STALE_ENTRY_ERROR'),
        (save_server, onsite_service.find_server, server, 'STALE_SERVER_ERROR'),
        (save_note, onsite_service.find_note, note, 'STALE_NOTE_ERROR'),
    ):
        first = save('First', item.revision).unwrap()
        assert first.revision == item.revision + 1

        for stale in item.revision, None:
            refused = save('Second', stale)
            assert refused.unwrap_err() == getattr(onsite_service, error)
        assert find(party.id, item.id) == first

        assert save('Second', first.revision).is_ok()


def test_single_actions_keep_the_other_fields(admin_app, party, orga, now):
    entry, server, _ = _create_one_of_each(party, orga, now)
    by = {'initiator_id': orga.id}
    renamed = onsite_service.update_server(
        party.id,
        server.id,
        name='New name',
        address='10.0.0.2',
        kind=ServerKind.voice,
        expected_revision=server.revision,
        **by,
    ).unwrap()

    hidden = onsite_service.set_server_visibility(
        party.id, server.id, hidden=True, **by
    ).unwrap()
    ended = onsite_service.end_entry_now(party.id, entry.id, **by).unwrap()

    assert hidden == replace(renamed, hidden=True, revision=renamed.revision + 1)
    assert onsite_service.find_server(party.id, server.id) == hidden
    assert ended.revision == entry.revision + 1
    assert _find(party, entry) == ended
