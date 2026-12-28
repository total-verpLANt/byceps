"""
tests.integration.services.lan_tournament.test_admin_list_page
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The tournament list page and its detail pane through a real admin app.
"""

from dataclasses import dataclass
from io import BytesIO
import json
import re
from uuid import uuid4
from zipfile import ZipFile

import pytest

from byceps.services.lan_tournament import (
    tournament_orga_service,
    tournament_service,
    tournament_template_service,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_category import (
    TournamentCategory,
)
from byceps.services.lan_tournament.models.tournament_details import (
    SeedingMethod,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import Party, PartyID
from byceps.services.user.models import User

from tests.helpers import log_in_user


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'

PARTY_ID = PartyID('lan-party-list-page')
SIBLING_PARTY_ID = PartyID('lan-party-list-page-b')
FOREIGN_PARTY_ID = PartyID('lan-party-list-foreign')

_ALL_PERMISSIONS = {
    'admin.access',
    'lan_tournament.view',
    'lan_tournament.create',
    'lan_tournament.update',
    'lan_tournament.administrate',
    'lan_tournament.orga_assign',
}

_NOTES = 'TOP SECRET planning note'


@dataclass(frozen=True)
class World:
    party: Party
    admin: User
    client: object
    viewer_client: object
    main: object
    fun: object
    sibling: object
    foreign: object


def _create(party_id, name, **kwargs):
    kwargs.setdefault('tournament_status', TournamentStatus.DRAFT)
    tournament, _ = tournament_service.create_tournament(
        party_id, name, **kwargs
    ).unwrap()
    return tournament


@pytest.fixture(scope='module')
def world(
    make_brand, make_party, make_admin, make_client, admin_app, make_user
):
    brand = make_brand('listpagebrand', 'List Page Brand')
    other_brand = make_brand('listforeignbrand', 'List Foreign Brand')
    party = make_party(brand, PARTY_ID, 'List Page Party')
    make_party(brand, SIBLING_PARTY_ID, 'List Page Sibling')
    make_party(other_brand, FOREIGN_PARTY_ID, 'List Foreign Party')

    admin = make_admin(_ALL_PERMISSIONS)
    viewer = make_admin({'admin.access', 'lan_tournament.view'})
    for user in (admin, viewer):
        log_in_user(user.id)

    main = _create(
        PARTY_ID,
        'List Main Cup',
        category=TournamentCategory.MAIN,
        position=1,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_teams=16,
        max_players_in_team=5,
        tournament_status=TournamentStatus.ONGOING,
        description='Bring a mouse.',
        details=TournamentDetails(
            seeding_method=SeedingMethod.MANUAL,
            contact='Orga desk',
            internal_notes=_NOTES,
        ),
    )
    fun = _create(
        PARTY_ID,
        'List Fun Cup',
        category=TournamentCategory.FUN,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.HIGHSCORE,
        max_players=32,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    )
    sibling = _create(SIBLING_PARTY_ID, 'List Sibling Cup')
    foreign = _create(FOREIGN_PARTY_ID, 'List Foreign Cup')

    orga = make_user(screen_name='ListPageOrga')
    tournament_orga_service.assign_orga(main.id, orga.id, admin.id).unwrap()
    tournament_orga_service.assign_orga(fun.id, admin.id, admin.id).unwrap()
    tournament_template_service.create_template(
        brand.id, 'A template', {}, None, admin.id
    ).unwrap()

    return World(
        party=party,
        admin=admin,
        client=make_client(admin_app, user_id=admin.id),
        viewer_client=make_client(admin_app, user_id=viewer.id),
        main=main,
        fun=fun,
        sibling=sibling,
        foreign=foreign,
    )


def _list_url(query='') -> str:
    return f'{BASE_URL}/for_party/{PARTY_ID}{query}'


def _get(client, url):
    response = client.get(url, headers={'Accept-Language': 'en'})
    assert response.status_code == 200, (url, response.status_code)
    return response.get_data(as_text=True)


def _pane_of(html: str) -> str:
    return html[html.index('data-list-detail=') : html.index('</aside>')]


def _text(html: str) -> str:
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', html)).strip()


def test_list_shows_tabs_with_counts(world):
    html = _get(world.client, _list_url())

    tabs = html[html.index('<nav class="lt-admin-list__tabs') :]
    tabs = tabs[: tabs.index('</nav>')]
    # The templates are those of all brands.
    templates = str(tournament_template_service.count_templates())
    assert re.findall(r'lt-admin-list__count">(\d+)<', tabs) == [
        '2',
        templates,
        '0',
    ]
    assert '2 of 2 tournaments' in html

    # Rows in category order, carrying what the client sorts and filters by.
    ids = re.findall(r'data-tournament-id="([^"]+)"', html)
    assert ids == [str(world.main.id), str(world.fun.id)]
    row = html[html.index(f'data-tournament-id="{world.main.id}"') :]
    row = row[: row.index('</tr>')]
    assert 'data-status="ONGOING"' in row
    assert 'data-utilisation="0.0000"' in row
    assert 'data-position="0"' in row
    assert f'selected={world.main.id}' in row
    assert '5v5 · Single Elim.' in _text(row)
    assert '0 / 16 Teams' in _text(row)


def test_selected_tournament_fills_pane(world):
    first = _pane_of(_get(world.client, _list_url()))
    assert f'data-list-detail="{world.main.id}"' in first

    html = _get(world.client, _list_url(f'?selected={world.fun.id}'))
    assert f'data-list-detail="{world.fun.id}"' in _pane_of(html)

    pane = _pane_of(_get(world.client, _list_url()))
    assert 'ListPageOrga' in pane
    assert '5v5 · Single elimination' in _text(pane)
    assert 'lt-admin-list__chevron" aria-hidden="true"' in html
    assert 'Manual' in _text(pane)
    preview = pane[pane.index('lt-admin-list__preview') :]
    preview = preview[: preview.index('</dialog>')]
    assert 'Orga desk' in preview and 'Bring a mouse.' in preview
    assert _NOTES not in html
    assert _NOTES not in _get(world.client, _list_url())

    config = json.loads(
        re.search(
            r'data-list-simulation-config>(.*?)</script>', pane, re.S
        ).group(1)
    )
    assert config['settings']['game_format'] == 'ONE_V_ONE'
    assert config['settings']['elimination_mode'] == 'SINGLE_ELIMINATION'
    assert (config['count'], config['max']) == (16, 16)
    assert 'Final' in config['strings']


def test_pane_route_returns_only_the_fragment(world):
    url = f'{BASE_URL}/tournaments/{world.fun.id}/pane'
    response = world.client.get(url)

    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    html = response.get_data(as_text=True)
    assert f'data-list-detail="{world.fun.id}"' in html
    assert '<html' not in html

    for unknown in (uuid4(), 'not-a-uuid'):
        response = world.client.get(f'{BASE_URL}/tournaments/{unknown}/pane')
        assert response.status_code == 404


def test_selected_from_other_party_gives_404(world):
    for raw in (world.sibling.id, world.foreign.id, uuid4(), 'nope', ''):
        response = world.client.get(_list_url(f'?selected={raw}'))
        assert response.status_code == 404, raw


def test_drag_handles_only_with_update_permission(world):
    html = _get(world.client, _list_url())
    assert html.count('class="drag-handle"') == 2
    assert 'lan_tournament_sort.js' in html

    html = _get(world.viewer_client, _list_url())
    assert 'drag-handle' not in html
    assert 'lan_tournament_sort.js' not in html


def test_supervised_view_lists_only_own(world):
    html = _get(world.client, _list_url('?assignment=mine'))

    assert re.findall(r'data-tournament-id="([^"]+)"', html) == [
        str(world.fun.id)
    ]
    assert f'data-list-detail="{world.fun.id}"' in html
    assert 'drag-handle' not in html
    assert f'assignment=mine&amp;selected={world.fun.id}' in html.replace(
        f'selected={world.fun.id}&amp;assignment=mine',
        f'assignment=mine&amp;selected={world.fun.id}',
    )
    tabs = html[html.index('<nav class="lt-admin-list__tabs') :]
    assert re.search(r'lt-admin-list__count">1<', tabs)

    response = world.client.get(
        _list_url(f'?assignment=mine&selected={world.main.id}')
    )
    assert response.status_code == 404


def test_pane_buttons_follow_permissions(world):
    tournament_id = world.main.id
    markers = {
        'update': f'/tournaments/{tournament_id}/update"',
        'duplicate': f'copy_from={tournament_id}',
        'template': f'/tournaments/{tournament_id}/template"',
        'status': 'Change status',
        'export': f'/tournaments/{tournament_id}/export"',
        'participants': f'/tournaments/{tournament_id}/participants"',
    }

    full = _pane_of(_get(world.client, _list_url()))
    limited = _pane_of(_get(world.viewer_client, _list_url()))

    assert {k for k, v in markers.items() if v in full} == set(markers)
    assert {k for k, v in markers.items() if v in limited} == {
        'export',
        'participants',
    }


def test_copy_dialog_loads_one_party_at_a_time(world):
    def options(html):
        select = re.search(r'name="copy_from">(.*?)</select>', html, re.S)
        return re.findall(r'<option value="([^"]+)"', select.group(1))

    html = _get(world.client, _list_url())
    assert set(options(html)) == {str(world.main.id), str(world.fun.id)}
    assert str(SIBLING_PARTY_ID) in html
    assert str(FOREIGN_PARTY_ID) not in html

    html = _get(world.client, _list_url(f'?copy_party={SIBLING_PARTY_ID}'))
    assert options(html) == [str(world.sibling.id)]
    assert '<details class="lt-admin-list__more" open>' in html

    response = world.client.get(_list_url(f'?copy_party={FOREIGN_PARTY_ID}'))
    assert response.status_code == 404

    assert 'name="copy_from"' not in _get(world.viewer_client, _list_url())


def test_export_all_returns_one_document_per_tournament(world):
    response = world.client.post(f'{_list_url()}/export')

    assert response.status_code == 200
    with ZipFile(BytesIO(response.get_data())) as archive:
        assert len(archive.namelist()) == 2


def test_dialogs_of_the_head_follow_permissions(world):
    html = _get(world.client, _list_url())
    assert 'data-list-box="duplicate"' in html
    dialog = html[html.index('data-list-box="import"') :]
    dialog = dialog[: dialog.index('</dialog>')]
    assert f'/for_party/{PARTY_ID}/import"' in dialog
    assert 'name="action" value="check"' in dialog
    assert 'name="config_file"' in dialog
    assert f'data-list-duplicate="{world.main.id}"' in html

    html = _get(world.viewer_client, _list_url())
    assert 'data-list-box=' not in html
    assert 'data-list-duplicate=' not in html


def test_supervised_foot_counts_all_tournaments_of_the_party(world):
    html = _get(world.client, _list_url('?assignment=mine'))

    assert 'data-total="2"' in html
    assert '1 of 2 tournaments' in html
    assert 'aria-current="true">Supervised by me</a>' in html


def test_template_cards_name_one_tournament_of_a_category(world):
    template = tournament_template_service.create_template(
        world.party.brand_id,
        'A main template',
        {'category': 'MAIN'},
        None,
        world.admin.id,
    ).unwrap()

    html = _get(world.client, f'{_list_url()}/templates')

    assert 'Main tournament</dd>' in html
    tournament_template_service.delete_template(
        template.id, world.admin.id
    ).unwrap()


def test_saving_a_template_is_announced_once(world):
    templates_url = f'{_list_url()}/templates'
    world.client.post(f'{BASE_URL}/tournaments/{world.fun.id}/template')

    first = _get(world.client, templates_url)
    second = _get(world.client, templates_url)

    assert 'data-list-toast>Template saved</p>' in first
    assert 'data-list-toast' not in second
    for template in tournament_template_service.get_templates():
        if template.name == world.fun.name:
            tournament_template_service.delete_template(
                template.id, world.admin.id
            ).unwrap()


def test_import_page_says_that_the_import_failed(world):
    response = world.client.post(
        f'{_list_url()}/import',
        headers={'Accept-Language': 'en'},
        data={
            'action': 'check',
            'config_file': (BytesIO(b'{}'), 'config.json'),
        },
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'Import failed' in html
