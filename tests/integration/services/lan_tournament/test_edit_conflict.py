"""
tests.integration.services.lan_tournament.test_edit_conflict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Two admins edit one tournament, and the maximum drops below the number
of registered entrants.
"""

from concurrent.futures import ThreadPoolExecutor
import html as html_module
from io import BytesIO
import re
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import select, text

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_participant_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.dbmodels.tournament_image import (
    DbTournamentImage,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_edit_conflict import (
    EditConflict,
)
from byceps.services.party.models import PartyID

from .edit_form_helpers import opened_fingerprint
from .test_edit_wizard_http import (
    _attach,
    _flashes,
    _form,
    _form_url,
    _hidden_value,
    _name,
    _png,
    _set_row,
    _solo,
    _store_image,
    _stored,
    _update_url,
)

from tests.helpers import log_in_user


CONFLICT = 'Someone else changed the tournament since you opened this page.'
OUTDATED = 'Someone else may have changed the tournament'
OVER_PLAYERS = 'The maximum is below the number of registered players: '
OVER_TEAMS = 'The maximum is below the number of registered teams: '

_IMAGES = 'byceps.services.lan_tournament.tournament_image_service'


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('editconflictbrand', 'Edit Conflict Brand')
    return make_party(
        brand, PartyID('lan-party-edit-conflict'), 'Edit Conflict Party'
    )


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin({'admin.access', 'lan_tournament.update'})
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def client(make_client, admin_app, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(autouse=True)
def data_dir(tmp_path, party):
    app = SimpleNamespace(byceps_config=SimpleNamespace(data_path=tmp_path))
    with patch(f'{_IMAGES}.get_current_byceps_app', return_value=app):
        yield tmp_path


def _opened(client, tournament) -> str:
    """Open the edit page and return the fingerprint it carries."""
    response = client.get(_form_url(tournament.id))
    assert response.status_code == 200
    return _hidden_value(
        response.get_data(as_text=True), 'settings_fingerprint'
    )


def _post(client, tournament, fingerprint, name, **extra):
    data = _form(name, **extra)
    if fingerprint is not None:
        data['settings_fingerprint'] = fingerprint
    return client.post(_update_url(tournament.id), data=data)


def _conflict_of(response) -> str:
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    start = body.index('data-wiz-conflict>') + len('data-wiz-conflict>')
    return html_module.unescape(body[start : body.index('</div>', start)])


def test_second_save_is_refused_and_the_third_overwrites(client, party):
    name = _name('Two admins')
    tournament = _solo(party, name)
    first = _opened(client, tournament)
    second = _opened(client, tournament)
    assert first and first == second
    assert (
        _post(client, tournament, first, name, max_players='12').status_code
        == 302
    )

    response = _post(
        client, tournament, second, name, description='Mine', max_players='16'
    )

    message = _conflict_of(response)
    assert CONFLICT in message
    assert 'Changed fields: Maximum players.' in message
    body = response.get_data(as_text=True)
    assert 'data-wiz-unsaved' in body
    assert 'Mine</textarea>' in body
    assert _stored(tournament.id).max_players == 12
    assert _stored(tournament.id).description is None

    renewed = _hidden_value(body, 'settings_fingerprint')
    assert renewed != second
    again = _post(
        client, tournament, renewed, name, description='Mine', max_players='16'
    )
    assert again.status_code == 302
    assert _stored(tournament.id).max_players == 16
    assert _stored(tournament.id).description == 'Mine'


def test_changed_information_field_is_named(client, party):
    name = _name('Detail conflict')
    tournament = _solo(party, name)
    opened = _opened(client, tournament)
    assert (
        _post(
            client, tournament, opened, name, has_details='y', reminders='y'
        ).status_code
        == 302
    )

    response = _post(client, tournament, opened, name, has_details='y')

    assert 'Changed fields: Enable reminders.' in _conflict_of(response)


def test_same_values_are_no_conflict(client, party):
    name = _name('Same values')
    tournament = _solo(party, name)
    opened = _opened(client, tournament)
    for _ in range(2):
        response = _post(
            client,
            tournament,
            opened,
            name,
            description='Both',
            max_players='9',
        )
        assert response.status_code == 302


@pytest.mark.parametrize(
    'fingerprint', [None, '', 'nonsense', 'a.b.c', 'ä' * 40]
)
def test_missing_or_malformed_fingerprint_is_a_conflict(
    client, party, fingerprint
):
    name = _name('Old page')
    tournament = _solo(party, name)

    response = _post(
        client, tournament, fingerprint, name, description='From an old page'
    )

    message = _conflict_of(response)
    assert OUTDATED in message
    assert re.search(
        r'differ in these fields: (Description|Beschreibung)\.', message
    )
    assert _stored(tournament.id).description is None


def test_missing_fingerprint_is_a_conflict_even_without_a_change(client, party):
    name = _name('Unchanged old page')
    tournament = _solo(party, name)

    response = _post(client, tournament, None, name)

    assert OUTDATED in _conflict_of(response)


def test_field_error_keeps_the_opened_fingerprint(client, party):
    name = _name('Error keeps')
    tournament = _solo(party, name)
    opened = _opened(client, tournament)
    assert (
        _post(client, tournament, opened, name, max_players='12').status_code
        == 302
    )

    refused = _post(client, tournament, opened, name, min_players='0')

    body = refused.get_data(as_text=True)
    assert _hidden_value(body, 'settings_fingerprint') == opened
    assert 'data-wiz-conflict' not in body


def test_sign_ups_and_status_changes_are_no_conflict(client, party, make_user):
    name = _name('Status moves')
    tournament = _solo(party, name)
    opened = _opened(client, tournament)
    tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_OPEN
    ).unwrap()
    tournament_participant_service.admin_add_participant(
        tournament.id, make_user().id
    ).unwrap()

    response = _post(client, tournament, opened, name, description='Still ok')

    assert response.status_code == 302


def test_upload_survives_a_conflict(client, party):
    name = _name('Upload conflict')
    tournament = _solo(party, name)
    opened = _opened(client, tournament)
    assert (
        _post(client, tournament, opened, name, max_players='12').status_code
        == 302
    )
    images_before = len(db.session.scalars(select(DbTournamentImage)).all())

    response = _post(
        client,
        tournament,
        opened,
        name,
        image=(BytesIO(_png()), 'conflict.png'),
    )

    _conflict_of(response)
    body = response.get_data(as_text=True)
    image_id = _hidden_value(body, 'image_id')
    assert image_id
    assert _stored(tournament.id).image_id is None

    again = _post(
        client,
        tournament,
        _hidden_value(body, 'settings_fingerprint'),
        name,
        image_id=image_id,
    )
    assert again.status_code == 302
    assert str(_stored(tournament.id).image_id) == image_id
    images_after = len(db.session.scalars(select(DbTournamentImage)).all())
    assert images_after == images_before + 1


def test_image_changed_by_another_admin_is_named(client, party, admin):
    name = _name('Image conflict')
    tournament = _solo(party, name)
    opened = _opened(client, tournament)
    _attach(tournament, _store_image(party, admin.id))

    response = _post(client, tournament, opened, name)

    message = _conflict_of(response)
    assert 'Image' in message
    assert 'URL' not in message


def test_two_parallel_saves_cannot_both_win(party, admin_app):
    name = _name('Parallel')
    tournament = _solo(party, name)
    opened = opened_fingerprint(tournament.id)
    db.session.commit()

    def save(description):
        with admin_app.app_context():
            return tournament_service.update_tournament(
                tournament.id,
                name=name,
                description=description,
                contestant_type=ContestantType.SOLO,
                game_format=GameFormat.ONE_V_ONE,
                elimination_mode=EliminationMode.SINGLE_ELIMINATION,
                min_players=4,
                max_players=16,
                opened_fingerprint=opened,
            )

    waiting = text(
        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
        ' AND datname = current_database()'
    )
    with db.engine.connect() as holder:
        holder.execute(
            text('SELECT 1 FROM lan_tournaments WHERE id = :id FOR UPDATE'),
            {'id': tournament.id},
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(save, word) for word in ('one', 'two')]
            try:
                deadline = time.monotonic() + 20
                with db.engine.connect() as observer:
                    while observer.execute(waiting).scalar() < 2:
                        assert time.monotonic() < deadline
                        observer.rollback()
                        time.sleep(0.05)
            finally:
                holder.rollback()
            results = [future.result(timeout=20) for future in futures]

    assert sorted(result.is_ok() for result in results) == [False, True]
    refused = next(r for r in results if r.is_err()).unwrap_err()
    assert isinstance(refused, EditConflict)
    assert refused.fields == ('description',)


def _join_solo(tournament, make_user, count):
    for _ in range(count):
        tournament_participant_service.admin_add_participant(
            tournament.id, make_user().id
        ).unwrap()


def test_maximum_below_registered_players_warns_and_saves(
    client, party, make_user
):
    name = _name('Over maximum')
    tournament = _solo(party, name, status='REGISTRATION_OPEN')
    _join_solo(tournament, make_user, 3)
    _flashes(client)

    response = _post(
        client,
        tournament,
        _opened(client, tournament),
        name,
        min_players='2',
        max_players='2',
    )

    assert response.status_code == 302
    assert OVER_PLAYERS + '3. Nobody is removed.' in _flashes(client)
    assert _stored(tournament.id).max_players == 2
    counts = tournament_service.get_participant_counts_for_tournaments(
        [tournament.id]
    )
    assert counts[tournament.id] == 3

    page = client.get(_form_url(tournament.id)).get_data(as_text=True)
    start = page.index('data-wiz-overmax="max_players"')
    notice = page[start : page.index('</div>', start)]
    assert 'hidden' not in notice
    assert OVER_PLAYERS + '3.' in notice


def test_maximum_at_the_registered_number_does_not_warn(
    client, party, make_user
):
    name = _name('At maximum')
    tournament = _solo(party, name, status='REGISTRATION_OPEN')
    _join_solo(tournament, make_user, 3)
    _flashes(client)

    response = _post(
        client,
        tournament,
        _opened(client, tournament),
        name,
        min_players='2',
        max_players='3',
    )

    assert response.status_code == 302
    assert OVER_PLAYERS not in _flashes(client)
    page = client.get(_form_url(tournament.id)).get_data(as_text=True)
    start = page.index('data-wiz-overmax="max_players"')
    assert 'hidden' in page[start : page.index('>', start)]


def _team_tournament(party, name, **row):
    tournament, _ = tournament_service.create_tournament(
        party.id,
        name,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        min_players_in_team=1,
        max_players_in_team=4,
        max_teams=8,
    ).unwrap()
    _set_row(tournament.id, **row)
    return tournament


def _add_team(tournament, make_user, initiator, tag):
    return tournament_team_service.admin_create_team_with_members(
        tournament.id, f'Team {tag}', [make_user().id], initiator=initiator
    )


def test_maximum_below_registered_teams_warns_and_saves(
    client, party, make_user, admin
):
    name = _name('Over team maximum')
    tournament = _team_tournament(
        party, name, tournament_status='REGISTRATION_OPEN'
    )
    for tag in ('a', 'b', 'c'):
        _add_team(tournament, make_user, admin, tag).unwrap()
    _flashes(client)

    response = _post(
        client,
        tournament,
        _opened(client, tournament),
        name,
        contestant_type='TEAM',
        min_players='',
        max_players='',
        min_players_in_team='1',
        max_players_in_team='4',
        max_teams='2',
    )

    assert response.status_code == 302
    assert OVER_TEAMS + '3. Nobody is removed.' in _flashes(client)
    page = client.get(_form_url(tournament.id)).get_data(as_text=True)
    assert 'data-wiz-overmax="max_teams" data-wiz-registered="3"' in page


def test_team_above_the_team_limit_is_refused(party, make_user, admin):
    tournament = _team_tournament(
        party,
        _name('Team limit'),
        tournament_status='REGISTRATION_OPEN',
        max_teams=2,
    )
    _add_team(tournament, make_user, admin, 'x').unwrap()
    _add_team(tournament, make_user, admin, 'y').unwrap()

    result = _add_team(tournament, make_user, admin, 'z')

    assert result.is_err()
    counts = tournament_team_service.get_team_counts_for_tournaments(
        [tournament.id]
    )
    assert counts[tournament.id] == 2
