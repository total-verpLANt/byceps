"""
tests.unit.services.lan_tournament.test_bracket_labels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path

from babel.messages.pofile import read_po
import pytest


ROOT = Path(__file__).parents[4]
SCRIPT = ROOT / 'byceps/static/behavior/lan_tournament_bracket.js'
HELPERS = ROOT / 'byceps/services/lan_tournament/lan_tournament_view_helpers.py'
CATALOGUE = ROOT / 'byceps/translations/de/LC_MESSAGES/messages.po'


# fmt: off
@pytest.mark.parametrize(
    ('key', 'msgid', 'german'),
    [
        ('bracketMatches',        'Bracket matches',              'Partien im Turnierbaum'),
        ('winnersBracketMatches', 'Winners Bracket (WB) matches', 'Partien der Gewinnerrunde (WB)'),
        ('losersBracketMatches',  'Losers Bracket (LB) matches',  'Partien der Verliererrunde (LB)'),
    ],
)
# fmt: on
def test_tree_label_is_translated_as_a_whole(key, msgid, german):
    with CATALOGUE.open('rb') as f:
        catalogue = read_po(f)

    assert f"_t('{key}', '{msgid}')" in SCRIPT.read_text()
    assert f"'{key}': gettext('{msgid}')" in HELPERS.read_text()
    assert catalogue.get(msgid).string == german
