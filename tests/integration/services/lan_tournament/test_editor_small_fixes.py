"""
tests.integration.services.lan_tournament.test_editor_small_fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# The imported fixtures are used as test parameters.
# ruff: noqa: F811

from datetime import datetime
from io import BytesIO
import json

from markupsafe import escape
import pytest
from sqlalchemy import event

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_config_document,
    tournament_config_service,
    tournament_draft_service,
    tournament_service,
    tournament_template_service,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_draft import (
    TournamentDraftKind,
)
from byceps.services.party.models import PartyID

from tests.helpers import log_in_user

from .test_edit_wizard_http import (  # noqa: F401
    _form,
    _grouped_form,
    _name,
    _save,
    _set_row,
    _solo,
    _store_image,
    _stored,
    BASE_URL,
    data_dir,
)


@pytest.fixture(scope='module')
def edit_brand(make_brand):
    return make_brand('smallfixesbrand', 'Editor Small Fixes Brand')


@pytest.fixture(scope='module')
def party(make_party, edit_brand):
    return make_party(edit_brand, PartyID('lan-party-small-fixes'), 'Small')


@pytest.fixture(scope='module')
def sibling_party(make_party, edit_brand):
    party_id = PartyID('lan-party-small-fixes-sibling')
    return make_party(edit_brand, party_id, 'Small Sibling')


@pytest.fixture(scope='module')
def foreign_party(make_party, make_brand):
    brand = make_brand('smallfixesotherbrand', 'Editor Small Fixes Other')
    party_id = PartyID('lan-party-small-fixes-foreign')
    return make_party(brand, party_id, 'Small Foreign')


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.create',
            'lan_tournament.update',
            'lan_tournament.view',
        }
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def client(make_client, admin_app, admin):
    return make_client(admin_app, user_id=admin.id)


# -- unchanged times --


# Naive UTC with the value the edit page shows in Europe/Berlin.
_WITH_SECONDS = (datetime(2027, 6, 1, 16, 0, 30), '2027-06-01T18:00')
_REPEATED_HOUR = (datetime(2027, 10, 31, 0, 30), '2027-10-31T02:30')

_TIME_FIELDS = (
    'planned_end',
    'registration_opens_at',
    'registration_closes_at',
    'checkin_opens_at',
    'checkin_closes_at',
)


@pytest.mark.parametrize('status', ['ONGOING', 'DRAFT'])
@pytest.mark.parametrize(('stored', 'shown'), [_WITH_SECONDS, _REPEATED_HOUR])
def test_saving_keeps_the_shown_times(client, party, status, stored, shown):
    start = stored.replace(year=2026)
    shown_start = shown.replace('2027', '2026')
    if stored == _REPEATED_HOUR[0]:
        start = datetime(2026, 10, 25, 0, 30)
        shown_start = '2026-10-25T02:30'
    tournament = _solo(
        party,
        _name('Small times'),
        status=status,
        start_time=start,
        details={f: stored.isoformat() + 'Z' for f in _TIME_FIELDS},
    )
    form = _form(
        tournament.name,
        description='New text',
        has_details='y',
        start_time=shown_start,
        **dict.fromkeys(_TIME_FIELDS, shown),
    )

    response = _save(client, tournament.id, data=form)

    assert response.status_code == 302
    row = _stored(tournament.id)
    assert row.description == 'New text'
    assert row.start_time == start
    assert row.details == {f: stored.isoformat() + 'Z' for f in _TIME_FIELDS}


def test_saving_stores_a_changed_time(client, party):
    tournament = _solo(party, _name('Small moved'), start_time=_WITH_SECONDS[0])
    form = _form(tournament.name, start_time='2027-06-01T19:00')

    assert _save(client, tournament.id, data=form).status_code == 302
    assert _stored(tournament.id).start_time == datetime(2027, 6, 1, 17, 0)


# -- import --


def _document(**overrides) -> bytes:
    return json.dumps(
        {
            'format': tournament_config_document.FORMAT,
            'version': tournament_config_document.VERSION,
            'tournament': {
                'name': _name('Small import'),
                'category': 'MAIN',
                'contestant_type': 'SOLO',
                'game_format': 'ONE_V_ONE',
                'elimination_mode': 'SINGLE_ELIMINATION',
                'max_players': 16,
                **overrides,
            },
        }
    ).encode()


def _check(client, party, raw: bytes) -> str:
    response = client.post(
        f'{BASE_URL}/for_party/{party.id}/import',
        data={'action': 'check', 'config_file': (BytesIO(raw), 'c.json')},
        content_type='multipart/form-data',
        headers={'Accept-Language': 'en'},
    )
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.mark.parametrize(('cost', 'shown'), [(4321, True), (0, False)])
def test_import_summary_shows_the_coin_cost(client, party, cost, shown):
    from byceps.services.lan_tournament.blueprints.admin import views

    html = _check(client, party, _document(coin_cost=cost))

    with client.application.test_request_context(
        headers={'Accept-Language': 'en'}
    ):
        label = str(escape(views._create_form_labels()['coin_cost']))
    assert (label in html) is shown
    assert (f'>{cost}<' in html) is shown


def test_import_cuts_seconds_from_all_times(admin, party):
    raw = _document(
        start_time='2027-06-01T16:00:30.5Z',
        details={f: '2027-06-01T18:00:45.25Z' for f in _TIME_FIELDS},
    )

    check = tournament_config_service.check_import(raw).unwrap()
    tournament, _ = tournament_config_service.import_tournament_config(
        party.id, check, admin.id
    ).unwrap()

    row = _stored(tournament.id)
    assert row.start_time == datetime(2027, 6, 1, 16, 0)
    assert set(row.details.values()) == {'2027-06-01T18:00:00Z'}


def test_import_checks_the_end_after_cutting_seconds():
    raw = _document(
        start_time='2027-06-01T16:00:10Z',
        details={'planned_end': '2027-06-01T16:00:50Z'},
    )

    assert tournament_config_service.check_import(raw).is_err()


# -- fields of single elimination --


_SE_ONLY = {'consolation_round': True, 'best_of_third_place': 3}
_SE_ONLY_FORM = {
    'has_details': 'y',
    'consolation_round': 'y',
    'best_of_third_place': '3',
}


def _rr_form(name, **extra):
    return _form(name, elimination_mode='ROUND_ROBIN', min_players='8', **extra)


def _de_form(name, **extra):
    return _form(name, elimination_mode='DOUBLE_ELIMINATION', **extra)


@pytest.mark.parametrize(
    ('make_form', 'kept'),
    [
        (_form, True),
        (_de_form, False),
        (_rr_form, False),
        (_grouped_form, False),
        (
            lambda name, **extra: _grouped_form(
                name,
                playoff_elimination_mode='DOUBLE_ELIMINATION',
                **extra,
            ),
            False,
        ),
    ],
    ids=['se', 'de', 'rr', 'rr-se-playoffs', 'rr-de-playoffs'],
)
def test_edit_keeps_third_place_fields_for_se_only(
    client, party, make_form, kept
):
    tournament = _solo(party, _name('Small edit mode'))

    response = _save(
        client,
        tournament.id,
        data=make_form(tournament.name, **_SE_ONLY_FORM),
    )

    assert response.status_code == 302
    details = _stored(tournament.id).details or {}
    assert {k: details.get(k) for k in _SE_ONLY} == (
        _SE_ONLY if kept else dict.fromkeys(_SE_ONLY)
    )


@pytest.mark.parametrize(
    ('overrides', 'kept'),
    [
        ({}, True),
        ({'elimination_mode': 'DOUBLE_ELIMINATION'}, False),
        (
            {
                'elimination_mode': 'ROUND_ROBIN',
                'playoff_enabled': True,
                'playoff_group_count': 2,
                'playoff_qualifiers_per_group': 2,
                'playoff_elimination_mode': 'SINGLE_ELIMINATION',
                'playoff_release_mode': 'MANUAL',
            },
            False,
        ),
        ({'elimination_mode': 'ROUND_ROBIN'}, False),
    ],
    ids=['se', 'de', 'rr-se-playoffs', 'rr'],
)
def test_import_keeps_third_place_fields_for_se_only(overrides, kept):
    raw = _document(min_players=8, details=_SE_ONLY, **overrides)

    details = (
        tournament_config_service.check_import(raw).unwrap().config.details
    )

    assert details.consolation_round is kept
    assert details.best_of_third_place == (3 if kept else None)


@pytest.mark.parametrize(
    ('mode', 'playoff_mode', 'shown'),
    [
        (EliminationMode.SINGLE_ELIMINATION, None, True),
        (EliminationMode.DOUBLE_ELIMINATION, None, False),
        (EliminationMode.ROUND_ROBIN, None, False),
        (
            EliminationMode.ROUND_ROBIN,
            EliminationMode.SINGLE_ELIMINATION,
            False,
        ),
    ],
)
def test_old_rows_show_third_place_fields_for_se_only(
    party, mode, playoff_mode, shown
):
    playoff = {}
    if playoff_mode:
        playoff = {
            'playoff_game_format': GameFormat.ONE_V_ONE,
            'playoff_elimination_mode': playoff_mode,
            'playoff_group_count': 2,
            'playoff_qualifiers_per_group': 2,
            'playoff_release_mode': PlayoffReleaseMode.MANUAL,
        }
    tournament, _ = tournament_service.create_tournament(
        party.id,
        _name('Small old row'),
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=mode,
        min_players=8,
        max_players=16,
        details=TournamentDetails(**_SE_ONLY),
        **playoff,
    ).unwrap()

    from byceps.services.lan_tournament import (
        tournament_details_domain_service as details_domain,
    )

    labels = {
        entry.label
        for entry in details_domain.build_public_details(
            tournament_service.get_tournament(tournament.id)
        )
    }

    expected = {'Consolation round', 'Best of (third place)'}
    assert labels & expected == (expected if shown else set())


# -- queries of the card lists --


def _queries_of(client, url) -> int:
    statements = []

    def observe(conn, cursor, statement, *args):
        statements.append(statement)

    db.session.rollback()
    db.session.expunge_all()
    event.listen(db.engine, 'before_cursor_execute', observe)
    try:
        response = client.get(url)
    finally:
        event.remove(db.engine, 'before_cursor_execute', observe)
    assert response.status_code == 200
    return len(statements)


@pytest.mark.parametrize('kind', ['drafts', 'templates'])
def test_card_list_queries_do_not_grow(
    client, admin, party, sibling_party, foreign_party, edit_brand, kind
):
    url = f'{BASE_URL}/for_party/{party.id}/{kind}'
    shown, hidden = [], []

    def store(owner):
        return _store_image(owner, admin.id).id

    def add_template(brand_id, image_id):
        name = _name('Card')
        values = {'name': name, 'image_id': str(image_id)}
        tournament_template_service.create_template(
            brand_id, name, values, image_id, admin.id
        ).unwrap()

    def add_draft(image_id):
        name = _name('Card')
        values = {'name': name, 'image_id': str(image_id)}
        tournament_draft_service.save_draft(
            party.id,
            admin.id,
            TournamentDraftKind.TOURNAMENT,
            name,
            values,
            1,
            image_id,
        ).unwrap()

    def add_cards(count):
        for _ in range(count):
            for owner in (party, sibling_party, foreign_party):
                image_id = store(owner)
                if kind == 'templates':
                    add_template(owner.brand_id, image_id)
                    shown.append(image_id)
                    continue
                add_draft(image_id)
                (hidden if owner == foreign_party else shown).append(image_id)
            if kind == 'drafts':
                # A template of its own brand lets every party show it.
                image_id = store(foreign_party)
                add_template(foreign_party.brand_id, image_id)
                add_draft(image_id)
                shown.append(image_id)

    add_cards(1)
    client.get(url)
    few = _queries_of(client, url)
    add_cards(3)
    many = _queries_of(client, url)

    assert many == few
    html = client.get(url).get_data(as_text=True)
    assert all(f'{image_id}.png' in html for image_id in shown)
    assert not any(f'{image_id}.png' in html for image_id in hidden)
