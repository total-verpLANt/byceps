"""
tests.unit.services.announcement.test_display_name_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from types import SimpleNamespace

import pytest

from byceps.services.announcement import display_name_service as service
from byceps.services.announcement.display_name_service import NameKey


PARTY = SimpleNamespace(id='party-1', brand_id='brand-1')
SITE_ID = 'site-1'
USER_ID = 'user-1'


@pytest.fixture
def settings(monkeypatch):
    """Back the party, brand and site settings with one dictionary."""
    store: dict[tuple[str, str], str] = {}

    for module in (
        service.party_setting_service,
        service.brand_setting_service,
        service.site_setting_service,
    ):
        monkeypatch.setattr(
            module,
            'find_setting_value',
            lambda owner, name: store.get((owner, name)),
        )

    monkeypatch.setattr(
        service.party_setting_service,
        'create_or_update_setting',
        lambda owner, name, value: store.update({(owner, name): value}),
    )
    monkeypatch.setattr(
        service.party_setting_service,
        'remove_setting',
        lambda owner, name: store.pop((owner, name), None),
    )
    monkeypatch.setattr(
        service.announcement_log_service,
        'log_change',
        lambda *args, **kwargs: None,
    )

    return store


def set_name(key, value, locale='de', initiator_id=USER_ID):
    return service.set_name(
        PARTY.id, key, locale, value, initiator_id=initiator_id
    )


def resolve(key, locale='de', site_id=SITE_ID):
    return service.resolve_name(key, locale, PARTY, site_id)


# fmt: off
@pytest.mark.parametrize(
    ('key', 'fallback_owner', 'ignored_owner', 'builtin'),
    [
        (NameKey.guest_heading,    SITE_ID,        PARTY.brand_id, 'Vor Ort'),
        (NameKey.guest_navigation, SITE_ID,        PARTY.brand_id, 'Vor Ort'),
        (NameKey.onsite_admin,     PARTY.brand_id, SITE_ID,        'Vor Ort'),
        (NameKey.projector_admin,  PARTY.brand_id, SITE_ID,        'Beamer-Shows'),
    ],
)
# fmt: on
def test_resolution_order(
    settings, key, fallback_owner, ignored_owner, builtin
):
    name = f'display_name.{key.value}.de'

    settings[ignored_owner, name] = 'Ignored'
    assert resolve(key) == builtin

    settings[fallback_owner, name] = 'Fallback'
    assert resolve(key) == 'Fallback'

    assert set_name(key, 'Party').is_ok()
    assert resolve(key) == 'Party'


@pytest.mark.parametrize(
    ('locale', 'expected'),
    [('en', 'Projector Shows'), ('fr', 'Projector Shows')],
)
def test_builtin_text_by_locale(settings, locale, expected):
    assert resolve(NameKey.projector_admin, locale) == expected


@pytest.mark.parametrize('blank', ['', '  \t '])
def test_blank_value_inherits(settings, blank):
    name = 'display_name.guest_heading.de'
    settings[SITE_ID, name] = 'Site'
    set_name(NameKey.guest_heading, 'Party')

    assert set_name(NameKey.guest_heading, blank).is_ok()

    assert (PARTY.id, name) not in settings
    assert resolve(NameKey.guest_heading) == 'Site'


def test_browser_title_follows_the_heading(settings):
    assert resolve(NameKey.browser_title) == 'Vor Ort'

    settings[SITE_ID, 'display_name.guest_heading.de'] = 'Site heading'
    assert resolve(NameKey.browser_title) == 'Site heading'

    set_name(NameKey.guest_heading, 'Halle')
    assert resolve(NameKey.browser_title) == 'Halle'

    settings[SITE_ID, 'display_name.browser_title.de'] = 'Site title'
    assert resolve(NameKey.browser_title) == 'Site title'


def test_name_length_limit(settings):
    assert set_name(NameKey.guest_heading, ' ' + 'x' * 40 + ' ').is_ok()

    result = set_name(NameKey.guest_heading, 'y' * 41)

    assert result.unwrap_err() == service.NAME_TOO_LONG_ERROR
    assert resolve(NameKey.guest_heading) == 'x' * 40
