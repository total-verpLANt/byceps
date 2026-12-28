"""
tests.integration.services.lan_tournament.test_start_check_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The start check box on the tournament and seeding pages of both surfaces,
the start routes that ask for a confirmation, and the removal route.
"""

from datetime import datetime, UTC
import html as htmllib
from io import BytesIO
from pathlib import Path
import re
from types import SimpleNamespace
from uuid import uuid4

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
import flask_babel
from jinja2 import StrictUndefined
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_orga_service,
    tournament_repository,
    tournament_seeding_service as svc,
    tournament_service,
    tournament_start_check_service,
    tournament_team_service,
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
from byceps.services.site import site_service
from byceps.services.site.models import Site, SiteID
from byceps.services.ticketing import ticket_creation_service
from byceps.services.ticketing.dbmodels.ticket import DbTicket
from byceps.util.uuid import generate_uuid7

from tests.helpers import create_site, http_client, log_in_user


PARTY_ID = PartyID('lan-party-start-check-routes')
OTHER_PARTY_ID = PartyID('lan-party-start-check-routes-b')

ADMIN = 'http://admin.acmecon.test/lan-tournaments'

SITES = {
    'generic': (SiteID('startcheck-generic'), 'startcheck.acmecon.test'),
    'totalverplant-36': (
        SiteID('totalverplant-36'),
        'tv36-startcheck.acmecon.test',
    ),
    'genial-verplant': (
        SiteID('genial-verplant'),
        'gv-startcheck.acmecon.test',
    ),
}

S = TournamentStatus

NEW_TEXTS = {
    'no_ack': (
        'Noch nicht alle sind vor Ort. Bestätige den Start mit den'
        ' angezeigten Namen.'
    ),
    'changed': (
        'Die Liste der fehlenden Spieler hat sich geändert. Prüfe sie und'
        ' bestätige erneut.'
    ),
    'status': 'Fehlende Spieler können nur vor dem Start entfernt werden.',
}


# -------------------------------------------------------------------- setup


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('startcheckroutesbrand', 'Start Check Routes Brand')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party Start Check Routes')


@pytest.fixture(scope='module')
def other_party(make_party, brand):
    return make_party(brand, OTHER_PARTY_ID, 'LAN Party Start Check Routes B')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, 'Start Check Routes Entry')


def _bind_site(site_id: SiteID, server_name: str, party):
    """Bind the site to the party for this module, then undo it."""
    previous: Site | None = site_service.find_site(site_id)
    if previous is None:
        site = create_site(
            site_id,
            party.brand_id,
            server_name=server_name,
            party_id=party.id,
        )
    else:
        site = _rebind(previous, party.id)

    yield site

    if previous is None:
        site_service.delete_site(site_id)
    else:
        _rebind(previous, previous.party_id)


def _rebind(site: Site, party_id):
    return site_service.update_site(
        site.id,
        site.title,
        site.server_name,
        site.brand_id,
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
def site_apps(database, make_site_app, party):
    bindings = []
    apps = {}
    for name, (site_id, server_name) in SITES.items():
        binding = _bind_site(site_id, server_name, party)
        next(binding)
        bindings.append(binding)
        bound = site_service.get_site(site_id).server_name
        app = make_site_app(bound, site_id)
        assert app.jinja_env.undefined is StrictUndefined
        apps[name] = SimpleNamespace(app=app, url=f'http://{bound}')

    yield apps

    for binding in bindings:
        next(binding, None)


@pytest.fixture(scope='module')
def german_translations():
    po_path = (
        Path(__file__).parents[4]
        / 'byceps/translations/de/LC_MESSAGES/messages.po'
    )
    with po_path.open('rb') as f:
        catalog = read_po(f, locale='de')
    buffer = BytesIO()
    write_mo(buffer, catalog)
    buffer.seek(0)
    return Translations(fp=buffer)


@pytest.fixture(autouse=True)
def german(monkeypatch, german_translations):
    """Read the catalogue as it stands, not the compiled one on disk."""
    monkeypatch.setattr(
        flask_babel.Domain,
        'get_translations',
        lambda self: german_translations,
    )


@pytest.fixture(autouse=True)
def _clean_session(admin_app):
    yield
    db.session.rollback()


def _logged_in(user):
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def admin(make_admin):
    return _logged_in(
        make_admin(
            {
                'admin.access',
                'lan_tournament.administrate',
                'lan_tournament.view',
            }
        )
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    """Hold the view permission, but not the administration one."""
    return _logged_in(make_admin({'admin.access', 'lan_tournament.view'}))


@pytest.fixture(scope='module')
def orga(make_user):
    return _logged_in(make_user(f'StartRoutesOrga{uuid4().hex[:8]}'))


@pytest.fixture(scope='module')
def other_orga(make_user):
    return _logged_in(make_user(f'StartRoutesOtherOrga{uuid4().hex[:8]}'))


@pytest.fixture(scope='module')
def player(make_user):
    return _logged_in(make_user(f'StartRoutesPlayer{uuid4().hex[:8]}'))


@pytest.fixture
def make_players(make_user, ticket_category):
    """Make three players on site and three who are not.

    Two of the absent have a ticket that is not checked in, one has none.
    """

    def _make():
        token = uuid4().hex[:6]
        here = [make_user(f'Nachteule{i}x{token}') for i in range(3)]
        waiting = [
            make_user(f'Frostbyte{token}'),
            make_user(f'Moorhuhn{token}'),
        ]
        ticketless = make_user(f'Lagmeister{token}')
        for user in here:
            _ticket(ticket_category, user, on_site=True)
        for user in waiting:
            _ticket(ticket_category, user, on_site=False)
        return SimpleNamespace(
            here=here,
            waiting=waiting,
            ticketless=ticketless,
            absent=[*waiting, ticketless],
            all=[*here, *waiting, ticketless],
        )

    return _make


def _ticket(category, user, *, on_site):
    ticket = ticket_creation_service.create_ticket(category, user, user=user)
    if on_site:
        db.session.get(DbTicket, ticket.id).user_checked_in = True
        db.session.commit()


def _check_in(user):
    ticket = db.session.query(DbTicket).filter_by(used_by_id=user.id).one()
    ticket.user_checked_in = True
    db.session.commit()


@pytest.fixture
def created():
    tournaments = []
    yield tournaments
    db.session.rollback()
    for tournament in tournaments:
        if tournament_repository.find_tournament(tournament.id) is not None:
            tournament_service.delete_tournament(tournament.id)


@pytest.fixture
def make_tournament(party, orga, created):
    """Make a closed tournament with the players joined and an orga.

    `generate` makes a bracket, so that the start button is a plain one.
    """

    def _make(
        players,
        *,
        party_id=PARTY_ID,
        format_=GameFormat.ONE_V_ONE,
        mode=EliminationMode.SINGLE_ELIMINATION,
        generate=True,
        status=S.REGISTRATION_CLOSED,
    ):
        extra = {}
        if format_ is GameFormat.HIGHSCORE:
            mode = EliminationMode.NONE
            extra['score_ordering'] = ScoreOrdering.HIGHER_IS_BETTER
            generate = False
        tournament, _ = tournament_service.create_tournament(
            party_id,
            f'Start Check Routes {uuid4().hex[:8]}',
            contestant_type=ContestantType.SOLO,
            game_format=format_,
            elimination_mode=mode,
            tournament_status=S.REGISTRATION_CLOSED,
            **extra,
        ).unwrap()
        created.append(tournament)
        for user in players:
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
        if generate:
            board = svc.get_board(tournament.id).unwrap()
            svc.generate_from_seeding(
                tournament.id,
                expected_version=board.version,
                initiator_id=orga.id,
            ).unwrap()
        if status is not S.REGISTRATION_CLOSED:
            tournament_repository.set_tournament_status_flush(
                tournament.id, status
            ).unwrap()
            db.session.commit()
        return tournament

    return _make


def _fingerprint(tournament):
    db.session.rollback()
    return tournament_start_check_service.fingerprint(
        tournament_start_check_service.get_missing_at_event(
            tournament_repository.get_tournament(tournament.id, fresh=True)
        )
    )


def _status(tournament):
    db.session.rollback()
    return tournament_repository.get_tournament(
        tournament.id, fresh=True
    ).tournament_status


def _player_ids(tournament):
    db.session.rollback()
    return {
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }


def _start_entries(tournament):
    db.session.rollback()
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if e.event_type == 'tournament-status-changed'
        and e.data['new_status'] == 'ONGOING'
    ]


# ------------------------------------------------------------------- http


class Client:
    """A client of one surface that collects its flashes."""

    def __init__(self, app, base_url, user):
        self.app = app
        self.base_url = base_url
        self.user = user

    def _run(self, method, path, **kwargs):
        with http_client(
            self.app, user_id=self.user.id if self.user else None
        ) as client:
            response = getattr(client, method)(
                f'{self.base_url}{path}', **kwargs
            )
            with client.session_transaction() as session:
                flashes = session.pop('_flashes', [])
        self.flashes = [(m['category'], m['text']) for _, m in flashes]
        return response

    def get(self, path):
        return self._run('get', path)

    def post(self, path, data=None):
        return self._run('post', path, data=data or {})

    def page(self, path):
        response = self.get(path)
        assert response.status_code == 200, (path, response.status_code)
        return response.get_data(as_text=True)


@pytest.fixture
def admin_client(admin_app, admin):
    return Client(admin_app, ADMIN, admin)


@pytest.fixture
def site_client(site_apps, orga):
    def _make(name='generic', user=orga):
        site = site_apps[name]
        return Client(site.app, f'{site.url}/lan-tournaments', user)

    return _make


def _surface(name, admin_client, site_client, tournament):
    """Return the client and the paths of a surface for the tournament."""
    if name == 'admin':
        base = f'/tournaments/{tournament.id}'
        return SimpleNamespace(
            client=admin_client,
            view=base,
            seeding=f'{base}/seeding',
            start=f'{base}/start',
            remove=f'{base}/remove_missing',
        )

    orga_base = f'/orga/tournaments/{tournament.id}'
    return SimpleNamespace(
        client=site_client(name),
        view=f'/{tournament.id}',
        seeding=f'{orga_base}/seeding',
        start=f'{orga_base}/start',
        remove=f'{orga_base}/remove_missing',
    )


SURFACES = ['admin', 'generic', 'totalverplant-36', 'genial-verplant']


# ------------------------------------------------------------------- pages


def _box(html):
    """Return the start check box of the page, `None` if it has none."""
    match = re.search(
        r'<div class="(?:lt-note warn|adm-note adm) lt-start-check">'
        r'.*?</div>',
        html,
        re.S,
    )
    return match.group(0) if match else None


def _text(fragment):
    stripped = re.sub(r'<[^>]+>', ' ', fragment)
    return ' '.join(htmllib.unescape(stripped).split())


def _forms(html):
    return {
        action: body
        for action, body in re.findall(
            r'<form[^>]*action="([^"]*)"[^>]*>(.*?)</form>', html, re.S
        )
    }


def _form_ending(html, suffix):
    matches = [
        body for action, body in _forms(html).items() if action.endswith(suffix)
    ]
    assert len(matches) <= 1, suffix
    return matches[0] if matches else None


def _hidden(body, name):
    return re.findall(
        rf'<input type="hidden" name="{name}" value="([^"]*)"', body
    )


@pytest.mark.parametrize('name', SURFACES)
def test_tournament_page_names_who_is_missing(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)

    html = s.client.page(s.view)

    box = _box(html)
    assert box is not None
    text = _text(box)
    assert '3 von 6 sind noch nicht vor Ort' in text
    assert 'Ihr Ticket ist am Einlass nicht eingecheckt.' in text
    for user in players.waiting:
        assert f'{user.screen_name} Ticket nicht eingecheckt' in text
    assert f'{players.ticketless.screen_name} Kein Ticket' in text
    for user in players.here:
        assert user.screen_name not in text
    assert 'Diese 3 entfernen' in text
    assert (
        'Danach rücken Wartende nach und die Setzliste muss neu generiert'
        ' werden.' in text
    )

    start = _form_ending(html, '/start')
    assert start is not None
    assert 'name="confirm_missing_players" value="1" required' in start
    assert 'Trotzdem starten. Die 3 Namen stehen dann im Protokoll.' in _text(
        start
    )
    assert _hidden(start, 'missing_fingerprint') == [_fingerprint(tournament)]
    assert html.index(box) < html.index(start)

    remove = _form_ending(html, '/remove_missing')
    assert sorted(_hidden(remove, 'user_id')) == sorted(
        str(u.id) for u in players.absent
    )
    assert _hidden(remove, 'return_to') == []


@pytest.mark.parametrize('name', SURFACES)
def test_seeding_page_shows_the_box_without_a_start(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)

    html = s.client.page(s.seeding)

    box = _box(html)
    assert box is not None
    assert '3 von 6 sind noch nicht vor Ort' in _text(box)
    assert 'Diese 3 entfernen' in _text(box)
    assert 'confirm_missing_players' not in html
    assert 'missing_fingerprint' not in html
    assert _form_ending(html, '/start') is None
    assert _hidden(_form_ending(html, '/remove_missing'), 'return_to') == [
        'seeding'
    ]


@pytest.mark.parametrize('name', SURFACES)
def test_nobody_missing_leaves_the_pages_as_they_were(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.here)
    s = _surface(name, admin_client, site_client, tournament)

    for path in (s.view, s.seeding):
        html = s.client.page(path)
        assert _box(html) is None
        assert 'confirm_missing_players' not in html
        assert 'remove_missing' not in html
    assert 'Turnier starten' in s.client.page(s.view)


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_box_and_confirmation_are_gone_after_the_start(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all, status=S.ONGOING)
    s = _surface(name, admin_client, site_client, tournament)

    for path in (s.view, s.seeding):
        html = s.client.page(path)
        assert _box(html) is None
        assert 'confirm_missing_players' not in html
        assert 'remove_missing' not in html


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_blocked_start_keeps_the_box_without_a_confirmation(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all, generate=False)
    s = _surface(name, admin_client, site_client, tournament)

    html = s.client.page(s.view)

    assert 'data-lt-start-gate="blocked"' in html
    assert '3 von 6 sind noch nicht vor Ort' in _text(_box(html))
    assert 'confirm_missing_players' not in html


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_highscore_page_does_not_speak_of_a_seeding(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all, format_=GameFormat.HIGHSCORE)
    s = _surface(name, admin_client, site_client, tournament)

    box = _text(_box(s.client.page(s.view)))

    assert 'Danach rücken Wartende nach.' in box
    assert 'Setzliste' not in box


def test_team_members_are_listed_with_their_team(
    admin_client, admin, make_players, created
):
    players = make_players()
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Start Check Teams {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=4,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=S.REGISTRATION_OPEN,
    ).unwrap()
    created.append(tournament)
    team_name = f'Kabelsalat {uuid4().hex[:6]}'
    tournament_team_service.admin_create_team_with_members(
        tournament.id,
        team_name,
        [players.ticketless.id, players.here[0].id],
        initiator=admin,
    ).unwrap()
    tournament_service.change_status(
        tournament.id, S.REGISTRATION_CLOSED
    ).unwrap()

    box = _text(_box(admin_client.page(f'/tournaments/{tournament.id}')))

    assert f'{players.ticketless.screen_name} {team_name} · Kein Ticket' in box
    assert '1 von 2 ist noch nicht vor Ort' in box
    assert 'Diese Person entfernen' in box


# ------------------------------------------------------------------- start


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_start_without_the_checkbox_is_refused(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)

    response = s.client.post(
        s.start, {'missing_fingerprint': _fingerprint(tournament)}
    )

    assert response.status_code == 302
    assert response.location.endswith(f'/{tournament.id}')
    ((category, text),) = s.client.flashes
    assert category == 'danger'
    assert NEW_TEXTS['no_ack'] in text
    assert _status(tournament) is S.REGISTRATION_CLOSED
    assert _start_entries(tournament) == []


@pytest.mark.parametrize('name', ['admin', 'generic'])
@pytest.mark.parametrize('fingerprint', [None, '', '0123456789abcdef'])
def test_start_with_another_list_is_refused(
    name,
    fingerprint,
    admin_client,
    site_client,
    make_players,
    make_tournament,
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)
    data = {'confirm_missing_players': '1'}
    if fingerprint is not None:
        data['missing_fingerprint'] = fingerprint

    s.client.post(s.start, data)

    ((_, text),) = s.client.flashes
    assert NEW_TEXTS['changed'] in text
    assert _status(tournament) is S.REGISTRATION_CLOSED


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_a_list_that_changed_since_the_page_needs_a_new_confirmation(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)
    shown = _fingerprint(tournament)
    _check_in(players.waiting[0])

    s.client.post(
        s.start,
        {'confirm_missing_players': '1', 'missing_fingerprint': shown},
    )

    ((_, text),) = s.client.flashes
    assert NEW_TEXTS['changed'] in text
    assert _status(tournament) is S.REGISTRATION_CLOSED


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_a_confirmed_start_logs_who_was_missing(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)

    s.client.post(
        s.start,
        {
            'confirm_missing_players': '1',
            'missing_fingerprint': _fingerprint(tournament),
            'generated_code': svc.peek_generated_code(tournament.id),
        },
    )

    assert _status(tournament) is S.ONGOING
    (entry,) = _start_entries(tournament)
    assert entry.data['old_status'] == 'REGISTRATION_CLOSED'
    assert entry.data['missing_count'] == 3
    assert sorted(entry.data['missing_user_ids']) == sorted(
        str(u.id) for u in players.absent
    )


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_a_start_with_everybody_here_needs_nothing_and_logs_nothing(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.here)
    s = _surface(name, admin_client, site_client, tournament)

    s.client.post(
        s.start, {'generated_code': svc.peek_generated_code(tournament.id)}
    )

    assert _status(tournament) is S.ONGOING
    (entry,) = _start_entries(tournament)
    assert set(entry.data) == {'old_status', 'new_status'}


def test_the_resume_action_of_the_orga_asks_too(
    site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    client = site_client()

    client.post(f'/orga/tournaments/{tournament.id}/resume')

    ((_, text),) = client.flashes
    assert NEW_TEXTS['no_ack'] in text
    assert _status(tournament) is S.REGISTRATION_CLOSED


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_a_resume_of_a_paused_tournament_asks_nothing(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all, status=S.PAUSED)
    s = _surface(name, admin_client, site_client, tournament)

    s.client.post(s.start.removesuffix('/start') + '/resume')

    assert _status(tournament) is S.ONGOING
    (entry,) = _start_entries(tournament)
    assert set(entry.data) == {'old_status', 'new_status'}


def test_the_audit_page_puts_the_start_into_words(
    admin_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    admin_client.post(
        f'/tournaments/{tournament.id}/start',
        {
            'confirm_missing_players': '1',
            'missing_fingerprint': _fingerprint(tournament),
            'generated_code': svc.peek_generated_code(tournament.id),
        },
    )

    html = admin_client.page(f'/tournaments/{tournament.id}/audit-log')

    assert '3 Spieler nicht vor Ort, Start bestätigt' in _text(html)


# ------------------------------------------------------------------ remove


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_remove_takes_only_those_who_are_still_missing(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)
    shown = _hidden(
        _form_ending(s.client.page(s.view), '/remove_missing'), 'user_id'
    )
    _check_in(players.waiting[0])

    response = s.client.post(s.remove, {'user_id': shown})

    assert response.status_code == 302
    assert response.location.endswith(f'/{tournament.id}')
    assert _player_ids(tournament) == {
        u.id for u in [*players.here, players.waiting[0]]
    }
    assert s.client.flashes == [
        ('success', '2 Personen wurden entfernt.'),
        ('info', '1 Person ist inzwischen vor Ort und bleibt.'),
    ]
    assert _status(tournament) is S.REGISTRATION_CLOSED


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_remove_from_the_seeding_page_returns_to_it(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)

    response = s.client.post(
        s.remove,
        {
            'user_id': [str(players.ticketless.id)],
            'return_to': 'seeding',
        },
    )

    assert response.location.endswith(f'/{tournament.id}/seeding')
    assert players.ticketless.id not in _player_ids(tournament)
    assert s.client.flashes == [('success', '1 Person wurde entfernt.')]


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_remove_skips_users_who_do_not_play_here(
    name,
    admin_client,
    site_client,
    make_players,
    make_tournament,
):
    players = make_players()
    others = make_players()
    tournament = make_tournament(players.all)
    other = make_tournament(others.all)
    s = _surface(name, admin_client, site_client, tournament)

    s.client.post(s.remove, {'user_id': [str(others.ticketless.id)]})

    assert _player_ids(tournament) == {u.id for u in players.all}
    assert _player_ids(other) == {u.id for u in others.all}
    assert s.client.flashes == [('info', 'Es wurde niemand entfernt.')]


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_remove_with_a_broken_id_is_a_bad_request(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    s = _surface(name, admin_client, site_client, tournament)

    response = s.client.post(
        s.remove,
        {'user_id': [str(players.ticketless.id), 'not-a-uuid']},
    )

    assert response.status_code == 400
    assert _player_ids(tournament) == {u.id for u in players.all}


@pytest.mark.parametrize('name', ['admin', 'generic'])
def test_remove_after_the_start_is_refused(
    name, admin_client, site_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all, status=S.ONGOING)
    s = _surface(name, admin_client, site_client, tournament)

    s.client.post(s.remove, {'user_id': [str(players.ticketless.id)]})

    assert s.client.flashes == [('danger', NEW_TEXTS['status'])]
    assert _player_ids(tournament) == {u.id for u in players.all}


def test_site_remove_is_for_the_orgas_of_the_tournament(
    site_client, make_players, make_tournament, player, other_orga, admin
):
    players = make_players()
    tournament = make_tournament(players.all)
    other = make_tournament(players.here)
    tournament_orga_service.assign_orga(
        other.id, other_orga.id, other_orga.id
    ).unwrap()
    path = f'/orga/tournaments/{tournament.id}/remove_missing'
    data = {'user_id': [str(players.ticketless.id)]}

    anonymous = site_client(user=None).post(path, data)
    assert anonymous.status_code == 302
    assert 'log_in' in anonymous.location
    assert site_client(user=player).post(path, data).status_code == 403
    assert site_client(user=other_orga).post(path, data).status_code == 403
    assert _player_ids(tournament) == {u.id for u in players.all}

    assert site_client(user=admin).post(path, data).status_code == 302
    assert players.ticketless.id not in _player_ids(tournament)


def test_site_remove_by_the_orga_of_the_tournament(
    site_client, orga, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)

    response = site_client(user=orga).post(
        f'/orga/tournaments/{tournament.id}/remove_missing',
        {'user_id': [str(players.ticketless.id)]},
    )

    assert response.status_code == 302
    assert players.ticketless.id not in _player_ids(tournament)


def test_admin_remove_needs_the_administrate_permission(
    admin_app, viewer, admin_client, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(players.all)
    path = f'/tournaments/{tournament.id}/remove_missing'
    data = {'user_id': [str(players.ticketless.id)]}

    assert Client(admin_app, ADMIN, None).post(path, data).status_code == 403
    assert Client(admin_app, ADMIN, viewer).post(path, data).status_code == 403
    assert _player_ids(tournament) == {u.id for u in players.all}

    assert admin_client.post(path, data).status_code == 302
    assert players.ticketless.id not in _player_ids(tournament)


@pytest.mark.parametrize('name', ['admin', 'generic'])
@pytest.mark.parametrize('tournament_id', ['nonsense', str(uuid4())])
def test_remove_of_an_unknown_tournament_is_not_found(
    name, tournament_id, admin_client, site_client, admin
):
    client = admin_client if name == 'admin' else site_client(user=admin)
    base = '' if name == 'admin' else '/orga'

    response = client.post(f'{base}/tournaments/{tournament_id}/remove_missing')

    assert response.status_code == 404


def test_site_remove_of_a_tournament_of_another_party_is_not_found(
    site_client, orga, other_party, make_players, make_tournament
):
    players = make_players()
    tournament = make_tournament(
        players.all, party_id=OTHER_PARTY_ID, generate=False
    )

    response = site_client(user=orga).post(
        f'/orga/tournaments/{tournament.id}/remove_missing',
        {'user_id': [str(players.ticketless.id)]},
    )

    assert response.status_code == 404
    assert _player_ids(tournament) == {u.id for u in players.all}
