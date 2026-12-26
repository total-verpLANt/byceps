"""
tests.integration.blueprints.site.genial_verplant.test_chairs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
import re

from flask_babel import force_locale, gettext
import pytest

from byceps.services.party import party_service
from byceps.services.seating import seat_service, seating_area_service
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
    ticket_seat_management_service,
)
from byceps.services.ticketing.models.ticket import ChairSource

from tests.helpers import log_in_user

from .conftest import update_party


@pytest.fixture
def ticketing_enabled(gv_app, gv_party):
    party = party_service.get_party(gv_party.id)
    update_party(
        party,
        starts_at=datetime(2038, 4, 2, 15, 0),
        ends_at=datetime(2038, 4, 4, 8, 0),
        ticket_management_enabled=True,
        seat_management_enabled=False,
    )
    yield
    update_party(party)


@pytest.fixture(scope='module')
def ticket_category(gv_app, gv_party, make_ticket_category):
    return make_ticket_category(gv_party.id, 'Entry GV Chairs')


@pytest.fixture(scope='module')
def hall(gv_app, gv_party, ticket_category):
    area = seating_area_service.create_area(
        gv_party.id, 'gv-chair-hall', 'Stuhlhalle'
    )
    seat = seat_service.create_seat(area.id, 10, 10, ticket_category.id)
    yield area
    seat_service.delete_seat(seat.id)
    seating_area_service.delete_area(area.id)


@pytest.fixture
def ticket(ticketing_enabled, ticket_category, reader):
    owner, _ = reader
    ticket = ticket_creation_service.create_ticket(
        ticket_category, owner, user=owner
    )
    yield ticket
    ticket_revocation_service.revoke_ticket(ticket.id, owner)


def _choose_chair(ticket, user):
    ticket_seat_management_service.set_chair_source(
        ticket.id, ChairSource.venue, user
    ).unwrap()


def _get_html(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.mark.parametrize('viewer', ['owner', 'other_user', 'anonymous'])
def test_profile_shows_chair_data_to_owner_only(
    gv_app, reader, anonymous, make_user, make_client, ticket, viewer
):
    owner, owner_client = reader
    _choose_chair(ticket, owner)
    if viewer == 'owner':
        client = owner_client
    elif viewer == 'anonymous':
        client = anonymous
    else:
        other = make_user()
        log_in_user(other.id)
        client = make_client(gv_app, user_id=other.id)
        client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    with gv_app.test_request_context(), force_locale('de'):
        state = gettext('Needs a provided chair')

    html = _get_html(client, f'/users/{owner.id}')

    for value in (ticket.code, state, f'/tickets/mine#ticket-{ticket.id}'):
        assert (value in html) == (viewer == 'owner'), value


def test_seating_plan_meter_counts_places(hall, anonymous):
    html = _get_html(anonymous, '/seating/areas/gv-chair-hall')

    assert '<span class="gv-remaining">1 Platz frei</span>' in html
    assert 'noch verfügbar' not in html
    assert (
        'data-gv-free-none="Kein Platz frei" '
        'data-gv-free-one="%d Platz frei" '
        'data-gv-free-many="%d Plätze frei"'
    ) in html
    assert re.search(r'<span class="gv-percent">[\d,]+ %</span>', html)


@pytest.mark.parametrize('url', ['/dashboard', '/seating/areas/gv-chair-hall'])
def test_chair_prompt_disappears_after_choice(hall, reader, ticket, url):
    owner, client = reader
    link = f'href="/tickets/mine#ticket-{ticket.id}"'

    before = _get_html(client, url)
    _choose_chair(ticket, owner)
    after = _get_html(client, url)

    assert 'class="gv-prompt"' in before
    assert link in before
    assert 'class="gv-prompt"' not in after
    assert link not in after
