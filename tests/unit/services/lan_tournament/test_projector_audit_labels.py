"""
tests.unit.services.lan_tournament.test_projector_audit_labels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The audit page's words for the changes of projector screens.
"""

from datetime import datetime, UTC
from pathlib import Path
from types import SimpleNamespace

from babel.messages.pofile import read_po
import pytest

from byceps.services.lan_tournament import audit_view_helpers


WHEN = datetime(2026, 12, 28, 18, 0, tzinfo=UTC)
PARTY_ID = 'party-1'
SCREEN_ID = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d10'
FIRST = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d11'
SECOND = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d12'

EVENT_TYPES = (
    'projector-screen-created',
    'projector-screen-renamed',
    'projector-screen-settings-changed',
    'projector-screen-deleted',
)


@pytest.fixture(scope='module')
def german():
    path = Path('byceps/translations/de/LC_MESSAGES/messages.po')
    with path.open('rb') as po_file:
        catalog = read_po(po_file, locale='de')

    return {
        message.id if isinstance(message.id, str) else message.id[0]: (
            message.string
        )
        for message in catalog
        if message.id and not message.context
    }


@pytest.fixture(autouse=True)
def translations(monkeypatch, german):
    def translate(message, **params):
        text = german[message]
        return text % params if params else text

    def translate_plural(singular, plural, num, **params):
        forms = german[singular]
        return forms[0 if num == 1 else 1] % {**params, 'num': num}

    monkeypatch.setattr(audit_view_helpers, 'gettext', translate)
    monkeypatch.setattr(audit_view_helpers, 'ngettext', translate_plural)


def _describe(event_type, **data):
    names = audit_view_helpers.AuditNames(
        users={}, contestants={}, matches={}, release_codes={}
    )
    entry = SimpleNamespace(
        id=None,
        occurred_at=WHEN,
        event_type=event_type,
        initiator_id=None,
        data={
            'party_id': PARTY_ID,
            'screen_id': SCREEN_ID,
            'name': 'Halle',
            **data,
        },
    )

    return audit_view_helpers.describe(entry, names)


def test_events_have_german_labels():
    labels = [_describe(event_type).label for event_type in EVENT_TYPES]

    assert labels == [
        'Beamer-Bildschirm angelegt',
        'Beamer-Bildschirm umbenannt',
        'Einstellungen des Beamer-Bildschirms geändert',
        'Beamer-Bildschirm gelöscht',
    ]
    for event_type in EVENT_TYPES:
        assert audit_view_helpers.group_of(event_type) == 'status'


@pytest.mark.parametrize(
    'event_type',
    [
        'projector-screen-created',
        'projector-screen-settings-changed',
        'projector-screen-deleted',
    ],
)
def test_the_screen_is_named_once(event_type):
    row = _describe(event_type)

    assert row.subject == 'Halle'
    assert row.details == ()


def test_details_name_old_and_new_values():
    renamed = _describe('projector-screen-renamed', old_name='Saal')

    assert dict(renamed.details) == {
        'Name': 'Halle',
        'Vorheriger Name': 'Saal',
    }

    changed = _describe(
        'projector-screen-settings-changed',
        old_mode='show',
        mode='bracket',
        old_tournament_ids=None,
        tournament_ids=[FIRST, SECOND],
        old_views=['now', 'results', 'starts', 'winners', 'standings'],
        views=[],
        old_seconds_per_view=15,
        seconds_per_view=20,
        old_bracket_tournament_id=None,
        bracket_tournament_id=FIRST,
    )

    assert dict(changed.details) == {
        'Vorheriger Modus': 'Wechselnde Show',
        'Modus': 'Turnierbaum',
        'Vorherige Turniere': 'Alle laufenden',
        'Turniere': '2 Turniere',
        'Vorherige Ansichten': (
            'Jetzt dran, Letzte Ergebnisse, Nächste Starts, Sieger, '
            'Turnierbaum oder Tabelle'
        ),
        'Ansichten': '\u2013',
        'Vorherige Sekunden je Ansicht': '15',
        'Sekunden je Ansicht': '20',
        'Vorheriges Turnier im Turnierbaum': '\u2013',
        'Turnier im Turnierbaum': '1 Turnier',
    }


def test_the_matches_mode_and_a_full_selection_read_in_words():
    row = _describe(
        'projector-screen-settings-changed',
        old_mode='matches',
        mode='show',
        old_tournament_ids=[FIRST],
        tournament_ids=None,
    )

    assert dict(row.details) == {
        'Vorheriger Modus': 'Partien',
        'Modus': 'Wechselnde Show',
        'Vorherige Turniere': '1 Turnier',
        'Turniere': 'Alle laufenden',
    }
