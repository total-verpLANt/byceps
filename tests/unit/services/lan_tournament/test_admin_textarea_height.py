"""Reason fields of the admin pages keep their stated height."""

from pathlib import Path
import re

import pytest


TEMPLATES = (
    Path(__file__).parents[4]
    / 'byceps/services/lan_tournament/blueprints/admin/templates'
)
HEAD_BLOCK = re.compile(r'{% block head %}(.*?){%-? endblock', re.DOTALL)


def _pages():
    for path in sorted((TEMPLATES / 'admin/lan_tournament').glob('*.html')):
        match = HEAD_BLOCK.search(path.read_text())
        if match:
            yield pytest.param(match.group(1), id=path.name)


def test_layout_lets_rows_decide():
    layout = TEMPLATES / 'layout/admin/lan_tournament.html'
    head = HEAD_BLOCK.search(layout.read_text()).group(1)
    assert 'super()' in head
    assert re.search(r'textarea\.form-control\[rows\] {\s+height: auto;', head)


@pytest.mark.parametrize('head', _pages())
def test_page_keeps_the_layout_head(head):
    assert 'super()' in head


@pytest.mark.parametrize('form', ['create_team_form', 'update_team_form'])
def test_team_description_states_its_rows(form):
    page = TEMPLATES / f'admin/lan_tournament/{form}.html'
    assert "form_field(form.description, rows='4')" in page.read_text()
