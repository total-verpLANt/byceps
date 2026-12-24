"""
tests.integration.services.lan_tournament.test_tournament_draft_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, UTC
from unittest.mock import patch

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_draft_service,
    tournament_image_repository,
)
from byceps.services.lan_tournament.dbmodels.tournament_draft import (
    DbTournamentDraft,
)
from byceps.services.lan_tournament.dbmodels.tournament_image import (
    DbTournamentImage,
)
from byceps.services.lan_tournament.models.tournament_draft import (
    TournamentDraftID,
    TournamentDraftKind,
)
from byceps.services.lan_tournament.models.tournament_image import (
    TournamentImage,
    TournamentImageID,
)
from byceps.util.image.image_type import ImageType
from byceps.util.uuid import generate_uuid7


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    return make_party(make_brand())


@pytest.fixture(scope='module')
def other_party(make_party, make_brand):
    return make_party(make_brand())


@pytest.fixture(scope='module')
def user(make_user):
    return make_user()


@pytest.fixture(scope='module')
def other_user(make_user):
    return make_user()


@pytest.fixture(autouse=True)
def clean_up(party, other_party):
    yield
    db.session.rollback()
    ids = [party.id, other_party.id]
    db.session.execute(
        DbTournamentDraft.__table__.delete().where(
            DbTournamentDraft.party_id.in_(ids)
        )
    )
    db.session.execute(
        DbTournamentImage.__table__.delete().where(
            DbTournamentImage.party_id.in_(ids)
        )
    )
    db.session.commit()


def _save(party, user, title='Cup', values=None, image_id=None, **kwargs):
    return tournament_draft_service.save_draft(
        party.id,
        user.id,
        TournamentDraftKind.TOURNAMENT,
        title,
        values or {'name': title},
        2,
        image_id,
        **kwargs,
    )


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


def test_draft_is_saved_and_updated(party, user, other_user):
    values = {'name': '', 'start_time': '2026-01-01T10:00'}
    draft = _save(party, user, values=values).unwrap()
    assert draft.version == 1
    assert draft.form_values == values

    updated = _save(
        party, other_user, 'New', draft_id=draft.id, version=1
    ).unwrap()

    assert updated.id == draft.id
    assert updated.version == 2
    assert updated.title == 'New'
    assert updated.creator_id == user.id
    assert updated.updated_by_id == other_user.id
    found = tournament_draft_service.find_draft_for_party(draft.id, party.id)
    assert found == updated
    assert tournament_draft_service.get_drafts_for_party(party.id) == [updated]


def test_draft_of_other_party_is_not_found(party, other_party, user):
    draft = _save(party, user).unwrap()
    service = tournament_draft_service
    gone = 'The draft does not exist anymore.'

    assert service.find_draft_for_party(draft.id, other_party.id) is None
    assert service.get_drafts_for_party(other_party.id) == []
    result = _save(
        other_party, user, 'Hijack', draft_id=draft.id, version=draft.version
    )
    assert result.unwrap_err() == gone
    unknown = TournamentDraftID(generate_uuid7())
    result = _save(party, user, draft_id=unknown, version=1)
    assert result.unwrap_err() == gone
    assert service.delete_draft(draft.id, other_party.id).unwrap_err() == gone
    assert service.find_draft_for_party(draft.id, party.id) == draft
    assert service.delete_draft(draft.id, party.id).is_ok()
    assert service.find_draft_for_party(draft.id, party.id) is None


@pytest.mark.parametrize('version', [1, None])
def test_stale_draft_version_is_refused(party, user, version):
    draft = _save(party, user).unwrap()
    _save(party, user, 'Second', draft_id=draft.id, version=1).unwrap()

    result = _save(party, user, 'Third', draft_id=draft.id, version=version)

    assert result.unwrap_err() == 'The draft was changed in the meantime.'
    found = tournament_draft_service.find_draft_for_party(draft.id, party.id)
    assert (found.title, found.version) == ('Second', 2)


def test_draft_limit_per_party(party, other_party, user):
    with patch.object(tournament_draft_service, 'MAX_DRAFTS_PER_PARTY', 2):
        first = _save(party, user).unwrap()
        assert _save(party, user).is_ok()
        assert _save(party, user).unwrap_err() == (
            'The maximum number of drafts has been reached.'
        )
        assert _save(other_party, user).is_ok()
        # Overwriting an existing draft is not limited.
        assert _save(party, user, draft_id=first.id, version=1).is_ok()


def test_image_of_foreign_brand_is_not_kept(party, other_party, user):
    foreign = _image(other_party, user)

    assert _save(party, user, image_id=foreign.id).unwrap().image_id is None


def test_image_of_draft_is_not_unused(party, user):
    image = _image(party, user)
    assert not tournament_image_repository.is_image_referenced(image.id)

    draft = _save(party, user, image_id=image.id).unwrap()

    assert draft.image_id == image.id
    assert tournament_image_repository.is_image_referenced(image.id)
    assert (
        tournament_image_repository.find_unused_images(
            party.id, created_before=datetime.now(UTC), limit=10
        )
        == []
    )

    tournament_draft_service.delete_draft(draft.id, party.id)
    assert not tournament_image_repository.is_image_referenced(image.id)
