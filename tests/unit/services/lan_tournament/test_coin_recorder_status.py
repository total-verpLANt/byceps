"""
tests.unit.services.lan_tournament.test_coin_recorder_status
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The site records coins only after a request that was not refused.
"""

from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask, g, Response
import pytest

from byceps.services.lan_tournament.blueprints.site import views
from byceps.services.lan_tournament.text_validation import name_key


@pytest.mark.parametrize(
    ('status', 'runs'),
    [(200, 1), (302, 1), (400, 0), (403, 0), (404, 0), (500, 0), (503, 0)],
)
def test_recorder_depends_on_the_answer(status, runs):
    with Flask(__name__).test_request_context(method='POST'):
        g.user = SimpleNamespace(authenticated=True)
        g.party = SimpleNamespace(id='party')
        with patch.object(
            views.tournament_coin_history_service, 'record_party'
        ) as record:
            views.record_coin_movements(Response(status=status))

    assert record.call_count == runs


# fmt: off
@pytest.mark.parametrize('char', [
    '\u00ad', '\u034f', '\u061c', '\u115f', '\u1160', '\u17b4', '\u17b5',
    '\u180b', '\u180f', '\u200b', '\u2065', '\u2800', '\u3164', '\ufe00',
    '\ufe0f', '\uffa0', '\ufff0', '\U0001bca0', '\U0001d173', '\U000e0000',
    '\U000e01ef', '\U000e0fff',
])
# fmt: on
def test_name_key_ignores_invisible_characters(char):
    assert name_key(f'Al{char}pha') == name_key('Alpha')


@pytest.mark.parametrize('name', ['Über Öle', '🦉', '❤️ Team', 'Alpha Beta'])
def test_name_key_keeps_visible_names(name):
    assert name_key(name)
    assert name_key('Alpha Beta') != name_key('AlphaBeta')
