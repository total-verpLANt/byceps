from datetime import datetime, timedelta

import pytest

from byceps.database import db
from byceps.services.authn.session.models import CurrentUser
from byceps.services.onsite import onsite_access_service, onsite_service
from byceps.services.onsite.models import ServerKind
from byceps.services.orga_team import orga_team_service
from byceps.services.party.dbmodels import DbParty
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
    ticket_user_management_service,
)

from tests.helpers import create_site, generate_token, log_in_user


@pytest.fixture()
def party(make_brand, make_party):
    return make_party(make_brand())


@pytest.fixture()
def category(party, make_ticket_category):
    return make_ticket_category(party.id, generate_token())


def _make_orga(party, user):
    team = orga_team_service.create_team(party.id, generate_token())
    orga_team_service.create_membership(team.id, user.id, None)


def _current(user, permissions=()):
    return CurrentUser.create_authenticated(user, None, frozenset(permissions))


def test_ticket_user_may_view(admin_app, party, category, make_user):
    user = make_user()
    ticket_creation_service.create_ticket(category, user, user=user)

    assert onsite_access_service.may_view(_current(user), party.id)


def test_buyer_without_a_used_ticket_may_not(
    admin_app, party, category, make_user
):
    buyer = make_user()
    ticket_creation_service.create_ticket(category, buyer)

    assert not onsite_access_service.may_view(_current(buyer), party.id)


def test_transfer_moves_the_access(admin_app, party, category, make_user):
    owner = make_user()
    friend = make_user()
    ticket = ticket_creation_service.create_ticket(category, owner, user=owner)

    ticket_user_management_service.appoint_user(
        ticket.id, friend, owner
    ).unwrap()

    assert not onsite_access_service.may_view(_current(owner), party.id)
    assert onsite_access_service.may_view(_current(friend), party.id)


@pytest.mark.parametrize(
    'permission', ['onsite.view', 'onsite.manage', 'announcement.publish']
)
def test_permission_without_ticket_or_team_may_view(
    admin_app, party, make_user, permission
):
    user = _current(make_user(), {permission})

    assert onsite_access_service.may_view(user, party.id)


def test_team_membership_alone_gives_no_access(admin_app, party, make_user):
    user = make_user()
    _make_orga(party, user)

    assert not onsite_access_service.may_view(_current(user), party.id)


def test_revoked_ticket_gives_no_access(admin_app, party, category, make_user):
    user = make_user()
    ticket = ticket_creation_service.create_ticket(category, user, user=user)

    ticket_revocation_service.revoke_ticket(ticket.id, user)

    assert not onsite_access_service.may_view(_current(user), party.id)


def test_checked_in_only_after_check_in(admin_app, party, category, make_user):
    user = make_user()
    ticket = ticket_creation_service.create_ticket(category, user, user=user)

    assert not onsite_access_service.is_checked_in(user.id, party.id)

    ticket.user_checked_in = True
    db.session.commit()

    assert onsite_access_service.is_checked_in(user.id, party.id)


@pytest.mark.parametrize(
    'permission', ['onsite.view', 'onsite.manage', 'announcement.publish']
)
def test_permission_may_see_strip_without_check_in(
    admin_app, party, make_user, permission
):
    user = _current(make_user(), {permission})

    assert onsite_access_service.may_see_strip(user, party.id)


def test_guest_may_see_strip_only_after_check_in(
    admin_app, party, category, make_user
):
    user = make_user()
    ticket = ticket_creation_service.create_ticket(category, user, user=user)
    _make_orga(party, user)

    assert not onsite_access_service.may_see_strip(_current(user), party.id)

    ticket.user_checked_in = True
    db.session.commit()

    assert onsite_access_service.may_see_strip(_current(user), party.id)


# fmt: off
@pytest.mark.parametrize(
    ('permissions', 'may_edit', 'may_edit_messages'),
    [
        ({'onsite.manage'},                         True,  False),
        ({'announcement.publish'},                  False, True),
        ({'onsite.manage', 'announcement.publish'}, True,  True),
        ({'onsite.view'},                           False, False),
        (set(),                                     False, False),
    ],
)
# fmt: on
def test_editing_needs_its_permission(
    admin_app, make_user, permissions, may_edit, may_edit_messages
):
    user = _current(make_user(), permissions)

    assert onsite_access_service.may_edit(user) == may_edit
    assert onsite_access_service.may_edit_messages(user) == may_edit_messages


def test_state_leaks_no_addresses_before_the_party(
    admin_app,
    make_brand,
    make_email_config,
    make_party,
    make_site_app,
    make_ticket_category,
    make_user,
    make_client,
):
    brand = make_brand()
    make_email_config(brand.id)
    party = make_party(brand)
    server_name = f'{generate_token()}.onsite.test'
    site = create_site(
        generate_token(), brand.id, server_name=server_name, party_id=party.id
    )
    app = make_site_app(server_name, site.id)

    db_party = db.session.get(DbParty, party.id)
    db_party.starts_at = datetime.utcnow() + timedelta(days=2)
    db_party.ends_at = datetime.utcnow() + timedelta(days=4)
    db.session.commit()

    orga = make_user()
    onsite_service.create_server(
        party.id,
        name='Counter server',
        address='10.37.0.21:27015',
        kind=ServerKind.game,
        hidden=False,
        initiator_id=orga.id,
    ).unwrap()

    guest = make_user()
    category = make_ticket_category(party.id, generate_token())
    ticket_creation_service.create_ticket(category, guest, user=guest)
    log_in_user(guest.id)
    client = make_client(app, user_id=guest.id)

    response = client.get(f'http://{server_name}/onsite/state')

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'ons-server' in body
    assert '10.37.0.21' not in body
    assert 'Counter server' not in body
