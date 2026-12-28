"""
tests.integration.services.lan_tournament.test_admin_start_flow_walkthrough
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Walks the admin pages from the open registration to the running tournament.
"""

from dataclasses import dataclass, field
from datetime import datetime, UTC
from html.parser import HTMLParser
from itertools import count
import re

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_repository,
    tournament_seeding_repository,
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
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user


HOST = 'http://admin.acmecon.test'
BASE_URL = f'{HOST}/lan-tournaments'

PARTY_ID = PartyID('lan-party-admin-start-walk')

DETAILS = '<details class="lt-flow-details">'
DESCRIPTION = 'Bring your own mouse.'

_REAL_GET_MISSING = tournament_start_check_service.get_missing_at_event

_counter = count(1)


@pytest.fixture(autouse=True)
def everybody_is_here(monkeypatch):
    """Nobody is missing unless a test says so."""
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        lambda tournament: [],
    )


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('adminstartwalkbrand', 'Admin Start Walk Brand')
    return make_party(brand, PARTY_ID, 'LAN Party Admin Start Walk')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'AdminStartWalkUser{i}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.administrate',
            'lan_tournament.delete',
            'lan_tournament.view',
        }
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def viewer(make_admin):
    user = make_admin({'admin.access', 'lan_tournament.view'})
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def client(make_client, admin_app, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(scope='module')
def viewer_client(make_client, admin_app, viewer):
    return make_client(admin_app, user_id=viewer.id)


@pytest.fixture
def make_tournament(party, users):
    created = []

    def _make(
        status=TournamentStatus.REGISTRATION_CLOSED,
        mode=(GameFormat.ONE_V_ONE, EliminationMode.SINGLE_ELIMINATION),
        contestant_type=ContestantType.SOLO,
        players=None,
        **extra,
    ):
        if mode[0] is GameFormat.HIGHSCORE:
            extra['score_ordering'] = ScoreOrdering.HIGHER_IS_BETTER
        if mode[0] is GameFormat.FREE_FOR_ALL:
            extra.update(
                max_players=8,
                group_size_min=2,
                group_size_max=4,
                advancement_count=2,
                point_table=[10, 6, 3, 1],
            )
        if contestant_type is ContestantType.TEAM:
            extra.update(min_players_in_team=2, max_players_in_team=2)
        result = tournament_service.create_tournament(
            PARTY_ID,
            f'Admin Start Walk Tournament {next(_counter)}',
            contestant_type=contestant_type,
            game_format=mode[0],
            elimination_mode=mode[1],
            tournament_status=status,
            description=DESCRIPTION,
            **extra,
        )
        assert result.is_ok(), result.unwrap_err()
        tournament, _ = result.unwrap()
        created.append(tournament)
        participants = [
            _add_player(tournament, user) for user in users[:players]
        ]
        if contestant_type is ContestantType.TEAM:
            _form_teams(tournament, users, participants)
        return tournament

    yield _make
    db.session.rollback()
    for tournament in created:
        if tournament_repository.find_tournament(tournament.id) is not None:
            tournament_service.delete_tournament(tournament.id)


def _add_player(tournament, user):
    participant = TournamentParticipant(
        id=TournamentParticipantID(generate_uuid7()),
        user_id=user.id,
        tournament_id=tournament.id,
        substitute_player=False,
        team_id=None,
        created_at=datetime.now(UTC),
    )
    tournament_repository.create_participant(participant)
    db.session.commit()
    return participant


def _form_teams(tournament, users, participants):
    for number in range(4):
        captain, member = 2 * number, 2 * number + 1
        team, _ = tournament_team_service.create_team(
            tournament.id, f'Start Walk Team {number}', users[captain].id
        ).unwrap()
        tournament_team_service.join_team(
            participants[member].id, team.id
        ).unwrap()


@dataclass
class _Form:
    attrs: dict
    fields: list = field(default_factory=list)


class _Page(HTMLParser):
    """Collect the forms and the marked controls of a page."""

    def __init__(self, html):
        super().__init__()
        self.forms = []
        self.marked = []
        self.outside = []
        self._form = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self._form = _Form(attrs)
            self.forms.append(self._form)
        elif tag == 'input':
            if 'form' in attrs:
                self.outside.append(attrs)
            elif self._form is not None:
                self._form.fields.append(attrs)
        if 'data-lt-flow-next' in attrs:
            self.marked.append((tag, attrs, self._form))

    def handle_endtag(self, tag):
        if tag == 'form':
            self._form = None

    def data_of(self, form):
        """Return what a browser sends, with the required boxes ticked."""
        form_id = form.attrs.get('id')
        inputs = form.fields + [
            a for a in self.outside if form_id and a['form'] == form_id
        ]
        data = {}
        for attrs in inputs:
            kind = attrs.get('type', 'text')
            if kind == 'hidden' or (kind == 'checkbox' and 'required' in attrs):
                data.setdefault(attrs['name'], []).append(
                    attrs.get('value', 'on')
                )
        return data


def _url(tournament, suffix=''):
    return f'{BASE_URL}/tournaments/{tournament.id}{suffix}'


def _absolute(url):
    return url if url.startswith('http') else f'{HOST}{url}'


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, url
    return response.get_data(as_text=True)


def _follow(client, response):
    """Return the address and body of the page a redirect leads to."""
    assert response.status_code == 302
    url = _absolute(response.headers['Location'])
    return url, _get(client, url)


def _press_marked(client, url, html):
    """Use the one marked control of the page, as a browser would."""
    page = _Page(html)
    assert len(page.marked) == 1, f'{url}: {len(page.marked)} marked controls'
    tag, attrs, form = page.marked[0]
    if tag == 'a':
        target = _absolute(attrs['href'])
        return target, _get(client, target)

    assert tag == 'button', tag
    assert attrs.get('type') == 'submit'
    assert 'disabled' not in attrs, f'{url}: the marked control is disabled'
    assert form is not None
    assert form.attrs.get('method') == 'post'
    response = client.post(
        _absolute(form.attrs['action']), data=page.data_of(form)
    )
    return _follow(client, response)


def _status(tournament):
    db.session.rollback()
    return tournament_repository.get_tournament(tournament.id).tournament_status


def _stored(tournament):
    db.session.rollback()
    return tournament_seeding_repository.find_seeding(
        tournament.id, svc.INITIAL_TARGET
    )


def _generate(tournament, admin):
    board = svc.get_board(tournament.id).unwrap()
    generated = svc.generate_from_seeding(
        tournament.id, expected_version=board.version, initiator_id=admin.id
    )
    assert generated.is_ok(), generated.unwrap_err()


def _make_absent(monkeypatch, absent_user_ids):
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        _REAL_GET_MISSING,
    )
    monkeypatch.setattr(
        tournament_start_check_service,
        '_get_missing_reasons',
        lambda party_id, user_ids: {
            user_id: tournament_start_check_service.MissingReason.NO_TICKET
            for user_id in user_ids
            if user_id in absent_user_ids
        },
    )


@pytest.mark.parametrize(
    ('mode', 'contestant_type', 'clicks'),
    [
        pytest.param(
            (GameFormat.ONE_V_ONE, EliminationMode.SINGLE_ELIMINATION),
            ContestantType.SOLO,
            3,
            id='single-elimination',
        ),
        pytest.param(
            (GameFormat.ONE_V_ONE, EliminationMode.DOUBLE_ELIMINATION),
            ContestantType.SOLO,
            3,
            id='double-elimination',
        ),
        pytest.param(
            (GameFormat.ONE_V_ONE, EliminationMode.ROUND_ROBIN),
            ContestantType.SOLO,
            3,
            id='round-robin',
        ),
        pytest.param(
            (GameFormat.FREE_FOR_ALL, EliminationMode.SINGLE_ELIMINATION),
            ContestantType.SOLO,
            3,
            id='ffa',
        ),
        pytest.param(
            (GameFormat.HIGHSCORE, EliminationMode.NONE),
            ContestantType.SOLO,
            2,
            id='highscore',
        ),
        pytest.param(
            (GameFormat.ONE_V_ONE, EliminationMode.SINGLE_ELIMINATION),
            ContestantType.TEAM,
            3,
            id='team-single-elimination',
        ),
    ],
)
def test_walk_from_open_to_running(
    client, make_tournament, mode, contestant_type, clicks
):
    tournament = make_tournament(
        TournamentStatus.REGISTRATION_OPEN, mode, contestant_type
    )
    url = _url(tournament)
    html = _get(client, url)

    used = 0
    while _status(tournament) is not TournamentStatus.ONGOING:
        assert used < clicks, f'no start after {used} clicks, at {url}'
        url, html = _press_marked(client, url, html)
        used += 1

    assert used == clicks
    assert url == _url(tournament)
    assert not _Page(html).marked
    has_matches = tournament_match_service.has_matches(tournament.id)
    assert has_matches is (mode[0] is not GameFormat.HIGHSCORE)


def test_step_stands_above_the_details(client, admin, make_tournament):
    draft = make_tournament(TournamentStatus.DRAFT)
    registration = make_tournament(TournamentStatus.REGISTRATION_OPEN)
    seeding = make_tournament()
    check = make_tournament()
    _generate(check, admin)

    for tournament in (draft, registration, seeding, check):
        html = _get(client, _url(tournament))

        assert html.count(DETAILS) == 1
        details = html.index(DETAILS)
        assert html.index('class="lt-flow-steps"') < details
        assert html.index('class="lt-flow-panel"') < details
        assert html.index('data-lt-flow-next') < details
        assert html.index(DESCRIPTION) > details
    assert '/start"' in html[: html.index(DETAILS)]


def test_viewer_sees_no_flow_and_no_seeding_data(
    viewer_client, admin, make_tournament
):
    tournament = make_tournament()
    _generate(tournament, admin)
    code = svc.peek_generated_code(tournament.id)

    html = _get(viewer_client, _url(tournament))

    assert 'class="lt-flow' not in html.replace('class="lt-flow-details', '')
    assert 'data-lt-flow-next' not in html
    assert code not in html.replace('-', '')
    assert f'/tournaments/{tournament.id}/seeding' not in html
    assert f'/tournaments/{tournament.id}/start"' not in html
    assert viewer_client.get(_url(tournament, '/seeding')).status_code == 403


def test_overview_draws_no_draft(client, make_tournament):
    tournament = make_tournament(TournamentStatus.REGISTRATION_OPEN)
    _get(client, _url(tournament))
    assert _stored(tournament) is None

    client.post(_url(tournament, '/close_registration'))
    html = _get(client, _url(tournament))

    assert 'Generate brackets first.' in html
    assert _stored(tournament) is None
    assert not tournament_match_service.has_matches(tournament.id)


@pytest.mark.parametrize(
    ('status', 'reopen_registration', 'cancel', 'delete'),
    [
        (TournamentStatus.DRAFT, False, True, True),
        (TournamentStatus.REGISTRATION_OPEN, False, True, True),
        (TournamentStatus.REGISTRATION_CLOSED, True, True, True),
        (TournamentStatus.ONGOING, False, True, False),
        (TournamentStatus.PAUSED, False, True, False),
        (TournamentStatus.COMPLETED, False, False, False),
        (TournamentStatus.CANCELLED, False, False, True),
    ],
)
def test_secondary_actions_stay(
    client, make_tournament, status, reopen_registration, cancel, delete
):
    tournament = make_tournament(status)

    html = _get(client, _url(tournament))

    reopen_url = f'/tournaments/{tournament.id}/open_registration"'
    if status is TournamentStatus.DRAFT:
        # Opening the registration is the step of a draft, not a reopening.
        assert 'Reopen registration' not in html
    else:
        assert (reopen_url in html) is reopen_registration
    assert ('data-action="cancel-tournament"' in html) is cancel
    assert ('data-action="delete-tournament"' in html) is delete
    assert ('data-action="reopen-tournament"' in html) is (
        status is TournamentStatus.COMPLETED
    )


def test_missing_player_can_be_removed_or_confirmed_in_the_flow(
    client, admin, make_tournament, users, monkeypatch
):
    confirmed = make_tournament()
    removed = make_tournament()
    _generate(confirmed, admin)
    _generate(removed, admin)
    _make_absent(monkeypatch, {users[0].id})

    url, html = _url(confirmed), _get(client, _url(confirmed))
    assert 'name="confirm_missing_players"' in html
    _press_marked(client, url, html)
    assert _status(confirmed) is TournamentStatus.ONGOING

    html = _get(client, _url(removed))
    page = _Page(html)
    removal = next(
        f for f in page.forms if f.attrs['action'].endswith('/remove_missing')
    )
    url, html = _follow(
        client,
        client.post(
            _absolute(removal.attrs['action']), data=page.data_of(removal)
        ),
    )
    assert url == _url(removed)
    assert 'name="confirm_missing_players"' not in html
    assert (
        len(tournament_repository.get_participants_for_tournament(removed.id))
        == 7
    )

    # The roster changed, so the board has to be drawn and generated anew.
    url, html = _press_marked(client, url, html)
    assert url.endswith('/seeding')
    assert 'The seed code is outdated. Re-seed first.' in html
    ((_, _, reseed),) = _Page(html).marked
    assert any(a.get('value') == 'reseed_keep_tiers' for a in reseed.fields)
    url, html = _press_marked(client, url, html)
    url, html = _press_marked(client, url, html)
    assert _status(removed) is TournamentStatus.REGISTRATION_CLOSED
    assert url == _url(removed)
    _press_marked(client, url, html)
    assert _status(removed) is TournamentStatus.ONGOING


# Three players give no double elimination bracket to generate.
@pytest.mark.parametrize(
    ('elimination', 'generated'),
    [
        (EliminationMode.SINGLE_ELIMINATION, False),
        (EliminationMode.SINGLE_ELIMINATION, True),
        (EliminationMode.DOUBLE_ELIMINATION, False),
    ],
)
def test_walk_after_reopening_with_a_new_player(
    client, admin, make_tournament, users, elimination, generated
):
    tournament = make_tournament(
        mode=(GameFormat.ONE_V_ONE, elimination), players=3
    )
    _get(client, _url(tournament, '/seeding'))
    if generated:
        _generate(tournament, admin)
    client.post(_url(tournament, '/open_registration'))
    assert _status(tournament) is TournamentStatus.REGISTRATION_OPEN
    _add_player(tournament, users[3])

    url = _url(tournament)
    html = _get(client, url)
    # Close, re-seed, generate, start.
    for used in range(4):
        assert _status(tournament) is not TournamentStatus.ONGOING, used
        url, html = _press_marked(client, url, html)

    assert _status(tournament) is TournamentStatus.ONGOING
    assert url == _url(tournament)
    assert tournament_match_service.has_matches(tournament.id)


@pytest.mark.parametrize('suffix', ['', '/seeding'])
def test_too_few_players_lead_to_the_open_registration(
    client, make_tournament, suffix
):
    tournament = make_tournament(
        mode=(GameFormat.ONE_V_ONE, EliminationMode.DOUBLE_ELIMINATION),
        players=3,
    )
    _get(client, _url(tournament, '/seeding'))

    url = _url(tournament, suffix)
    html = _get(client, url)
    _press_marked(client, url, html)

    assert _status(tournament) is TournamentStatus.REGISTRATION_OPEN


def test_start_check_sends_the_generated_code(client, admin, make_tournament):
    tournament = make_tournament()
    _generate(tournament, admin)
    code = svc.peek_generated_code(tournament.id)

    page = _Page(_get(client, _url(tournament)))

    ((_, _, form),) = page.marked
    assert page.data_of(form)['generated_code'] == [code]


@pytest.mark.parametrize(
    ('contestant_type', 'label'),
    [(ContestantType.SOLO, None), (ContestantType.TEAM, 'Teams')],
)
def test_tile_counts_what_takes_part(
    client, make_tournament, contestant_type, label
):
    tournament = make_tournament(contestant_type=contestant_type)

    html = client.get(
        _url(tournament), headers={'Accept-Language': 'en'}
    ).get_data(as_text=True)

    facts = html[html.index('data-wiz-overview>') :]
    facts = facts[: facts.index('Starts at')]
    link = (
        f'<a href="/lan-tournaments/tournaments/{tournament.id}/teams">'
        'Teams</a></div>'
    )
    assert (link in facts) is (label == 'Teams')
    assert ('<div class="data-label">Participants</div>' in facts) is (
        label is None
    )


def test_delete_asks_first(client, viewer_client, make_tournament):
    tournament = make_tournament(TournamentStatus.DRAFT)

    html = _get(client, _url(tournament))

    delete_url = f'/tournaments/{tournament.id}/delete'
    (form,) = re.findall(
        r'<form[^>]*data-action="delete-tournament"[^>]*>', html
    )
    assert delete_url in form
    assert 'id="delete-modal-overlay"' in html
    assert 'aria-labelledby="delete-modal-title"' in html
    assert 'Yes, delete tournament' in html
    assert "setupConfirmModal('delete-tournament'" in html
    assert 'id="delete-modal-overlay"' not in _get(
        viewer_client, _url(tournament)
    )
