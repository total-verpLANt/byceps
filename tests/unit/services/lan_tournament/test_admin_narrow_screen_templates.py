"""
tests.unit.services.lan_tournament.test_admin_narrow_screen_templates
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Wide admin tables scroll in their own box, not the whole page.
"""

from pathlib import Path
import re

import pytest


TEMPLATES = (
    Path(__file__).parents[4]
    / 'byceps/services/lan_tournament/blueprints/admin/templates'
)
PAGES = TEMPLATES / 'admin/lan_tournament'


@pytest.mark.parametrize(
    'name',
    [
        'overview.html',
        'coins.html',
        'participants_for_tournament.html',
        'view_team.html',
        'teams_for_tournament.html',
        'matches_for_tournament.html',
    ],
)
def test_every_list_table_is_wrapped(name):
    source = (PAGES / name).read_text()
    tables = re.findall(r'<table class=', source)
    wrapped = re.findall(
        r'<div class="lt-table-scroll">\s*<table class=', source
    )

    assert tables
    assert len(wrapped) == len(tables)


def test_bracket_standings_are_wrapped():
    source = (PAGES / 'bracket.html').read_text()
    calls = re.findall(r'\{\{ render_(?:round_robin|ffa)_standings\(', source)
    wrapped = re.findall(
        r'<div class="lt-table-scroll">\s*'
        r'\{\{ render_(?:round_robin|ffa)_standings\(',
        source,
    )

    assert calls
    assert len(wrapped) == len(calls)


def test_layout_scrolls_the_wrapper_on_narrow_screens():
    layout = (TEMPLATES / 'layout/admin/lan_tournament.html').read_text()
    narrow = layout.split('@media (max-width: 60rem)')[1]

    assert re.search(
        r'\.lt-table-scroll \{\s*contain: inline-size;\s*overflow-x: auto;',
        narrow,
    )


def test_hidden_header_labels_do_not_widen_the_page():
    layout = (TEMPLATES / 'layout/admin/lan_tournament.html').read_text()
    narrow = layout.split('@media (max-width: 60rem)')[1]

    assert re.search(
        r'\.lt-table-scroll th \{\s*position: relative;\s*\}', narrow
    )
