import re

import pytest

from byceps.services.pizza_delivery import pizza_delivery_service, signals
from byceps.services.pizza_delivery.models import PizzaDeliveryStatus

from tests.helpers import log_in_user


BASE_URL = 'http://admin.acmecon.test'


@pytest.fixture(scope='module')
def other_party(make_party, brand):
    return make_party(brand)


@pytest.fixture(scope='module')
def admin_without_checkin(make_admin):
    admin = make_admin({'admin.access'})
    log_in_user(admin.id)
    return admin


@pytest.fixture()
def make_entry(party, pizza_admin):
    """Create entries and delete all entries of their parties afterwards."""
    party_ids = {party.id}

    def _wrapper(number, *, delivered=False, party_id=party.id, user_id=None):
        party_ids.add(party_id)
        entry = pizza_delivery_service.create_entry(
            party_id, number, user_id, pizza_admin.id
        ).unwrap()
        if delivered:
            pizza_delivery_service.deliver_entry(entry.id)
        return entry

    yield _wrapper

    for party_id in party_ids:
        for entry in _get_entries(party_id):
            pizza_delivery_service.delete_entry(entry.id)


@pytest.fixture()
def delivered_numbers():
    numbers = []

    def _record(sender, *, event):
        numbers.append(event.number)

    signals.entry_delivered.connect(_record)
    yield numbers
    signals.entry_delivered.disconnect(_record)


def _get_entries(party_id):
    return pizza_delivery_service.get_entries_for_party(party_id, limit=None)


def _find_status(entry):
    return pizza_delivery_service.find_entry(entry.id).status


def _party_url(party, suffix=''):
    return f'{BASE_URL}/pizza-deliveries/parties/{party.id}{suffix}'


def _get_index(client, party, **query):
    response = client.get(_party_url(party), query_string=query)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _visible_numbers(html):
    rows = re.findall(r'<tr data-number="([^"]*)"([^>]*)>', html)
    return {number for number, rest in rows if not rest.endswith(' hidden')}


def _offers_adding(html):
    [tag] = re.findall(r'<form class="pizza-add"[^>]*>', html)
    return not tag.endswith(' hidden>')


def _post_and_follow(client, party, suffix, data):
    """POST, expect a redirect to the list, and return the list's HTML."""
    response = client.post(_party_url(party, suffix), data=data)
    assert response.status_code == 302
    location = response.headers['Location']
    assert f'/pizza-deliveries/parties/{party.id}' in location
    return client.get(location).get_data(as_text=True)


def test_index_for_party_requires_permission(
    make_client, admin_app, party
) -> None:
    """Unauthenticated user gets redirected (not 200)."""
    client = make_client(admin_app)
    url = f'{BASE_URL}/pizza-deliveries/parties/{party.id}'
    response = client.get(url)
    # Without authentication, should get a redirect or 403.
    assert response.status_code in (301, 302, 403)


def test_index_for_party_empty(pizza_admin_client, party) -> None:
    """Authenticated orga sees page (even if empty)."""
    url = f'{BASE_URL}/pizza-deliveries/parties/{party.id}'
    response = pizza_admin_client.get(url)
    assert response.status_code == 200


def test_create_entry_via_form(pizza_admin_client, party) -> None:
    """POST creates entry, redirects to index."""
    url = f'{BASE_URL}/pizza-deliveries/parties/{party.id}'
    form_data = {
        'number': 'TEST-42',
    }
    response = pizza_admin_client.post(url, data=form_data)
    assert response.status_code == 302

    # Verify entry was created.
    entries = pizza_delivery_service.get_entries_for_party(party.id)
    test_entries = [e for e in entries if e.number == 'TEST-42']
    assert len(test_entries) == 1

    # Clean up.
    for entry in test_entries:
        pizza_delivery_service.delete_entry(entry.id)


def test_delete_entry_via_admin(pizza_admin_client, party, pizza_admin) -> None:
    """DELETE removes entry."""
    # Create an entry first.
    result = pizza_delivery_service.create_entry(
        party.id, 'DEL-ADMIN-01', None, pizza_admin.id
    )
    assert result.is_ok()
    entry = result.unwrap()

    url = f'{BASE_URL}/pizza-deliveries/entries/{entry.id}'
    response = pizza_admin_client.delete(url)
    assert response.status_code == 204

    # Verify entry is gone.
    assert pizza_delivery_service.find_entry(entry.id) is None


def test_index_for_party_renders_sort_hooks(
    pizza_admin_client, party, pizza_admin
) -> None:
    """Index renders sort keys per column and loads the sort assets."""
    linked = pizza_delivery_service.create_entry(
        party.id, 'SORT-A9', pizza_admin.id, pizza_admin.id
    ).unwrap()
    unlinked = pizza_delivery_service.create_entry(
        party.id, 'SORT-A10', None, pizza_admin.id
    ).unwrap()
    pizza_delivery_service.deliver_entry(linked.id)

    try:
        url = f'{BASE_URL}/pizza-deliveries/parties/{party.id}'
        response = pizza_admin_client.get(url)
        assert response.status_code == 200
        body = response.get_data(as_text=True)

        assert 'data-pizza-delivery-sortable' in body
        assert body.count('data-sort-key=') == 5
        for key in ('number', 'user', 'status', 'updated_at', 'created_by'):
            assert f'data-sort-key="{key}"' in body
        assert 'pizza-sort-button' not in body

        assert 'data-sort-value="SORT-A9"' in body
        assert 'data-sort-value="SORT-A10"' in body
        assert f'data-sort-value="{pizza_admin.screen_name}"' in body
        assert 'data-sort-value=""' in body
        assert 'data-sort-value="1"' in body
        assert 'data-sort-value="0"' in body

        found = pizza_delivery_service.find_entry(linked.id)
        assert found is not None
        updated_at = found.updated_at.isoformat(timespec='microseconds')
        assert f'data-sort-value="{updated_at}"' in body

        assert 'behavior/pizza_delivery_admin_sort.js' in body
        assert 'style/pizza_delivery_admin.css' in body
    finally:
        pizza_delivery_service.delete_entry(linked.id)
        pizza_delivery_service.delete_entry(unlinked.id)


def test_deliver_selected_marks_all_and_reports_skipped(
    pizza_admin_client, party, other_party, make_entry, delivered_numbers
) -> None:
    first = make_entry('SEL-1')
    second = make_entry('SEL-2')
    late = make_entry('SEL-3', delivered=True)
    foreign = make_entry('SEL-4', party_id=other_party.id)
    delivered_numbers.clear()

    body = _post_and_follow(
        pizza_admin_client,
        party,
        '/deliver_selected',
        {'number': ['SEL-1', 'SEL-2', 'SEL-3', 'SEL-4', 'SEL-5', 'SEL-1']},
    )

    assert _find_status(first) == PizzaDeliveryStatus.DELIVERED
    assert _find_status(second) == PizzaDeliveryStatus.DELIVERED
    assert _find_status(late) == PizzaDeliveryStatus.DELIVERED
    assert _find_status(foreign) == PizzaDeliveryStatus.PENDING
    assert delivered_numbers == ['SEL-1', 'SEL-2']
    assert 'Marked as delivered: SEL-1, SEL-2' in body
    assert 'Already delivered, skipped: SEL-3' in body
    assert 'No longer there: SEL-4, SEL-5' in body


def test_deliver_selected_uses_sorted_order(
    pizza_admin_client, party, make_entry, delivered_numbers
) -> None:
    numbers = [f'ORD-{i}' for i in range(8)]
    for number in numbers:
        make_entry(number)

    _post_and_follow(
        pizza_admin_client,
        party,
        '/deliver_selected',
        {'number': list(reversed(numbers))},
    )

    assert delivered_numbers == numbers


def test_deliver_selected_without_selection(pizza_admin_client, party) -> None:
    body = _post_and_follow(pizza_admin_client, party, '/deliver_selected', {})

    assert 'No pizzas selected.' in body
    assert 'Marked as delivered' not in body


def test_deliver_selected_message_stays_short(
    pizza_admin_client, party
) -> None:
    numbers = [f'LONG-{i:015d}' for i in range(100)]

    body = _post_and_follow(
        pizza_admin_client, party, '/deliver_selected', {'number': numbers}
    )

    assert f'No longer there: {", ".join(numbers[:20])}, +80' in body
    assert numbers[20] not in body


def test_deliver_by_number_delivers_and_redirects(
    pizza_admin_client, party, make_entry
) -> None:
    entry = make_entry('NUM-1')

    body = _post_and_follow(
        pizza_admin_client, party, '/deliver', {'number': ' num-1 '}
    )

    assert _find_status(entry) == PizzaDeliveryStatus.DELIVERED
    assert 'Pizza #NUM-1 marked as delivered.' in body

    body = _post_and_follow(
        pizza_admin_client, party, '/deliver', {'number': 'NUM-1'}
    )

    assert 'Pizza #NUM-1 is already delivered.' in body


def test_index_has_checkboxes_for_pending_entries_only(
    pizza_admin_client, party, make_entry
) -> None:
    make_entry('BOX-"<1')
    make_entry('BOX-2', delivered=True)

    body = pizza_admin_client.get(_party_url(party)).get_data(as_text=True)

    assert 'id="pizza-delivery-selection"' in body
    assert len(re.findall(r'type="checkbox"[^>]* value="BOX-', body)) == 1
    assert 'value="BOX-&#34;&lt;1"' in body
    assert 'aria-label="Select BOX-&#34;&lt;1"' in body
    assert 'data-title-many="Deliver {count} pizzas?"' in body
    # A restored selection would hit the wrong rows after a delivery.
    boxes = re.findall(r'<input type="checkbox"[^>]*>', body)
    assert len(boxes) >= 2
    assert all('autocomplete="off"' in box for box in boxes)
    assert 'behavior/pizza_delivery_admin_list.js' in body


def test_deliver_unknown_number_changes_nothing(
    pizza_admin_client, party
) -> None:
    body = _post_and_follow(
        pizza_admin_client, party, '/deliver', {'number': 'nope-1'}
    )

    assert 'No longer there: NOPE-1' in body
    assert _offers_adding(body)
    assert 'NOPE-1' not in [e.number for e in _get_entries(party.id)]


@pytest.mark.parametrize('suffix', ['', '/deliver'])
@pytest.mark.parametrize(
    ('number', 'message'),
    [
        ('  ', 'Please enter a pizza number.'),
        ('X' * 21, 'Pizza number is too long.'),
    ],
)
def test_invalid_number_is_rejected(
    pizza_admin_client, party, make_entry, suffix, number, message
) -> None:
    count = len(_get_entries(party.id))

    body = _post_and_follow(
        pizza_admin_client, party, suffix, {'number': number}
    )

    assert message in body
    assert len(_get_entries(party.id)) == count


def test_search_filters_by_number_and_guest(
    pizza_admin_client, party, pizza_admin, make_entry
) -> None:
    make_entry('A-10')
    make_entry('A-11', delivered=True)
    make_entry('B-1', user_id=pizza_admin.id)

    body = _get_index(pizza_admin_client, party)
    assert _visible_numbers(body) == {'A-10', 'A-11', 'B-1'}
    assert not _offers_adding(body)

    body = _get_index(pizza_admin_client, party, q=' a-1 ')
    assert _visible_numbers(body) == {'A-10', 'A-11'}
    assert _offers_adding(body)

    body = _get_index(pizza_admin_client, party, q='a-10')
    assert _visible_numbers(body) == {'A-10'}
    assert not _offers_adding(body)

    # A part of a guest name can also be a new number.
    body = _get_index(
        pizza_admin_client, party, q=pizza_admin.screen_name[:20].lower()
    )
    assert _visible_numbers(body) == {'B-1'}
    assert _offers_adding(body)


def test_search_is_escaped_and_limited(pizza_admin_client, party) -> None:
    body = _get_index(pizza_admin_client, party, q='<b>"&1')

    assert '<B>"&1' not in body
    assert 'name="q" value="&lt;B&gt;&#34;&amp;1"' in body

    body = _get_index(pizza_admin_client, party, q='y' * 30)

    assert f'name="q" value="{"Y" * 20}"' in body
    assert 'Y' * 21 not in body


def test_create_leads_to_the_new_entry(
    pizza_admin_client, party, pizza_admin, make_entry, delivered_numbers
) -> None:
    make_entry('OTHER-1')

    body = _post_and_follow(
        pizza_admin_client,
        party,
        '',
        {'number': ' new-1 ', 'username': f' {pizza_admin.screen_name} '},
    )

    [entry] = [e for e in _get_entries(party.id) if e.number == 'NEW-1']
    assert entry.user_id == pizza_admin.id
    assert entry.status == PizzaDeliveryStatus.PENDING
    assert delivered_numbers == []
    assert _visible_numbers(body) == {'NEW-1'}

    body = _post_and_follow(pizza_admin_client, party, '', {'number': 'NEW-1'})

    assert 'already exists for this party.' in body
    assert _visible_numbers(body) == {'NEW-1'}


def test_create_with_unknown_guest_keeps_the_input(
    pizza_admin_client, party, make_entry
) -> None:
    make_entry('OTHER-1')

    response = pizza_admin_client.post(
        _party_url(party), data={'number': 'new-2', 'username': '"><i>nobody'}
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert _offers_adding(body)
    assert 'name="number" value="NEW-2"' in body
    assert 'name="username" value="&#34;&gt;&lt;i&gt;nobody"' in body
    assert 'aria-invalid="true"' in body
    assert '<i>nobody' not in body
    assert [e.number for e in _get_entries(party.id)] == ['OTHER-1']


def test_row_buttons_depend_on_the_status(
    pizza_admin_client, party, pizza_admin, make_entry
) -> None:
    pending = make_entry('ROW-1')
    done = make_entry('ROW-2', delivered=True, user_id=pizza_admin.id)

    body = _get_index(pizza_admin_client, party)

    deliver = 'form="pizza-delivery-deliver" name="number" value="'
    assert body.count(deliver) == 1
    assert f'{deliver}ROW-1"' in body
    assert f'/entries/{done.id}/undeliver' in body
    assert f'/entries/{pending.id}/undeliver' not in body
    assert 'data-title="Delete pizza ROW-1?"' in body
    assert f'{pizza_admin.screen_name} follows this number' in body


@pytest.mark.parametrize('suffix', ['', '/deliver', '/deliver_selected'])
def test_writing_routes_require_permission(
    make_client, admin_app, party, make_entry, admin_without_checkin, suffix
) -> None:
    entry = make_entry('PERM-1')
    client = make_client(admin_app, user_id=admin_without_checkin.id)
    count = len(_get_entries(party.id))

    number = 'PERM-1' if suffix else 'PERM-2'
    response = client.post(_party_url(party, suffix), data={'number': number})

    assert response.status_code == 403
    assert _find_status(entry) == PizzaDeliveryStatus.PENDING
    assert len(_get_entries(party.id)) == count
