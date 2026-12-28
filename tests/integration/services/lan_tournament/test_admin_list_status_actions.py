"""
tests.integration.services.lan_tournament.test_admin_list_status_actions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The status block of the admin list pane.
"""

from collections import Counter
from datetime import datetime, UTC
from html.parser import HTMLParser
from io import BytesIO
from itertools import count
from pathlib import Path
import re

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
import flask_babel
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_service,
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
from byceps.services.lan_tournament.models.tournament_category import (
    TournamentCategory,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.lan_tournament.tournament_domain_service import (
    _VALID_STATUS_TRANSITIONS,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'

PARTY_ID = PartyID('lan-party-list-status-block')
COIN_PARTY_ID = PartyID('lan-party-list-status-coins')

S = TournamentStatus

TARGETS = {
    'open_registration': S.REGISTRATION_OPEN,
    'close_registration': S.REGISTRATION_CLOSED,
    'start': S.ONGOING,
    'pause': S.PAUSED,
    'resume': S.ONGOING,
    'complete': S.COMPLETED,
    'cancel': S.CANCELLED,
    'reopen': S.ONGOING,
}

NEW_MSGIDS = (
    'Cancel tournament',
    'Open tournament page',
    'Start the tournament?',
    'Reopen the tournament?',
)

_counter = count(1)


class _Markup(HTMLParser):
    """Collect forms, ids and buttons as far as a browser would see them."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.forms: list[dict] = []
        self.ids: list[str] = []
        self.nested_forms = 0
        self.buttons: list[dict] = []
        self._open_forms: list[dict] = []
        self._dialogs = 0
        self._outside: list[dict] = []
        self.feed(html)
        for field in self._outside:
            for form in self.forms:
                if form['id'] == field['form']:
                    form['fields'].append(field)

    def handle_starttag(self, tag, attrs) -> None:
        attrs = dict(attrs)
        if 'id' in attrs:
            self.ids.append(attrs['id'])
        if tag == 'dialog':
            self._dialogs += 1
        elif tag == 'form':
            self.nested_forms += bool(self._open_forms)
            form = {
                'id': attrs.get('id'),
                'action': attrs.get('action', '').rsplit('/', 1)[-1],
                'in_dialog': self._dialogs > 0,
                'fields': [],
            }
            self.forms.append(form)
            self._open_forms.append(form)
        elif tag in ('input', 'textarea'):
            if 'form' in attrs:
                self._outside.append(attrs)
            elif self._open_forms:
                self._open_forms[-1]['fields'].append(attrs)
        elif tag == 'button':
            self.buttons.append(attrs)

    def handle_endtag(self, tag) -> None:
        if tag == 'dialog':
            self._dialogs -= 1
        elif tag == 'form' and self._open_forms:
            self._open_forms.pop()

    def form(self, action: str) -> dict:
        (form,) = [f for f in self.forms if f['action'] == action]
        return form

    def actions(self) -> set[str]:
        return {f['action'] for f in self.forms}


def _field_names(form: dict) -> set[str]:
    return {field['name'] for field in form['fields']}


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('liststatusblockbrand', 'List Status Block Brand')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party Status Block')


@pytest.fixture(scope='module')
def coin_party(make_party, brand, admin):
    party = make_party(brand, COIN_PARTY_ID, 'LAN Party Status Coins')
    tournament_coin_service.set_party_coin_settings(
        party.id,
        enabled=True,
        default_coins=10,
        expected_revision=0,
        confirm_overbook=False,
        initiator=admin,
    ).unwrap()
    return party


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'StatusBlockUser{i}') for i in range(4)]


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'}
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def client(make_client, admin_app, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(scope='module')
def viewer_client(make_admin, make_client, admin_app):
    viewer = make_admin({'admin.access', 'lan_tournament.view'})
    log_in_user(viewer.id)
    return make_client(admin_app, user_id=viewer.id)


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
def missing_players(monkeypatch):
    """Everybody is at the event unless a test adds somebody."""
    missing = []
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        lambda tournament: list(missing),
    )
    return missing


@pytest.fixture
def make_tournament(party, users):
    created = []

    def _make(
        status=S.DRAFT,
        *,
        party_id=PARTY_ID,
        bracket=False,
        participants=0,
        contestant_type=ContestantType.SOLO,
        **extra,
    ):
        if bracket:
            extra['game_format'] = GameFormat.ONE_V_ONE
            extra['elimination_mode'] = EliminationMode.SINGLE_ELIMINATION
        else:
            extra['game_format'] = GameFormat.HIGHSCORE
            extra['score_ordering'] = ScoreOrdering.HIGHER_IS_BETTER
        tournament, _ = tournament_service.create_tournament(
            party_id,
            f'Status Block Cup {next(_counter)}',
            contestant_type=contestant_type,
            tournament_status=status,
            **extra,
        ).unwrap()
        created.append(tournament)
        for user in users[:participants]:
            tournament_repository.create_participant(
                TournamentParticipant(
                    id=TournamentParticipantID(generate_uuid7()),
                    user_id=user.id,
                    tournament_id=tournament.id,
                    substitute_player=False,
                    team_id=None,
                    created_at=datetime.now(UTC),
                    coin_cost_bound=tournament.coin_cost,
                )
            )
        db.session.commit()
        return tournament

    yield _make
    db.session.rollback()
    for tournament in created:
        tournament_service.delete_tournament(tournament.id)


def _get(client, url) -> str:
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    return response.get_data(as_text=True)


def _page(client, tournament, query='') -> str:
    return _get(
        client,
        f'{BASE_URL}/for_party/{tournament.party_id}'
        f'?selected={tournament.id}{query}',
    )


def _fragment(client, tournament, query='') -> str:
    return _get(client, f'{BASE_URL}/tournaments/{tournament.id}/pane{query}')


def _block(html: str) -> str:
    start = html.rindex('<div', 0, html.index('data-list-status-block'))
    return html[start : html.index('<dl class="lt-admin-list__facts"', start)]


def _text(html: str) -> str:
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', html)).strip()


def _generate(tournament, admin) -> None:
    board = svc.get_board(tournament.id).unwrap()
    svc.generate_from_seeding(
        tournament.id, expected_version=board.version, initiator_id=admin.id
    ).unwrap()


def _post_form(client, tournament, form: dict):
    """Send the form as a browser does with every box checked."""
    return client.post(
        f'{BASE_URL}/tournaments/{tournament.id}/{form["action"]}',
        data={f['name']: f['value'] for f in form['fields']},
    )


def _status(tournament) -> TournamentStatus:
    return tournament_repository.get_tournament(tournament.id).tournament_status


def _missing_player(user):
    return tournament_start_check_service.MissingPlayer(
        user=user,
        team_name=None,
        reason=tournament_start_check_service.MissingReason.NO_TICKET,
    )


@pytest.mark.parametrize('status', list(TournamentStatus))
def test_pane_offers_the_allowed_transitions(client, make_tournament, status):
    tournament = make_tournament(status)

    html = _fragment(client, tournament)

    if status is S.CANCELLED:
        assert 'data-list-status-block' not in html
        offered = set()
    else:
        offered = {TARGETS[a] for a in _Markup(_block(html)).actions()}
    assert offered == _VALID_STATUS_TRANSITIONS[status]


def test_fragment_offers_the_same_as_the_page(client, make_tournament):
    tournament = make_tournament(S.ONGOING, category=TournamentCategory.FUN)

    page = _block(_page(client, tournament, '&category=FUN'))
    fragment = _block(_fragment(client, tournament, '?category=FUN'))

    assert _text(page) == _text(fragment)
    assert _Markup(page).forms == _Markup(fragment).forms
    assert {f['value'] for f in _Markup(page).form('pause')['fields']} == {
        'list',
        'FUN',
    }


def test_no_status_block_without_the_administrate_permission(
    viewer_client, make_tournament
):
    tournament = make_tournament(S.REGISTRATION_CLOSED)

    for html in (
        _page(viewer_client, tournament),
        _fragment(viewer_client, tournament),
    ):
        assert 'data-list-status-block' not in html
        assert f'/tournaments/{tournament.id}/cancel' not in html
        assert f'href="/lan-tournaments/tournaments/{tournament.id}"' in html
        assert 'Turnierseite öffnen' in html


# fmt: off
@pytest.mark.parametrize(
    ('status', 'step', 'label'),
    [
        (S.DRAFT,               0, 'Entwurf'),
        (S.REGISTRATION_OPEN,   1, 'Anmeldung offen'),
        (S.REGISTRATION_CLOSED, 2, 'Anmeldung geschlossen'),
        (S.ONGOING,             3, 'Laufend'),
        (S.PAUSED,              3, 'Pausiert'),
        (S.COMPLETED,           4, 'Abgeschlossen'),
    ],
)
# fmt: on
def test_progress_bar_marks_the_current_step(
    client, make_tournament, status, step, label
):
    tournament = make_tournament(status)

    block = _block(_fragment(client, tournament))

    steps = re.findall(r'<li([^>]*)>(.*?)</li>', block, re.S)
    assert len(steps) == 5
    assert block.count('aria-current="step"') == 1
    assert 'aria-current="step"' in steps[step][0]
    assert _text(steps[step][1]) == label
    assert [('--done' in attrs) for attrs, _ in steps] == [
        index <= step for index in range(5)
    ]


def test_blocked_start_is_disabled_and_says_why(client, make_tournament):
    tournament = make_tournament(
        S.REGISTRATION_CLOSED, bracket=True, participants=4
    )

    block = _block(_fragment(client, tournament))
    markup = _Markup(block)

    (disabled,) = [b for b in markup.buttons if 'disabled' in b]
    assert disabled['aria-describedby'] == 'lt-list-start-why'
    reason = block[block.index('id="lt-list-start-why"') :]
    reason = reason[: reason.index('</p>')]
    assert len(_text(f'<p {reason}')) > len('Setzliste öffnen')
    assert f'/tournaments/{tournament.id}/seeding"' in reason
    assert 'start' not in markup.actions()


def test_start_with_missing_players_opens_a_dialog(
    client, make_tournament, missing_players, users
):
    tournament = make_tournament(S.REGISTRATION_CLOSED, participants=4)
    missing_players.extend(_missing_player(user) for user in users[:2])

    block = _block(_fragment(client, tournament))
    markup = _Markup(block)

    for user in users[:2]:
        assert user.screen_name in block
    assert '2 von 4 sind noch nicht vor Ort' in block
    removal = markup.form('remove_missing')
    assert [
        f['value'] for f in removal['fields'] if f['name'] == 'user_id'
    ] == [str(user.id) for user in users[:2]]
    assert {f['name']: f['value'] for f in removal['fields']}[
        'return_to'
    ] == 'list'
    start = markup.form('start')
    assert start['in_dialog']
    fields = {f['name']: f for f in start['fields']}
    assert fields['missing_fingerprint']['value']
    assert 'required' in fields['confirm_missing_players']


def test_start_with_a_changed_board_asks_for_the_layout(
    client, admin, make_tournament
):
    tournament = make_tournament(
        S.REGISTRATION_CLOSED, bracket=True, participants=4
    )
    _generate(tournament, admin)
    board = svc.get_board(tournament.id).unwrap()
    svc.apply_action(
        tournament.id,
        svc.INITIAL_TARGET,
        svc.Swap(0, 1),
        expected_version=board.version,
        initiator_id=admin.id,
    ).unwrap()

    start = _Markup(_block(_fragment(client, tournament))).form('start')

    assert start['in_dialog']
    assert 'confirm_generated_layout' in _field_names(start)


def test_start_dialog_sends_every_confirmation(
    client, admin, make_tournament, missing_players, users
):
    tournament = make_tournament(
        S.REGISTRATION_CLOSED, bracket=True, participants=4
    )
    _generate(tournament, admin)
    board = svc.get_board(tournament.id).unwrap()
    svc.apply_action(
        tournament.id,
        svc.INITIAL_TARGET,
        svc.Swap(0, 1),
        expected_version=board.version,
        initiator_id=admin.id,
    ).unwrap()
    missing_players.append(_missing_player(users[0]))
    start = _Markup(_block(_fragment(client, tournament))).form('start')
    boxes = {'confirm_generated_layout', 'confirm_missing_players'}
    assert boxes <= _field_names(start)

    for box in boxes:
        fields = [f for f in start['fields'] if f['name'] != box]
        _post_form(client, tournament, {**start, 'fields': fields})
        assert _status(tournament) is S.REGISTRATION_CLOSED, box

    response = _post_form(client, tournament, start)

    assert f'selected={tournament.id}' in response.headers['Location']
    assert _status(tournament) is S.ONGOING


def test_start_with_a_coin_conflict_needs_the_confirmation(
    client, admin, make_tournament, coin_party, users
):
    tournament = make_tournament(
        S.REGISTRATION_CLOSED,
        party_id=coin_party.id,
        bracket=True,
        participants=4,
        coin_cost=5,
    )
    _generate(tournament, admin)
    # 3 coins owned, 5 bound.
    tournament_coin_service.adjust_user_coins(
        coin_party.id,
        users[3].id,
        -7,
        expected_adjustment=0,
        reason='Correction',
        confirm_overbook=True,
        initiator=admin,
    ).unwrap()

    block = _block(_fragment(client, tournament))
    start = _Markup(block).form('start')

    assert start['in_dialog']
    assert users[3].screen_name in block
    assert 'confirm_generated_layout' not in _field_names(start)
    fields = [f for f in start['fields'] if f['name'] != 'ack_coin_conflicts']
    assert len(fields) == len(start['fields']) - 1
    _post_form(client, tournament, {**start, 'fields': fields})
    assert _status(tournament) is S.REGISTRATION_CLOSED

    _post_form(client, tournament, start)

    assert _status(tournament) is S.ONGOING


def test_start_with_an_incomplete_team_is_blocked(
    client, make_tournament, users
):
    tournament = make_tournament(
        S.REGISTRATION_CLOSED,
        bracket=True,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=2,
        max_players_in_team=2,
    )
    tournament_repository.create_team(
        TournamentTeam(
            id=TournamentTeamID(generate_uuid7()),
            tournament_id=tournament.id,
            name='Halbe Truppe',
            tag=None,
            description=None,
            image_url=None,
            captain_user_id=users[0].id,
            join_code=None,
            created_at=datetime.now(UTC),
        )
    )
    db.session.commit()

    block = _block(_fragment(client, tournament))
    markup = _Markup(block)

    assert [b for b in markup.buttons if 'disabled' in b]
    assert 'start' not in markup.actions()
    assert 'Halbe Truppe (0/2)' in block
    assert f'/tournaments/{tournament.id}/teams"' in block


def test_plain_start_has_no_dialog(client, admin, make_tournament):
    tournament = make_tournament(
        S.REGISTRATION_CLOSED, bracket=True, participants=4
    )
    _generate(tournament, admin)

    start = _Markup(_block(_fragment(client, tournament))).form('start')

    assert not start['in_dialog']
    assert _field_names(start) == {'return_to', 'generated_code'}


def test_complete_names_the_open_matches(client, admin, make_tournament):
    tournament = make_tournament(
        S.REGISTRATION_CLOSED, bracket=True, participants=4
    )
    _generate(tournament, admin)
    tournament_service.change_status(tournament.id, S.ONGOING, admin.id).unwrap()

    block = _block(_fragment(client, tournament))

    note = block[block.index('lt-admin-list__status-note') :]
    assert 'haben noch kein bestätigtes Ergebnis.' in note
    complete = _Markup(block).form('complete')
    assert complete['in_dialog']
    assert 'ack_open_matches' in _field_names(complete)


def test_reopen_shows_the_coin_box_only_with_coins(
    client, make_tournament, coin_party
):
    without = make_tournament(S.COMPLETED)
    with_coins = make_tournament(
        S.COMPLETED, party_id=coin_party.id, participants=1, coin_cost=1
    )

    plain = _Markup(_block(_fragment(client, without))).form('reopen')
    coins = _Markup(_block(_fragment(client, with_coins))).form('reopen')

    assert 'ack_coin_overbook' not in _field_names(plain)
    assert {'ack_coin_overbook', 'coin_overbook_reason'} <= _field_names(coins)


@pytest.mark.parametrize(
    'status',
    [s for s, to in _VALID_STATUS_TRANSITIONS.items() if S.CANCELLED in to],
)
def test_cancel_always_has_a_confirmation(client, make_tournament, status):
    tournament = make_tournament(status)

    cancel = _Markup(_block(_fragment(client, tournament))).form('cancel')

    assert cancel['in_dialog']


def test_change_from_the_pane_returns_with_the_new_block(
    client, make_tournament
):
    tournament = make_tournament(category=TournamentCategory.FUN)
    form = _Markup(
        _block(_page(client, tournament, '&category=FUN'))
    ).form('open_registration')

    response = _post_form(client, tournament, form)

    assert response.status_code == 302
    location = response.headers['Location']
    assert f'selected={tournament.id}' in location
    assert 'category=FUN' in location
    assert 'close_registration' in _Markup(
        _block(_get(client, location))
    ).actions()


def test_forms_are_not_nested_and_ids_are_unique(
    client, admin, make_tournament, missing_players, users
):
    tournament = make_tournament(
        S.REGISTRATION_CLOSED, bracket=True, participants=4
    )
    _generate(tournament, admin)
    missing_players.append(_missing_player(users[0]))

    markup = _Markup(_page(client, tournament))

    assert markup.form('start')['id'] == 'lt-list-start-form'
    assert markup.nested_forms == 0
    assert [i for i, n in Counter(markup.ids).items() if n > 1] == []


def test_block_is_german(client, make_tournament, missing_players, users):
    closed = make_tournament(S.REGISTRATION_CLOSED, participants=1)
    missing_players.append(_missing_player(users[0]))
    completed = make_tournament(S.COMPLETED)

    html = _fragment(client, closed) + _fragment(client, completed)

    for msgid in NEW_MSGIDS:
        assert msgid not in html
    for german_text in (
        'Turnier abbrechen',
        'Turnierseite öffnen',
        'Turnier starten?',
        'Turnier wieder öffnen?',
    ):
        assert german_text in html
