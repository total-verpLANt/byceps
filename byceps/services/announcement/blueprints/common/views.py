"""
byceps.services.announcement.blueprints.common.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from flask import g

from byceps.services.announcement.announcement_form_helpers import (
    build_time_data,
    format_when,
    to_local_input,
)
from byceps.services.party.models import Party
from byceps.util.framework.blueprint import create_blueprint


# Template-only: no routes, shared by the admin and site parents.
blueprint = create_blueprint('announcement_common', __name__)
blueprint.add_app_template_filter(to_local_input, 'to_local_input')


def _find_party() -> Party | None:
    """Return the party of the page; admin views set it themselves."""
    return g.get('announcement_party') or g.get('party')


@blueprint.app_template_global()
def announcement_when(value: datetime, now: datetime) -> str:
    return format_when(value, now, _find_party())


@blueprint.app_template_global()
def announcement_time_data() -> dict[str, str]:
    return build_time_data(_find_party())
