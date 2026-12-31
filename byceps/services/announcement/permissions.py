"""
byceps.services.announcement.permissions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from flask_babel import lazy_gettext

from byceps.util.authz import register_permissions


register_permissions(
    'announcement',
    [
        ('publish', lazy_gettext('Publish announcements')),
        ('view_log', lazy_gettext('View the announcement log')),
        ('purge_texts', lazy_gettext('Delete all announcement texts')),
    ],
)
