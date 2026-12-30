from base64 import b64decode
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from PIL import Image
import pytest

from byceps.services.menu_card.svg_primitives import (
    baseline,
    BRUSH,
    define_fonts,
    define_picture,
    line,
    picture,
    picture_size,
    SPARTAN,
    SPARTAN_BLACK,
    text,
    text_width,
)


_IMAGE_DIR = (
    Path(__file__).parents[4] / 'byceps' / 'static' / 'menu_card' / 'images'
)

_PICTURE_FILES = {
    'owl_sunglasses': 'owl_sunglasses.webp',
    'owl_vegan': 'owl_vegan.webp',
    'owl_virgin': 'owl_virgin.webp',
    'icon_cocktail': 'icon_cocktail.png',
    'icon_shot': 'icon_shot.png',
    'icon_softdrink': 'icon_softdrink.png',
    'background-blue-small': 'background-blue-small.webp',
    'background-green-small': 'background-green-small.webp',
    'background-red-small': 'background-red-small.webp',
}


def _parse(markup):
    return ET.fromstring(markup)  # noqa: S314


def test_text_is_escaped_and_upper_cased():
    actual = text('<b>&" straße', 1, 2, font=SPARTAN, size=10)

    assert '<b>' not in actual
    assert '&lt;B&gt;&amp;" STRASSE' in actual
    assert _parse(actual).text == '<B>&" STRASSE'


def test_text_drops_characters_that_xml_forbids():
    actual = text('a\x00b\x0bc\ud800d\uffff', 0, 0, font=SPARTAN, size=10)

    assert _parse(actual).text == 'ABCD'


def test_text_attributes():
    actual = _parse(
        text(
            'x',
            -0.001,
            1.005001,
            font=SPARTAN_BLACK,
            size=98,
            spacing=-3.43,
            fill='#ff9d0a',
            opacity=0.45,
            anchor='end',
        )
    )

    assert actual.attrib == {
        'x': '0',
        'y': '1.01',
        'font-family': "'Menu Card Spartan', sans-serif",
        'font-weight': '900',
        'font-size': '98',
        'fill': '#ff9d0a',
        'letter-spacing': '-3.43',
        'opacity': '0.45',
        'text-anchor': 'end',
    }


@pytest.mark.parametrize(
    ('top', 'size', 'line_height', 'font', 'expected'),
    # fmt: off
    [
        (0, 100, 1, BRUSH, 87.5),
        (10, 54, 1.16, SPARTAN, 54.28),
    ],
    # fmt: on
)
def test_baseline(top, size, line_height, font, expected):
    assert baseline(top, size, line_height, font) == pytest.approx(expected)


def test_text_width_counts_spacing_after_each_upper_cased_character():
    # S is 560 wide, and `ß` becomes `SS`.
    assert text_width('ß', SPARTAN, 100, spacing=-2) == pytest.approx(108)


def test_text_width_counts_kerning():
    # Chromium pulls these two letters together.
    separate = text_width('V', SPARTAN, 1000) + text_width('A', SPARTAN, 1000)

    assert text_width('va', SPARTAN, 1000) == pytest.approx(separate - 90)


def test_line_and_picture():
    rect = _parse(line(1, 2, 3.5, 4, fill='#fff', opacity=0.5))
    use = _parse(picture('owl_vegan', 1, 2, 3, 4))

    assert rect.attrib == {
        'x': '1',
        'y': '2',
        'width': '3.5',
        'height': '4',
        'fill': '#fff',
        'opacity': '0.5',
    }
    assert use.attrib == {
        'href': '#owl_vegan',
        'x': '1',
        'y': '2',
        'width': '3',
        'height': '4',
    }


def test_unknown_picture_name_is_rejected():
    with pytest.raises(KeyError):
        define_picture('../fonts/eulenpinsel')


@pytest.mark.parametrize(('name', 'filename'), _PICTURE_FILES.items())
def test_define_picture_embeds_the_file(name, filename):
    symbol = _parse(define_picture(name))
    image = symbol[0]
    data = image.attrib['href'].partition(';base64,')[2]
    width, height = picture_size(name)

    assert symbol.attrib['id'] == name
    assert symbol.attrib['viewBox'] == f'0 0 {width} {height}'
    assert b64decode(data) == (_IMAGE_DIR / filename).read_bytes()
    assert ('preserveAspectRatio' in image.attrib) == (
        name.startswith('background-')
    )


def test_define_fonts():
    actual = define_fonts()

    assert actual.count('@font-face') == 2
    assert "font-family:'Menu Card Brush'" in actual
    assert "font-family:'Menu Card Spartan';font-weight:100 900" in actual
    assert re.findall(r'url\((?!data:font/woff2;base64,)', actual) == []
    _parse(actual)


@pytest.mark.parametrize(('name', 'filename'), _PICTURE_FILES.items())
def test_picture_sizes_match_the_files(name, filename):
    with Image.open(_IMAGE_DIR / filename) as image:
        assert picture_size(name) == image.size


@pytest.mark.parametrize('theme', ['blue', 'green', 'red'])
def test_small_backgrounds(theme):
    path = _IMAGE_DIR / f'background-{theme}-small.webp'

    with Image.open(path) as image:
        width, height = image.size

    assert width == 1654
    assert height == pytest.approx(1654 * 3508 / 2480, abs=0.5)
    assert path.stat().st_size <= 60_000
