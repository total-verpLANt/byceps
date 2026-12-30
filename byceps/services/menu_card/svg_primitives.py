"""
byceps.services.menu_card.svg_primitives
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The SVG elements of a menu image, with fonts and pictures embedded.
"""

from base64 import b64encode
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from xml.sax.saxutils import escape, quoteattr

from .font_kerning import (
    BRUSH_KERNING,
    measure_kerning,
    SPARTAN_BLACK_KERNING,
    SPARTAN_KERNING,
)
from .font_metrics import (
    BRUSH_WIDTHS,
    measure,
    SPARTAN_BLACK_WIDTHS,
    SPARTAN_WIDTHS,
)


_STATIC_DIR = Path(__file__).parents[2] / 'static' / 'menu_card'

_XML_FORBIDDEN = re.compile(
    '[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]'
)


@dataclass(frozen=True, kw_only=True)
class SvgLabels:
    sold_out: str
    legend: str
    virgin: str
    vegan: str
    vegan_drink: str
    codes: str


@dataclass(frozen=True, kw_only=True)
class Font:
    family: str
    weight: int
    ascent: float
    descent: float
    widths: Mapping[str, int]
    kerning: Mapping[str, int]


BRUSH = Font(
    family='Menu Card Brush',
    weight=400,
    ascent=1.0,
    descent=0.25,
    widths=BRUSH_WIDTHS,
    kerning=BRUSH_KERNING,
)
SPARTAN = Font(
    family='Menu Card Spartan',
    weight=700,
    ascent=0.7,
    descent=0.22,
    widths=SPARTAN_WIDTHS,
    kerning=SPARTAN_KERNING,
)
SPARTAN_BLACK = Font(
    family='Menu Card Spartan',
    weight=900,
    ascent=0.7,
    descent=0.22,
    widths=SPARTAN_BLACK_WIDTHS,
    kerning=SPARTAN_BLACK_KERNING,
)


@dataclass(frozen=True, kw_only=True)
class _Picture:
    filename: str
    size: tuple[int, int]
    stretched: bool = False


_PICTURES = {
    'owl_sunglasses': _Picture(
        filename='owl_sunglasses.webp', size=(981, 1000)
    ),
    'owl_vegan': _Picture(filename='owl_vegan.webp', size=(338, 420)),
    'owl_virgin': _Picture(filename='owl_virgin.webp', size=(394, 420)),
    'icon_cocktail': _Picture(filename='icon_cocktail.png', size=(97, 159)),
    'icon_shot': _Picture(filename='icon_shot.png', size=(108, 117)),
    'icon_softdrink': _Picture(filename='icon_softdrink.png', size=(170, 192)),
} | {
    f'background-{theme}-small': _Picture(
        filename=f'background-{theme}-small.webp',
        size=(1654, 2340),
        stretched=True,
    )
    for theme in ('blue', 'green', 'red')
}


def remove_forbidden_characters(content: str) -> str:
    """Remove the characters that XML 1.0 does not allow."""
    return _XML_FORBIDDEN.sub('', content)


def baseline(top: float, size: float, line_height: float, font: Font) -> float:
    """Return the baseline of a line, placed as CSS places it."""
    half_leading = (line_height - font.ascent - font.descent) * size / 2
    return top + half_leading + font.ascent * size


def text_width(text: str, font: Font, size: float, spacing: float = 0) -> float:
    """Return the width of the upper-cased text."""
    cleaned = remove_forbidden_characters(text)
    units = measure(cleaned, font.widths)
    units += measure_kerning(cleaned, font.kerning)
    return units * size / 1000 + spacing * len(cleaned.upper())


def text(
    content: str,
    x: float,
    y: float,
    *,
    font: Font,
    size: float,
    spacing: float = 0,
    fill: str = '#fff',
    opacity: float = 1,
    anchor: str = 'start',
) -> str:
    """Return a text element in upper case, `y` being its baseline."""
    family = f"'{font.family}', sans-serif"
    if font.family == BRUSH.family:
        family = f"'{font.family}', '{SPARTAN.family}', sans-serif"

    attributes = [
        f'x="{_number(x)}"',
        f'y="{_number(y)}"',
        f'font-family={quoteattr(family)}',
        f'font-weight="{font.weight}"',
        f'font-size="{_number(size)}"',
        f'fill={quoteattr(fill)}',
    ]
    if spacing:
        attributes.append(f'letter-spacing="{_number(spacing)}"')
    if opacity != 1:
        attributes.append(f'opacity="{_number(opacity)}"')
    if anchor != 'start':
        attributes.append(f'text-anchor={quoteattr(anchor)}')

    escaped = escape(remove_forbidden_characters(content).upper())
    return f'<text {" ".join(attributes)}>{escaped}</text>'


def line(
    x: float,
    y: float,
    width: float,
    thickness: float,
    *,
    fill: str,
    opacity: float = 1,
) -> str:
    """Return a horizontal line, `y` being its top."""
    opacity_attribute = f' opacity="{_number(opacity)}"' if opacity != 1 else ''
    return (
        f'<rect x="{_number(x)}" y="{_number(y)}" width="{_number(width)}"'
        f' height="{_number(thickness)}" fill={quoteattr(fill)}'
        f'{opacity_attribute}/>'
    )


def picture(name: str, x: float, y: float, width: float, height: float) -> str:
    """Return a use of a picture, which `define_picture` has to define."""
    _PICTURES[name]  # reject unknown names
    return (
        f'<use href="#{name}" x="{_number(x)}" y="{_number(y)}"'
        f' width="{_number(width)}" height="{_number(height)}"/>'
    )


def define_picture(name: str) -> str:
    """Return the symbol that holds a picture."""
    found = _PICTURES[name]
    width, height = found.size
    mime_type = f'image/{Path(found.filename).suffix[1:]}'
    data = _read_base64(f'images/{found.filename}')
    ratio = ' preserveAspectRatio="none"' if found.stretched else ''
    return (
        f'<symbol id="{name}" viewBox="0 0 {width} {height}"{ratio}>'
        f'<image width="{width}" height="{height}"{ratio}'
        f' href="data:{mime_type};base64,{data}"/></symbol>'
    )


def define_fonts() -> str:
    """Return the style element that holds both fonts."""
    brush = _read_base64('fonts/eulenpinsel.woff2')
    spartan = _read_base64('fonts/league-spartan.woff2')
    return (
        '<style>'
        f"@font-face{{font-family:'{BRUSH.family}';"
        f"src:url(data:font/woff2;base64,{brush}) format('woff2');}}"
        f"@font-face{{font-family:'{SPARTAN.family}';font-weight:100 900;"
        f"src:url(data:font/woff2;base64,{spartan}) format('woff2');}}"
        '</style>'
    )


def picture_size(name: str) -> tuple[int, int]:
    """Return the width and height of a picture in pixels."""
    return _PICTURES[name].size


@lru_cache
def _read_base64(path: str) -> str:
    return b64encode((_STATIC_DIR / path).read_bytes()).decode('ascii')


def _number(value: float) -> str:
    formatted = f'{value:.2f}'.rstrip('0').rstrip('.')
    return '0' if formatted == '-0' else formatted
