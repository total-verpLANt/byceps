"""
byceps.services.menu_card.menu_card_svg_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Draw a page of a menu as a self-contained SVG image.
"""

import re
from xml.sax.saxutils import escape, quoteattr

from .menu_card_page_service import MenuPage
from .models import MenuCard
from .svg_body import draw_body
from .svg_frame import draw_frame
from .svg_primitives import (
    define_fonts,
    define_picture,
    remove_forbidden_characters,
    SvgLabels,
)


SVG_VERSION = 1  # increase it when the drawing changes

# User text is escaped, so it cannot look like the start of an element.
_USED_PICTURE = re.compile('<use href="#([^"]+)"')


def get_version(card: MenuCard) -> str:
    """Return a value that changes whenever the image of a card changes."""
    return f'{SVG_VERSION}.{card.id}.{card.revision}'


def render_page(page: MenuPage, labels: SvgLabels) -> str:
    """Return the SVG document of a page."""
    parts = draw_frame(page, labels) + draw_body(page, labels)
    pictures = ''.join(
        define_picture(name)
        for name in sorted(set(_USED_PICTURE.findall(parts)))
    )
    title = escape(remove_forbidden_characters(page.card.title))

    return (
        '<svg xmlns="http://www.w3.org/2000/svg"'
        f' data-version={quoteattr(get_version(page.card))}'
        ' width="1240" height="1754" viewBox="0 0 2480 3508" role="img">'
        f'<title>{title}</title>'
        f'<defs>{define_fonts()}{pictures}</defs>'
        f'{parts}</svg>'
    )
