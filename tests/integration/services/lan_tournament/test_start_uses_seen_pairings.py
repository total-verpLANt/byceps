"""
tests.integration.services.lan_tournament.test_start_uses_seen_pairings
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A start sends the code of the generated pairings that the page showed,
and is refused without it or with an outdated one.
"""

from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import uuid4

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
    tournament_repository,
    tournament_seeding_service as svc,
    tournament_service,
    tournament_start_check_service,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament.test_start_check_routes import (
    _bind_site,
    _form_ending,
    _hidden,
    ADMIN,
    Client,
    german,  # noqa: F401
    german_translations,  # noqa: F401
    SITES,
)


PARTY_ID = PartyID('lan-party-seen-pairings')

S = TournamentStatus

UNSEEN = 'Diese Seite ist veraltet.'
SURFACES = ['admin-overview', 'admin-pane', 'generic', 'genial-verplant']


@pytest.fixture(autouse=True)
def everybody_is_here(monkeypatch):
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        lambda tournament: [],
    )


@pytest.fixture(autouse=True)
def _clean_session(admin_app):
    yield
    db.session.rollback()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('seenpairingsbrand', 'Seen Pairings Brand')
    return make_party(brand, PARTY_ID, 'LAN Party Seen Pairings')


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:6]
    return [make_user(f'Seen{i}x{token}') for i in range(4)]


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'}
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def orga(make_user):
    user = make_user(f'SeenOrga{uuid4().hex[:8]}')
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def site_apps(database, make_site_app, party):
    bindings, apps = [], {}
    for name in ('generic', 'genial-verplant'):
        site_id, server_name = SITES[name]
        binding = _bind_site(site_id, f'seen-{server_name}', party)
        site = next(binding)
        bindings.append(binding)
        apps[name] = (
            make_site_app(site.server_name, site.id),
            f'http://{site.server_name}/lan-tournaments',
        )

    yield apps

    for binding in bindings:
        next(binding, None)


@pytest.fixture
def make_tournament(party, users, orga):
    created = []

    def _make(format_=GameFormat.ONE_V_ONE, *, generate='seeding'):
        mode = EliminationMode.SINGLE_ELIMINATION
        extra = {}
        if format_ is GameFormat.HIGHSCORE:
            mode = EliminationMode.NONE
            extra['score_ordering'] = ScoreOrdering.HIGHER_IS_BETTER
            generate = None
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID,
            f'Seen Pairings {uuid4().hex[:8]}',
            contestant_type=ContestantType.SOLO,
            game_format=format_,
            elimination_mode=mode,
            tournament_status=S.REGISTRATION_CLOSED,
            **extra,
        ).unwrap()
        created.append(tournament)
        for user in users:
            tournament_repository.create_participant(
                TournamentParticipant(
                    id=TournamentParticipantID(generate_uuid7()),
                    user_id=user.id,
                    tournament_id=tournament.id,
                    substitute_player=False,
                    team_id=None,
                    created_at=datetime.now(UTC),
                )
            )
        db.session.commit()
        tournament_orga_service.assign_orga(
            tournament.id, orga.id, orga.id
        ).unwrap()
        if generate == 'seeding':
            _generate(tournament, orga)
        elif generate == 'legacy':
            tournament_match_service.generate_single_elimination_bracket(
                tournament.id, initiator_id=orga.id
            ).unwrap()
        return tournament

    yield _make
    db.session.rollback()
    for tournament in created:
        if tournament_repository.find_tournament(tournament.id) is not None:
            tournament_service.delete_tournament(tournament.id)


@pytest.fixture
def make_surface(admin_app, admin, orga, site_apps):
    def _make(name, tournament):
        if name.startswith('admin'):
            base = f'/tournaments/{tournament.id}'
            client = Client(admin_app, ADMIN, admin)
            page = base if name == 'admin-overview' else f'{base}/pane'
            start = f'{base}/start'
        else:
            app, url = site_apps[name]
            client = Client(app, url, orga)
            page = f'/{tournament.id}'
            start = f'/orga/tournaments/{tournament.id}/start'
        return SimpleNamespace(client=client, page=page, start=start)

    return _make


def _generate(tournament, orga):
    board = svc.get_board(tournament.id).unwrap()
    svc.generate_from_seeding(
        tournament.id, expected_version=board.version, initiator_id=orga.id
    ).unwrap()


def _swap(tournament, orga):
    board = svc.get_board(tournament.id).unwrap()
    svc.apply_action(
        tournament.id,
        svc.INITIAL_TARGET,
        svc.Swap(0, 1),
        expected_version=board.version,
        initiator_id=orga.id,
    ).unwrap()


def _code(tournament):
    db.session.rollback()
    return svc.peek_generated_code(tournament.id)


def _status(tournament):
    db.session.rollback()
    return tournament_repository.get_tournament(
        tournament.id, fresh=True
    ).tournament_status


def _page_codes(surface):
    body = _form_ending(surface.client.page(surface.page), '/start')
    assert body is not None
    return _hidden(body, 'generated_code')


@pytest.mark.parametrize('variant', ['plain', 'confirm'])
@pytest.mark.parametrize('name', SURFACES)
def test_every_start_form_carries_the_code(
    name, variant, make_tournament, make_surface, orga
):
    tournament = make_tournament()
    if variant == 'confirm':
        _swap(tournament, orga)
    surface = make_surface(name, tournament)

    html = surface.client.page(surface.page)
    body = _form_ending(html, '/start')

    assert ('confirm_generated_layout' in html) is (variant == 'confirm')
    assert _hidden(body, 'generated_code') == [_code(tournament)]


@pytest.mark.parametrize('name', SURFACES)
def test_start_form_with_missing_players_carries_the_code(
    name, make_tournament, make_surface, users, monkeypatch
):
    tournament = make_tournament()
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        lambda _: [
            tournament_start_check_service.MissingPlayer(
                user=users[0],
                team_name=None,
                reason=tournament_start_check_service.MissingReason.NO_TICKET,
            )
        ],
    )

    assert _page_codes(make_surface(name, tournament)) == [_code(tournament)]


@pytest.mark.parametrize('name', ['admin-overview', 'generic'])
def test_stale_and_missing_code_are_refused(
    name, make_tournament, make_surface, orga
):
    tournament = make_tournament()
    surface = make_surface(name, tournament)
    (seen,) = _page_codes(surface)
    _swap(tournament, orga)
    _generate(tournament, orga)
    assert _code(tournament) != seen

    for data, text in (
        ({'generated_code': seen}, 'neu generiert'),
        ({}, UNSEEN),
        ({'generated_code': ''}, UNSEEN),
    ):
        surface.client.post(surface.start, data)

        ((category, flashed),) = surface.client.flashes
        assert category == 'danger', flashed
        assert text in flashed
        assert _status(tournament) is S.REGISTRATION_CLOSED

    (code,) = _page_codes(surface)
    surface.client.post(surface.start, {'generated_code': code})

    assert _status(tournament) is S.ONGOING


@pytest.mark.parametrize('name', ['admin-overview', 'generic'])
def test_draft_only_edit_keeps_its_own_confirmation(
    name, make_tournament, make_surface, orga
):
    tournament = make_tournament()
    surface = make_surface(name, tournament)
    (seen,) = _page_codes(surface)
    _swap(tournament, orga)

    surface.client.post(surface.start, {'generated_code': seen})
    assert _status(tournament) is S.REGISTRATION_CLOSED

    surface.client.post(
        surface.start,
        {'generated_code': seen, 'confirm_generated_layout': '1'},
    )
    assert _status(tournament) is S.ONGOING


@pytest.mark.parametrize(
    ('format_', 'generate'),
    [(GameFormat.HIGHSCORE, None), (GameFormat.ONE_V_ONE, 'legacy')],
)
@pytest.mark.parametrize('name', ['admin-overview', 'generic'])
def test_start_without_a_stored_code_works(
    name, format_, generate, make_tournament, make_surface
):
    tournament = make_tournament(format_, generate=generate)
    surface = make_surface(name, tournament)
    assert _page_codes(surface) == []

    surface.client.post(surface.start)

    assert _status(tournament) is S.ONGOING


def test_start_without_a_check_stays_unchecked(make_tournament, orga):
    tournament = make_tournament()

    tournament_service.change_status(tournament.id, S.ONGOING, orga.id).unwrap()

    assert _status(tournament) is S.ONGOING
