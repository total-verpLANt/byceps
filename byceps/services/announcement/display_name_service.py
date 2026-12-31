"""
byceps.services.announcement.display_name_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime
from enum import Enum

from byceps.database import db
from byceps.services.brand import brand_setting_service
from byceps.services.party import party_setting_service
from byceps.services.party.models import Party, PartyID
from byceps.services.site import site_setting_service
from byceps.services.site.models import SiteID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result

from . import announcement_domain_service as rules, announcement_log_service
from .models import LoggedName, Origin


MAX_NAME_LENGTH = 40

NAME_TOO_LONG_ERROR = 'The name must not be longer than 40 characters.'


class NameKey(Enum):
    onsite_admin = 'onsite_admin'
    projector_admin = 'projector_admin'
    guest_navigation = 'guest_navigation'
    guest_heading = 'guest_heading'
    browser_title = 'browser_title'


_ADMIN_KEYS = frozenset({NameKey.onsite_admin, NameKey.projector_admin})

_BUILTIN_NAMES = {
    'de': {
        NameKey.onsite_admin: 'Vor Ort',
        NameKey.projector_admin: 'Beamer-Shows',
        NameKey.guest_navigation: 'Vor Ort',
        NameKey.guest_heading: 'Vor Ort',
    },
    'en': {
        NameKey.onsite_admin: 'On Site',
        NameKey.projector_admin: 'Projector Shows',
        NameKey.guest_navigation: 'On Site',
        NameKey.guest_heading: 'On Site',
    },
}


def resolve_name(
    key: NameKey, locale: str, party: Party, site_id: SiteID | None = None
) -> str:
    """Return the party's name, else the site's or brand's, else the built-in."""
    setting_name = _get_setting_name(key, locale)

    value = party_setting_service.find_setting_value(party.id, setting_name)
    if not value:
        if key in _ADMIN_KEYS:
            value = brand_setting_service.find_setting_value(
                party.brand_id, setting_name
            )
        elif site_id is not None:
            value = site_setting_service.find_setting_value(
                site_id, setting_name
            )

    if value:
        return value

    if key is NameKey.browser_title:
        return resolve_name(NameKey.guest_heading, locale, party, site_id)

    return _BUILTIN_NAMES.get(locale, _BUILTIN_NAMES['en'])[key]


def set_name(
    party_id: PartyID,
    key: NameKey,
    locale: str,
    value: str,
    *,
    initiator_id: UserID,
) -> Result[None, str]:
    """Set the party's name, or remove it if blank."""
    value = value.strip()
    if len(value) > MAX_NAME_LENGTH:
        return Err(NAME_TOO_LONG_ERROR)
    if rules.has_forbidden_character(value):
        return Err(rules.FORBIDDEN_CHARACTER_ERROR)

    setting_name = _get_setting_name(key, locale)
    old_value = (
        party_setting_service.find_setting_value(party_id, setting_name) or ''
    )
    if value == old_value:
        return Ok(None)

    before = LoggedName(
        party_id=party_id,
        name_key=key.value,
        locale=locale,
        value=old_value,
    )
    try:
        # The setting service commits, which writes the entry too.
        announcement_log_service.log_change(
            before,
            replace(before, value=value),
            'name-changed' if value else 'name-removed',
            Origin.onsite,
            initiator_id,
            datetime.utcnow(),
            subject_fields=('name_key', 'locale'),
        )
        if value:
            party_setting_service.create_or_update_setting(
                party_id, setting_name, value
            )
        else:
            party_setting_service.remove_setting(party_id, setting_name)
    except Exception:
        db.session.rollback()
        raise

    return Ok(None)


def _get_setting_name(key: NameKey, locale: str) -> str:
    return f'display_name.{key.value}.{locale}'
