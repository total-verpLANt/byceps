"""
byceps.services.menu_card.blueprints.admin.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
from uuid import UUID

from flask import abort, request, url_for
from flask_babel import (
    format_date,
    format_time,
    gettext,
    to_user_timezone,
)

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.menu_card_image_service import (
    find_remaining_paths,
)
from byceps.services.menu_card.menu_card_templates import TEMPLATES
from byceps.services.menu_card.models import (
    MenuCard,
    MenuCardID,
    MenuItem,
    MenuSectionIcon,
)
from byceps.services.more.blueprints.admin import item_service
from byceps.services.more.blueprints.admin.item_service import MoreItem
from byceps.services.party import party_service
from byceps.services.party.models import Party, PartyID
from byceps.services.site import site_service
from byceps.util.framework.blueprint import (
    create_blueprint,
    register_blueprints,
)
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.framework.templating import templated
from byceps.util.result import Err, Ok
from byceps.util.views import permission_required, redirect_to


blueprint = create_blueprint('menu_card_admin', __name__)
register_blueprints(blueprint, [('services.menu_card.blueprints.common', None)])


# --- Monkey-patch "More" party items to include Menus ---
if not getattr(item_service.get_party_items, '_menu_card_patched', False):
    _original_get_party_items = item_service.get_party_items

    def _get_party_items_with_menu_cards(party):
        items = _original_get_party_items(party)
        items.append(
            MoreItem(
                label=gettext('Menu cards'),
                icon='catalog',
                url=url_for(
                    'menu_card_admin.index_for_party', party_id=party.id
                ),
                required_permission='menu_card.administrate',
            )
        )
        return items

    _get_party_items_with_menu_cards._menu_card_patched = True
    item_service.get_party_items = _get_party_items_with_menu_cards


@blueprint.get('/parties/<party_id>')
@permission_required('menu_card.administrate')
@templated
def index_for_party(
    party_id,
    new_title='',
    new_template='',
    new_error=None,
    copy_source_id=None,
    copy_card_ids=None,
    copy_error=None,
    open_dialog=None,
):
    """List the menus of that party."""
    party = _get_party_or_404(party_id)

    if open_dialog is None:
        open_dialog = request.args.get('dialog')

    cards = menu_card_service.get_cards_for_party(party.id)

    sources = menu_card_service.get_copy_sources(party)
    wanted_source_id = copy_source_id or request.args.get('source')
    source = next(
        (other for other in sources if other.id == wanted_source_id),
        sources[0] if sources else None,
    )
    source_cards = (
        menu_card_service.get_cards_for_party(source.id) if source else []
    )
    if copy_card_ids is None:
        copy_card_ids = {str(card.id) for card in source_cards}

    delete_id = request.args.get('delete')
    menus = _get_menus_to_report(party.id)

    return {
        'party': party,
        'cards': [_build_row(card) for card in cards],
        'menus': menus,
        'server_name': _find_server_name(party),
        'templates': [
            (
                key,
                gettext(
                    '%(title)s · %(count)s entries',
                    title=template.title,
                    count=sum(len(s.items) for s in template.sections),
                ),
            )
            for key, template in TEMPLATES.items()
        ],
        'open_dialog': open_dialog,
        'new_title': new_title,
        'new_template': new_template,
        'new_error': new_error,
        'sources': sources,
        'source': source,
        'source_cards': source_cards,
        'copy_card_ids': copy_card_ids,
        'copy_error': copy_error,
        'card_to_delete': next(
            (card for card in cards if str(card.id) == delete_id), None
        ),
    }


@blueprint.post('/parties/<party_id>')
@permission_required('menu_card.administrate')
def create(party_id):
    """Create a menu, empty or from a template."""
    party = _get_party_or_404(party_id)

    title = request.form.get('title', '')
    template_key = request.form.get('template', '')

    match menu_card_service.create_card(party.id, title, template_key or None):
        case Ok(card):
            flash_success(gettext('The menu has been created.'))
            return redirect_to('.edit', card_id=card.id)
        case Err(error):
            return index_for_party(
                party.id,
                new_title=title,
                new_template=template_key,
                new_error=gettext(error),
                open_dialog='new',
            )


@blueprint.post('/parties/<party_id>/copy')
@permission_required('menu_card.administrate')
def copy(party_id):
    """Copy menus of an earlier party."""
    party = _get_party_or_404(party_id)

    source_id = request.form.get('source_party_id', '')
    card_ids = request.form.getlist('card_id')

    # Only offered parties reach the database.
    sources = menu_card_service.get_copy_sources(party)
    if source_id not in {source.id for source in sources}:
        result = Err(menu_card_service.OTHER_BRAND_ERROR)
    else:
        parsed_ids = [_parse_card_id(value) for value in card_ids]
        if None in parsed_ids:
            result = Err(menu_card_service.FOREIGN_CARD_ERROR)
        else:
            result = menu_card_service.copy_cards(
                PartyID(source_id), parsed_ids, party.id
            )

    match result:
        case Ok(_):
            flash_success(gettext('The menus have been copied.'))
            return redirect_to('.index_for_party', party_id=party.id)
        case Err(error):
            return index_for_party(
                party.id,
                copy_source_id=source_id,
                copy_card_ids=set(card_ids),
                copy_error=gettext(error),
                open_dialog='copy',
            )


@blueprint.post('/<uuid:card_id>/publish')
@permission_required('menu_card.administrate')
def publish(card_id):
    """Publish a menu."""
    card = _get_card_or_404(card_id)

    match menu_card_service.set_published(card.id, True):
        case Ok(_):
            flash_success(gettext('The menu has been published.'))
        case Err(error):
            flash_error(gettext(error))

    return _redirect_after_publishing(card)


@blueprint.post('/<uuid:card_id>/unpublish')
@permission_required('menu_card.administrate')
def unpublish(card_id):
    """Take a menu back to draft."""
    card = _get_card_or_404(card_id)

    match menu_card_service.set_published(card.id, False):
        case Ok(_):
            flash_success(gettext('The menu is a draft again.'))
            _report_remaining_images(card)
        case Err(error):
            flash_error(gettext(error))

    return _redirect_after_publishing(card)


@blueprint.post('/<uuid:card_id>/delete')
@permission_required('menu_card.administrate')
def delete(card_id):
    """Delete a menu."""
    card = _get_card_or_404(card_id)

    match menu_card_service.delete_card(card.id):
        case Ok(_):
            flash_success(gettext('The menu has been deleted.'))
            _report_remaining_images(card)
        case Err(error):
            flash_error(gettext(error))

    return redirect_to('.index_for_party', party_id=card.party_id)


def _report_remaining_images(card: MenuCard) -> None:
    """Name the image files that are still public, as nothing else does."""
    if paths := find_remaining_paths(card.party_id, card.slug):
        flash_error(
            gettext(
                'The image could not be removed and is still public. Delete'
                ' these files on the server by hand: %(files)s',
                files=', '.join(paths),
            )
        )


def _build_row(card: MenuCard) -> dict:
    items = [item for section in card.sections for item in section.items]

    return {
        'card': card,
        'icon': _choose_icon(card),
        'item_count': len(items),
        'sold_out_count': sum(item.sold_out_at is not None for item in items),
        'changed': _describe_last_change(card),
    }


def _choose_icon(card: MenuCard) -> str:
    """Return the name of the icon that fits the kind of menu."""
    if 'pizza' in card.slug:
        return 'pizza'

    glasses = set(MenuSectionIcon)
    if any(section.icon in glasses for section in card.sections):
        return 'drink'

    if any(word in card.slug for word in ('catering', 'snack', 'kaffee')):
        return 'cup'

    return 'list'


def _describe_last_change(card: MenuCard) -> str:
    changed_at = to_user_timezone(card.updated_at)
    age = to_user_timezone(datetime.utcnow()).date() - changed_at.date()
    time = format_time(card.updated_at, 'short')

    if age == timedelta(0):
        return gettext('Changed today at %(time)s', time=time)

    if age == timedelta(days=1):
        return gettext('Changed yesterday at %(time)s', time=time)

    return gettext(
        'Changed on %(date)s', date=format_date(card.updated_at, 'medium')
    )


def _get_menus_to_report(
    party_id: PartyID,
) -> list[tuple[MenuCard, list[MenuItem]]]:
    """Return the published menus with their visible entries."""
    cards = menu_card_service.get_published_cards_for_party(party_id)
    menus = [(card, _get_visible_items(card)) for card in cards]
    return [(card, items) for card, items in menus if items]


def _get_visible_items(card: MenuCard) -> list[MenuItem]:
    return [
        item
        for section in card.sections
        if not section.hidden
        for item in section.items
        if not item.hidden
    ]


def _find_server_name(party: Party) -> str | None:
    """Return the first host name of the sites that serve this party."""
    return min(
        (
            site.server_name
            for site in site_service.get_sites_for_brand(party.brand_id)
            if site.party_id == party.id
        ),
        default=None,
    )


def _redirect_after_publishing(card: MenuCard):
    if request.form.get('back') == 'list':
        return redirect_to('.index_for_party', party_id=card.party_id)

    return redirect_to('.edit', card_id=card.id)


def _parse_card_id(value: str) -> MenuCardID | None:
    try:
        return MenuCardID(UUID(value))
    except ValueError:
        return None


def _get_party_or_404(party_id) -> Party:
    # PostgreSQL rejects NUL characters with an error.
    if '\x00' in party_id:
        abort(404)

    party = party_service.find_party(PartyID(party_id))
    if party is None:
        abort(404)
    return party


def _get_card_or_404(card_id) -> MenuCard:
    card = menu_card_service.find_card(MenuCardID(card_id))
    if card is None:
        abort(404)
    return card


# Register the routes of the further view modules on the shared blueprint.
from . import editor_views, sold_out_views  # noqa: E402, F401
