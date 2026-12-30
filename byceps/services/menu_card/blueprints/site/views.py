"""
byceps.services.menu_card.blueprints.site.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from flask import abort, g, jsonify, make_response, render_template, url_for
from flask_babel import force_locale

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.menu_card_page_service import (
    build_landscape_pages,
    build_portrait_pages,
)
from byceps.services.menu_card.models import MenuCard
from byceps.util.framework.blueprint import (
    create_blueprint,
    register_blueprints,
)
from byceps.util.framework.templating import templated


blueprint = create_blueprint('menu_card', __name__)
register_blueprints(blueprint, [('services.menu_card.blueprints.common', None)])


# The screens are German, whatever the browser of the device asks for.
_SCREEN_LOCALE = 'de'

_SCREENS = {
    'landscape': ('common/menu_card/_landscape.html', build_landscape_pages),
    'portrait': ('common/menu_card/_poster.html', build_portrait_pages),
}


@blueprint.get('/')
@templated
def index():
    """Show the published menus of the current party."""
    if not g.party:
        abort(404)

    cards = menu_card_service.get_published_cards_for_party(g.party.id)

    return {'menus': [_build_menu(card) for card in cards]}


@blueprint.get('/screens/<slug>/<any(landscape, portrait):orientation>')
def screen(slug, orientation):
    """Show a menu as a stand-alone page for a screen."""
    card = _get_published_card_or_404(slug)

    with force_locale(_SCREEN_LOCALE):
        html = render_template(
            'site/menu_card/screen.html',
            card=card,
            state_url=url_for(
                '.screen_state', slug=card.slug, orientation=orientation
            ),
            **_build_screen_context(card, orientation),
        )

    return _uncached(make_response(html))


@blueprint.get('/screens/<slug>/<any(landscape, portrait):orientation>/state')
def screen_state(slug, orientation):
    """Return the revision and the rendered content of a screen."""
    card = _get_published_card_or_404(slug)
    context = _build_screen_context(card, orientation)

    with force_locale(_SCREEN_LOCALE):
        html = render_template('common/menu_card/_screen_pages.html', **context)

    return _uncached(jsonify(revision=card.revision, html=html))


def _build_menu(card: MenuCard) -> dict:
    """Return the menu with its visible sections and entries only."""
    sections = []
    for section in card.sections:
        items = [item for item in section.items if not item.hidden]
        if items and not section.hidden:
            sections.append({'section': section, 'items': items})

    return {'card': card, 'sections': sections}


def _build_screen_context(card: MenuCard, orientation: str) -> dict:
    content_template, build_pages = _SCREENS[orientation]

    return {
        'pages': build_pages(card),
        'live': True,
        'size': 'mc-screen-portrait',
        'content_template': content_template,
    }


def _get_published_card_or_404(slug: str) -> MenuCard:
    """Return the published menu of the current site's party."""
    if not g.party:
        abort(404)

    card = menu_card_service.find_published_card(g.party.id, slug)
    if card is None:
        abort(404)

    return card


def _uncached(response):
    response.headers['Cache-Control'] = 'no-store'
    return response
