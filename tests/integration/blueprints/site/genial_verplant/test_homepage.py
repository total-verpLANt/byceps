"""
tests.integration.blueprints.site.genial_verplant.test_homepage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
import re

import pytest

from byceps.services.news import news_channel_service, news_item_service
from byceps.services.news.models import BodyFormat, NewsChannelID
from byceps.services.party import party_service
from byceps.services.site import site_service

from .conftest import update_party, update_site


@pytest.fixture
def no_party(gv_app, gv_site):
    update_site(gv_site.id, party_id=None)
    yield
    update_site(gv_site.id, party_id=gv_site.party_id)


@pytest.fixture
def party_on_sale(gv_app, gv_party):
    party = party_service.get_party(gv_party.id)
    update_party(
        party,
        starts_at=datetime(2027, 4, 2, 15, 0),
        ends_at=datetime(2027, 4, 4, 8, 0),
        max_ticket_quantity=240,
    )
    yield
    update_party(party)


@pytest.fixture
def news(gv_app, gv_site, brand, make_user):
    channel = news_channel_service.create_channel(
        brand, NewsChannelID('gv-kontur-home')
    )
    site_service.add_news_channel(gv_site.id, channel.id)
    creator = make_user()
    items = []
    for number in range(1, 5):
        item = news_item_service.create_item(
            channel,
            f'gv-home-{number}',
            creator,
            f'Meldung {number} <b>',
            'Text',
            BodyFormat.html,
        ).unwrap()
        news_item_service.publish_item(
            item.id, publish_at=datetime(2026, 10, number, 12, 0)
        ).unwrap()
        items.append(item)
    yield
    site_service.remove_news_channel(gv_site.id, channel.id)
    for item in items:
        news_item_service.delete_item(item.id)
    news_channel_service.delete_channel(channel.id)


def _get_homepage(client) -> str:
    response = client.get('/')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert len(re.findall(r'<h1[\s>]', html)) == 1
    assert 'gv-hero-title' in html
    assert 'class="gv-band"' not in html
    assert 'style/gv-home.css' in html
    assert 'behavior/gv-home.js' in html
    return html


def test_homepage_loads_only_first_hero_photo(anonymous, no_party):
    html = _get_homepage(anonymous)

    hero = re.search(r'<div class="gv-photo".*?</div>', html, re.S).group()
    loaded = re.findall(r'\s(?:src|srcset)="([^"]*)"', hero)
    deferred = re.findall(r'\sdata-gv-(?:src|srcset)="([^"]*)"', hero)

    assert len(loaded) == 3
    assert all('images/hero-1-' in value for value in loaded)
    assert len(deferred) == 9
    assert not any('images/hero-1-' in value for value in deferred)


def test_homepage_without_news_storefront_or_party(anonymous, no_party):
    html = _get_homepage(anonymous)

    assert 'gv-status' not in html
    assert 'data-gv-meter' not in html
    assert 'data-starts' not in html
    assert 'gv-news' not in html
    assert 'gv-issue' not in html
    assert '/shop/order' not in html
    assert 'gv-faq' in html
    assert 'gv-logos' in html


def test_homepage_with_party_ticket_stats_and_news(
    anonymous, party_on_sale, news
):
    html = _get_homepage(anonymous)

    assert '<span class="gv-issue" aria-hidden="true">37</span>' in html
    assert '2.–4. April 2027' in html
    assert 'href="/shop/order"' in html
    assert 'aria-valuemax="240"' in html
    assert '240 Plätze frei' in html
    assert html.count('<div class="gv-bank"') == 10
    assert 'class="gv-on"' not in html
    assert (
        'role="timer" data-starts="2027-04-02T15:00:00Z" '
        'data-ends="2027-04-04T08:00:00Z"'
    ) in html
    assert 'Fr. 17 Uhr – So. 10 Uhr' in html
    assert 'Meldung 4 &lt;b&gt;' in html
    assert 'Meldung 2 &lt;b&gt;' in html
    assert 'Meldung 1 &lt;b&gt;' not in html
    assert html.count('gv-lead gv-newslink') == 1
    assert html.count('gv-mini gv-newslink') == 2
    assert '<figure>' not in html[html.index('gv-news') :].split('gv-faq')[0]


@pytest.mark.parametrize(
    ('taken', 'total', 'lit', 'free'),
    # fmt: off
    [
        (0, 240, 0, '240 Plätze frei'),
        (168, 240, 168, '72 Plätze frei'),
        (1, 1000, 1, '999 Plätze frei'),
        (999, 1000, 239, '1 Platz frei'),
        (90, 80, 240, 'Kein Platz frei'),
    ],
    # fmt: on
)
def test_meter_lights(gv_app, taken, total, lit, free):
    with gv_app.test_request_context():
        template = gv_app.jinja_env.from_string(
            "{% from 'layout/_gv_meter.html' import meter %}"
            "{{ meter(taken, total, 'Plätze belegt') }}"
        )
        html = template.render(taken=taken, total=total)

    assert html.count('<i class="gv-on">') == lit
    assert html.count('<i') == 240
    assert free in html
