"""
tests.unit.services.lan_tournament.test_editor_values
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import fields
from datetime import datetime
from types import SimpleNamespace

from wtforms.fields.core import UnboundField

from byceps.services.lan_tournament import editor_values
from byceps.services.lan_tournament.blueprints.admin.forms import (
    TournamentCreateForm,
)
from byceps.services.lan_tournament.models.tournament_details import (
    SeedingMethod,
    TournamentDetails,
)


NOT_STORED = {
    'draft_id',
    'draft_version',
    # A constant marker of the page, not a value of the tournament.
    'has_details',
    'has_tmt2_enabled',
    'image',
    'submission_token',
}

ADDED_LATER = {'has_bracket_reset', 'orga_screen_names', 'use_bracket_reset'}


def _form_field_names() -> set[str]:
    return {
        name
        for name in dir(TournamentCreateForm)
        if isinstance(getattr(TournamentCreateForm, name), UnboundField)
    }


def test_every_create_form_field_is_stored_or_excluded():
    detail_names = {field.name for field in fields(TournamentDetails)}
    form_names = _form_field_names()

    assert form_names - NOT_STORED - editor_values.EDITOR_FIELD_NAMES == set()
    assert (
        editor_values.EDITOR_FIELD_NAMES
        - form_names
        - detail_names
        - ADDED_LATER
    ) == set()
    assert detail_names <= editor_values.EDITOR_FIELD_NAMES
    assert not editor_values.EDITOR_FIELD_NAMES & NOT_STORED


def test_unknown_names_are_dropped():
    raw = {
        'name': 'A\x00B\ud800',
        'submission_token': 'x',
        'evil': 'x',
        'game': 5,
        'best_of': '3',
    }

    result = editor_values.clean_values(raw)

    assert result.unwrap() == {'name': 'AB', 'best_of': '3'}


def test_size_limit_is_enforced():
    overhead = len('{"description": ""}')
    fitting = 'x' * (editor_values.MAX_VALUES_BYTES - overhead)

    assert editor_values.clean_values({'description': fitting}).is_ok()
    assert editor_values.clean_values({'description': fitting + 'x'}).is_err()
    # The limit counts bytes, not characters.
    assert editor_values.clean_values(
        {'description': 'ä' * (editor_values.MAX_VALUES_BYTES // 2)}
    ).is_err()


def test_without_schedule_removes_times_and_request():
    values = {
        'name': 'Cup',
        'start_time': '2026-01-01T10:00',
        'from_request_id': 'r',
        'save_as_template': 'y',
        'submission_token': 't',
        'planned_end': '2026-01-01T12:00',
        'registration_opens_at': '2026-01-01T12:00',
        'registration_closes_at': '2026-01-01T12:00',
        'checkin_opens_at': '2026-01-01T12:00',
        'checkin_closes_at': '2026-01-01T12:00',
        'submission_deadline': '2026-01-01T12:00',
        'match_minutes': '10',
    }

    assert editor_values.without_schedule(values) == {
        'name': 'Cup',
        'match_minutes': '10',
    }


def test_values_of_tournament():
    tournament = SimpleNamespace(
        details=TournamentDetails(
            best_of=3,
            seeding_method=SeedingMethod.MANUAL,
            map_veto=True,
            planned_end=datetime(2026, 1, 1, 9, 0),
        ),
        use_bracket_reset=False,
    )
    form_data = {
        'name': 'Cup',
        'id': 'not-a-field',
        'game': None,
        'playoff_enabled': False,
        'max_players': 8,
        'start_time': datetime(2026, 1, 1, 10, 30),
    }

    values = editor_values.values_of_tournament(tournament, form_data)

    assert values == {
        'name': 'Cup',
        'max_players': '8',
        'start_time': '2026-01-01T10:30',
        'best_of': '3',
        'seeding_method': 'MANUAL',
        'map_veto': 'y',
        'waitlist_enabled': 'y',
        'waitlist_auto_promote': 'y',
        'has_bracket_reset': 'y',
        'has_signup_switches': 'y',
    }


def test_clean_values_drops_retired_individual_signup():
    values = {'name': 'Cup', 'individual_signup': 'y'}

    assert editor_values.clean_values(values).unwrap() == {'name': 'Cup'}
