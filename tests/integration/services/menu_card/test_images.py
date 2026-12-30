from threading import Thread

from flask_babel import force_locale, get_locale, gettext
import pytest
from sqlalchemy import func, select, update

from byceps.database import db
from byceps.services.menu_card import (
    menu_card_image_service,
    menu_card_repository,
    menu_card_service,
)
from byceps.services.menu_card.dbmodels import DbMenuCard
from byceps.services.menu_card.menu_card_image_service import (
    find_state,
    ImageState,
    sync_images,
)
from byceps.services.menu_card.menu_card_svg_service import get_version
from byceps.services.menu_card.models import MenuSectionKind


@pytest.fixture()
def party(make_brand, make_party):
    return make_party(make_brand())


@pytest.fixture()
def card(admin_app, party):
    """Return a draft menu with one entry."""
    card = menu_card_service.create_card(party.id, 'Bar', None).unwrap()
    card = menu_card_service.add_section(
        card.id,
        title='Drinks',
        kind=MenuSectionKind.list,
        icon=None,
        size_note='',
        deposit_note='',
        has_deposit=False,
        hidden=False,
    ).unwrap()
    return menu_card_service.add_item(
        card.sections[0].id, **_item_fields()
    ).unwrap()


@pytest.fixture()
def image(menu_image_dir, party):
    return menu_image_dir(party.id) / 'bar.svg'


def _item_fields(**changes):
    fields = {
        'name': 'Cola',
        'description': '',
        'price': '1,50',
        'remark': '',
        'is_virgin': False,
        'is_vegan': False,
        'has_deposit': False,
        'codes': (),
        'hidden': False,
    }
    return fields | changes


def _publish(card):
    return menu_card_service.set_published(card.id, True).unwrap()


def _read(path):
    return path.read_text(encoding='utf-8')


def test_publishing_writes_the_image(card, image):
    published = _publish(card)

    assert f'data-version="{get_version(published)}"' in _read(image)
    assert '>COLA<' in _read(image)
    assert find_state(published, 1) == ImageState.current
    assert find_state(published, 2) == ImageState.outdated

    image.with_name('bar_2.svg').write_text('<svg/>')
    assert find_state(published, 1) == ImageState.outdated


def test_draft_has_no_image(card, image):
    assert not image.exists()
    assert find_state(card, 1) is None

    image.parent.mkdir(parents=True)
    image.with_name('bar_2.svg').write_text('<svg/>')
    assert find_state(card, 1) == ImageState.leftover


def test_price_change_updates_the_image(card, image):
    published = _publish(card)
    assert '1,50 EUR' in _read(image)

    changed = menu_card_service.update_item(
        published.sections[0].items[0].id, **_item_fields(price='2,70')
    ).unwrap()

    assert '2,70 EUR' in _read(image)
    assert '1,50 EUR' not in _read(image)
    assert find_state(changed, 1) == ImageState.current


def test_sold_out_shows_in_the_image(card, image):
    published = _publish(card)
    with force_locale('de'):
        label = gettext('Sold out').upper()
    assert label not in _read(image)

    menu_card_service.set_sold_out(
        published.sections[0].items[0].id, True
    ).unwrap()

    assert label in _read(image)


def test_unpublishing_removes_the_image(card, image):
    _publish(card)
    assert image.exists()

    menu_card_service.set_published(card.id, False).unwrap()

    assert not image.exists()


def test_deleting_removes_the_image(card, image):
    _publish(card)
    assert image.exists()

    menu_card_service.delete_card(card.id).unwrap()

    assert not image.exists()


def test_deleting_a_draft_removes_an_image_that_was_left(card, image):
    image.parent.mkdir(parents=True)
    image.write_text('<svg/>')

    menu_card_service.delete_card(card.id).unwrap()

    assert not image.exists()


def test_the_labels_are_german(card, monkeypatch):
    locales = set()

    def record(msgid):
        locales.add(str(get_locale()))
        return gettext(msgid)

    monkeypatch.setattr(menu_card_image_service, 'gettext', record)

    with force_locale('en'):
        _publish(card)

    assert locales == {'de'}


def test_failed_write_does_not_undo_the_change(card, image, monkeypatch):
    published = _publish(card)

    def fail(*args):
        raise OSError('disk full')

    monkeypatch.setattr(menu_card_image_service, 'write_files', fail)

    result = menu_card_service.update_item(
        published.sections[0].items[0].id, **_item_fields(price='2,70')
    )

    assert result.is_ok()
    stored = menu_card_service.find_card(card.id)
    assert stored == result.unwrap()
    assert find_state(stored, 1) == ImageState.outdated
    assert not sync_images(stored.party_id, stored.slug)


def test_failed_rollback_does_not_hide_the_change(card, image, monkeypatch):
    published = _publish(card)
    rollback = db.session.rollback

    def fail():
        rollback()
        raise OSError('connection lost')

    monkeypatch.setattr(db.session, 'rollback', fail)

    assert sync_images(published.party_id, published.slug)


def test_sync_ignores_objects_loaded_before_the_lock(card, image):
    published = _publish(card)
    loaded = db.session.get(DbMenuCard, published.id)
    assert loaded.published

    with db.engine.begin() as connection:
        connection.execute(
            update(DbMenuCard)
            .filter_by(id=published.id)
            .values(published=False)
        )
    assert sync_images(published.party_id, published.slug)

    assert not image.exists()


def test_sync_reads_the_newest_state(admin_app, card, image):
    published = _publish(card)
    party_id, slug = published.party_id, published.slug
    results = []

    def run():
        with admin_app.app_context():
            results.append(sync_images(party_id, slug))

    thread = Thread(target=run, daemon=True)
    with db.engine.connect() as other_sync:
        key = f'menu_card_images:{party_id}:{slug}'
        other_sync.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0)))
        )
        thread.start()
        thread.join(timeout=0.5)
        assert thread.is_alive()  # It waits for the other sync.

        # The menu turns into a draft while the sync is waiting.
        menu_card_repository.update_card(
            published.id,
            slug=slug,
            title=published.title,
            ribbon_text=published.ribbon_text,
            theme=published.theme,
            compact_header=published.compact_header,
            legend_for_extras=published.legend_for_extras,
            notice=published.notice,
            published=False,
        )
        db.session.commit()
        assert image.exists()
        other_sync.rollback()

    thread.join(timeout=10)

    assert results == [True]
    assert not image.exists()
