"""
byceps.services.menu_card.blueprints.admin.sold_out_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from flask import abort, request

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.models import MenuItemID
from byceps.util.framework.templating import templated
from byceps.util.result import Err, Ok
from byceps.util.views import permission_required, redirect_to

from .views import _get_menus_to_report, _get_party_or_404, blueprint


@blueprint.get('/parties/<party_id>/sold-out')
@permission_required('menu_card.administrate')
@templated
def sold_out(party_id):
    """Show the page to report sold-out entries."""
    party = _get_party_or_404(party_id)

    return {
        'party': party,
        'menus': _get_menus_to_report(party.id),
    }


@blueprint.post('/items/<uuid:item_id>/sold-out')
@permission_required('menu_card.administrate')
def set_sold_out(item_id):
    """Report an entry as sold out."""
    return _change_availability(MenuItemID(item_id), True)


@blueprint.post('/items/<uuid:item_id>/available')
@permission_required('menu_card.administrate')
def set_available(item_id):
    """Report an entry as available again."""
    return _change_availability(MenuItemID(item_id), False)


def _change_availability(item_id: MenuItemID, sold_out: bool):
    match menu_card_service.set_sold_out(item_id, sold_out):
        case Ok(card):
            anchor = f'item-{item_id}'
            # Only fixed targets, so that `next` cannot redirect elsewhere.
            match request.form.get('next'):
                case 'editor':
                    return redirect_to('.edit', card_id=card.id, _anchor=anchor)
                case 'list':
                    return redirect_to(
                        '.index_for_party',
                        party_id=card.party_id,
                        dialog='sold-out',
                    )
                case _:
                    return redirect_to(
                        '.sold_out', party_id=card.party_id, _anchor=anchor
                    )
        case Err(_):
            # The entry or its menu is gone.
            abort(404)
