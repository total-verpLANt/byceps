"""
byceps.services.lan_tournament.projector_form_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Read and fill the settings form of a projector screen.
"""

from collections.abc import Iterable
from dataclasses import dataclass
import re
from typing import Any
from uuid import UUID

from werkzeug.datastructures import MultiDict

from byceps.util.result import Err, Ok, Result

from .models.projector_screen import (
    MAX_SECONDS,
    MIN_SECONDS,
    ProjectorScreen,
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
from .models.tournament import Tournament, TournamentID
from .tournament_projector_service import SCREEN_SECONDS_ERROR


SETTINGS_INVALID_ERROR = (
    'The form contained an invalid value. Please reload the page.'
)
MAX_TOURNAMENT_IDS = 200

_FIELDS = (
    'mode',
    'all_tournaments',
    'tournament_id',
    'view',
    'seconds',
    'bracket_tournament_id',
    'expected_revision',
)
_UUID_PATTERN = re.compile(
    r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}'
)
_SECONDS_PATTERN = re.compile(r'[0-9]{1,3}')
_REVISION_PATTERN = re.compile(r'[1-9][0-9]{0,8}')
_MAX_ECHO_LENGTH = 10


@dataclass(frozen=True, kw_only=True)
class ParsedSettings:
    settings: ScreenSettings
    expected_revision: int


def parse_settings_form(form: MultiDict) -> Result[ParsedSettings, str]:
    """Read the sent settings; whether they fit together is not checked."""
    if any('\x00' in value for name in _FIELDS for value in form.getlist(name)):
        return Err(SETTINGS_INVALID_ERROR)

    modes = {mode.value: mode for mode in ScreenMode}
    mode = modes.get(form.get('mode', ''))
    if mode is None:
        return Err(SETTINGS_INVALID_ERROR)

    revision = form.get('expected_revision', '')
    if not _REVISION_PATTERN.fullmatch(revision):
        return Err(SETTINGS_INVALID_ERROR)

    sent_views = set(form.getlist('view'))
    if not sent_views <= {view.value for view in ScreenView}:
        return Err(SETTINGS_INVALID_ERROR)

    sent_ids = form.getlist('tournament_id')
    if len(sent_ids) > MAX_TOURNAMENT_IDS or not all(
        _UUID_PATTERN.fullmatch(value) for value in sent_ids
    ):
        return Err(SETTINGS_INVALID_ERROR)

    bracket_id = form.get('bracket_tournament_id', '')
    if bracket_id and not _UUID_PATTERN.fullmatch(bracket_id):
        return Err(SETTINGS_INVALID_ERROR)

    seconds = form.get('seconds', '')
    if not (
        _SECONDS_PATTERN.fullmatch(seconds)
        and MIN_SECONDS <= int(seconds) <= MAX_SECONDS
    ):
        return Err(SCREEN_SECONDS_ERROR)

    tournament_ids = None
    if 'all_tournaments' not in form:
        tournament_ids = tuple(
            dict.fromkeys(TournamentID(UUID(value)) for value in sent_ids)
        )

    settings = ScreenSettings(
        mode=mode,
        tournament_ids=tournament_ids,
        views=tuple(view for view in ScreenView if view.value in sent_views),
        seconds_per_view=int(seconds),
        bracket_tournament_id=(
            TournamentID(UUID(bracket_id)) if bracket_id else None
        ),
    )

    return Ok(
        ParsedSettings(settings=settings, expected_revision=int(revision))
    )


def build_form_context(
    screen: ProjectorScreen,
    tournaments: Iterable[Tournament],
    submitted: MultiDict | None = None,
) -> dict[str, Any]:
    """Return the values of the form; the caller adds `csrf_token`."""
    if submitted is None:
        values = _stored_values(screen)
    else:
        values = _submitted_values(screen, submitted)

    selected = values.pop('tournament_ids')

    return values | {
        'name': screen.name,
        'tournaments': [
            {
                'id': str(tournament.id),
                'name': tournament.name,
                'selected': str(tournament.id) in selected,
            }
            for tournament in tournaments
        ],
    }


def _stored_values(screen: ProjectorScreen) -> dict[str, Any]:
    settings = screen.settings
    bracket_id = settings.bracket_tournament_id

    return {
        'mode': settings.mode.value,
        'all_tournaments': settings.tournament_ids is None,
        'tournament_ids': {str(x) for x in settings.tournament_ids or ()},
        'views': [view.value for view in settings.views],
        'seconds': str(settings.seconds_per_view),
        'bracket_tournament_id': '' if bracket_id is None else str(bracket_id),
        'expected_revision': str(screen.revision),
    }


def _submitted_values(
    screen: ProjectorScreen, form: MultiDict
) -> dict[str, Any]:
    mode = form.get('mode', '')
    if mode not in {x.value for x in ScreenMode}:
        mode = screen.settings.mode.value

    seconds = form.get('seconds', '')
    if len(seconds) > _MAX_ECHO_LENGTH or '\x00' in seconds:
        seconds = ''

    revision = form.get('expected_revision', '')
    if not _REVISION_PATTERN.fullmatch(revision):
        revision = str(screen.revision)

    return {
        'mode': mode,
        'all_tournaments': 'all_tournaments' in form,
        'tournament_ids': {x.lower() for x in form.getlist('tournament_id')},
        'views': form.getlist('view'),
        'seconds': seconds,
        'bracket_tournament_id': form.get('bracket_tournament_id', '').lower(),
        'expected_revision': revision,
    }
