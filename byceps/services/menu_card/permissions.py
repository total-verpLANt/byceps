"""
byceps.services.menu_card.permissions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from flask_babel import lazy_gettext

from byceps.util.authz import register_permissions


register_permissions(
    'menu_card',
    [
        ('administrate', lazy_gettext('Administrate menus')),
    ],
)
