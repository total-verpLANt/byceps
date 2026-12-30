from flask import url_for
import pytest

from byceps.services.menu_card import menu_card_service

from tests.helpers import log_in_user


BLUEPRINT_PREFIX = 'menu_card_admin.'
BASE_URL = 'http://admin.acmecon.test'


def test_each_admin_route_needs_the_permission(
    admin_app,
    make_client,
    make_admin,
    menu_admin_client,
    route_values,
):
    checkin_admin = make_admin({'admin.access', 'ticketing.checkin'})
    log_in_user(checkin_admin.id)
    plain_admin = make_admin({'admin.access'})
    log_in_user(plain_admin.id)

    clients = {
        'anonymous': make_client(admin_app),
        'no permission': make_client(admin_app, user_id=plain_admin.id),
        'ticketing.checkin': make_client(admin_app, user_id=checkin_admin.id),
    }

    routes = _collect_routes(admin_app, route_values)
    assert len(routes) >= 25

    failures = [
        (actor, method, url, status)
        for actor, client in clients.items()
        for method, url in routes
        if (status := client.open(url, method=method).status_code) != 403
    ]

    assert failures == []


def test_writes_reject_get(admin_app, menu_admin_client, route_values):
    routes = _collect_routes(admin_app, route_values)
    readable = {url for method, url in routes if method == 'GET'}
    write_only = sorted(
        {url for method, url in routes if method == 'POST'} - readable
    )

    assert any(url.endswith('/publish') for url in write_only)
    assert any(url.endswith('/delete') for url in write_only)
    assert any(url.endswith('/available') for url in write_only)

    assert {method for method, _ in routes} == {'GET', 'POST'}
    for url in write_only:
        assert menu_admin_client.get(url).status_code == 405, url


@pytest.fixture()
def route_values(menu_party, make_card):
    card = make_card(menu_party, 'Guarded', 'catering')
    section = card.sections[0]

    yield {
        'party_id': menu_party.id,
        'card_id': card.id,
        'section_id': section.id,
        'item_id': section.items[0].id,
        'view': 'poster',
    }

    # Nothing may have changed the menu.
    assert menu_card_service.find_card(card.id) == card


def _collect_routes(app, values) -> list[tuple[str, str]]:
    """Return method and URL of each route of the blueprint."""
    with app.test_request_context(base_url=BASE_URL):
        return [
            (
                method,
                url_for(
                    rule.endpoint,
                    **{name: values[name] for name in rule.arguments},
                ),
            )
            for rule in app.url_map.iter_rules()
            if rule.endpoint.startswith(BLUEPRINT_PREFIX)
            and not rule.endpoint.endswith('.static')
            for method in rule.methods - {'HEAD', 'OPTIONS'}
        ]
