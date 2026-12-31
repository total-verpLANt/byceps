import re

import pytest
from sqlalchemy import event

from byceps.database import db
from byceps.services.pizza_delivery import pizza_delivery_service
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
)
from byceps.util.uuid import generate_uuid7


BASE_URL = 'http://admin.acmecon.test/pizza-deliveries'


@pytest.fixture()
def party(make_party, brand):
    party = make_party(brand)
    yield party
    for entry in pizza_delivery_service.get_entries_for_party(
        party.id, limit=None
    ):
        pizza_delivery_service.delete_entry(entry.id)


@pytest.fixture()
def make_ticket_user(make_user, make_ticket_category):
    categories = {}

    def _wrapper(party, screen_name='__random__'):
        if party.id not in categories:
            categories[party.id] = make_ticket_category(
                party.id, str(generate_uuid7())
            )
        user = make_user(screen_name)
        ticket = ticket_creation_service.create_ticket(
            categories[party.id], user, user=user
        )
        return user, ticket

    return _wrapper


def _suffix():
    return generate_uuid7().hex[-10:]


def _create_entry(party, number, user_id, creator):
    return pizza_delivery_service.create_entry(
        party.id, number, user_id, creator.id
    ).unwrap()


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _list_url(party):
    return f'{BASE_URL}/parties/{party.id}'


def _edit_url(entry):
    return f'{BASE_URL}/entries/{entry.id}/edit'


def _suggestions(html):
    [datalist] = re.findall(
        r'<datalist id="[^"]+">(.*?)</datalist>', html, re.S
    )
    return re.findall(r'<option value="([^"]*)" data-meta="([^"]*)">', datalist)


@pytest.mark.parametrize('page', ['list', 'edit'])
def test_suggestions_are_the_ticket_users_of_the_party(
    pizza_admin_client,
    pizza_admin,
    party,
    make_party,
    brand,
    make_ticket_user,
    page,
) -> None:
    suffix = _suffix()
    zoe, _ = make_ticket_user(party, f'zoe-{suffix}')
    anna, _ = make_ticket_user(party, f'Anna-{suffix}')
    revoked, ticket = make_ticket_user(party, f'revoked-{suffix}')
    ticket_revocation_service.revoke_ticket(ticket.id, pizza_admin)
    make_ticket_user(make_party(brand), f'elsewhere-{suffix}')
    make_ticket_user(party, None)
    entry = _create_entry(party, 'S-1', None, pizza_admin)
    for number in ('B-2', 'A-1', 'C-3', 'D-4', 'E-5'):
        _create_entry(party, number, zoe.id, pizza_admin)

    url = _list_url(party) if page == 'list' else _edit_url(entry)
    html = _get(pizza_admin_client, url)

    assert _suggestions(html) == [
        (anna.screen_name, ''),
        (zoe.screen_name, '#A-1, #B-2, #C-3, +2'),
    ]
    assert 'data-user-search="fill"' in html
    assert 'behavior/lan_tournament_user_search.js' in html
    assert 'style/lan_tournament_user_search.css' in html


@pytest.mark.parametrize('page', ['list', 'edit'])
def test_suggested_names_are_escaped(
    pizza_admin_client, pizza_admin, party, make_ticket_user, page
) -> None:
    suffix = _suffix()
    make_ticket_user(party, f'"><i>{suffix}')
    entry = _create_entry(party, 'E-1', None, pizza_admin)

    url = _list_url(party) if page == 'list' else _edit_url(entry)
    html = _get(pizza_admin_client, url)

    assert f'<i>{suffix}' not in html
    assert f'value="&#34;&gt;&lt;i&gt;{suffix}"' in html


@pytest.mark.parametrize('page', ['list', 'edit'])
def test_query_count_does_not_grow_with_ticket_users(
    admin_app, pizza_admin_client, pizza_admin, party, make_ticket_user, page
) -> None:
    entry = _create_entry(party, 'Q-1', None, pizza_admin)
    url = _list_url(party) if page == 'list' else _edit_url(entry)
    make_ticket_user(party)

    def count_queries():
        statements = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        with admin_app.app_context():
            engine = db.engine
        event.listen(engine, 'before_cursor_execute', record)
        try:
            html = _get(pizza_admin_client, url)
        finally:
            event.remove(engine, 'before_cursor_execute', record)
        return len(statements), len(_suggestions(html))

    count_queries()  # warm up
    queries_before, suggested_before = count_queries()
    for i in range(5):
        user, _ = make_ticket_user(party)
        _create_entry(party, f'Q-{i + 2}', user.id, pizza_admin)
    queries_after, suggested_after = count_queries()

    assert (suggested_before, suggested_after) == (1, 6)
    assert queries_after == queries_before


def test_chosen_name_links_and_clearing_removes_the_link(
    pizza_admin_client, pizza_admin, party, make_ticket_user
) -> None:
    user, _ = make_ticket_user(party)

    response = pizza_admin_client.post(
        _list_url(party),
        data={'number': 'L-1', 'username': user.screen_name},
    )
    assert response.status_code == 302
    [entry] = pizza_delivery_service.get_entries_for_party(party.id)
    assert entry.user_id == user.id

    update_url = f'{BASE_URL}/entries/{entry.id}/update'
    response = pizza_admin_client.post(update_url, data={'username': ''})
    assert response.status_code == 302
    assert pizza_delivery_service.find_entry(entry.id).user_id is None

    response = pizza_admin_client.post(
        update_url, data={'username': user.screen_name}
    )
    assert response.status_code == 302
    assert pizza_delivery_service.find_entry(entry.id).user_id == user.id


def test_typed_name_without_ticket_or_unknown(
    pizza_admin_client, pizza_admin, party
) -> None:
    entry = _create_entry(party, 'U-1', None, pizza_admin)
    update_url = f'{BASE_URL}/entries/{entry.id}/update'

    response = pizza_admin_client.post(
        update_url, data={'username': 'nobody-"<x'}
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'value="nobody-&#34;&lt;x"' in html
    assert 'not found.' in html
    assert pizza_delivery_service.find_entry(entry.id).user_id is None

    response = pizza_admin_client.post(
        update_url, data={'username': pizza_admin.screen_name}
    )
    assert response.status_code == 302
    assert pizza_delivery_service.find_entry(entry.id).user_id == pizza_admin.id
