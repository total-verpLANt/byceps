"""
byceps.services.onsite.permissions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from flask_babel import lazy_gettext

from byceps.util.authz import register_permissions


register_permissions(
    'onsite',
    [
        ('view', lazy_gettext('View on-site page')),
        ('manage', lazy_gettext('Manage on-site page')),
    ],
)
