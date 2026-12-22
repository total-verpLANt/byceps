"""
tests.integration.blueprints.site.genial_verplant.conftest
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from flask_babel import get_babel
import pytest

from byceps.byceps_app import BycepsApp
from byceps.services.party import party_service
from byceps.services.party.models import Party, PartyID
from byceps.services.site import site_service
from byceps.services.site.models import Site, SiteID

from tests.helpers import create_site, log_in_user


TRANSLATIONS_DIR = Path(__file__).resolve().parents[5] / 'byceps/translations'


def update_site(site_id, **changes):
    site = asdict(site_service.get_site(site_id))
    fields = (
        'title',
        'server_name',
        'party_id',
        'enabled',
        'user_account_creation_enabled',
        'login_enabled',
        'board_id',
        'storefront_id',
        'is_intranet',
        'check_in_on_login',
        'archived',
    )
    site_service.update_site(
        site_id, **({name: site[name] for name in fields} | changes)
    )


def update_party(party, **changes):
    fields = (
        'title',
        'starts_at',
        'ends_at',
        'max_ticket_quantity',
        'ticket_management_enabled',
        'seat_management_enabled',
        'hidden',
        'canceled',
        'archived',
    )
    values = {name: getattr(party, name) for name in fields}
    party_service.update_party(party.id, **(values | changes))


@pytest.fixture(scope='package')
def gv_party(make_party, brand) -> Party:
    return make_party(brand, PartyID('gv-kontur-party'), 'genial verpLANt #37')


@pytest.fixture(scope='package')
def gv_site(gv_party: Party) -> Iterator[Site]:
    """The real on-disk `template_overrides` id, bound to our party."""
    site = create_site(
        SiteID('genial-verplant'),
        gv_party.brand_id,
        server_name='gv-kontur.test',
        party_id=gv_party.id,
    )
    yield site
    site_service.delete_site(site.id)


@pytest.fixture(scope='package')
def german_translations(tmp_path_factory) -> Path:
    """Compile `messages.po` into a temporary catalogue (no `.mo` in the repo)."""
    target = tmp_path_factory.mktemp('gv_kontur_translations')
    for po_path in sorted(TRANSLATIONS_DIR.glob('*/LC_MESSAGES/messages.po')):
        locale = po_path.parent.parent.name
        with po_path.open('rb') as f:
            catalog = read_po(f, locale=locale)
        mo_path = target / locale / 'LC_MESSAGES' / 'messages.mo'
        mo_path.parent.mkdir(parents=True)
        with mo_path.open('wb') as f:
            write_mo(f, catalog)
    return target


@pytest.fixture(scope='package')
def gv_app(
    database, make_site_app, gv_site: Site, german_translations: Path
) -> BycepsApp:
    app = make_site_app(gv_site.server_name, gv_site.id)
    babel = get_babel(app)
    babel.default_directories = [str(german_translations)]
    babel.translation_directories = [str(german_translations)]
    app.babel_instance.domain_instance.cache.clear()
    with app.app_context():
        return app


def _german(client):
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    return client


@pytest.fixture
def anonymous(make_client, gv_app):
    return _german(make_client(gv_app))


@pytest.fixture
def reader(make_user, make_client, gv_app):
    user = make_user()
    log_in_user(user.id)
    return user, _german(make_client(gv_app, user_id=user.id))
