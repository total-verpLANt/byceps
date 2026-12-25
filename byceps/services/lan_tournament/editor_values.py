"""
byceps.services.lan_tournament.editor_values
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Mapping
from dataclasses import fields
from datetime import datetime
from enum import Enum
import json
from typing import Any, get_args, get_type_hints

from byceps.util.result import Err, Ok, Result

from .models.tournament import Tournament
from .models.tournament_details import TournamentDetails
from .text_validation import has_unstorable_character


MAX_VALUES_BYTES = 256 * 1024

_DETAIL_NAMES = frozenset(field.name for field in fields(TournamentDetails))

_DETAIL_DATETIME_NAMES = frozenset(
    name
    for name, hint in get_type_hints(TournamentDetails).items()
    if datetime in get_args(hint)
)

# Every create-form field except files, tokens and draft bookkeeping.
EDITOR_FIELD_NAMES = (
    frozenset(
        {
            'advancement_count',
            'category',
            'coin_cost',
            'contestant_type',
            'description',
            'elimination_mode',
            'from_request_id',
            'game',
            'game_format',
            'group_size_max',
            'group_size_min',
            'has_bracket_reset',
            'has_signup_switches',
            'image_alt_text',
            'image_id',
            'image_url',
            'max_players',
            'max_players_in_team',
            'max_teams',
            'min_players',
            'min_players_in_team',
            'min_teams',
            'name',
            'orga_screen_names',
            'playoff_elimination_mode',
            'playoff_enabled',
            'playoff_group_count',
            'playoff_qualifier_count',
            'playoff_qualifiers_per_group',
            'playoff_release_mode',
            'point_table',
            'points_carry_to_losers',
            'ruleset',
            'save_as_template',
            'score_ordering',
            'start_time',
            'use_bracket_reset',
        }
    )
    | _DETAIL_NAMES
)

_ONE_TIME_NAMES = _DETAIL_DATETIME_NAMES | {
    'draft_id',
    'draft_version',
    'from_request_id',
    'save_as_template',
    'start_time',
    'submission_token',
}


def clean_values(raw: Mapping[str, Any]) -> Result[dict[str, str], str]:
    """Keep the known editor fields with storable text, within the limit."""
    values = {
        name: _drop_unstorable(value)
        for name, value in raw.items()
        if name in EDITOR_FIELD_NAMES and isinstance(value, str)
    }

    document = json.dumps(values, ensure_ascii=False)
    if len(document.encode('utf-8')) > MAX_VALUES_BYTES:
        return Err('The form values are too large.')

    return Ok(values)


def without_schedule(values: Mapping[str, str]) -> dict[str, str]:
    """Return the values without those that belong to one tournament."""
    return {
        name: value
        for name, value in values.items()
        if name not in _ONE_TIME_NAMES
    }


def values_of_tournament(
    tournament: Tournament, form_data: Mapping[str, Any]
) -> dict[str, str]:
    """Return the editor values of a tournament.

    `form_data` is the form prefill of the tournament. Its date-times must
    be in local time, so detail date-times are only taken from it.
    """
    data = {
        name: getattr(tournament.details, name)
        for name in _DETAIL_NAMES - _DETAIL_DATETIME_NAMES
    }
    data.update(form_data)
    data['use_bracket_reset'] = tournament.use_bracket_reset
    data['has_bracket_reset'] = True
    data['has_signup_switches'] = True

    values = {}
    for name, value in data.items():
        if name not in EDITOR_FIELD_NAMES or value is None or value is False:
            continue
        values[name] = _to_form_string(value)

    return values


def _to_form_string(value: Any) -> str:
    if value is True:
        return 'y'
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%dT%H:%M')
    return str(value)


def _drop_unstorable(value: str) -> str:
    if not has_unstorable_character(value):
        return value

    return ''.join(c for c in value if not has_unstorable_character(c))
