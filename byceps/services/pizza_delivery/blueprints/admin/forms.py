from flask_babel import lazy_gettext
from wtforms import StringField
from wtforms.validators import Optional

from byceps.util.l10n import LocalizedForm


class UpdateEntryForm(LocalizedForm):
    username = StringField(lazy_gettext('Username'), [Optional()])
