"""
tests.integration.blueprints.site.genial_verplant.test_homepage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
import re

from moneyed import EUR, Money
import pytest

from byceps.services.news import news_channel_service, news_item_service
from byceps.services.news.models import BodyFormat, NewsChannelID
from byceps.services.page import page_service
from byceps.services.party import party_service
from byceps.services.seating import seating_area_service
from byceps.services.shop.order.models.order import OrderID
from byceps.services.site import site_service
from byceps.services.ticket_sale.models import (
    PartyPhase,
    SaleState,
    TicketSale,
)

from tests.helpers import generate_uuid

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
        starts_at=datetime(2038, 1, 8, 16, 0),
        ends_at=datetime(2038, 1, 10, 9, 0),
        max_ticket_quantity=240,
    )
    yield
    update_party(party)


@pytest.fixture
def make_news(gv_app, gv_site, brand, make_user):
    channels = []
    items = []

    def _make_news(count: int) -> None:
        channel = news_channel_service.create_channel(
            brand, NewsChannelID('gv-kontur-home')
        )
        channels.append(channel)
        site_service.add_news_channel(gv_site.id, channel.id)
        creator = make_user()
        for number in range(1, count + 1):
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

    yield _make_news
    for channel in channels:
        site_service.remove_news_channel(gv_site.id, channel.id)
    for item in items:
        news_item_service.delete_item(item.id)
    for channel in channels:
        news_channel_service.delete_channel(channel.id)


@pytest.fixture
def news(make_news):
    make_news(4)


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
    assert 'gv-latest' not in html
    assert 'gv-issue' not in html
    assert '/shop/order' not in html
    assert 'gv-faq' in html
    assert 'gv-logos' in html
    assert 'gv-weekend' not in html
    assert 'href="/seating/"' not in html
    assert 'data-gv-ics' not in html


def test_homepage_with_party_ticket_stats_and_news(
    anonymous, party_on_sale, news
):
    html = _get_homepage(anonymous)

    assert '<span class="gv-issue" aria-hidden="true">37</span>' in html
    assert '8.–10. Januar 2038' in html
    assert (
        'role="timer" data-starts="2038-01-08T16:00:00Z" '
        'data-ends="2038-01-10T09:00:00Z"'
    ) in html
    assert 'Fr. 17 Uhr – So. 10 Uhr' in html
    assert 'Meldung 4 &lt;b&gt;' in html
    assert 'Meldung 2 &lt;b&gt;' in html
    assert 'Meldung 1 &lt;b&gt;' not in html
    assert html.count('gv-lead gv-newslink') == 1
    assert html.count('gv-mini gv-newslink') == 2


@pytest.mark.parametrize('count', [0, 1, 2, 3])
def test_homepage_news_block(anonymous, make_news, count):
    make_news(count)

    html = _get_homepage(anonymous)

    if not count:
        assert 'gv-latest' not in html
        assert 'gv-stories' not in html
        assert '<a class="gv-info" href="/news/">' not in html
        return

    block = html[html.index('gv-latest') :].split('class="gv-faq"')[0]
    assert '<a class="gv-info" href="/news/">' in block
    assert ('gv-stories gv-one' in block) == (count == 1)
    assert block.count('class="gv-side"') == (1 if count > 1 else 0)
    links = re.findall(r'<a [^>]*gv-newslink[^>]*>.*?</a>', block, re.S)
    assert len(links) == count
    assert f'Meldung {count} &lt;b&gt;' in links[0]
    assert 'gv-lead' in links[0]
    assert all(link.count('<a ') == 1 for link in links)
    # No item has a picture, so each preview shows the owl.
    assert block.count('gv-news-photo is-fallback') == count
    assert len(re.findall(r'<img src="[^"]*news-eule\.webp"', block)) == count


def test_homepage_hero_text_and_marquee(anonymous, party_on_sale):
    html = _get_homepage(anonymous)

    assert 'LAN-Party ab 18' not in html
    assert html.count('Fr. 17 Uhr') == 1
    assert 'class="gv-ribbon"' in html
    assert 'Bilder aus dem Archiv' not in html
    assert 'Bewegung reduzieren' not in html


@pytest.mark.parametrize(
    ('taken', 'total', 'lit', 'free'),
    # fmt: off
    [
        (0, 240, 0, '240 noch verfügbar'),
        (168, 240, 168, '72 noch verfügbar'),
        (1, 1000, 1, '999 noch verfügbar'),
        (999, 1000, 239, '1 noch verfügbar'),
        (90, 80, 240, 'Alle verkauft'),
    ],
    # fmt: on
)
def test_meter_lights(gv_app, taken, total, lit, free):
    with gv_app.test_request_context():
        template = gv_app.jinja_env.from_string(
            "{% from 'layout/_gv_meter.html' import meter %}"
            "{{ meter(taken, total, 'Tickets verkauft', separator='von') }}"
        )
        html = template.render(taken=taken, total=total)

    assert html.count('<i class="gv-on">') == lit
    assert html.count('<i') == 240
    assert free in html
    assert '<span class="gv-of">von</span>' in html
    assert f'aria-valuetext="{taken} von {total} Tickets verkauft"' in html
    assert 'frei' not in html
    assert 'gv-percent' not in html
    # The count-up words hold a '%d' placeholder.
    assert '%' not in re.sub(r' data-gv-free-\w+="[^"]*"', '', html)


@pytest.mark.parametrize(
    ('taken', 'free'),
    [(240, 'Kein Platz frei'), (239, '1 Platz frei'), (2, '238 Plätze frei')],
)
def test_meter_takes_the_words_of_the_seating_plan(gv_app, taken, free):
    with gv_app.test_request_context():
        template = gv_app.jinja_env.from_string(
            "{% from 'layout/_gv_meter.html' import meter %}"
            "{{ meter(taken, 240, 'Plätze belegt', rest=('Kein Platz frei',"
            " '%d Platz frei', '%d Plätze frei')) }}"
        )
        html = template.render(taken=taken)

    assert f'<span class="gv-remaining">{free}</span>' in html
    assert (
        'data-gv-free-none="Kein Platz frei" '
        'data-gv-free-one="%d Platz frei" '
        'data-gv-free-many="%d Plätze frei"'
    ) in html


def _section(html: str, start: str, end: str) -> str:
    return html[html.index(start) : html.index(end)]


@pytest.fixture
def party_dates(gv_app, gv_party):
    party = party_service.get_party(gv_party.id)

    def _wrapper(starts_at, ends_at, **changes):
        update_party(party, starts_at=starts_at, ends_at=ends_at, **changes)

    yield _wrapper
    update_party(party)


def test_homepage_section_order(anonymous, party_on_sale, news):
    html = _get_homepage(anonymous)

    marks = [
        'class="gv-hero"',
        'class="gv-ribbon"',
        'class="gv-status"',
        'id="gv-latest"',
        'id="gv-first"',
        'id="gv-partner-title"',
        '<footer',
    ]
    positions = [html.index(mark) for mark in marks]
    assert positions == sorted(positions)
    assert 'Das Wochenende in Brake' not in html


def test_homepage_first_lan_answers(anonymous, party_on_sale):
    html = _get_homepage(anonymous)

    block = _section(html, 'class="gv-faq"', 'class="gv-wrap gv-section gv-partners"')
    for href in (
        '/erste-lan',
        '/packliste',
        '/tickets-info',
        '/anfahrt',
        '/vor-ort',
        '/lan-tournaments/',
        '/gn',
    ):
        assert f'href="{href}"' in block
    assert block.count('<details>') == 5
    assert (
        'Von der B 212 fährst du über die Breite Straße in den Philosophenweg. '
        'Vor der Großsporthalle ist nur kurzes Be- und Entladen geduldet. '
        'Park dein Auto anschließend sofort am Gymnasium, an der BBS oder am '
        'Stadion. Halte die Zufahrten frei. Vom Gymnasium sind es rund 200 '
        'Meter zu Fuß.'
    ) in block
    assert (
        'Schlafen kannst du in den markierten Bereichen der Halle, unter '
        'deinem eigenen Tisch und in Umkleiden, die wir ausdrücklich dafür '
        'freigeben. Halte Fluchtwege und Notausgänge frei. In beiden Nächten '
        'gilt von 04:00 bis 09:00 Uhr Nachtruhe.'
    ) in block
    assert 'Die Gaming Night ist für 12- bis 15-Jährige.' in block


@pytest.fixture
def seating_plan(gv_app, gv_party):
    area = seating_area_service.create_area(gv_party.id, 'plan', 'Halle')
    yield
    seating_area_service.delete_area(area.id)


@pytest.fixture
def lan_page(gv_site, make_user):
    version, _ = page_service.create_page(
        gv_site, 'lan', 'de', '/lan', make_user(), 'LAN', '<h2>LAN</h2>'
    )
    yield
    page_service.delete_page(version.page.id)


def _find_body_tag(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return re.search(r'<body [^>]*>', response.get_data(as_text=True)).group()


def _links_seating(client) -> bool:
    html = _get_homepage(client)
    block = _section(html, 'class="gv-faq"', 'class="gv-wrap gv-section gv-partners"')
    return 'href="/seating/"' in block


def test_homepage_links_seating_plan_that_is_only_viewable(
    anonymous, party_dates, seating_plan
):
    party_dates(
        datetime(2038, 1, 8, 16, 0),
        datetime(2038, 1, 10, 9, 0),
        seat_management_enabled=False,
    )

    assert anonymous.get('/seating/').status_code == 200
    assert _links_seating(anonymous)


def test_homepage_hides_link_without_seating_plan(anonymous, party_dates):
    party_dates(
        datetime(2038, 1, 8, 16, 0),
        datetime(2038, 1, 10, 9, 0),
        seat_management_enabled=True,
    )

    assert anonymous.get('/seating/').status_code == 404
    assert not _links_seating(anonymous)


def test_lan_page_marks_missing_seating_plan(anonymous, lan_page):
    assert 'data-gv-seating="none"' in _find_body_tag(anonymous, '/lan')


def test_lan_page_has_no_mark_with_seating_plan(
    anonymous, lan_page, seating_plan
):
    assert 'data-gv-seating' not in _find_body_tag(anonymous, '/lan')


def test_seating_plan_is_looked_up_once_per_request(
    anonymous, gv_app, seating_plan, monkeypatch
):
    count = seating_area_service.count_areas_for_party
    calls = []

    def _spy(party_id):
        calls.append(party_id)
        return count(party_id)

    monkeypatch.setattr(seating_area_service, 'count_areas_for_party', _spy)
    has_seating_plan = gv_app.jinja_env.globals['has_seating_plan']

    with gv_app.test_request_context('/', base_url='http://gv-kontur.test'):
        assert gv_app.preprocess_request() is None
        assert has_seating_plan() is True
        assert has_seating_plan() is True

    assert len(calls) == 1


def test_homepage_without_sale_release(anonymous, party_on_sale):
    html = _get_homepage(anonymous)

    hero = _section(html, 'class="gv-hero"', 'class="gv-ribbon"')
    assert 'Ticketinfos</a>' in hero
    assert 'data-gv-ics' in hero
    assert 'Termin speichern' in hero
    assert 'gv-live' not in hero


def test_homepage_without_ticket_sale_module(
    anonymous, gv_app, party_on_sale, monkeypatch
):
    monkeypatch.delitem(gv_app.jinja_env.globals, 'get_ticket_sale')

    html = _get_homepage(anonymous)

    assert 'Ticketinfos</a>' in html
    assert 'Termin speichern' in html
    assert 'data-gv-meter' not in html
    assert 'data-sale-starts' not in html
    assert '/shop/order' not in html
    assert 'role="timer"' in html


def test_homepage_during_party(anonymous, party_dates):
    party_dates(datetime(2020, 4, 3, 15, 0), datetime(2038, 4, 5, 8, 0))

    html = _get_homepage(anonymous)

    hero = _section(html, 'class="gv-hero"', 'class="gv-ribbon"')
    assert 'href="/lan">Auf der LAN</a>' in hero
    assert 'role="timer"' in html
    assert 'gv-finish' not in html


def test_homepage_after_party(anonymous, party_dates):
    party_dates(datetime(2020, 4, 3, 15, 0), datetime(2020, 4, 5, 8, 0))

    html = _get_homepage(anonymous)

    hero = _section(html, 'class="gv-hero"', 'class="gv-ribbon"')
    assert 'href="/galleries/">Zur Galerie</a>' in hero
    assert '<a class="gv-finish" href="/galleries/">Zum Fotoarchiv</a>' in html
    assert 'role="timer"' not in html
    assert 'data-gv-meter' not in html


@pytest.fixture
def fake_sale(gv_app, monkeypatch):
    def _wrapper(state, phase=PartyPhase.before, **kwargs):
        sale = TicketSale(
            state=state,
            phase=phase,
            price=Money('35.00', EUR),
            **kwargs,
        )
        monkeypatch.setitem(
            gv_app.jinja_env.globals, 'get_ticket_sale', lambda: sale
        )

    return _wrapper


@pytest.mark.parametrize(
    ('has_ticket', 'has_order', 'counts_to_sale'),
    [(False, False, True), (True, False, False), (False, True, False)],
)
def test_homepage_clock_counts_to_sale_start_only_for_buyers(
    anonymous,
    party_on_sale,
    fake_sale,
    has_ticket,
    has_order,
    counts_to_sale,
):
    fake_sale(
        SaleState.announced,
        starts_at=datetime(2037, 12, 1, 17, 0),
        has_ticket=has_ticket,
        open_order_id=OrderID(generate_uuid()) if has_order else None,
    )

    html = _get_homepage(anonymous)

    assert 'role="timer"' in html
    assert ('data-sale-starts="2037-12-01T17:00:00Z"' in html) == counts_to_sale


def test_homepage_clock_ignores_sale_start_during_party(
    anonymous, party_dates, fake_sale
):
    party_dates(datetime(2020, 4, 3, 15, 0), datetime(2038, 4, 5, 8, 0))
    fake_sale(
        SaleState.announced,
        PartyPhase.running,
        starts_at=datetime(2037, 12, 1, 17, 0),
    )

    html = _get_homepage(anonymous)

    assert 'role="timer"' in html
    assert 'data-sale-starts' not in html


@pytest.mark.parametrize('state', [SaleState.open, SaleState.sold_out])
@pytest.mark.parametrize('phase', list(PartyPhase))
def test_homepage_meter_only_before_party(
    anonymous, party_on_sale, fake_sale, state, phase
):
    fake_sale(state, phase)

    html = _get_homepage(anonymous)

    assert ('data-gv-meter' in html) == (phase == PartyPhase.before)


def test_homepage_meter_hands_its_words_to_the_script(
    anonymous, party_on_sale, fake_sale
):
    fake_sale(SaleState.open)

    html = _get_homepage(anonymous)

    assert (
        'data-gv-free-none="Alle verkauft" '
        'data-gv-free-one="%d noch verfügbar" '
        'data-gv-free-many="%d noch verfügbar"'
    ) in html
