"""
tests.integration.services.lan_tournament.test_site_tournament_details
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Render the site tournament page with public details, through the module
templates and the genial-verplant overrides.
"""

from collections.abc import Iterator
from datetime import datetime
from uuid import uuid4

from jinja2 import StrictUndefined
import pytest

from byceps.byceps_app import BycepsApp
from byceps.services.lan_tournament import tournament_service
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    SideChoice,
    TournamentDetails,
)
from byceps.services.party.models import PartyID
from byceps.services.site import site_service
from byceps.services.site.models import SiteID

from tests.helpers import create_site, http_client


SECRET = 'INTERNAL-NOTES-MUST-STAY-PRIVATE'

DETAILS = TournamentDetails(
    participation_prizes=True,
    max_substitutes=0,
    side_choice=SideChoice.HIGHER_SEED,
    map_pool='de_nuke\n<script>alert(1)</script>',
    registration_closes_at=datetime(2026, 10, 9, 15, 0),
    match_minutes=45,
    discord='https://discord.example.org/turnier',
    internal_notes=SECRET,
)

SITES = ['generic', 'genial-verplant']


@pytest.fixture(scope='module')
def details_party(make_brand, make_party):
    brand = make_brand('sitedetailsbrand', 'Site Details Brand')
    return make_party(
        brand, PartyID('lan-party-site-details'), 'LAN Party Site Details'
    )


def _bind_site(site_id: SiteID, server_name: str, party) -> Iterator[None]:
    """Bind the site to the party, then undo it."""
    previous = site_service.find_site(site_id)
    if previous is None:
        create_site(
            site_id,
            party.brand_id,
            server_name=server_name,
            party_id=party.id,
        )
    else:
        _rebind(previous, party.id)

    yield

    if previous is None:
        site_service.delete_site(site_id)
    else:
        _rebind(previous, previous.party_id)


def _rebind(site, party_id):
    site_service.update_site(
        site.id,
        site.title,
        site.server_name,
        party_id,
        site.enabled,
        site.user_account_creation_enabled,
        site.login_enabled,
        site.board_id,
        site.storefront_id,
        site.is_intranet,
        site.check_in_on_login,
        site.archived,
    )


@pytest.fixture(scope='module')
def site_apps(
    database, make_site_app, details_party
) -> Iterator[dict[str, tuple[BycepsApp, str]]]:
    sites = {
        'generic': (SiteID('details-generic'), 'details.acmecon.test'),
        'genial-verplant': (
            SiteID('genial-verplant'),
            'gv-details.acmecon.test',
        ),
    }
    bindings = []
    apps = {}
    for name, (site_id, server_name) in sites.items():
        binding = _bind_site(site_id, server_name, details_party)
        next(binding)
        bindings.append(binding)
        bound_server_name = site_service.get_site(site_id).server_name
        app = make_site_app(bound_server_name, site_id)
        assert app.jinja_env.undefined is StrictUndefined
        apps[name] = (app, bound_server_name)

    yield apps

    for binding in bindings:
        next(binding, None)


def _create_tournament(party, details=None):
    result = tournament_service.create_tournament(
        party.id,
        f'Details {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        details=details,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    return tournament


def _get_page(site_apps, name, tournament) -> str:
    app, server_name = site_apps[name]
    with http_client(app) as client:
        response = client.get(
            f'http://{server_name}/lan-tournaments/{tournament.id}',
            headers={'Accept-Language': 'en'},
        )
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert ('gv-panel-facts' in page) == (name == 'genial-verplant')
    return page


@pytest.mark.parametrize('name', SITES)
def test_public_details_are_shown(site_apps, details_party, name):
    tournament = _create_tournament(details_party, DETAILS)

    page = _get_page(site_apps, name, tournament)

    assert page.count('class="lt-details"') == 1
    assert 'for information only' in page or 'nur der Information' in page
    assert '<dd>0</dd>' in page
    assert 'de_nuke\n&lt;script&gt;' in page
    assert '<script>alert(1)' not in page
    assert '<dd class="text-pre-wrap">https://discord.example.org' in page
    assert 'href="https://discord.example.org' not in page
    # Unset values, `False` and planning fields are left out.
    assert page.count('</dt>\n        <dd') == 6


@pytest.mark.parametrize('name', SITES)
def test_internal_notes_never_reach_the_site(site_apps, details_party, name):
    tournament = _create_tournament(details_party, DETAILS)

    assert SECRET not in _get_page(site_apps, name, tournament)


@pytest.mark.parametrize('name', SITES)
def test_block_is_absent_without_details(site_apps, details_party, name):
    tournament = _create_tournament(
        details_party, TournamentDetails(internal_notes=SECRET)
    )

    page = _get_page(site_apps, name, tournament)

    assert 'lt-details' not in page
    assert SECRET not in page


def test_genial_verplant_override_shows_details(site_apps, details_party):
    tournament = _create_tournament(details_party, DETAILS)

    page = _get_page(site_apps, 'genial-verplant', tournament)

    panel = page[page.index('gv-panel-facts') :]
    panel = panel[: panel.index('</section>')]
    assert 'class="lt-details"' in panel
