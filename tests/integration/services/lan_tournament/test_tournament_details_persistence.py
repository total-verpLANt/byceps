"""
tests.integration.services.lan_tournament.test_tournament_details_persistence
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import dataclasses
from datetime import datetime
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZipFile

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_config_service,
    tournament_service,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_details import (
    Aggregation,
    CheckinMode,
    NoShowRule,
    ResultKind,
    SeedingMethod,
    SeriesScore,
    SideChoice,
    TieRule,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID


PARTY_ID = PartyID('lan-party-details-persistence')

DETAILS = TournamentDetails(
    seeding_method=SeedingMethod.MANUAL,
    participation_prizes=True,
    best_of=3,
    best_of_final=5,
    map_pool='de_dust2\nde_inferno',
    checkin_mode=CheckinMode.EVERYONE,
    planned_end=datetime(2027, 3, 6, 22, 30),
    match_minutes=45,
    contact='Orga desk',
    internal_notes='Ask about the beamer.',
)


COMMON_DETAILS = {
    'seeding_method': SeedingMethod.RATING,
    'participation_prizes': True,
    'planned_end': datetime(2027, 3, 6, 22, 30),
    'match_minutes': 45,
    'changeover_minutes': 10,
    'parallel_matches': 4,
    'playoff_break_minutes': 30,
    'registration_opens_at': datetime(2027, 2, 1, 12, 0),
    'registration_closes_at': datetime(2027, 3, 1, 12, 0),
    'checkin_opens_at': datetime(2027, 3, 6, 16, 0),
    'checkin_closes_at': datetime(2027, 3, 6, 17, 0),
    'no_show_rule': NoShowRule.REMOVE,
    'late_signup': True,
    'reminders': True,
    'onsite_only': True,
    'contact': 'Orga desk',
    'discord': '#cup',
}

TEAM_DETAILS = TournamentDetails(
    **COMMON_DETAILS,
    checkin_mode=CheckinMode.CAPTAIN,
    max_substitutes=2,
    waitlist_enabled=False,
    waitlist_auto_promote=False,
    team_search=True,
    best_of=1,
    best_of_semifinal=3,
    best_of_final=5,
    best_of_third_place=7,
    consolation_round=True,
    map_pool='de_dust2\nde_inferno',
    side_choice=SideChoice.COIN_TOSS,
    map_veto=True,
    internal_notes='Secret beamer note',
)

# The connector takes no best of 7 and drops the side choice.
TMT2_DETAILS = dataclasses.replace(
    TEAM_DETAILS,
    best_of_third_place=3,
    map_pool='de_dust2\nde_inferno\nde_nuke\nde_mirage\nde_anubis',
    side_choice=None,
    tmt2_enabled=True,
    tmt2_series_score=SeriesScore.ROUNDS,
    tmt2_first_step_minutes=10,
    tmt2_step_seconds=30,
    tmt2_ready_alert_minutes=15,
)

HIGHSCORE_DETAILS = TournamentDetails(
    **COMMON_DETAILS,
    waitlist_enabled=False,
    waitlist_auto_promote=False,
    checkin_mode=CheckinMode.EVERYONE,
    result_kind=ResultKind.TIME,
    attempts=3,
    aggregation=Aggregation.AVERAGE,
    submission_deadline=datetime(2027, 3, 6, 20, 0),
    tie_rule=TieRule.SHARED,
    screenshot_required=True,
    orga_verification=True,
    internal_notes='Secret beamer note',
)


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'Details Persistence Party')


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('DetailsPersistenceAdmin')


def _create(status=TournamentStatus.DRAFT, **kwargs):
    result = tournament_service.create_tournament(
        PARTY_ID,
        f'Details Cup {uuid4().hex[:8]}',
        contestant_type=ContestantType.SOLO,
        tournament_status=status,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        **kwargs,
    )
    assert result.is_ok(), result
    tournament, _ = result.unwrap()
    return tournament


def _update(tournament, **kwargs):
    """Resubmit the stored settings, changed by `kwargs`."""
    values = {
        'name': tournament.name,
        'description': tournament.description,
        'contestant_type': tournament.contestant_type,
        'game_format': tournament.game_format,
        'elimination_mode': tournament.elimination_mode,
    }
    values.update(kwargs)
    return tournament_service.update_tournament(tournament.id, **values)


def _reload(tournament):
    db.session.expire_all()
    return tournament_service.get_tournament(tournament.id)


def _stored_details_is_null(tournament) -> bool:
    return db.session.execute(
        text('SELECT details IS NULL FROM lan_tournaments WHERE id = :id'),
        {'id': tournament.id},
    ).scalar_one()


def test_create_stores_all_details(party):
    tournament = _create(details=DETAILS, use_bracket_reset=False)

    stored = _reload(tournament)

    assert stored.details == DETAILS
    assert stored.use_bracket_reset is False


def test_create_without_details_stores_null(party):
    tournament = _create()

    stored = _reload(tournament)

    assert stored.details == TournamentDetails()
    assert stored.use_bracket_reset is True
    assert _stored_details_is_null(tournament)


def test_update_without_details_keeps_them(party):
    tournament = _create(details=DETAILS, use_bracket_reset=False)

    result = _update(tournament, description='Changed')

    assert result.is_ok(), result
    stored = _reload(tournament)
    assert stored.description == 'Changed'
    assert stored.details == DETAILS
    assert stored.use_bracket_reset is False


def test_update_replaces_and_clears_details(party):
    tournament = _create(details=DETAILS)

    changed = TournamentDetails(discord='#cup')
    assert _update(tournament, details=changed).is_ok()
    assert _reload(tournament).details == changed

    assert _update(tournament, details=TournamentDetails()).is_ok()
    assert _reload(tournament).details == TournamentDetails()
    assert _stored_details_is_null(tournament)


def test_details_are_editable_while_ongoing(party):
    tournament = _create(TournamentStatus.ONGOING, details=DETAILS)
    changed = TournamentDetails(contact='Stage', match_minutes=30)

    # The unchanged reset switch is passed along, as the edit form does.
    result = _update(tournament, details=changed, use_bracket_reset=True)

    assert result.is_ok(), result
    assert _reload(tournament).details == changed


def test_bracket_reset_is_locked_while_ongoing(party):
    tournament = _create(TournamentStatus.ONGOING)

    result = _update(tournament, use_bracket_reset=False, details=DETAILS)

    assert result.is_err()
    assert dict(result.unwrap_err().params) == {'fields': 'use_bracket_reset'}
    stored = _reload(tournament)
    assert stored.use_bracket_reset is True
    assert stored.details == TournamentDetails()


def test_bracket_reset_is_editable_before_start(party):
    tournament = _create()

    result = _update(tournament, use_bracket_reset=False)

    assert result.is_ok(), result
    assert _reload(tournament).use_bracket_reset is False


def test_change_status_keeps_details(party):
    tournament = _create(
        TournamentStatus.ONGOING, details=DETAILS, use_bracket_reset=False
    )

    result = tournament_service.change_status(
        tournament.id, TournamentStatus.PAUSED
    )

    assert result.is_ok(), result
    stored = _reload(tournament)
    assert stored.tournament_status is TournamentStatus.PAUSED
    assert stored.details == DETAILS
    assert stored.use_bracket_reset is False


def _create_exportable(name, details, **kwargs):
    result = tournament_service.create_tournament(
        PARTY_ID,
        name,
        start_time=datetime(2027, 3, 6, 18, 0),
        details=details,
        **kwargs,
    )
    assert result.is_ok(), result
    tournament, _ = result.unwrap()
    return tournament


def _create_team_bracket(
    name,
    elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    details=TEAM_DETAILS,
):
    return _create_exportable(
        name,
        details,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=elimination_mode,
        min_teams=2,
        max_teams=8,
        min_players_in_team=2,
        max_players_in_team=5,
        use_bracket_reset=False,
    )


def _create_highscore(name):
    return _create_exportable(
        name,
        HIGHSCORE_DETAILS,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.LOWER_IS_BETTER,
        max_players=32,
    )


def _import(document, admin):
    check = tournament_config_service.check_import(document)
    assert check.is_ok(), check
    result = tournament_config_service.import_tournament_config(
        PARTY_ID, check.unwrap(), admin.id
    )
    assert result.is_ok(), result
    tournament, _ = result.unwrap()
    return tournament


def test_export_import_round_trip(party, admin):
    sources = [
        _create_team_bracket(f'Round Trip {uuid4().hex[:8]}'),
        _create_highscore(f'Round Trip {uuid4().hex[:8]}'),
        _create_team_bracket(
            f'Round Trip {uuid4().hex[:8]}',
            EliminationMode.SINGLE_ELIMINATION,
        ),
        _create_team_bracket(
            f'Round Trip {uuid4().hex[:8]}', details=TMT2_DETAILS
        ),
    ]
    covered = set()

    for source in sources:
        document = tournament_config_service.export_tournament_config(
            _reload(source), admin.id
        )
        imported = _reload(_import(document, admin))

        expected = dataclasses.replace(source.details, internal_notes=None)
        if source.elimination_mode is EliminationMode.DOUBLE_ELIMINATION:
            # Only single elimination has a game for third place.
            expected = dataclasses.replace(
                expected, best_of_third_place=None, consolation_round=False
            )
        assert imported.details == expected
        assert imported.use_bracket_reset is source.use_bracket_reset
        covered |= {
            f.name
            for f in dataclasses.fields(TournamentDetails)
            if getattr(imported.details, f.name) != f.default
        }

    assert sources[0].use_bracket_reset is False
    assert covered == {
        f.name for f in dataclasses.fields(TournamentDetails)
    } - {'internal_notes'}


def test_export_has_no_internal_notes(party, admin):
    source = _create_team_bracket(f'Private {uuid4().hex[:8]}')

    single = tournament_config_service.export_tournament_config(
        _reload(source), admin.id
    )
    archive = tournament_config_service.export_all([source], admin.id)

    with ZipFile(BytesIO(archive)) as zip_file:
        documents = [zip_file.read(name) for name in zip_file.namelist()]
    for document in [single, *documents]:
        assert b'internal_notes' not in document
        assert b'Secret beamer note' not in document

    crafted = json.loads(single)
    crafted['tournament']['details']['internal_notes'] = 'smuggled'
    check = tournament_config_service.check_import(json.dumps(crafted).encode())
    assert [dict(p.message.params) for p in check.unwrap_err()] == [
        {'key': 'internal_notes'}
    ]


def test_export_all_gives_unique_safe_file_names(party, admin):
    name = f'../Twin/Cup {uuid4().hex[:8]}'
    twins = [_create_highscore(name), _create_highscore(f'{name}!')]

    archive = tournament_config_service.export_all(twins, admin.id)

    with ZipFile(BytesIO(archive)) as zip_file:
        names = zip_file.namelist()
        exported = [
            json.loads(zip_file.read(n))['tournament']['name'] for n in names
        ]
    assert exported == [name, f'{name}!']
    assert len(set(names)) == 2
    assert names[1] == names[0].removesuffix('.json') + '-2.json'
    assert not any('/' in n or '\\' in n or '..' in n for n in names)


@pytest.mark.parametrize(
    ('value', 'expected'),
    [(None, True), (False, False)],
    ids=['absent', 'explicit-false'],
)
def test_import_bracket_reset_default(party, admin, value, expected):
    source = _create_team_bracket(f'Reset {uuid4().hex[:8]}')
    document = json.loads(
        tournament_config_service.export_tournament_config(source, admin.id)
    )
    del document['tournament']['use_bracket_reset']
    del document['tournament']['details']
    if value is not None:
        document['tournament']['use_bracket_reset'] = value

    imported = _reload(_import(json.dumps(document).encode(), admin))

    assert imported.use_bracket_reset is expected
    assert imported.details == TournamentDetails()


# fmt: off
@pytest.mark.parametrize(
    ('key', 'value', 'location'),
    [
        ('use_bracket_reset', None,                  'use_bracket_reset'),
        ('use_bracket_reset', 'false',               'use_bracket_reset'),
        ('details',           [],                    'details'),
        ('details',           'text',                'details'),
        ('details',           {'nope': 1},           ''),
        ('details',           {'best_of': [3]},      'best_of'),
        ('details',           {'side_choice': {}},   'side_choice'),
        ('details',           {'planned_end': 7},    'planned_end'),
        ('details',           {'contact': {'a': 1}}, 'contact'),
    ],
)
# fmt: on
def test_import_refuses_wrong_detail_values(party, admin, key, value, location):
    source = _create_team_bracket(f'Refused {uuid4().hex[:8]}')
    document = json.loads(
        tournament_config_service.export_tournament_config(source, admin.id)
    )
    document['tournament'][key] = value

    check = tournament_config_service.check_import(
        json.dumps(document).encode()
    )

    assert [p.location for p in check.unwrap_err()] == [location]
