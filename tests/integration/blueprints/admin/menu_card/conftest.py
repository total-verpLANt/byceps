from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from byceps.services.menu_card import (
    menu_card_image_service,
    menu_card_service,
)

from tests.helpers import create_site, generate_token, log_in_user


@pytest.fixture(scope='package')
def menu_admin(make_admin):
    admin = make_admin({'admin.access', 'menu_card.administrate'})
    log_in_user(admin.id)
    return admin


@pytest.fixture(scope='package')
def menu_admin_client(make_client, admin_app, menu_admin):
    return make_client(admin_app, user_id=menu_admin.id)


@pytest.fixture()
def menu_brand(make_brand):
    return make_brand()


@pytest.fixture()
def menu_party(make_party, menu_brand):
    return make_party(menu_brand)


@pytest.fixture()
def make_site_for(admin_app):
    def _wrapper(party):
        site_id = generate_token()
        return create_site(
            site_id,
            party.brand_id,
            server_name=f'{site_id}.acmecon.test',
            party_id=party.id,
        )

    return _wrapper


@pytest.fixture()
def make_card(admin_app):
    def _wrapper(party, title='Bar', template_key=None):
        return menu_card_service.create_card(
            party.id, title, template_key
        ).unwrap()

    return _wrapper


@pytest.fixture(autouse=True)
def menu_image_dir(monkeypatch):
    """Keep the menu images of a test out of the shared data directory."""
    with TemporaryDirectory() as directory:

        def get_image_dir(party_id):
            return Path(directory) / party_id / 'menus'

        monkeypatch.setattr(
            menu_card_image_service, 'get_image_dir', get_image_dir
        )
        yield get_image_dir
