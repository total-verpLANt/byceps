"""
tests.unit.services.lan_tournament.test_substitute_offer_render
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup
import pytest


ROOT = Path(__file__).resolve().parents[4]
TEMPLATES = ROOT / 'byceps/services/lan_tournament/blueprints/site/templates'
PARTIAL = 'site/lan_tournament/_team_invitations.html'


def _render(**context) -> str:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        undefined=StrictUndefined,
        autoescape=True,
    )
    env.globals['_'] = lambda msgid, **values: Markup(msgid) % values
    env.globals['url_for'] = lambda endpoint, **values: endpoint
    return env.get_template(PARTIAL).render(**context)


def _offer(source='REQUEST', note=None, coins_short=None):
    return SimpleNamespace(
        substitution=SimpleNamespace(
            id='s1',
            tournament_id='t1',
            source=SimpleNamespace(name=source),
            note=note,
        ),
        team_name='<Team>',
        outgoing='<Player>',
        coins_short=coins_short,
    )


def test_request_escapes_the_names_and_shows_note_and_coins():
    html = _render(
        substitution_offers=[_offer(note='<note>', coins_short=(3, 1))]
    )

    assert '<b>&lt;Team&gt;</b>' in html
    assert '<b>&lt;Player&gt;</b>' in html
    assert '&lt;note&gt;' in html
    assert 'binds 3 coins, you have 1 free' in html
    assert 'reason' not in html


def test_orga_offer_hides_the_note():
    html = _render(
        substitution_offers=[_offer(source='ADMIN_DIRECT', note='SECRET')]
    )

    assert 'The orga team offers you the place of' in html
    assert 'SECRET' not in html


@pytest.mark.parametrize(
    ('context', 'next_name'),
    [
        ({'overview_mode': 'all'}, 'list'),
        ({'overview_mode': 'personal'}, 'mine'),
        ({'active_tab': 'teams'}, 'teams'),
        ({'active_tab': 'team_search'}, 'search'),
        ({'active_tab': 'overview'}, 'overview'),
    ],
)
def test_box_names_the_page_to_return_to(context, next_name):
    html = _render(substitution_offers=[_offer()], **context)

    assert f'name="next" value="{next_name}"' in html
