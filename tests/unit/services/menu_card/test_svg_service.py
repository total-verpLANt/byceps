from collections import Counter
from dataclasses import replace
from datetime import datetime
import re
from xml.etree import ElementTree as ET

import pytest

from byceps.services.menu_card.menu_card_layout_service import build_poster
from byceps.services.menu_card.menu_card_page_service import (
    build_poster_pages,
    MenuPage,
)
from byceps.services.menu_card.menu_card_svg_service import (
    get_version,
    render_page,
    SvgLabels,
)
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
)
from byceps.services.menu_card.models import MenuCode
from byceps.services.party.models import PartyID


_NOW = datetime(2026, 1, 1)
_SVG = '{http://www.w3.org/2000/svg}'
_KEYS = ['catering', 'cocktails', 'pizza']
_LABELS = SvgLabels(
    sold_out='Ausverkauft',
    legend='Legende:',
    virgin='Auch alkoholfrei erhältlich – als',
    vegan='Komplett vegan',
    vegan_drink='Dieser Drink ist komplett vegan',
    codes='Zusatzstoffe & Allergene:',
)


def _card(key):
    return create_card_from_template(key, PartyID('party'), key, _NOW)


def _render(card):
    return [render_page(page, _LABELS) for page in build_poster_pages(card)]


def _fill_texts(card, value):
    """Return the card with the value in each text the user can write."""
    sections = tuple(
        replace(
            section,
            title=value,
            size_note=value,
            deposit_note=value,
            items=tuple(
                replace(item, name=value, description=value, remark=value)
                for item in section.items
            ),
        )
        for section in card.sections
    )
    return replace(
        card,
        title=value,
        ribbon_text=value,
        notice=value,
        codes=(MenuCode(code=1, text=value),),
        sections=sections,
    )


@pytest.mark.parametrize('key', _KEYS)
def test_page_is_well_formed_and_self_contained(key):
    for document in _render(_card(key)):
        root = ET.fromstring(document)  # noqa: S314

        ids = {element.get('id') for element in root.iter()}
        for element in root.iter():
            assert element.tag.removeprefix(_SVG) not in {
                'script',
                'foreignObject',
                'a',
            }
            for qualified, value in element.attrib.items():
                name = qualified.rpartition('}')[2]
                assert not name.startswith('on')
                if name == 'href':
                    assert value.startswith(('data:', '#'))
                    if value.startswith('#'):
                        assert value[1:] in ids

        assert all(
            target.startswith(('data:', '#'))
            for target in re.findall(r'url\(([^)]*)\)', document)
        )


@pytest.mark.parametrize('key', _KEYS)
def test_defs_hold_the_used_pictures_only(key):
    for document in _render(_card(key)):
        root = ET.fromstring(document)  # noqa: S314

        defined = {e.get('id') for e in root.iter(f'{_SVG}symbol')}
        used = {e.get('href')[1:] for e in root.iter(f'{_SVG}use')}
        assert defined == used


def test_user_text_cannot_add_elements():
    def count_elements(value):
        card = _fill_texts(_card('pizza'), value)
        page = MenuPage(card=card, layout=build_poster(card), number=1, count=1)
        root = ET.fromstring(render_page(page, _LABELS))  # noqa: S314
        return Counter(element.tag for element in root.iter())

    assert count_elements('"><script>') == count_elements('harmlosabc')


@pytest.mark.parametrize('key', _KEYS)
def test_file_size(key):
    for document in _render(_card(key)):
        assert len(document.encode()) <= 350_000


def test_version_is_at_the_start_of_the_file():
    card = replace(_card('pizza'), revision=7)

    document = _render(card)[0]

    assert get_version(card) == f'1.{card.id}.7'
    assert f' data-version="{get_version(card)}"' in document[:150]


def test_characters_that_xml_forbids_do_not_break_the_file():
    for document in _render(_fill_texts(_card('pizza'), 'A\ufffeB\x0bC')):
        root = ET.fromstring(document)  # noqa: S314
        assert root.findtext(f'{_SVG}title') == 'ABC'
