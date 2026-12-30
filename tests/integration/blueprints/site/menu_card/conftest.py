from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from byceps.services.menu_card import menu_card_image_service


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
