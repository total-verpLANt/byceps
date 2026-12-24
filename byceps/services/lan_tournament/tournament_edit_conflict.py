"""
byceps.services.lan_tournament.tournament_edit_conflict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import dataclasses
from datetime import datetime, UTC
from enum import Enum
import hashlib
from typing import Any

from . import tournament_domain_service
from .models.tournament import Tournament
from .models.tournament_details import TournamentDetails


_SETTING_NAMES = (
    'name',
    'category',
    'game',
    'description',
    'image_id',
    'image_url',
    'image_alt_text',
    'ruleset',
    'start_time',
    'min_players',
    'max_players',
    'min_teams',
    'max_teams',
    'min_players_in_team',
    'max_players_in_team',
    'contestant_type',
    'game_format',
    'elimination_mode',
    'score_ordering',
    'point_table',
    'advancement_count',
    'group_size_min',
    'group_size_max',
    'points_carry_to_losers',
    'playoff_game_format',
    'playoff_elimination_mode',
    'playoff_group_count',
    'playoff_qualifiers_per_group',
    'playoff_qualifier_count',
    'playoff_release_mode',
    'coin_cost',
    'use_bracket_reset',
)
_DETAIL_NAMES = tuple(f.name for f in dataclasses.fields(TournamentDetails))


@dataclasses.dataclass(frozen=True, kw_only=True)
class EditConflict:
    """A save refused because the stored settings are not the opened ones."""

    # Settings the refused save would overwrite.
    fields: tuple[str, ...]
    # `False` if the form carried no usable fingerprint.
    is_checked: bool
    # Fingerprint of the stored settings, for the next save.
    fingerprint: str


def fingerprint(tournament: Tournament) -> str:
    """Return one short hash per setting the edit form can change."""
    return '.'.join(_digests(tournament).values())


def find_conflict(
    opened: str | None, stored: Tournament, incoming: Tournament
) -> EditConflict | None:
    """Compare the opened settings with the stored and the incoming ones."""
    stored_digests = _digests(stored)
    incoming_digests = _digests(incoming)
    parts = opened.split('.') if isinstance(opened, str) else []
    is_checked = len(parts) == len(stored_digests) and all(
        len(part) == 12 and set(part) <= set('0123456789abcdef')
        for part in parts
    )
    opened_digests = dict(zip(stored_digests, parts, strict=False))

    fields = tuple(
        name
        for name, digest in stored_digests.items()
        if incoming_digests[name] != digest
        and (not is_checked or opened_digests[name] != digest)
    )
    if is_checked and not fields:
        return None

    return EditConflict(
        fields=fields,
        is_checked=is_checked,
        fingerprint='.'.join(stored_digests.values()),
    )


def _digests(tournament: Tournament) -> dict[str, str]:
    values = {name: getattr(tournament, name) for name in _SETTING_NAMES}
    # A legacy NULL type equals the one its team size derives to.
    values['contestant_type'] = (
        tournament_domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
    )
    for name in _DETAIL_NAMES:
        values[name] = getattr(tournament.details, name)

    return {
        name: hashlib.sha256(_canonical(value).encode()).hexdigest()[:12]
        for name, value in values.items()
    }


def _canonical(value: Any) -> str:
    if value is None or value is False or value == []:
        return ''
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value.replace(second=0, microsecond=0).isoformat()
    if isinstance(value, str):
        return value.replace('\r\n', '\n')
    return repr(value)
