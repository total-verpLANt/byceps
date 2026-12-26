"""
tests.integration.services.lan_tournament.test_tournament_template_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, UTC
from unittest.mock import patch

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_image_repository,
    tournament_image_service,
    tournament_template_service,
)
from byceps.services.lan_tournament.dbmodels.tournament_image import (
    DbTournamentImage,
)
from byceps.services.lan_tournament.dbmodels.tournament_template import (
    DbTournamentTemplate,
)
from byceps.services.lan_tournament.models.tournament_image import (
    TournamentImage,
    TournamentImageID,
)
from byceps.util.image.image_type import ImageType
from byceps.util.uuid import generate_uuid7


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand()


@pytest.fixture(scope='module')
def other_brand(make_brand):
    return make_brand()


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand)


@pytest.fixture(scope='module')
def other_party(make_party, other_brand):
    return make_party(other_brand)


@pytest.fixture(scope='module')
def user(make_user):
    return make_user()


@pytest.fixture(autouse=True)
def clean_up(party, other_party, brand, other_brand):
    yield
    db.session.rollback()
    db.session.execute(
        DbTournamentTemplate.__table__.delete().where(
            DbTournamentTemplate.brand_id.in_([brand.id, other_brand.id])
        )
    )
    db.session.execute(
        DbTournamentImage.__table__.delete().where(
            DbTournamentImage.party_id.in_([party.id, other_party.id])
        )
    )
    db.session.commit()


def _image(party, user) -> TournamentImage:
    image_id = TournamentImageID(generate_uuid7())
    image = TournamentImage(
        id=image_id,
        party_id=party.id,
        creator_id=user.id,
        created_at=datetime.now(UTC),
        filename=f'{image_id}.png',
        image_type=ImageType.png,
        width=1,
        height=1,
        byte_size=1,
    )
    tournament_image_repository.create_image(image)
    db.session.commit()
    return image


def _create(brand, user, name='Cup', values=None, image_id=None):
    return tournament_template_service.create_template(
        brand.id, name, values or {'name': name}, image_id, user.id
    )


def test_template_is_stored_without_schedule(brand, user):
    values = {'name': 'Cup', 'start_time': '2026-01-01T10:00', 'x': 'y'}

    template = _create(brand, user, ' Cup ', values).unwrap()

    found = tournament_template_service.find_template(template.id)
    assert found.name == 'Cup'
    assert found.form_values == {'name': 'Cup'}
    assert template.id in {
        t.id for t in tournament_template_service.get_templates()
    }


@pytest.mark.parametrize('name', ['', '  ', 'x' * 81, 'a\x00b'])
def test_bad_name_is_refused(brand, user, name):
    assert _create(brand, user, name).is_err()


def test_templates_are_shared_by_all_brands(brand, other_brand, user):
    service = tournament_template_service
    own = _create(brand, user).unwrap()
    other = _create(other_brand, user).unwrap()

    assert {own.id, other.id} <= {t.id for t in service.get_templates()}
    assert service.count_templates() == len(service.get_templates())
    assert service.find_template(other.id) is not None
    assert service.delete_template(other.id, user.id).is_ok()
    assert service.delete_template(other.id, user.id).is_err()
    assert service.find_template(other.id) is None


def test_template_limit_per_brand(brand, other_brand, user):
    with patch.object(
        tournament_template_service, 'MAX_TEMPLATES_PER_BRAND', 2
    ):
        assert _create(brand, user).is_ok()
        assert _create(brand, user).is_ok()
        assert _create(brand, user).unwrap_err() == (
            'The maximum number of templates has been reached.'
        )
        assert _create(other_brand, user).is_ok()


def test_image_of_foreign_brand_is_not_kept(brand, party, other_party, user):
    own = _image(party, user)
    foreign = _image(other_party, user)
    unknown = TournamentImageID(generate_uuid7())

    assert _create(brand, user, image_id=own.id).unwrap().image_id == own.id
    assert _create(brand, user, image_id=foreign.id).unwrap().image_id is None
    assert _create(brand, user, image_id=unknown).unwrap().image_id is None


def test_image_of_template_is_usable_by_all_brands(
    brand, other_brand, party, other_party, user
):
    image = _image(party, user)
    find = tournament_image_service.find_attachable_image
    assert find(image.id, other_party) is None

    template = _create(brand, user, image_id=image.id).unwrap()

    assert find(image.id, other_party) is not None
    copy = _create(other_brand, user, image_id=image.id).unwrap()
    assert copy.image_id == image.id

    tournament_template_service.delete_template(template.id, user.id)
    tournament_template_service.delete_template(copy.id, user.id)
    assert find(image.id, other_party) is None


def test_image_of_template_is_not_unused(brand, party, user):
    image = _image(party, user)
    assert not tournament_image_repository.is_image_referenced(image.id)

    template = _create(brand, user, image_id=image.id).unwrap()

    cutoff = datetime.now(UTC)
    assert tournament_image_repository.is_image_referenced(image.id)
    assert (
        tournament_image_repository.find_unused_images(
            party.id, created_before=cutoff, limit=10
        )
        == []
    )

    tournament_template_service.delete_template(template.id, user.id)
    assert not tournament_image_repository.is_image_referenced(image.id)
