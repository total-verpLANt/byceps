"""
tests.integration.blueprints.site.genial_verplant.test_account
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811

from datetime import datetime
import re

from moneyed import EUR
import pytest

from byceps.services.chair_planning import chair_setting_service
from byceps.services.party import party_service
from byceps.services.seating import seat_service, seating_area_service
from byceps.services.shop.cart.models import Cart
from byceps.services.shop.order import (
    order_checkout_service,
    order_command_service,
)
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
    ticket_seat_management_service,
    ticket_user_management_service,
)
from byceps.services.ticketing.models.ticket import ChairSource

from tests.helpers import log_in_user

from .conftest import update_party, update_site
from .test_ticket_sale import (  # noqa: F401
    catalog,
    make_sale_product,
    sale_brand,
    sale_category,
    sale_shop,
    storefront,
)


CANCEL_HINT = 'selbst stornieren'


def _get_html(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _section(html, ticket):
    start = html.index(f'id="ticket-{ticket.id}"')
    end = html.find('<li class="gv-ticket"', start)
    return html[start : end if end != -1 else html.index('</main>')]


@pytest.fixture
def management(gv_app, gv_party, request):
    seats = getattr(request, 'param', True)
    party = party_service.get_party(gv_party.id)
    update_party(
        party, ticket_management_enabled=True, seat_management_enabled=seats
    )
    yield seats
    update_party(party)


@pytest.fixture(scope='module')
def category(gv_app, gv_party, make_ticket_category):
    return make_ticket_category(gv_party.id, 'Entry GV Account')


@pytest.fixture(scope='module')
def seat(gv_app, gv_party, category):
    area = seating_area_service.create_area(
        gv_party.id, 'gv-account-hall', 'Kontohalle'
    )
    seat = seat_service.create_seat(area.id, 10, 10, category.id, label='B-7')
    yield seat
    seat_service.delete_seat(seat.id)
    seating_area_service.delete_area(area.id)


@pytest.fixture
def make_ticket(management, category, reader):
    user, _ = reader
    tickets = []

    def _wrapper(owner=None, **kwargs):
        ticket = ticket_creation_service.create_ticket(
            category, owner or user, **kwargs
        )
        tickets.append(ticket)
        return ticket

    yield _wrapper

    for ticket in tickets:
        ticket_revocation_service.revoke_ticket(ticket.id, user)


@pytest.fixture(scope='module')
def shop_setup(
    gv_app,
    gv_site,
    make_brand,
    make_shop,
    make_order_number_sequence,
    make_storefront,
    make_product,
):
    # A shop takes its brand's ID, and `test_pages` uses the shared brand.
    shop = make_shop(make_brand())
    sequence = make_order_number_sequence(shop.id)
    storefront = make_storefront(shop.id, sequence.id)
    product = make_product(shop.id, name='Kontoartikel')
    return storefront, product


@pytest.fixture
def place_order(gv_site, shop_setup, reader, make_orderer):
    storefront, product = shop_setup
    user, _ = reader
    update_site(gv_site.id, storefront_id=storefront.id)

    def _wrapper():
        cart = Cart(EUR)
        cart.add_item(product, 1)
        order, _ = order_checkout_service.place_order(
            storefront, make_orderer(user), cart
        ).unwrap()
        return order

    yield _wrapper

    update_site(gv_site.id, storefront_id=None)


def test_ticket_anchor_and_actions_are_kept(
    reader, make_user, make_ticket, seat
):
    user, client = reader
    buddy = make_user()
    own = make_ticket(user=buddy)
    managed = make_ticket(owner=buddy, user=buddy)
    ticket_user_management_service.appoint_user_manager(
        managed.id, user, buddy
    ).unwrap()
    ticket_user_management_service.appoint_user_manager(
        own.id, buddy, user
    ).unwrap()
    ticket_seat_management_service.appoint_seat_manager(
        own.id, buddy, user
    ).unwrap()

    html = _get_html(client, '/tickets/mine')

    section = _section(html, own)
    assert f'/tickets/tickets/{own.id}/appoint_user_manager' in section
    assert f'/tickets/tickets/{own.id}/appoint_seat_manager' in section
    assert 'data-action="withdraw-user-manager"' in section
    assert 'data-action="withdraw-seat-manager"' in section
    assert f'/tickets/tickets/{own.id}/printable.html' in section
    # Someone else manages user and seat.
    assert f'/tickets/tickets/{own.id}/appoint_user"' not in section
    assert 'Platz wählen' not in section

    section = _section(html, managed)
    assert f'/tickets/tickets/{managed.id}/appoint_user"' in section
    assert 'data-action="withdraw-user"' in section
    assert f'/tickets/tickets/{managed.id}/appoint_user_manager' not in section
    assert f'/tickets/tickets/{managed.id}/appoint_seat_manager' not in section
    assert 'data-action="set-chair-source"' in section
    assert '>Bestellung<' not in section

    for action in (
        'withdraw-user',
        'withdraw-user-manager',
        'withdraw-seat-manager',
        'set-chair-source',
    ):
        assert f'[data-action="{action}"]' in html


@pytest.mark.parametrize('management', [True, False], indirect=True)
def test_ticket_without_user_and_seat(reader, make_ticket, management):
    _, client = reader
    ticket = make_ticket()

    section = _section(_get_html(client, '/tickets/mine'), ticket)

    assert 'verfügbar' in section
    assert 'kein Sitzplatz' in section
    assert ('Platz wählen' in section) == management
    assert ('href="/seating/"' in section) == management


def test_several_tickets_with_and_without_seat(reader, make_ticket, seat):
    user, client = reader
    seated = make_ticket(user=user)
    unseated = make_ticket()
    ticket_seat_management_service.occupy_seat(
        seated.id, seat.id, user
    ).unwrap()

    html = _get_html(client, '/tickets/mine')
    ticket_seat_management_service.release_seat(seated.id, user).unwrap()

    assert html.count('<li class="gv-ticket"') == 2
    section = _section(html, seated)
    assert '>B-7</a>' in section
    assert '/seating/areas/gv-account-hall/manage_seats' in section
    assert 'Platz ändern' in section
    assert 'kein Sitzplatz' in _section(html, unseated)
    assert 'nutzt derzeit kein Ticket' not in html


@pytest.fixture
def rental_selection(gv_party, request):
    chair_setting_service.set_rental_selection_enabled(
        gv_party.id, request.param
    )
    yield request.param
    chair_setting_service.set_rental_selection_enabled(gv_party.id, False)


@pytest.mark.parametrize('rental_selection', [False, True], indirect=True)
def test_chair_picker_options(reader, make_user, make_ticket, rental_selection):
    user, client = reader
    buddy = make_user()
    used = make_ticket(user=user)
    foreign = make_ticket(user=buddy)
    ticket_user_management_service.appoint_user_manager(
        foreign.id, buddy, user
    ).unwrap()

    html = _get_html(client, '/tickets/mine')

    section = _section(html, used)
    expected = ['user', 'venue'] + (['rental'] if rental_selection else [])
    assert re.findall(r'type="radio"[^>]*value="(\w+)"', section) == expected
    for value in expected:
        assert (
            f'data-url="/tickets/tickets/{used.id}/chair_source/{value}"'
            in section
        )
    assert 'data-current="unknown"' in section
    assert ' checked>' not in section
    assert re.search(r'<button type="submit"[^>]* disabled>', section)
    assert 'aria-live="polite">Bitte eine Option auswählen.<' in section
    assert 'data-gv-chair-reset' not in section
    assert 'behavior/gv-chair.js' in html
    # Neither user nor user manager of this ticket: no picker.
    assert 'data-gv-chair' not in _section(html, foreign)


def test_chair_picker_shows_saved_choice(reader, make_ticket):
    user, client = reader
    ticket = make_ticket(user=user)
    ticket_seat_management_service.set_chair_source(
        ticket.id, ChairSource.venue, user
    ).unwrap()

    section = _section(_get_html(client, '/tickets/mine'), ticket)

    assert 'data-current="venue"' in section
    assert re.search(r'value="venue"[^>]* checked>', section)
    assert 'Gespeichert · Stuhl vor Ort' in section
    assert f'data-url="/tickets/tickets/{ticket.id}/chair_source/unknown"' in (
        section
    )


def test_no_ticket_gives_one_explanation_and_an_action(
    gv_party, management, reader
):
    _, client = reader
    party = party_service.get_party(gv_party.id)
    update_party(
        party,
        starts_at=datetime(2038, 4, 2, 15, 0),
        ends_at=datetime(2038, 4, 4, 8, 0),
    )

    try:
        html = _get_html(client, '/tickets/mine')
    finally:
        update_party(party)

    assert 'class="gv-tickets"' not in html
    assert 'class="gv-ticket-warning"' not in html
    assert html.count('<em>keine</em> Tickets') == 1
    assert 'href="/tickets-info">Ticketinfos</a>' in html


@pytest.mark.parametrize(
    ('ends_at', 'href', 'label'),
    [
        (datetime(2038, 4, 4, 8, 0), '/lan', 'Auf der LAN'),
        (datetime(2020, 4, 5, 8, 0), '/galleries/', 'Zur Galerie'),
    ],
)
def test_no_purchase_button_once_the_party_runs(
    gv_party, management, reader, make_sale_product, ends_at, href, label
):
    _, client = reader
    make_sale_product()
    party = party_service.get_party(gv_party.id)
    update_party(party, starts_at=datetime(2020, 4, 3, 15, 0), ends_at=ends_at)

    try:
        html = _get_html(client, '/tickets/mine')
    finally:
        update_party(party)

    assert f'<a class="gv-btn gv-primary" href="{href}">{label}</a>' in html
    assert 'href="/shop/order"' not in html


def test_orders_without_order_hide_table_and_cancel_hint(reader):
    _, client = reader

    html = _get_html(client, '/shop/orders')

    assert 'keine Bestellungen' in html
    assert 'gv-orders' not in re.sub(r'<(link|body)[^>]*>', '', html)
    assert CANCEL_HINT not in html


def test_open_orders_come_first_then_history_newest_first(
    reader, place_order, make_user
):
    user, client = reader
    older = place_order()
    newer = place_order()
    open_order = place_order()
    admin = make_user()
    order_command_service.mark_order_as_paid(
        older.id, 'bank_transfer', admin
    ).unwrap()
    order_command_service.cancel_order(newer.id, admin, 'Test').unwrap()

    html = _get_html(client, '/shop/orders')
    main = html[html.index('<main') :]

    positions = [
        main.index(f'>{order.order_number}</a>')
        for order in (open_order, newer, older)
    ]
    assert positions == sorted(positions)
    assert main.index('Offene Bestellungen') < positions[0]
    assert positions[0] < main.index('Bestellhistorie') < positions[1]
    assert CANCEL_HINT in main
    assert f'href="/shop/orders/{open_order.id}"' in main
    for label in ('offen', 'storniert', 'bezahlt'):
        assert label in main


def test_history_only_has_no_cancel_hint(reader, place_order, make_user):
    _, client = reader
    order = place_order()
    order_command_service.mark_order_as_paid(
        order.id, 'bank_transfer', make_user()
    ).unwrap()

    html = _get_html(client, '/shop/orders')

    assert 'Offene Bestellungen' not in html
    assert CANCEL_HINT not in html
    assert f'>{order.order_number}</a>' in html


def test_own_profile_has_no_message_button(reader):
    user, client = reader

    html = _get_html(client, f'/users/{user.id}')

    assert f'/user_messages/to/{user.id}' not in html
    assert 'Zu den Einstellungen' in html


@pytest.mark.parametrize('logged_in', [True, False])
def test_foreign_profile_has_no_account_navigation(
    reader, anonymous, make_user, logged_in
):
    _, client = reader
    other = make_user()
    log_in_user(other.id)

    html = _get_html(client if logged_in else anonymous, f'/users/{other.id}')

    assert f'/user_messages/to/{other.id}' in html
    assert 'Zu den Einstellungen' not in html
    assert 'aria-label="Mein Bereich"' not in html


PRIVATE_CHAIR_NOTE = 'Nur für dich. Die Stuhlangabe ist privat.'


def test_own_profile_marks_chair_data_as_private(reader, make_ticket):
    user, client = reader
    ticket = make_ticket(user=user)

    html = _get_html(client, f'/users/{user.id}')

    chairs = html[: html.index('gv-chairs')]
    assert PRIVATE_CHAIR_NOTE in chairs
    assert ticket.code in html


def test_foreign_profile_has_no_chair_data_or_note(
    reader, make_ticket, anonymous
):
    user, _ = reader
    ticket = make_ticket(user=user)

    html = _get_html(anonymous, f'/users/{user.id}')

    assert PRIVATE_CHAIR_NOTE not in html
    assert 'gv-chairs' not in html
    assert ticket.code not in html
