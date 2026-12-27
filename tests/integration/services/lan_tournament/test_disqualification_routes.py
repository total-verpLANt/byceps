"""
tests.integration.services.lan_tournament.test_disqualification_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Disqualify from the participant list of the admin pages and lift that
again: who may, which input is refused and what the page shows.
"""

# ruff: noqa: F811 -- the fixtures are imported

from contextlib import contextmanager
from datetime import datetime, UTC
import html as htmllib
import re
from uuid import uuid4

import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match_ruling import (
    DbTournamentDisqualification,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    admin,
    extra,
    users,
    world,
)
from tests.integration.services.lan_tournament.test_ruling_service import _join
from tests.integration.services.lan_tournament.test_start_check_routes import (  # noqa: F401
    _text,
    german,
    german_translations,
)


PARTY_ID = PartyID('lan-party-disqualification-routes')

ADMIN = 'http://admin.acmecon.test/lan-tournaments'

REASON = 'Unerlaubte Software nach zweimaliger Verwarnung.'
NOTE = 'Screenshot liegt bei Admin.'


# -------------------------------------------------------------------- setup


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('dqroutesbrand', 'Disqualification Routes Brand')
    return make_party(brand, PARTY_ID, 'LAN Party Disqualification Routes')


@pytest.fixture(autouse=True)
def _clean_session(admin_app):
    yield
    db.session.rollback()


def _logged_in(user):
    log_in_user(user.id)
    return user


def _user(make_user, name):
    return _logged_in(make_user(f'{name}{uuid4().hex[:8]}'))


@pytest.fixture(scope='module')
def boss(make_admin):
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
    return _user(make_user, 'DqRouteOrga')


@pytest.fixture(scope='module')
def players(make_user):
    return [_user(make_user, f'DqRoute{i}x') for i in range(4)]


@pytest.fixture
def created():
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def make_tournament(party, players, boss, orga, created):
    """Make a tournament with four players (two teams of two) and an orga."""

    def _make(*, running=False, teams=False):
        settings = {
            'contestant_type': ContestantType.SOLO,
            'game_format': GameFormat.ONE_V_ONE,
            'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
        }
        if teams:
            settings |= {
                'contestant_type': ContestantType.TEAM,
                'max_teams': 4,
                'min_players_in_team': 1,
                'max_players_in_team': 2,
            }
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID,
            f'Disqualification routes {uuid4().hex[:8]}',
            tournament_status=TournamentStatus.REGISTRATION_CLOSED,
            **settings,
        ).unwrap()
        created.append(tournament.id)

        team_ids = []
        if teams:
            team_ids = [
                _create_team(tournament.id, index, players[index * 2])
                for index in range(2)
            ]
        for index, user in enumerate(players):
            team_id = team_ids[index // 2] if teams else None
            _join(tournament.id, user, team_id=team_id)
        tournament_orga_service.assign_orga(
            tournament.id, orga.id, orga.id
        ).unwrap()

        if running:
            tournament_match_service.generate_single_elimination_bracket(
                tournament.id, initiator_id=boss.id
            ).unwrap()
            tournament_service.change_status(
                tournament.id, TournamentStatus.ONGOING, boss.id
            ).unwrap()

        return Setup(tournament.id, players, team_ids)

    return _make


def _create_team(tournament_id, index, captain):
    team_id = TournamentTeamID(generate_uuid7())
    tournament_repository.create_team(
        TournamentTeam(
            id=team_id,
            tournament_id=tournament_id,
            name=f'Sperrteam {index}',
            tag=None,
            description=None,
            image_url=None,
            captain_user_id=captain.id,
            join_code=None,
            created_at=datetime.now(UTC),
        )
    )
    db.session.commit()
    return team_id


class Setup:
    def __init__(self, tournament_id, players, team_ids):
        self.id = tournament_id
        self.players = players
        self.team_ids = team_ids

    def participant(self, user):
        db.session.rollback()
        (row,) = [
            p
            for p in tournament_repository.get_participants_for_tournament(
                self.id, include_removed=True
            )
            if p.user_id == user.id
        ]
        return row

    def active_user_ids(self):
        db.session.rollback()
        return {
            p.user_id
            for p in tournament_repository.get_participants_for_tournament(
                self.id
            )
        }

    def disqualified(self):
        db.session.rollback()
        return tournament_ruling_repository.get_active_for_tournament(self.id)

    def all_rows(self):
        db.session.rollback()
        return db.session.scalars(
            select(DbTournamentDisqualification)
            .filter_by(tournament_id=self.id)
            .execution_options(populate_existing=True)
        ).all()


def _set_status(setup, status):
    tournament_repository.set_tournament_status_flush(setup.id, status).unwrap()
    db.session.commit()


# ------------------------------------------------------------------- http


class Browser:
    """One visitor of the admin pages."""

    def __init__(self, client):
        self.client = client
        self.flashes = []

    def get(self, path):
        return self.client.get(f'{ADMIN}{path}')

    def post(self, path, data=None):
        response = self.client.post(f'{ADMIN}{path}', data=data or {})
        with self.client.session_transaction() as session:
            flashes = session.pop('_flashes', [])
        self.flashes = [(m['category'], m['text']) for _, m in flashes]
        return response

    def page(self, setup, query=''):
        response = self.get(f'/tournaments/{setup.id}/participants{query}')
        assert response.status_code == 200, response.status_code
        return response.get_data(as_text=True)

    def disqualify(self, setup, participant_id, data):
        return self.post(
            f'/tournaments/{setup.id}/participants/{participant_id}/disqualify',
            data,
        )

    def lift(self, setup, disqualification_id):
        return self.post(
            f'/tournaments/{setup.id}/disqualifications/'
            f'{disqualification_id}/lift'
        )


@pytest.fixture
def browse(admin_app):
    @contextmanager
    def _browse(user):
        with http_client(admin_app, user_id=user.id if user else None) as c:
            yield Browser(c)

    return _browse


# ---------------------------------------------------------------- reading


def _open_form(html):
    """Return the disqualification form of the page, `None` if closed."""
    found = re.search(
        r'<div class="lt-rule" id="disqualify">(.*?)</form>', html, re.S
    )
    return found[1] if found else None


def _textarea(form, name):
    (value,) = re.findall(
        rf'<textarea[^>]*name="{name}"[^>]*>(.*?)</textarea>', form, re.S
    )
    return htmllib.unescape(value)


def _checked(form, name):
    return re.findall(
        rf'<input type="(?:radio|checkbox)" name="{name}" value="([^"]*)"'
        r'[^>]*\bchecked\b',
        form,
    )


def _list(html):
    """Return the section of the disqualified, `None` without one."""
    found = re.search(r'<section id="disqualified">(.*?)</section>', html, re.S)
    return found[1] if found else None


def _links(html):
    """Return the participant IDs the page offers a form for."""
    return re.findall(r'\?disqualify=([0-9a-f-]+)#disqualify', html)


def _lift_actions(html):
    return re.findall(r'/disqualifications/([0-9a-f-]+)/lift', html)


def _disqualify_once(browser, setup, user, **data):
    participant = setup.participant(user)
    return browser.disqualify(
        setup,
        participant.id,
        {'public_text': REASON, 'internal_note': NOTE} | data,
    )


# ----------------------------------------------------------------- guards


@pytest.mark.parametrize('who', ['anonymous', 'player', 'orga', 'viewer'])
def test_who_may_not_disqualify_or_lift(
    who, browse, make_tournament, boss, players, request
):
    setup = make_tournament()
    with browse(boss) as browser:
        _disqualify_once(browser, setup, players[1])
    (row,) = setup.disqualified()
    target = setup.participant(players[0])
    before = setup.active_user_ids()
    user = {
        'anonymous': lambda: None,
        'player': lambda: players[2],
        'orga': lambda: request.getfixturevalue('orga'),
        'viewer': lambda: request.getfixturevalue('viewer'),
    }[who]()

    with browse(user) as browser:
        disqualified = browser.disqualify(
            setup, target.id, {'public_text': REASON}
        )
        lifted = browser.lift(setup, row.id)

    assert disqualified.status_code == 403
    assert lifted.status_code == 403
    assert setup.active_user_ids() == before
    assert [d.id for d in setup.disqualified()] == [row.id]


@pytest.mark.parametrize(
    'participant_id', ['not-a-uuid', str(uuid4()), 'foreign']
)
def test_a_participant_that_is_not_of_the_tournament_is_not_found(
    participant_id, browse, make_tournament, boss, players
):
    setup = make_tournament()
    foreign = make_tournament()
    if participant_id == 'foreign':
        participant_id = str(foreign.participant(players[0]).id)

    with browse(boss) as browser:
        response = browser.disqualify(
            setup, participant_id, {'public_text': REASON}
        )

    assert response.status_code == 404
    assert setup.disqualified() == foreign.disqualified() == []
    assert len(foreign.active_user_ids()) == 4


@pytest.mark.parametrize('tournament_id', ['not-a-uuid', str(uuid4())])
def test_an_unknown_tournament_is_not_found(
    tournament_id, browse, make_tournament, boss, players
):
    setup = make_tournament()
    participant = setup.participant(players[0])

    with browse(boss) as browser:
        disqualified = browser.post(
            f'/tournaments/{tournament_id}/participants/{participant.id}'
            '/disqualify',
            {'public_text': REASON},
        )
        lifted = browser.post(
            f'/tournaments/{tournament_id}/disqualifications/{uuid4()}/lift'
        )

    assert disqualified.status_code == 404
    assert lifted.status_code == 404
    assert setup.disqualified() == []


@pytest.mark.parametrize(
    'disqualification_id', ['not-a-uuid', str(uuid4()), 'foreign']
)
def test_lifting_what_is_not_of_the_tournament_is_not_found(
    disqualification_id, browse, make_tournament, boss, players
):
    setup = make_tournament()
    foreign = make_tournament()
    with browse(boss) as browser:
        _disqualify_once(browser, foreign, players[0])
        (row,) = foreign.disqualified()
        if disqualification_id == 'foreign':
            disqualification_id = str(row.id)

        response = browser.lift(setup, disqualification_id)

    assert response.status_code == 404
    assert [d.id for d in foreign.disqualified()] == [row.id]


def test_a_match_in_the_form_is_not_taken(
    browse, make_tournament, boss, players
):
    """The list disqualifies from the tournament, never for a match."""
    setup = make_tournament(running=True)
    foreign = make_tournament(running=True)
    matches = tournament_match_service.get_matches_for_tournament_ordered(
        foreign.id
    )

    with browse(boss) as browser:
        _disqualify_once(browser, setup, players[0], match_id=matches[0].id)

    (row,) = setup.disqualified()
    assert row.match_id is None
    assert (
        tournament_repository.find_match_fresh(matches[0].id).confirmed_by
        is None
    )
    assert foreign.disqualified() == []


# ------------------------------------------------------------------- page


def test_the_list_offers_one_form_at_a_time(
    browse, make_tournament, boss, players
):
    setup = make_tournament()
    target = setup.participant(players[1])

    with browse(boss) as browser:
        closed = browser.page(setup)
        opened = browser.page(setup, f'?disqualify={target.id}')

    assert sorted(_links(closed)) == sorted(
        str(setup.participant(user).id) for user in players
    )
    assert _open_form(closed) is None
    assert _list(closed) is None
    assert opened.count('id="disqualify"') == 1
    form = _open_form(opened)
    assert f'/participants/{target.id}/disqualify' in form
    text = _text(form)
    for expected in (
        f'{players[1].screen_name} disqualifizieren',
        (
            'Wird aus dem Turnier entfernt, offene Partien gehen an die Gegner.'
            ' Eine neue Anmeldung zu diesem Turnier ist gesperrt.'
        ),
        'Begründung (Pflicht)',
        'Interne Notiz (optional)',
        'Disqualifizieren',
        'Zurück',
    ):
        assert expected in text
    assert 'name="scope"' not in form
    assert 'lt-coin-ack' not in form


@pytest.mark.parametrize('query', ['garbage', str(uuid4())])
def test_a_form_for_nobody_stays_closed(query, browse, make_tournament, boss):
    setup = make_tournament()

    with browse(boss) as browser:
        html = browser.page(setup, f'?disqualify={query}')

    assert _open_form(html) is None


def test_the_viewer_reads_the_list_without_note_and_actions(
    browse, make_tournament, boss, viewer, players
):
    setup = make_tournament()
    with browse(boss) as browser:
        _disqualify_once(browser, setup, players[1])
    target = setup.participant(players[0])

    with browse(viewer) as browser:
        html = browser.page(setup, f'?disqualify={target.id}')

    assert REASON in _text(_list(html))
    assert NOTE not in html
    assert _links(html) == []
    assert _open_form(html) is None
    assert _lift_actions(html) == []


@pytest.mark.parametrize(
    'status', [TournamentStatus.COMPLETED, TournamentStatus.CANCELLED]
)
def test_nobody_is_disqualified_after_the_end(
    status, browse, make_tournament, boss, players
):
    setup = make_tournament(running=True)
    _set_status(setup, status)
    target = setup.participant(players[0])

    with browse(boss) as browser:
        closed = browser.page(setup, f'?disqualify={target.id}')
        response = browser.disqualify(setup, target.id, {'public_text': REASON})

    assert _links(closed) == []
    assert _open_form(closed) is None
    assert response.status_code == 200
    assert (
        'Disqualifikation nicht möglich: Nach dem Ende des Turniers kann'
        ' niemand mehr disqualifiziert werden.'
    ) in _text(response.get_data(as_text=True))
    assert setup.disqualified() == []
    assert len(setup.active_user_ids()) == 4


# ------------------------------------------------------------------- acts


@pytest.mark.parametrize('running', [False, True])
def test_disqualify_removes_the_player_and_lists_them(
    running, browse, make_tournament, boss, players
):
    setup = make_tournament(running=running)

    with browse(boss) as browser:
        response = _disqualify_once(browser, setup, players[1])
        html = browser.page(setup)

    assert response.status_code == 302
    assert response.location.endswith(f'/tournaments/{setup.id}/participants')
    assert browser.flashes == [
        (
            'success',
            f'{players[1].screen_name} wurde vom Turnier disqualifiziert.',
        )
    ]
    assert players[1].id not in setup.active_user_ids()
    (row,) = setup.disqualified()
    assert (row.user_id, row.public_text, row.internal_note) == (
        players[1].id,
        REASON,
        NOTE,
    )
    assert row.created_by == boss.id

    section = _list(html)
    text = _text(section)
    assert text.startswith('Disqualifiziert 1 ')
    for expected in (
        'Spieler Begründung Entschieden',
        players[1].screen_name,
        REASON,
        f'Intern: {NOTE}',
        boss.screen_name,
        'Sperre aufheben',
        (
            'Eine aufgehobene Sperre erlaubt eine neue Anmeldung. Ergebnisse'
            ' ändern sich dadurch nicht.'
        ),
    ):
        assert expected in text
    assert _lift_actions(section) == [str(row.id)]


def test_the_texts_are_escaped(browse, make_tournament, boss, players):
    setup = make_tournament()
    participant = setup.participant(players[0])

    with browse(boss) as browser:
        browser.disqualify(
            setup,
            participant.id,
            {'public_text': '<img src=x>', 'internal_note': '<b>n</b>'},
        )
        html = browser.page(setup)

    assert '<img src=x>' not in html
    assert '<b>n</b>' not in html
    assert '&lt;img src=x&gt;' in _list(html)
    assert '&lt;b&gt;n&lt;/b&gt;' in _list(html)


# fmt: off
@pytest.mark.parametrize(
    ('data', 'error'),
    [
        ({'public_text': '   '}, 'Eine Begründung ist erforderlich.'),
        ({'public_text': 'x' * 501}, None),
        ({'public_text': REASON, 'internal_note': 'x' * 1001}, None),
        ({'public_text': 'nul\x00'}, None),
    ],
    ids=['blank', 'public-too-long', 'note-too-long', 'nul'],
)
# fmt: on
def test_a_refused_form_keeps_the_input(
    data, error, browse, make_tournament, boss, players
):
    setup = make_tournament()
    target = setup.participant(players[0])
    data = {'internal_note': NOTE} | data

    with browse(boss) as browser:
        response = browser.disqualify(setup, target.id, data)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'Disqualifikation nicht möglich: ' in _text(html)
    if error:
        assert error in _text(html)
    form = _open_form(html)
    assert f'/participants/{target.id}/disqualify' in form
    assert _textarea(form, 'public_text') == data['public_text']
    assert _textarea(form, 'internal_note') == data['internal_note']
    assert setup.disqualified() == []
    assert players[0].id in setup.active_user_ids()


def test_lifting_is_possible_once(browse, make_tournament, boss, players):
    setup = make_tournament()

    with browse(boss) as browser:
        _disqualify_once(browser, setup, players[1])
        (row,) = setup.disqualified()

        response = browser.lift(setup, row.id)

        assert response.status_code == 302
        assert response.location.endswith(
            f'/tournaments/{setup.id}/participants'
        )
        assert browser.flashes == [('success', 'Die Sperre wurde aufgehoben.')]
        assert setup.disqualified() == []
        assert _list(browser.page(setup)) is None

        browser.lift(setup, row.id)

    assert browser.flashes == [
        (
            'danger',
            (
                'Sperre konnte nicht aufgehoben werden: Die Disqualifikation'
                ' wurde bereits aufgehoben.'
            ),
        )
    ]
    (stored,) = setup.all_rows()
    assert stored.lifted_by == boss.id
    assert players[1].id not in setup.active_user_ids()


def test_a_stale_form_does_not_act_twice(
    browse, make_tournament, boss, players
):
    setup = make_tournament(running=True)
    participant = setup.participant(players[1])

    with browse(boss) as browser:
        _disqualify_once(browser, setup, players[1])
        response = browser.disqualify(
            setup, participant.id, {'public_text': REASON}
        )

    assert response.status_code == 302
    assert browser.flashes == [
        (
            'danger',
            'Disqualifikation nicht möglich: Teilnehmer nicht gefunden.',
        )
    ]
    assert len(setup.all_rows()) == 1


# ------------------------------------------------------------------ teams


def test_a_team_member_is_offered_both_scopes(
    browse, make_tournament, boss, players
):
    setup = make_tournament(teams=True)
    target = setup.participant(players[1])

    with browse(boss) as browser:
        html = browser.page(setup, f'?disqualify={target.id}')

    form = _open_form(html)
    assert _checked(form, 'scope') == ['player']
    text = _text(form)
    for expected in (
        'Wer wird disqualifiziert?',
        f'{players[1].screen_name} Nur diese Person',
        'Sperrteam 0 Das ganze Team',
    ):
        assert expected in text


@pytest.mark.parametrize('running', [False, True])
def test_one_player_leaves_their_team_in_the_tournament(
    running, browse, make_tournament, boss, players
):
    setup = make_tournament(teams=True, running=running)

    with browse(boss) as browser:
        _disqualify_once(browser, setup, players[1], scope='player')

    assert setup.active_user_ids() == {
        players[0].id,
        players[2].id,
        players[3].id,
    }
    assert [d.user_id for d in setup.disqualified()] == [players[1].id]


@pytest.mark.parametrize('running', [False, True])
def test_the_whole_team_is_disqualified_at_once(
    running, browse, make_tournament, boss, players
):
    setup = make_tournament(teams=True, running=running)

    with browse(boss) as browser:
        _disqualify_once(browser, setup, players[1], scope='team')
        html = browser.page(setup)

    assert browser.flashes == [
        ('success', 'Sperrteam 0 wurde vom Turnier disqualifiziert.')
    ]
    assert setup.active_user_ids() == {players[2].id, players[3].id}
    rows = setup.disqualified()
    assert {d.user_id for d in rows} == {players[0].id, players[1].id}
    assert {d.team_name for d in rows} == {'Sperrteam 0'}
    text = _text(_list(html))
    assert text.startswith('Disqualifiziert 2 ')
    assert f'{players[0].screen_name} Sperrteam 0' in text
    assert len(_lift_actions(html)) == 2


def test_a_stale_team_form_leaves_the_team_alone(
    browse, make_tournament, boss, players
):
    setup = make_tournament(teams=True, running=True)
    participant = setup.participant(players[1])

    with browse(boss) as browser:
        _disqualify_once(browser, setup, players[1])
        browser.disqualify(
            setup,
            participant.id,
            {'public_text': REASON, 'scope': 'team'},
        )

    assert browser.flashes == [
        (
            'danger',
            'Disqualifikation nicht möglich: Teilnehmer nicht gefunden.',
        )
    ]
    assert players[0].id in setup.active_user_ids()


@pytest.mark.parametrize(
    ('teams', 'scope'),
    [(False, 'team'), (True, 'everybody'), (False, '')],
)
def test_a_scope_the_page_does_not_offer_is_a_bad_request(
    teams, scope, browse, make_tournament, boss, players
):
    setup = make_tournament(teams=teams)
    target = setup.participant(players[0])

    with browse(boss) as browser:
        response = browser.disqualify(
            setup, target.id, {'public_text': REASON, 'scope': scope}
        )

    assert response.status_code == 400
    assert setup.disqualified() == []


# ------------------------------------------------------------------ coins


@pytest.mark.parametrize('teams', [False, True])
def test_coin_overbooking_is_confirmed_in_the_form(
    teams, browse, boss, world
):
    w = rb._ffa_world(world, teams=teams)
    top = sorted(
        str(c.participant_id or c.team_id)
        for c in tournament_match_service.get_contestants_for_match(
            w.lobbies[0].id
        )
    )[0]
    participant = next(
        p
        for p in tournament_repository.get_participants_for_tournament(
            w.tournament.id
        )
        if str(p.team_id if teams else p.id) == top
    )
    setup = Setup(w.tournament.id, [], [])
    data = {'public_text': REASON, 'scope': 'team' if teams else 'player'}
    box = re.compile(r'<div class="notification color-warning lt-coin-ack"')

    with browse(boss) as browser:
        closed = browser.page(setup, f'?disqualify={participant.id}')
        refused = browser.disqualify(setup, participant.id, data)

        assert box.search(_open_form(closed)) is None
        assert refused.status_code == 200
        html = refused.get_data(as_text=True)
        assert 'Disqualifikation nicht möglich: ' in _text(html)
        form = _open_form(html)
        assert box.search(form)
        assert _textarea(form, 'public_text') == REASON
        assert setup.disqualified() == []

        no_reason = browser.disqualify(
            setup, participant.id, data | {'ack_coin_overbook': 'y'}
        )

        form = _open_form(no_reason.get_data(as_text=True))
        assert _checked(form, 'ack_coin_overbook') == ['y']
        assert setup.disqualified() == []

        # A later refusal of the texts keeps the box and what it holds.
        no_text = browser.disqualify(
            setup,
            participant.id,
            data
            | {
                'public_text': '',
                'ack_coin_overbook': 'y',
                'coin_overbook_reason': 'Am Tisch geklärt.',
            },
        )

        form = _open_form(no_text.get_data(as_text=True))
        assert box.search(form)
        assert _checked(form, 'ack_coin_overbook') == ['y']
        assert _textarea(form, 'coin_overbook_reason') == 'Am Tisch geklärt.'

        done = browser.disqualify(
            setup,
            participant.id,
            data
            | {
                'ack_coin_overbook': 'y',
                'coin_overbook_reason': 'Am Tisch geklärt.',
            },
        )

    assert done.status_code == 302
    assert [c for c, _ in browser.flashes] == ['success']
    assert len(setup.disqualified()) == 1


@pytest.mark.parametrize(
    ('text', 'error'),
    [
        ('', 'Eine Begründung ist erforderlich.'),
        ('x' * 501, 'Die Begründung darf höchstens 500 Zeichen lang sein.'),
    ],
)
def test_reason_of_this_form_is_not_called_public(
    make_tournament, browse, boss, players, text, error
):
    setup = make_tournament()
    participant = setup.participant(players[0])

    with browse(boss) as browser:
        response = browser.disqualify(
            setup, participant.id, {'public_text': text}
        )

    page = response.get_data(as_text=True)
    assert f'Disqualifikation nicht möglich: {error}' in _text(page)
    form = _text(_open_form(page))
    assert 'Begründung (Pflicht)' in form
    assert 'Der Text ist nur im Adminbereich sichtbar.' in form
    assert 'ffentlich' not in form
