"""
byceps.services.projector.permissions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from flask_babel import lazy_gettext

from byceps.util.authz import register_permissions


register_permissions(
    'projector',
    [
        ('view', lazy_gettext('View projector shows')),
        ('manage', lazy_gettext('Manage projector shows')),
    ],
)
