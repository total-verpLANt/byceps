"""
tests.unit.sites.genial_verplant.test_gv_podium
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, StrictUndefined
import pytest


REPO_ROOT = Path(__file__).parents[4]
SITE_PATH = REPO_ROOT / 'sites' / 'genial-verplant'
TEMPLATE_ROOTS = {
    'genial': SITE_PATH / 'template_overrides',
    'module': REPO_ROOT / 'byceps/services/lan_tournament/blueprints/site'
    '/templates',
}
PODIUM = 'site/lan_tournament/_tournament_podium.html'


def _render(variant, **context):
    env = Environment(
        loader=FileSystemLoader(TEMPLATE_ROOTS[variant]),
        undefined=StrictUndefined,
        autoescape=True,
    )
    env.globals['_'] = lambda message: message
    tournament = SimpleNamespace(
        tournament_status=SimpleNamespace(name='COMPLETED')
    )
    values = {
        'winner_name': 'Eins',
        'runner_up_name': 'Zwei',
        'bronze_name': None,
    }
    return env.get_template(PODIUM).render(
        tournament=tournament, **(values | context)
    )


@pytest.mark.parametrize('variant', TEMPLATE_ROOTS)
@pytest.mark.parametrize(
    ('context', 'places'),
    [
        ({'is_team_tournament': False, 'participant_count': 2}, 2),
        ({'is_team_tournament': True, 'team_count': 2}, 2),
        # Members of two teams are more than two participants.
        (
            {
                'is_team_tournament': True,
                'team_count': 2,
                'participant_count': 10,
            },
            2,
        ),
        ({'is_team_tournament': False, 'participant_count': 3}, 3),
        (
            {
                'is_team_tournament': False,
                'participant_count': 2,
                'bronze_name': 'Drei',
            },
            3,
        ),
        ({}, 3),
    ],
)
def test_podium_places(variant, context, places):
    html = _render(variant, **context)

    assert html.count('🥇') + html.count('🥈') + html.count('🥉') == places
    assert ('🥉' in html) == (places == 3)
