"""
tests.integration.services.lan_tournament.test_projector_screen_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime, timedelta, UTC
from threading import Barrier, BrokenBarrierError, Thread
from unittest.mock import patch

import pytest
from sqlalchemy import select, update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_projector_repository,
    tournament_projector_service as service,
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.projector_screen import (
    DbProjectorScreen,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.projector_screen import (
    MAX_SCREENS_PER_PARTY,
    ProjectorScreenID,
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.dbmodels import DbParty
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


@pytest.fixture(scope='module')
def brand(make_brand, admin_app):
    return make_brand('projectorbrand', 'Projector Brand')


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user()


@pytest.fixture
def make_screen_party(make_party, brand):
    def _wrapper():
        party_id = PartyID(f'projector-{generate_uuid7().hex}')
        return make_party(brand, party_id, f'Projector {party_id}')

    return _wrapper


@pytest.fixture
def party(make_screen_party):
    return make_screen_party()


def _create(party, admin, name='Halle'):
    return service.create_screen(party.id, name, initiator_id=admin.id)


def _change(screen, admin, settings, *, revision=None):
    return service.change_settings(
        screen.party_id,
        screen.id,
        settings,
        expected_revision=screen.revision if revision is None else revision,
        initiator_id=admin.id,
    )


def _tournament(party, status=TournamentStatus.REGISTRATION_OPEN):
    tournament, _ = tournament_service.create_tournament(
        party.id,
        f'Projector Cup {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
        tournament_status=status,
    ).unwrap()
    return tournament


def _entries(party):
    db.session.rollback()
    return [
        (e.event_type, e.tournament_id, e.initiator_id, e.data)
        for e in db.session.scalars(
            select(DbTournamentLogEntry)
            .where(
                DbTournamentLogEntry.data['party_id'].astext == str(party.id)
            )
            .order_by(DbTournamentLogEntry.occurred_at)
        )
    ]


@pytest.mark.parametrize(
    ('name', 'slug'),
    [
        ('Halle', 'halle'),
        ('  Bühne 2  ', 'buehne-2'),
        ('Große Öfen & Äste', 'grosse-oefen-aeste'),
        ('!!!', 'screen'),
    ],
)
def test_create_makes_a_slug_from_the_name(party, admin, name, slug):
    screen = _create(party, admin, name).unwrap()

    assert screen.name == name.strip()
    assert screen.slug == slug
    assert screen.settings == ScreenSettings()
    assert screen.revision == 1
    assert service.find_screen_by_slug(party.id, slug) == screen
    assert service.find_screen(party.id, screen.id) == screen


def test_taken_slug_gets_a_number(party, admin):
    slugs = [
        _create(party, admin, name).unwrap().slug
        for name in ('A B', 'A-B', 'A.B')
    ]

    assert slugs == ['a-b', 'a-b-2', 'a-b-3']


@pytest.mark.parametrize(
    'name',
    [
        '',
        '   ',
        'x' * 41,
        'a\x00b',
        'a\nb',
        'a\x7fb',
        'a\ud800',
        '\u200b',
        ' \u200b\u2060 \ufeff ',
    ],
)
def test_hostile_names_are_refused(party, admin, name):
    assert _create(party, admin, name).unwrap_err() == (
        service.SCREEN_NAME_INVALID_ERROR
    )
    screen = _create(party, admin).unwrap()
    assert service.rename_screen(
        party.id,
        screen.id,
        name,
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap_err() == (service.SCREEN_NAME_INVALID_ERROR)


def test_invisible_characters_make_no_other_name(party, admin):
    _create(party, admin).unwrap()
    other = _create(party, admin, 'Foyer').unwrap()
    taken = service.SCREEN_NAME_TAKEN_ERROR

    assert _create(party, admin, 'Hal\u200ble').unwrap_err() == taken
    assert service.rename_screen(
        party.id,
        other.id,
        '\u2060Halle\ufeff',
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap_err() == (taken)


def test_parallel_creates_keep_the_limit(party, admin, admin_app):
    for n in range(MAX_SCREENS_PER_PARTY - 1):
        _create(party, admin, f'Screen {n}').unwrap()
    party_id, admin_id = party.id, admin.id
    barrier, counted = Barrier(5), Barrier(5)
    read_screens = tournament_projector_repository.get_screens_for_party
    results = []

    # Holds each count until all five have one. With the lock only one gets
    # that far, so the wait ends by its timeout.
    def read_and_meet(party_id):
        screens = read_screens(party_id)
        try:
            counted.wait(timeout=2)
        except BrokenBarrierError:
            pass
        return screens

    def run(index):
        with admin_app.app_context():
            try:
                barrier.wait(timeout=30)
                results.append(
                    service.create_screen(
                        party_id, f'Race {index}', initiator_id=admin_id
                    )
                )
            finally:
                db.session.remove()

    db.session.commit()
    with patch.object(
        tournament_projector_repository,
        'get_screens_for_party',
        read_and_meet,
    ):
        threads = [Thread(target=run, args=(i,)) for i in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

    errors = [r.unwrap_err() for r in results if r.is_err()]
    assert errors == [service.SCREEN_LIMIT_ERROR] * 4
    assert len(results) == 5
    db.session.rollback()
    assert len(service.get_screens_for_party(party_id)) == MAX_SCREENS_PER_PARTY


def test_parallel_renames_keep_names_apart(party, admin, admin_app):
    ids = [_create(party, admin, name).unwrap().id for name in ('A', 'B')]
    party_id, admin_id = party.id, admin.id
    read = Barrier(2)
    read_screens = tournament_projector_repository.get_screens_for_party
    results = []

    def read_and_meet(party_id):
        screens = read_screens(party_id)
        try:
            read.wait(timeout=2)
        except BrokenBarrierError:
            pass
        return screens

    def run(screen_id, name):
        with admin_app.app_context():
            try:
                results.append(
                    service.rename_screen(
                        party_id,
                        screen_id,
                        name,
                        expected_revision=1,
                        initiator_id=admin_id,
                    )
                )
            finally:
                db.session.remove()

    db.session.commit()
    with patch.object(
        tournament_projector_repository,
        'get_screens_for_party',
        read_and_meet,
    ):
        threads = [
            Thread(target=run, args=args)
            for args in zip(ids, ('Halle', 'Hal\u200ble'), strict=True)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

    errors = [r.unwrap_err() for r in results if r.is_err()]
    assert errors == [service.SCREEN_NAME_TAKEN_ERROR]
    assert len(results) == 2


@pytest.mark.parametrize(
    ('name', 'limit', 'error'),
    [
        ('Halle', 2, service.SCREEN_NAME_TAKEN_ERROR),
        ('Neu', 1, service.SCREEN_LIMIT_ERROR),
    ],
)
def test_refused_create_frees_the_party_lock(party, admin, name, limit, error):
    _create(party, admin).unwrap()

    with patch.object(service, 'MAX_SCREENS_PER_PARTY', limit):
        assert _create(party, admin, name).unwrap_err() == error

    # Another connection gets the row at once, or raises.
    with db.engine.connect() as connection:
        connection.execute(
            select(DbParty.id)
            .where(DbParty.id == party.id)
            .with_for_update(nowait=True)
        )
        connection.rollback()


def test_latest_changes_are_of_the_party_and_limited(
    party, make_screen_party, admin
):
    _create(make_screen_party(), admin, 'Fremd').unwrap()
    screen = _create(party, admin).unwrap()
    for revision in range(1, 21):
        screen = service.rename_screen(
            party.id,
            screen.id,
            f'Halle {revision}',
            expected_revision=revision,
            initiator_id=admin.id,
        ).unwrap()

    entries = service.get_latest_changes(party.id)

    assert [e.data['name'] for e in entries] == [
        f'Halle {n}' for n in range(20, 0, -1)
    ]
    assert {e.data['party_id'] for e in entries} == {str(party.id)}


def test_nul_in_slug_finds_nothing(party):
    assert service.find_screen_by_slug(party.id, 'a\x00') is None


def test_same_name_is_refused_ignoring_case(party, make_screen_party, admin):
    _create(party, admin, 'Bühne').unwrap()
    other = _create(party, admin, 'Halle').unwrap()

    taken = service.SCREEN_NAME_TAKEN_ERROR
    assert _create(party, admin, 'BÜHNE').unwrap_err() == taken
    _create(party, admin, 'Straße').unwrap()
    assert _create(party, admin, 'STRASSE').unwrap_err() == taken
    assert service.rename_screen(
        party.id,
        other.id,
        'bühne',
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap_err() == (taken)
    assert _create(make_screen_party(), admin, 'Bühne').is_ok()


@pytest.mark.parametrize('name', ['halle', 'HALLE!'])
def test_unique_violation_in_a_race_is_answered(party, admin, name):
    _create(party, admin).unwrap()
    before = _entries(party)

    # The other writer is not visible to the checks, only to the database.
    with patch.object(
        tournament_projector_repository,
        'get_screens_for_party',
        return_value=[],
    ):
        result = _create(party, admin, name)

    assert result.unwrap_err() == service.SCREEN_NAME_TAKEN_ERROR
    assert _entries(party) == before


def test_rename_keeps_the_slug(party, admin):
    screen = _create(party, admin).unwrap()

    renamed = service.rename_screen(
        party.id,
        screen.id,
        'Foyer',
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap()

    assert (renamed.name, renamed.slug, renamed.revision) == (
        'Foyer',
        'halle',
        2,
    )
    assert service.find_screen(party.id, screen.id) == renamed
    recased = service.rename_screen(
        party.id,
        screen.id,
        'FOYER',
        expected_revision=2,
        initiator_id=admin.id,
    )
    assert recased.unwrap().name == 'FOYER'


def test_settings_of_another_party_are_not_found(
    party, make_screen_party, admin
):
    screen = _create(party, admin).unwrap()
    other = make_screen_party()
    not_found = service.SCREEN_NOT_FOUND_ERROR
    settings = ScreenSettings(seconds_per_view=30)

    assert service.change_settings(
        other.id,
        screen.id,
        settings,
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap_err() == (not_found)
    assert service.rename_screen(
        other.id,
        screen.id,
        'Mine',
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap_err() == (not_found)
    assert service.delete_screen(
        other.id, screen.id, initiator_id=admin.id
    ).unwrap_err() == (not_found)
    assert service.find_screen(other.id, screen.id) is None
    assert service.find_screen_by_slug(other.id, screen.slug) is None
    assert service.get_screens_for_party(other.id) == []
    assert service.find_screen(party.id, screen.id) == screen
    assert _entries(other) == []


def test_stale_revision_is_refused(party, admin):
    screen = _create(party, admin).unwrap()
    saved = _change(screen, admin, ScreenSettings(seconds_per_view=30)).unwrap()
    before = _entries(party)
    stale = service.SCREEN_STALE_ERROR

    for revision in (1, 3, 2**70):
        result = _change(
            screen,
            admin,
            ScreenSettings(seconds_per_view=40),
            revision=revision,
        )
        assert result.unwrap_err() == stale
    assert service.rename_screen(
        party.id,
        screen.id,
        'Foyer',
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap_err() == (stale)
    assert service.find_screen(party.id, screen.id) == saved
    assert _entries(party) == before


def test_write_after_a_concurrent_change_is_refused(party, admin):
    screen = _create(party, admin).unwrap()
    before = _entries(party)
    read = service.find_screen(party.id, screen.id)
    db.session.execute(
        update(DbProjectorScreen).filter_by(id=screen.id).values(revision=2)
    )
    db.session.commit()

    with patch.object(service, 'find_screen', return_value=read):
        result = _change(screen, admin, ScreenSettings(seconds_per_view=30))

    assert result.unwrap_err() == service.SCREEN_STALE_ERROR
    assert service.find_screen(party.id, screen.id).settings == ScreenSettings()
    assert _entries(party) == before


def test_foreign_and_draft_tournaments_are_refused(
    party, make_screen_party, admin
):
    screen = _create(party, admin).unwrap()
    good = _tournament(party)
    bad = [
        _tournament(party, TournamentStatus.DRAFT),
        _tournament(party, TournamentStatus.CANCELLED),
        _tournament(make_screen_party()),
    ]

    assert [t.id for t in service.get_selectable_tournaments(party.id)] == [
        good.id
    ]
    for tournament in bad:
        selected = ScreenSettings(tournament_ids=(good.id, tournament.id))
        assert _change(screen, admin, selected).unwrap_err() == (
            service.SCREEN_TOURNAMENTS_ERROR
        )
        for mode in (ScreenMode.BRACKET, ScreenMode.SHOW):
            bracket = ScreenSettings(
                mode=mode, bracket_tournament_id=tournament.id
            )
            assert _change(screen, admin, bracket).unwrap_err() == (
                service.SCREEN_BRACKET_ERROR
            )
    assert service.find_screen(party.id, screen.id) == screen


@pytest.mark.parametrize(
    ('settings', 'error'),
    [
        (ScreenSettings(seconds_per_view=4), service.SCREEN_SECONDS_ERROR),
        (ScreenSettings(seconds_per_view=121), service.SCREEN_SECONDS_ERROR),
        (ScreenSettings(views=()), service.SCREEN_VIEWS_ERROR),
        (
            ScreenSettings(tournament_ids=()),
            service.SCREEN_TOURNAMENTS_ERROR,
        ),
        (
            ScreenSettings(mode=ScreenMode.BRACKET),
            service.SCREEN_BRACKET_ERROR,
        ),
    ],
)
def test_incomplete_settings_are_refused(party, admin, settings, error):
    screen = _create(party, admin).unwrap()

    assert _change(screen, admin, settings).unwrap_err() == error


def test_matches_mode_needs_no_view(party, admin):
    screen = _create(party, admin).unwrap()
    settings = ScreenSettings(mode=ScreenMode.MATCHES, views=())

    assert _change(screen, admin, settings).unwrap().settings == settings


def test_saved_tournament_that_is_cancelled_stays(party, admin):
    tournament = _tournament(party)
    screen = _create(party, admin).unwrap()
    settings = ScreenSettings(
        tournament_ids=(tournament.id,),
        bracket_tournament_id=tournament.id,
    )
    screen = _change(screen, admin, settings).unwrap()
    tournament_repository.set_tournament_status_flush(
        tournament.id, TournamentStatus.CANCELLED
    ).unwrap()
    db.session.commit()

    saved = _change(screen, admin, replace(settings, seconds_per_view=30))

    assert saved.unwrap().settings.tournament_ids == (tournament.id,)


def test_bracket_mode_ignores_an_empty_selection(party, admin):
    listed, shown = _tournament(party), _tournament(party)
    screen = _create(party, admin).unwrap()
    bracket = ScreenSettings(
        mode=ScreenMode.BRACKET,
        tournament_ids=(),
        bracket_tournament_id=shown.id,
    )

    # Nothing stored: all running ones.
    screen = _change(screen, admin, bracket).unwrap()
    assert screen.settings.tournament_ids is None

    screen = _change(
        screen, admin, ScreenSettings(tournament_ids=(listed.id,))
    ).unwrap()
    tournament_repository.set_tournament_status_flush(
        listed.id, TournamentStatus.CANCELLED
    ).unwrap()
    db.session.commit()

    saved = _change(screen, admin, bracket).unwrap()

    assert saved.settings.mode is ScreenMode.BRACKET
    assert saved.settings.tournament_ids == (listed.id,)


def test_deleted_tournament_is_dropped_on_save(party, admin):
    kept, gone = _tournament(party), _tournament(party)
    screen = _create(party, admin).unwrap()
    settings = ScreenSettings(
        tournament_ids=(kept.id, gone.id), bracket_tournament_id=gone.id
    )
    screen = _change(screen, admin, settings).unwrap()
    tournament_service.delete_tournament(gone.id)

    saved = _change(screen, admin, settings).unwrap()

    assert saved.settings.tournament_ids == (kept.id,)
    assert saved.settings.bracket_tournament_id is None
    bracket = replace(saved.settings, mode=ScreenMode.BRACKET)
    assert _change(saved, admin, bracket).unwrap_err() == (
        service.SCREEN_BRACKET_ERROR
    )


def test_every_change_is_logged_with_the_person(party, admin, make_user):
    orga = make_user()
    tournament = _tournament(party)

    screen = _create(party, admin).unwrap()
    screen = service.rename_screen(
        party.id,
        screen.id,
        'Foyer',
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap()
    settings = ScreenSettings(
        mode=ScreenMode.BRACKET,
        tournament_ids=(tournament.id,),
        views=(ScreenView.RESULTS, ScreenView.NOW),
        seconds_per_view=30,
        bracket_tournament_id=tournament.id,
    )
    _change(screen, orga, settings).unwrap()
    service.delete_screen(party.id, screen.id, initiator_id=admin.id).unwrap()

    base = {'party_id': str(party.id), 'screen_id': str(screen.id)}
    foyer = base | {'name': 'Foyer'}
    changed = foyer | {
        'old_mode': 'show',
        'mode': 'bracket',
        'old_tournament_ids': None,
        'tournament_ids': [str(tournament.id)],
        'old_views': ['now', 'results', 'starts', 'winners', 'standings'],
        'views': ['now', 'results'],
        'old_seconds_per_view': 15,
        'seconds_per_view': 30,
        'old_bracket_tournament_id': None,
        'bracket_tournament_id': str(tournament.id),
    }
    assert _entries(party) == [
        (
            'projector-screen-created',
            None,
            admin.id,
            base | {'name': 'Halle'},
        ),
        (
            'projector-screen-renamed',
            None,
            admin.id,
            foyer | {'old_name': 'Halle'},
        ),
        ('projector-screen-settings-changed', None, orga.id, changed),
        ('projector-screen-deleted', None, admin.id, foyer),
    ]
    assert service.find_screen(party.id, screen.id) is None


@pytest.mark.parametrize('action', ['create', 'rename', 'settings', 'delete'])
def test_failed_write_leaves_nothing(party, admin, action):
    screen = _create(party, admin).unwrap()
    before = _entries(party)
    run = {
        'create': lambda: _create(party, admin, 'Foyer'),
        'rename': lambda: service.rename_screen(
            party.id,
            screen.id,
            'Foyer',
            expected_revision=1,
            initiator_id=admin.id,
        ),
        'settings': lambda: _change(
            screen, admin, ScreenSettings(seconds_per_view=30)
        ),
        'delete': lambda: service.delete_screen(
            party.id, screen.id, initiator_id=admin.id
        ),
    }[action]

    with patch.object(
        tournament_repository,
        'commit_session',
        side_effect=RuntimeError('commit failed'),
    ):
        with pytest.raises(RuntimeError):
            run()

    assert service.get_screens_for_party(party.id) == [screen]
    assert _entries(party) == before


def test_unchanged_settings_are_not_logged(party, admin):
    screen = _create(party, admin).unwrap()
    before = _entries(party)

    same = replace(ScreenSettings(), views=tuple(reversed(ScreenView)))
    assert _change(screen, admin, same).unwrap() == screen
    assert (
        service.rename_screen(
            party.id,
            screen.id,
            ' Halle ',
            expected_revision=1,
            initiator_id=admin.id,
        ).unwrap()
        == screen
    )
    assert service.find_screen(party.id, screen.id) == screen
    assert _entries(party) == before


def test_unknown_views_are_dropped_on_read(party, admin):
    screen = _create(party, admin).unwrap()
    db.session.execute(
        update(DbProjectorScreen)
        .filter_by(id=screen.id)
        .values(views=['sponsors', 'now'])
    )
    db.session.commit()

    assert service.find_screen(party.id, screen.id).settings.views == (
        ScreenView.NOW,
    )


def test_limit_of_screens(party, admin):
    screens = [
        _create(party, admin, f'Screen {i}').unwrap()
        for i in range(MAX_SCREENS_PER_PARTY)
    ]

    assert _create(party, admin, 'One more').unwrap_err() == (
        service.SCREEN_LIMIT_ERROR
    )
    assert service.delete_screen(
        party.id, screens[0].id, initiator_id=admin.id
    ).is_ok()
    assert _create(party, admin, 'One more').is_ok()


def test_delete_of_unknown_screen(party, admin):
    unknown = ProjectorScreenID(generate_uuid7())

    assert service.delete_screen(
        party.id, unknown, initiator_id=admin.id
    ).unwrap_err() == (service.SCREEN_NOT_FOUND_ERROR)


def test_completion_log_times(party, admin):
    done, open_, silent = (_tournament(party) for _ in range(3))

    def log(tournament, status, event='tournament-status-changed'):
        tournament_log_service.create_log_entry(
            event, tournament.id, admin.id, data={'new_status': status}
        )

    before = datetime.now(UTC)
    log(done, 'COMPLETED')
    log(done, 'COMPLETED')
    after = datetime.now(UTC)
    # Later entries that do not count.
    log(done, 'ONGOING')
    log(done, 'COMPLETED', 'tournament-probe')
    log(open_, 'ONGOING')

    times = tournament_projector_repository.get_completion_log_times(
        [done.id, open_.id, silent.id]
    )

    assert list(times) == [done.id]
    assert before <= times[done.id] <= after
    assert times[done.id].utcoffset() == timedelta(0)
    second = db.session.scalars(
        select(DbTournamentLogEntry.occurred_at)
        .filter_by(
            tournament_id=done.id, event_type='tournament-status-changed'
        )
        .where(DbTournamentLogEntry.data['new_status'].astext == 'COMPLETED')
        .order_by(DbTournamentLogEntry.occurred_at.desc())
    ).first()
    assert times[done.id] == second
    assert tournament_projector_repository.get_completion_log_times([]) == {}
