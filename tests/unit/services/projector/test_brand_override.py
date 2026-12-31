"""
tests.unit.services.projector.test_brand_override
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, StrictUndefined
import pytest


_ROOT = Path(__file__).resolve().parents[4]
_OVERRIDE = (
    _ROOT
    / 'sites/genial-verplant/template_overrides/site/projector/_brand.html'
)


# fmt: off
@pytest.mark.parametrize(
    ('title', 'number'),
    [
        ('genial verpLANt #37',     '<mark>#37</mark>'),
        ('genial verpLANt',         None),
        ('genial verpLANt #<b>x',   None),
    ],
)
# fmt: on
def test_number_of_the_brand_mark_comes_from_the_party_title(title, number):
    env = Environment(autoescape=True, undefined=StrictUndefined)
    template = env.from_string(_OVERRIDE.read_text(encoding='utf-8'))

    html = template.render(
        g=SimpleNamespace(party=SimpleNamespace(title=title)),
        url_for_site_file=lambda name: f'/static_sites/{name}',
    )

    assert '/static_sites/images/owl.png' in html
    assert 'data-projector-name>genial verp<u>LAN</u>t</span>' in html
    assert ('<mark>' in html) == bool(number)
    if number:
        assert number in html
