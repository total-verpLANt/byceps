"""
tests.integration.blueprints.site.genial_verplant.test_news
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
import re

import pytest
from sqlalchemy import delete

from byceps.database import db
from byceps.services.news import news_channel_service, news_item_service
from byceps.services.news.dbmodels import DbFeaturedNewsImage, DbNewsImage
from byceps.services.news.models import BodyFormat, NewsChannelID
from byceps.services.site import site_service
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user


ESCAPED = '&lt;gv-x&gt;'


@pytest.fixture
def channel(gv_app, gv_site, brand):
    channel = news_channel_service.create_channel(
        brand, NewsChannelID('gv-news-tests')
    )
    site_service.add_news_channel(gv_site.id, channel.id)
    item_ids = []
    yield channel, item_ids
    site_service.remove_news_channel(gv_site.id, channel.id)
    for item_id in item_ids:
        for table in (DbFeaturedNewsImage, DbNewsImage):
            db.session.execute(delete(table).where(table.item_id == item_id))
        news_item_service.delete_item(item_id)
    news_channel_service.delete_channel(channel.id)


@pytest.fixture
def add_item(channel, make_user):
    news_channel, item_ids = channel
    creator = make_user()

    def _add(slug, published_at=None, body='Text', image=None):
        item = news_item_service.create_item(
            news_channel,
            slug,
            creator,
            f'Titel {slug} <gv-x>',
            body,
            BodyFormat.html,
        ).unwrap()
        item_ids.append(item.id)
        if published_at:
            news_item_service.publish_item(
                item.id, publish_at=published_at
            ).unwrap()
        if image is not None:
            db_image = DbNewsImage(
                generate_uuid7(),
                datetime.utcnow(),
                creator.id,
                item.id,
                1,
                f'{slug}.jpg',
                **image,
            )
            db.session.add(db_image)
            db.session.commit()
            news_item_service.set_featured_image(item.id, db_image.id)

    return _add


@pytest.fixture
def draft_reader(make_admin, make_client, gv_app):
    user = make_admin({'news_item.view_draft'})
    log_in_user(user.id)
    client = make_client(gv_app, user_id=user.id)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    return client


def get_html(client, url, status=200):
    response = client.get(url)
    assert response.status_code == status
    html = response.get_data(as_text=True)
    assert '<gv-x>' not in html
    return html


def copy_of(html):
    return html.split('<div class="gv-copy">', 1)[1].split('</main>', 1)[0]


def test_news_list_has_one_heading_and_fallback_owl(anonymous, add_item):
    add_item('plain', datetime(2026, 10, 1, 12, 0))

    html = get_html(anonymous, '/news/')

    assert len(re.findall(r'<h1[\s>]', html)) == 1
    copy = copy_of(html)
    assert copy.count('<a class="gv-news-row" href="/news/plain">') == 1
    assert '<article' not in copy
    assert f'<h2>Titel plain {ESCAPED}</h2>' in copy
    assert 'gv-news-photo is-fallback' in copy
    assert re.search(r'<img src="[^"]*news-eule\.webp[^"]*" alt=""', copy)
    assert 'data-news-fallback=' in copy
    assert 'href="/news/archive"' in copy
    row = copy.split('<a class="gv-news-row"', 1)[1].split('</a>', 1)[0]
    assert '<use href="#gv-i-arrow"/>' in row
    assert 'Donnerstag, 1. Oktober 2026' in row


def test_news_list_shows_featured_picture(anonymous, add_item):
    add_item(
        'pic',
        datetime(2026, 10, 1, 12, 0),
        image={'alt_text': 'Stuhl "<gv-x>"', 'caption': 'Nur im Artikel'},
    )

    copy = copy_of(get_html(anonymous, '/news/'))

    assert 'is-fallback' not in copy
    assert re.search(r'<img src="[^"]*/pic\.jpg" alt="Stuhl &#34;', copy)
    assert 'Nur im Artikel' not in copy


def test_article_shows_credit_without_caption(anonymous, add_item):
    add_item(
        'credit',
        datetime(2026, 10, 1, 12, 0),
        image={'attribution': 'Foto <gv-x>'},
    )

    copy = copy_of(get_html(anonymous, '/news/credit'))

    assert re.search(r'<figcaption>\s*<small>Bild: Foto &lt;gv-x&gt;', copy)
    assert '/credit.jpg"' in copy
    assert '<span>' not in copy.split('<figcaption>')[1].split('</fig')[0]


def test_article_escapes_hostile_caption(anonymous, add_item):
    add_item(
        'caption',
        datetime(2026, 10, 1, 12, 0),
        image={'caption': '</figcaption><gv-x>'},
    )

    copy = copy_of(get_html(anonymous, '/news/caption'))

    assert '<span>&lt;/figcaption&gt;&lt;gv-x&gt;</span>' in copy
    assert '<small>' not in copy


def test_article_title_has_no_link_in_band(anonymous, add_item):
    add_item('first', datetime(2026, 10, 1, 12, 0))
    add_item('second', datetime(2026, 10, 2, 12, 0))
    add_item('third', datetime(2026, 10, 3, 12, 0))

    html = get_html(anonymous, '/news/second')

    assert len(re.findall(r'<h1[\s>]', html)) == 1
    band_title = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.S).group(1)
    assert band_title == f'Titel second {ESCAPED}'
    copy = copy_of(html)
    assert re.search(
        r'<a href="/news/"><svg[^>]*>.*?</svg> Alle News</a>', copy
    )
    assert f'Titel first {ESCAPED}' in copy
    assert f'Titel third {ESCAPED}' in copy
    # No picture means no picture, not even the owl.
    assert '<figure' not in copy
    assert 'news-eule' not in copy


def test_article_keeps_the_body_error_branch(anonymous, add_item):
    add_item(
        'broken', datetime(2026, 10, 1, 12, 0), body='{{ render_image(9) }}'
    )

    copy = copy_of(get_html(anonymous, '/news/broken'))

    assert 'notification color-danger' in copy


def test_archive_groups_by_year_and_hides_drafts(
    anonymous, draft_reader, add_item
):
    add_item('old', datetime(2025, 5, 3, 12, 0))
    add_item('new-a', datetime(2026, 9, 1, 12, 0))
    add_item('new-b', datetime(2026, 10, 2, 12, 0))
    add_item('secret')

    public = copy_of(get_html(anonymous, '/news/archive'))

    assert re.findall(r'<h2>(.*?)</h2>', public) == ['2026', '2025']
    assert re.findall(r'href="/news/([a-z-]+)"', public) == [
        'new-b',
        'new-a',
        'old',
    ]
    assert '2. Oktober 2026' in public
    assert 'secret' not in public
    assert 'secret' not in get_html(anonymous, '/news/')
    get_html(anonymous, '/news/secret', status=404)

    private = copy_of(get_html(draft_reader, '/news/archive'))

    assert re.findall(r'<h2>(.*?)</h2>', private) == [
        'Entwürfe',
        '2026',
        '2025',
    ]
    assert private.index('/news/secret') < private.index('<h2>2026</h2>')
    assert 'Entwurf</span>' in private
    listing = copy_of(get_html(draft_reader, '/news/'))
    assert 'Entwurf</span>' in listing
    article = copy_of(get_html(draft_reader, '/news/secret'))
    assert 'Entwurf</span>' in article


def test_archive_groups_by_the_year_of_the_local_date(anonymous, add_item):
    add_item('old', datetime(2025, 5, 3, 12, 0))
    add_item('new-year', datetime(2025, 12, 31, 23, 30))
    add_item('new', datetime(2026, 9, 1, 12, 0))

    archive = copy_of(get_html(anonymous, '/news/archive'))

    assert re.findall(r'<h2>(.*?)</h2>|href="/news/([a-z-]+)"', archive) == [
        ('2026', ''),
        ('', 'new'),
        ('', 'new-year'),
        ('2025', ''),
        ('', 'old'),
    ]
    assert '1. Januar 2026' in archive


def test_news_without_channel_is_not_found(anonymous):
    for url in ('/news/', '/news/archive', '/news/anything'):
        assert 'gv-band' in get_html(anonymous, url, status=404)
