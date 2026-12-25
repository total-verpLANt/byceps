"""
tests.unit.services.lan_tournament.test_admin_status_change_view
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The status-change flash must not be half translated.
"""

from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.validation_message import (
    ValidationMessage,
)
from byceps.util.result import Err

from tests.helpers import generate_uuid


TOURNAMENT_ID = TournamentID(generate_uuid())

_V = 'byceps.services.lan_tournament.blueprints.admin.views'

# The catalogue msgid for a bracket that was never generated.
SERVICE_ERROR = (
    'Cannot start tournament without generated brackets. '
    'Generate brackets first.'
)

CATALOGUE = {
    'Status change failed: %(error)s': 'Statuswechsel fehlgeschlagen: %(error)s',
    SERVICE_ERROR: (
        'Turnier kann nicht gestartet werden ohne generierten '
        'Turnierbaum. Generiere zuerst den Turnierbaum.'
    ),
}


@pytest.fixture(scope='module')
def app():
    a = Flask(__name__)
    a.config['TESTING'] = True
    a.config['LOCALE'] = 'en'
    return a


def _translate(msg, **kw):
    translated = CATALOGUE.get(msg, msg)
    return translated % kw if kw else translated


def _call_change_status(app, service_error: str):
    from byceps.services.lan_tournament.blueprints.admin import views

    tournament = MagicMock()
    tournament.id = TOURNAMENT_ID

    with app.test_request_context('/'):
        with (
            patch(f'{_V}.g'),
            patch(f'{_V}.gettext', side_effect=_translate),
            patch(f'{_V}.flash_error') as mock_flash_error,
            patch(f'{_V}.redirect_to'),
            patch(f'{_V}.tournament_service') as mock_service,
            patch(
                f'{_V}.tournament_coin_service.is_enabled', return_value=False
            ),
            patch(f'{_V}._get_tournament_or_404') as mock_get_tournament,
        ):
            mock_get_tournament.return_value = tournament
            mock_service.change_status.return_value = Err(service_error)

            views._change_status(
                str(TOURNAMENT_ID), TournamentStatus.ONGOING
            )

    return mock_flash_error


def test_status_change_error_is_translated_whole(app):
    """Both halves of the flash, not just the wrapper."""
    mock_flash_error = _call_change_status(app, SERVICE_ERROR)

    (flashed,) = mock_flash_error.call_args.args
    assert flashed.startswith('Statuswechsel fehlgeschlagen')
    assert 'Turnier kann nicht gestartet werden' in flashed
    assert 'Generate brackets first' not in flashed


def test_ungenerated_bracket_reports_the_catalogued_sentence(app):
    """The start gate must keep returning a translatable msgid."""
    from byceps.services.lan_tournament import tournament_service

    tournament = MagicMock()
    tournament.id = TOURNAMENT_ID
    tournament.tournament_status = TournamentStatus.REGISTRATION_CLOSED
    tournament.min_players_in_team = None
    tournament.game_format.requires_bracket_generation = True

    _S = 'byceps.services.lan_tournament.tournament_service'
    with (
        patch(f'{_S}.tournament_repository') as mock_repo,
        patch(f'{_S}.tournament_domain_service') as mock_domain,
        patch(f'{_S}.tournament_match_service') as mock_match_svc,
    ):
        mock_repo.get_tournament.return_value = tournament
        mock_domain.change_tournament_status.return_value = MagicMock(
            is_err=lambda: False, unwrap=lambda: (MagicMock(),)
        )
        mock_match_svc.validate_bracket_for_start.return_value = [
            'no matches generated'
        ]

        result = tournament_service.change_status(
            TOURNAMENT_ID, TournamentStatus.ONGOING
        )

    assert result.is_err()
    assert result.unwrap_err() == SERVICE_ERROR


def test_invalid_transition_reports_a_static_catalogued_msgid():
    """The refused-transition error must be a real catalogue msgid."""
    import pathlib

    from babel.messages.pofile import read_po

    from byceps.services.lan_tournament import tournament_domain_service

    result = tournament_domain_service.validate_status_transition(
        TournamentStatus.COMPLETED, TournamentStatus.REGISTRATION_OPEN
    )
    assert result.is_err()
    message = result.unwrap_err()

    # Static: the same sentence whichever pair was refused.
    other = tournament_domain_service.validate_status_transition(
        TournamentStatus.ONGOING, TournamentStatus.REGISTRATION_OPEN
    )
    assert other.is_err()
    assert other.unwrap_err() == message

    po_path = pathlib.Path(
        'byceps/translations/de/LC_MESSAGES/messages.po'
    )
    with po_path.open('rb') as f:
        catalogue = read_po(f)
    entry = catalogue.get(message)
    assert entry is not None, (
        f'{message!r} is not a msgid in {po_path}'
    )
    assert entry.string, f'{message!r} has no German translation'


def test_a_parameterised_service_error_is_formatted_after_gettext(app):
    from byceps.services.lan_tournament.blueprints.admin import views

    catalogue = {'At most %(max)s places.': 'Höchstens %(max)s Plätze.'}

    def translate(msg, **kw):
        translated = catalogue.get(msg, msg)
        return translated % kw if kw else translated

    with app.test_request_context('/'):
        with patch(f'{_V}.gettext', side_effect=translate):
            translated = views._translate_error(
                ValidationMessage('At most %(max)s places.', (('max', 64),))
            )

    assert translated == 'Höchstens 64 Plätze.'
