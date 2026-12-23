"""
tests.integration.blueprints.site.genial_verplant.test_draft_profile
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re
from types import SimpleNamespace

import pytest

from byceps.services.orga_team import orga_team_service
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
)
from byceps.services.user_badge import (
    user_badge_awarding_service,
    user_badge_service,
)

from tests.helpers import log_in_user


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, url
    html = response.get_data(as_text=True)
    return html[html.index('<main') : html.index('</main>')]


@pytest.fixture(scope='module')
def profiles(gv_app, gv_party, brand, make_user, make_ticket_category):
    member = make_user('GvProfileMember')
    other = make_user('GvProfileOther')
    log_in_user(member.id)

    team = orga_team_service.create_team(gv_party.id, 'GvProfileOrgas')
    membership = orga_team_service.create_membership(team.id, other.id, None)
    category = make_ticket_category(gv_party.id, 'GvProfile')
    ticket = ticket_creation_service.create_ticket(category, other, user=other)

    for name, count in [('twice', 2), ('once', 1)]:
        badge = user_badge_service.create_badge(
            f'gv-profile-{name}-{member.id}',
            f'Abzeichen {name} {member.id}',
            'gv-profile.svg',
            description=f'Beschreibung {name}',
            brand_id=brand.id,
        )
        for _ in range(count):
            user_badge_awarding_service.award_badge_to_user(badge, member)

    yield SimpleNamespace(member=member, other=other)

    ticket_revocation_service.revoke_ticket(ticket.id, member)
    orga_team_service.delete_membership(membership.id)
    orga_team_service.delete_team(team.id)


@pytest.fixture
def client(make_client, gv_app, profiles):
    client = make_client(gv_app, user_id=profiles.member.id)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    return client


def test_own_profile_panel_is_private(client, anonymous, profiles):
    url = f'/users/{profiles.member.id}'

    own = _get(client, url)
    foreign = _get(anonymous, url)

    [panel] = re.findall(
        r'<aside class="gv-paper gv-private">.*?</aside>', own, re.S
    )
    assert re.findall(r'<a class="gv-line" href="([^"]*)"', panel) == [
        '/tickets/mine',
        '/shop/orders',
        '/users/me/settings',
    ]
    assert 'Profil bearbeiten' in own
    assert 'Meine Abzeichen' in own
    for text in ['Nur für dich', 'gv-private', 'Profil bearbeiten']:
        assert text not in foreign


def test_foreign_profile_offers_message(client, anonymous, profiles):
    url = f'/users/{profiles.other.id}'
    link = f'href="/user_messages/to/{profiles.other.id}'

    for html in [_get(client, url), _get(anonymous, url)]:
        [panel] = re.findall(
            r'<aside class="gv-paper gv-contact">.*?</aside>', html, re.S
        )
        assert link in panel
    own = _get(client, f'/users/{profiles.member.id}')
    assert '/user_messages/to/' not in own


def test_badges_show_description_and_quantity(anonymous, profiles):
    html = _get(anonymous, f'/users/{profiles.member.id}')

    rows = re.findall(r'<li class="gv-award">.*?</li>', html, re.S)
    assert len(rows) == 2
    once, twice = rows
    assert 'Beschreibung once' in once
    assert '&times;' not in once
    assert 'Beschreibung twice' in twice
    assert '&times;2' in twice
    assert f'Abzeichen twice {profiles.member.id}</a>' in twice
    assert 'gv-profile.svg' in twice


def test_orga_and_ticket_marks(anonymous, profiles):
    marked = _get(anonymous, f'/users/{profiles.other.id}')
    unmarked = _get(anonymous, f'/users/{profiles.member.id}')

    assert 'gv-mark--orga' in marked
    assert 'GvProfileOrgas' in marked
    assert re.search(
        r'gv-mark--ticket"[^>]*>.*?Ticket #37</span>', marked, re.S
    )
    assert 'gv-mark' not in unmarked
    assert 'Noch keine Abzeichen.' in marked
