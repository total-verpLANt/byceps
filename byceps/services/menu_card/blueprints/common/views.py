"""
byceps.services.menu_card.blueprints.common.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from byceps.services.menu_card.menu_card_domain_service import format_price
from byceps.util.framework.blueprint import create_blueprint


# Template-only: no routes, shared by the admin and site parents.
blueprint = create_blueprint('menu_card_common', __name__)

blueprint.add_app_template_global(format_price, 'menu_card_format_price')
