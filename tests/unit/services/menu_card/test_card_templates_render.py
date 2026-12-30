"""
tests.unit.services.menu_card.test_card_templates_render
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import re

from flask import Blueprint, Flask, render_template_string
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader, StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
import pytest

from byceps.services.menu_card.menu_card_domain_service import format_price
from byceps.services.menu_card.menu_card_layout_service import (
    build_landscape,
    build_poster,
)
from byceps.services.menu_card.menu_card_page_service import (
    build_landscape_pages,
    build_poster_pages,
)
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
    TEMPLATES,
)
from byceps.services.menu_card.models import MenuSectionIcon
from byceps.services.party.models import PartyID
from byceps.util.framework.blueprint import register_blueprints


_TEMPLATE_PATH = 'byceps/services/menu_card/blueprints/common/templates'
_SITE_TEMPLATE_PATH = 'sites/genial-verplant/template_overrides'
_DEFAULT_SITE_TEMPLATE_PATH = (
    'byceps/services/menu_card/blueprints/site/templates'
)
_NOW = datetime(2026, 12, 29, 12, 0)


def _environment() -> SandboxedEnvironment:
    env = SandboxedEnvironment(
        undefined=StrictUndefined,
        autoescape=True,
        loader=FileSystemLoader(_TEMPLATE_PATH),
    )
    env.globals['_'] = lambda message, **values: (
        message % values if values else message
    )
    env.globals['url_for'] = lambda endpoint, filename: f'/static/{filename}'
    env.globals['menu_card_format_price'] = format_price
    return env


def _render(card, *, screen=False, live=False) -> str:
    name = '_landscape' if screen else '_poster'
    build = build_landscape if screen else build_poster
    template = _environment().get_template(f'common/menu_card/{name}.html')
    return template.render(card=card, layout=build(card), live=live)


def _render_pages(card, *, screen=False) -> list[str]:
    name = '_landscape' if screen else '_poster'
    build = build_landscape_pages if screen else build_poster_pages
    template = _environment().get_template(f'common/menu_card/{name}.html')
    return [
        template.render(
            card=page.card, layout=page.layout, live=True, menu_page=page
        )
        for page in build(card)
    ]


def _card(key):
    return create_card_from_template(key, PartyID('party'), key, _NOW)


def _change_item(card, name, **changes):
    sections = tuple(
        replace(
            section,
            items=tuple(
                replace(item, **changes) if item.name == name else item
                for item in section.items
            ),
        )
        for section in card.sections
    )
    return replace(card, sections=sections)


def _row(out, name) -> str:
    rows = re.findall(r'<li\b.*?</li>', out, re.DOTALL)
    return next(row for row in rows if f'>{name}<' in row)


@pytest.mark.parametrize('screen', [False, True])
@pytest.mark.parametrize('key', list(TEMPLATES))
def test_poster_renders_each_template(key, screen):
    card = _card(key)

    out = _render(card, screen=screen)

    assert f'mc-{card.theme.value}' in out
    assert f'id="mc-arc-{card.id}"' in out
    for section in card.sections:
        for item in section.items:
            row = _row(out, item.name.replace('&', '&amp;'))
            assert f'{format_price(item.price)} EUR' in row
            assert ('<sup>**</sup>' in row) == item.has_deposit
    for code in card.codes:
        assert f'= {code.text}' in out


@pytest.mark.parametrize('screen', [False, True])
def test_hidden_items_and_sections_do_not_appear(screen):
    card = _change_item(_card('cocktails'), 'Woo Woo', hidden=True)
    shots = card.sections[1]
    card = replace(
        card,
        sections=(card.sections[0], replace(shots, hidden=True))
        + card.sections[2:],
    )

    out = _render(card, screen=screen)

    assert 'Woo Woo' not in out
    assert 'Eulenschiss' not in out
    assert 'Shots' not in out


@pytest.mark.parametrize('screen', [False, True])
def test_poster_never_shows_sold_out(screen):
    card = _card('pizza')
    sold_out = _change_item(card, 'Pizza Gyros', sold_out_at=_NOW)
    sold_out = _change_item(sold_out, 'Dressing', sold_out_at=_NOW)

    assert _render(sold_out, screen=screen) == _render(card, screen=screen)


@pytest.mark.parametrize('screen', [False, True])
@pytest.mark.parametrize(
    ('key', 'name'),
    [('catering', 'Wasser 0,5l'), ('pizza', 'Dressing')],
)
def test_screen_shows_sold_out_instead_of_the_price(key, name, screen):
    card = _change_item(_card(key), name, sold_out_at=_NOW, has_deposit=True)

    out = _render(card, screen=screen, live=True)

    row = _row(out, name)
    assert 'mc-sold-out' in row
    assert 'Sold out' in row
    assert 'EUR' not in row
    assert '**' not in row
    assert out.count('mc-sold-out') == 1


@pytest.mark.parametrize('screen', [False, True])
def test_user_text_is_escaped(screen):
    card = _card('pizza')
    evil = '"><script>x</script>'
    pizza, extras = card.sections
    first = replace(
        pizza.items[0],
        name=evil + 'name',
        description=evil + 'description',
        remark=evil + 'vegan',
    )
    pizza = replace(
        pizza,
        title=evil + 'section',
        size_note=evil + 'size',
        deposit_note=evil + 'one / ' + evil + 'two',
        items=(first,) + pizza.items[1:],
    )
    extra = replace(
        extras.items[0], name=evil + 'extra', description=evil + 'more'
    )
    extras = replace(
        extras, title=evil + 'extras', items=(extra,) + extras.items[1:]
    )
    card = replace(
        card,
        title=evil + 'title',
        ribbon_text=evil + 'ribbon',
        notice=evil + 'notice',
        codes=(replace(card.codes[0], text=evil + 'code'),) + card.codes[1:],
        sections=(pizza, extras),
    )

    out = _render(card, screen=screen)

    assert '<script>' not in out
    assert '&lt;script&gt;x&lt;/script&gt;ribbon' in out
    assert '&lt;script&gt;x&lt;/script&gt;two' in out


def test_only_a_vegan_remark_gets_the_vegan_owl():
    card = _change_item(_card('catering'), 'Hot Dog', remark='Scharf')

    out = _render(card)

    assert 'owl_vegan' in _row(out, 'Bockwurst')
    assert 'owl_vegan' not in _row(out, 'Hot Dog')


def test_format_price_is_available_with_nested_mounting():
    for parent_name in 'admin', 'site':
        app = Flask(__name__)
        app.jinja_env.undefined = StrictUndefined
        parent = Blueprint(parent_name, __name__)
        register_blueprints(
            parent, [('services.menu_card.blueprints.common', None)]
        )
        app.register_blueprint(parent)

        with app.app_context():
            out = render_template_string(
                '{{ menu_card_format_price(2) }}'
                '{% include "common/menu_card/_macros.html" %}'
            )

        assert out.strip() == '2,00'


@pytest.mark.parametrize('notice', ['', 'Nur Barzahlung'])
def test_a_split_section_is_filled_up_only_without_a_foot(notice):
    card = _card('catering')
    drinks = card.sections[0]
    odd = replace(drinks, items=drinks.items[:5])

    out = _render(replace(card, sections=(odd,), notice=notice), screen=True)

    assert 'mc-continued' in out
    assert ('mc-col-foot' in out) == bool(notice)
    assert ('mc-filler' in out) == (not notice)


def _css_rule(selector) -> str:
    css = Path('byceps/static/style/menu_card.css').read_text()
    return re.search(rf'^{re.escape(selector)} {{[^}}]*}}', css, re.M)[0]


@pytest.mark.parametrize(
    ('key', 'icon'),
    [
        ('catering', MenuSectionIcon.softdrink),  # wide
        ('pizza', MenuSectionIcon.cocktail),  # compact
    ],
)
def test_heading_with_an_icon_keeps_a_left_margin(key, icon):
    card = _card(key)
    first = replace(card.sections[0], icon=icon)

    out = _render(replace(card, sections=(first,) + card.sections[1:]))

    assert f'mc-head-{icon.value}' in out
    assert '--text-left:110;' in out
    assert (
        'max(calc(var(--u) * 40), calc(var(--u) *'
        ' (var(--text-left) - 10 - var(--icon-space, 0))))'
    ) in _css_rule('.mc.mc-poster .mc-head')


@pytest.mark.parametrize(
    'selector', ['.mc .mc-head h2 span', '.mc .mc-deposit']
)
def test_heading_texts_do_not_wrap(selector):
    assert 'white-space: nowrap;' in _css_rule(selector)


def test_codes_of_extras_have_the_measured_size_on_the_screen():
    rule = _css_rule('.mc-landscape .mc-extras small')

    assert 'font-size: calc(var(--px) * 17);' in rule


@pytest.mark.parametrize('screen', [False, True])
def test_extras_show_their_codes_after_the_name(screen):
    card = _change_item(_card('pizza'), 'Dressing', codes=(3, 4))

    out = _render(card, screen=screen)

    assert '>Dressing</span><small>*3, *4</small>' in _row(out, 'Dressing')
    assert '<small>' not in _row(out, 'Salami/Schinken')


@pytest.mark.parametrize('screen', [False, True])
def test_extras_show_their_owls_after_the_name(screen):
    card = _change_item(
        _card('pizza'), 'Dressing', is_virgin=True, is_vegan=True
    )

    out = _render(card, screen=screen)

    row = _row(out, 'Dressing')
    assert row.index('owl_virgin.webp') < row.index('owl_vegan.webp')
    assert 'owl_' not in _row(out, 'Salami/Schinken')


@pytest.mark.parametrize(
    ('selector', 'width'),
    [
        ('.mc-poster .mc-extra-owls img', 'width: calc(var(--u) * 68);'),
        ('.mc-landscape .mc-extra-owls img', 'width: calc(var(--px) * 30);'),
    ],
)
def test_owls_of_extras_have_the_measured_width(selector, width):
    assert width in _css_rule(selector)


@pytest.mark.parametrize('screen', [False, True])
def test_legend_speaks_of_drinks_only_for_marked_list_entries(screen):
    pizza = _change_item(
        replace(_card('pizza'), legend_for_extras=True),
        'Dressing',
        is_vegan=True,
    )

    assert '<span>Completely vegan</span>' in _render(pizza, screen=screen)
    out = _render(_card('cocktails'), screen=screen)
    assert '<span>This drink is completely vegan</span>' in out


def _long_card():
    card = _card('catering')
    drinks = card.sections[0]
    items = tuple(replace(drinks.items[0], id=n) for n in range(36))
    return replace(card, sections=(replace(drinks, items=items),))


@pytest.mark.parametrize('screen', [False, True])
def test_one_page_has_no_page_number(screen):
    card = _card('catering')

    [out] = _render_pages(card, screen=screen)

    assert out == _render(card, screen=screen, live=True)
    assert 'mc-page-number' not in out
    assert f'href="#mc-arc-{card.id}"' in out


@pytest.mark.parametrize('screen', [False, True])
def test_pages_are_numbered_and_complete_on_their_own(screen):
    card = _long_card()

    pages = _render_pages(card, screen=screen)

    assert len(pages) == 2
    for number, out in enumerate(pages, start=1):
        assert f'>{number}/2</p>' in out
        assert f'aria-label="Page {number} of 2"' in out
        assert '<h1>Catering</h1>' in out
        assert 'Snacks, Drinks &amp; gute Laune!' in out
        for code in card.codes:
            assert f'= {code.text}' in out
    arcs = [re.findall(r'id="(mc-arc-[^"]+)"', out) for out in pages]
    assert arcs == [[f'mc-arc-{card.id}-1'], [f'mc-arc-{card.id}-2']]
    for number, out in enumerate(pages, start=1):
        assert f'href="#mc-arc-{card.id}-{number}"' in out


def test_only_the_poster_keeps_page_breaks_between_sheets():
    css = Path('byceps/static/style/menu_card.css').read_text()

    assert '.mc.mc-poster + .mc.mc-poster { break-before: page; }' in css


@pytest.mark.parametrize('sold_out_at', [None, _NOW])
@pytest.mark.parametrize('key', list(TEMPLATES))
def test_website_page_renders_each_template(key, sold_out_at):
    card = _card(key)
    name = card.sections[0].items[0].name
    card = _change_item(card, name, sold_out_at=sold_out_at)

    out = _render_website_page(card)

    items = [item for section in card.sections for item in section.items]
    assert out.count('<li class="gv-menu-item') == len(items)
    assert ('Sold out' in out) == (sold_out_at is not None)
    assert ('Completely vegan' in out) == any(item.is_vegan for item in items)


def test_website_marks_each_price_of_a_section_with_deposit():
    out = _render_website_page(_card('pizza'))

    assert '** zzgl. 0,50 € Karton-Pfand' in out
    assert '7,50 €**' in out
    assert out.count('€**') == 9
    assert out.count('€</p>') == 5


# fmt: off
@pytest.mark.parametrize(
    ('key', 'marked', 'unmarked'),
    [
        ('catering', 4, 7),  # entries with deposit
        ('pizza',    9, 5),  # a section with deposit
    ],
)
# fmt: on
def test_default_website_page_marks_each_price_with_deposit(
    key, marked, unmarked
):
    out = _render_website_page(_card(key), _DEFAULT_SITE_TEMPLATE_PATH)

    assert out.count('€ **</span>') == marked
    assert out.count('€</span>') == unmarked
    assert not re.search(r'<h3[^>]*>[^<]*\*\*', out)


def _render_website_page(card, path=_SITE_TEMPLATE_PATH) -> str:
    env = _environment()
    env.loader = ChoiceLoader(
        [
            DictLoader({'layout/base.html': '{% block body %}{% endblock %}'}),
            FileSystemLoader([path, _TEMPLATE_PATH]),
        ]
    )

    return env.get_template('site/menu_card/index.html').render(
        menus=[
            {
                'card': card,
                'sections': [
                    {'section': section, 'items': section.items}
                    for section in card.sections
                ],
            }
        ]
    )
