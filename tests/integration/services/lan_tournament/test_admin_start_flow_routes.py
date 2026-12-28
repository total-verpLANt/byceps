"""
tests.integration.services.lan_tournament.test_admin_start_flow_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drives the redirects and page contexts of the admin way to the start.
"""

from datetime import datetime, timedelta, UTC
from itertools import count

from flask import template_rendered
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_restart_service,
    tournament_schedule_service,
    tournament_seeding_repository,
    tournament_seeding_service as svc,
    tournament_service,
    tournament_start_check_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    START_NOT_GENERATED_ERROR,
    start_gate,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.scheduled_action import (
    ScheduledAction,
    ScheduledActionID,
    ScheduledActionKind,
)
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.party.models import PartyID
from byceps.util.result import Ok
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament.test_admin_start_flow_walkthrough import (
    _form_teams,
    _Page,
    _press_marked,
)


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'

PARTY_ID = PartyID('lan-party-admin-start-flow')

_counter = count(1)


@pytest.fixture(autouse=True)
def everybody_is_here(monkeypatch):
    """The start check has tests of its own."""
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        lambda tournament: [],
    )


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('adminstartflowbrand', 'Admin Start Flow Brand')
    return make_party(brand, PARTY_ID, 'LAN Party Admin Start Flow')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'AdminStartFlowUser{i}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'}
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
        participants=8,
        **extra,
    ):
        if mode[0] is GameFormat.HIGHSCORE:
            extra['score_ordering'] = ScoreOrdering.HIGHER_IS_BETTER
        result = tournament_service.create_tournament(
            PARTY_ID,
            f'Admin Start Flow Tournament {next(_counter)}',
            contestant_type=contestant_type,
            game_format=mode[0],
            elimination_mode=mode[1],
            tournament_status=status,
            **extra,
        )
        assert result.is_ok(), result.unwrap_err()
        tournament, _ = result.unwrap()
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
                )
            )
        db.session.commit()
        return tournament

    yield _make
    db.session.rollback()
    for tournament in created:
        if tournament_repository.find_tournament(tournament.id) is not None:
            tournament_service.delete_tournament(tournament.id)


def _url(tournament, suffix=''):
    return f'{BASE_URL}/tournaments/{tournament.id}{suffix}'


def _path(tournament, suffix=''):
    return f'/lan-tournaments/tournaments/{tournament.id}{suffix}'


def _location(response):
    assert response.status_code == 302
    return response.headers['Location'].removeprefix(
        'http://admin.acmecon.test'
    )


def _status(tournament):
    db.session.rollback()
    return tournament_repository.get_tournament(tournament.id).tournament_status


def _stored(tournament):
    db.session.rollback()
    return tournament_seeding_repository.find_seeding(
        tournament.id, svc.INITIAL_TARGET
    )


def _match_ids(tournament):
    db.session.rollback()
    return {
        m.id
        for m in tournament_match_service.get_matches_for_tournament(
            tournament.id
        )
    }


def _post_generate(client, tournament, version, target=svc.INITIAL_TARGET):
    return client.post(
        _url(tournament, '/seeding/generate'),
        data={'target': target, 'version': str(version)},
    )


def _context(app, client, url):
    """Return the context of the page's template."""
    captured = []

    def _record(sender, template, context, **extra):
        captured.append(context)

    with template_rendered.connected_to(_record, app):
        response = client.get(url)
    assert response.status_code == 200
    return captured[0]


@pytest.mark.parametrize(
    ('mode', 'return_to', 'suffix'),
    [
        (None, 'seeding', '/seeding'),
        (None, None, ''),
        ((GameFormat.HIGHSCORE, EliminationMode.NONE), 'seeding', ''),
    ],
)
def test_close_goes_to_the_seeding(
    client, make_tournament, mode, return_to, suffix
):
    kwargs = {} if mode is None else {'mode': mode}
    tournament = make_tournament(TournamentStatus.REGISTRATION_OPEN, **kwargs)
    data = {} if return_to is None else {'return_to': return_to}

    response = client.post(_url(tournament, '/close_registration'), data=data)

    assert _location(response) == _path(tournament, suffix)
    assert _status(tournament) is TournamentStatus.REGISTRATION_CLOSED


def test_close_from_the_list_goes_back_to_the_list(client, make_tournament):
    tournament = make_tournament(TournamentStatus.REGISTRATION_OPEN)

    response = client.post(
        _url(tournament, '/close_registration'), data={'return_to': 'list'}
    )

    assert f'selected={tournament.id}' in _location(response)


def test_refused_close_stays_on_the_overview(client, make_tournament):
    tournament = make_tournament(TournamentStatus.DRAFT)

    response = client.post(
        _url(tournament, '/close_registration'), data={'return_to': 'seeding'}
    )

    assert _location(response) == _path(tournament)
    assert _status(tournament) is TournamentStatus.DRAFT


def test_unknown_return_token_is_ignored(client, make_tournament):
    tournament = make_tournament(TournamentStatus.REGISTRATION_OPEN)

    response = client.post(
        _url(tournament, '/close_registration'),
        data={'return_to': 'https://evil.example/'},
    )

    assert _location(response) == _path(tournament)


def test_initial_generation_goes_to_the_overview(client, make_tournament):
    tournament = make_tournament()
    version = svc.get_board(tournament.id).unwrap().version

    generated = _post_generate(client, tournament, version)
    unchanged = _post_generate(client, tournament, _stored(tournament).version)

    assert _location(generated) == _path(tournament)
    assert _location(unchanged) == _path(tournament)
    assert _match_ids(tournament)


def test_refused_generation_stays_on_the_board(client, make_tournament):
    tournament = make_tournament()
    version = svc.get_board(tournament.id).unwrap().version

    refused = _post_generate(client, tournament, version + 5)
    without_version = client.post(
        _url(tournament, '/seeding/generate'), data={'target': 'initial'}
    )

    board = _path(tournament, '/seeding?target=initial')
    assert _location(refused) == board
    assert _location(without_version) == board
    assert not _match_ids(tournament)


@pytest.mark.parametrize('target', [svc.PLAYOFF_TARGET, 'ffa:SE:1'])
@pytest.mark.parametrize('outcome', [4, svc.GENERATION_UNCHANGED])
def test_ffa_round_and_playoff_generation_stay_on_their_board(
    client, make_tournament, monkeypatch, target, outcome
):
    tournament = make_tournament()
    monkeypatch.setattr(
        svc, 'generate_from_seeding', lambda *args, **kwargs: Ok(outcome)
    )

    response = _post_generate(client, tournament, 1, target)

    location = _location(response).replace('%3A', ':')
    assert location == _path(tournament, f'/seeding?target={target}')


def test_replay_of_the_generated_code_matches_again(client, make_tournament):
    tournament = make_tournament()
    assert svc.peek_generated_code(tournament.id) is None
    version = svc.get_board(tournament.id).unwrap().version
    assert svc.peek_generated_code(tournament.id) is None
    _post_generate(client, tournament, version)
    matches = _match_ids(tournament)
    code = svc.peek_generated_code(tournament.id)
    assert code == _stored(tournament).generated_seed_code
    client.post(
        _url(tournament, '/seeding/actions'),
        data={
            'target': 'initial',
            'version': str(_stored(tournament).version),
            'action': 'swap',
            'p': '0',
            'q': '1',
        },
    )
    assert (
        svc.peek_initial_generation_status(tournament.id)
        is svc.GenerationStatus.DIFFERS
    )

    response = client.post(
        _url(tournament, '/seeding/actions'),
        data={
            'target': 'initial',
            'version': str(_stored(tournament).version),
            'action': 'replay',
            'code': code,
        },
    )

    assert response.status_code == 302
    db.session.rollback()
    assert (
        svc.peek_initial_generation_status(tournament.id)
        is svc.GenerationStatus.MATCHES
    )
    assert _match_ids(tournament) == matches


def test_too_small_team_keeps_the_seeding_reason(
    admin_app, make_tournament, users
):
    tournament = make_tournament(
        contestant_type=ContestantType.TEAM,
        participants=2,
        min_players_in_team=2,
        max_players_in_team=2,
    )
    for number, user in enumerate(users[:2]):
        created = tournament_team_service.create_team(
            tournament.id, f'Start Flow Team {number}', user.id
        )
        assert created.is_ok(), created.unwrap_err()

    with admin_app.test_request_context():
        gate = start_gate(tournament_repository.get_tournament(tournament.id))

    assert gate.reason == tournament_service.TEAMS_INCOMPLETE_START_ERROR
    assert gate.seeding_reason == START_NOT_GENERATED_ERROR


def test_the_overview_gets_the_start_check(
    admin_app, client, viewer_client, make_tournament
):
    tournament = make_tournament()
    version = svc.get_board(tournament.id).unwrap().version

    before = _context(admin_app, client, _url(tournament))

    assert before['start_flow'].current == 'seeding'
    assert before['start_checklist'] == ()
    assert before['round_one'] == ()
    assert before['seed_code_display'] is None

    _post_generate(client, tournament, version)
    after = _context(admin_app, client, _url(tournament))

    assert after['start_flow'].current == 'check'
    assert after['start_checklist'][0].text == '8 participants'
    assert len(after['round_one']) == 4
    code = svc.peek_generated_code(tournament.id)
    assert after['seed_code_display'].replace('-', '') == code

    seen = _context(admin_app, viewer_client, _url(tournament))

    assert seen['start_flow'] is None
    assert seen['start_checklist'] == ()
    assert seen['round_one'] == ()
    assert seen['seed_code_display'] is None


def test_only_the_initial_board_gets_the_flow(
    admin_app, client, make_tournament
):
    tournament = make_tournament()

    context = _context(admin_app, client, _url(tournament, '/seeding'))

    assert context['start_flow'].current == 'seeding'


def _act(client, tournament, action, **data):
    response = client.post(
        _url(tournament, '/seeding/actions'),
        data={
            'target': 'initial',
            'version': str(_stored(tournament).version),
            'action': action,
            **data,
        },
    )
    assert response.status_code == 302


def _participants(tournament, users):
    by_user = {
        p.user_id: p
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }
    return [by_user[user.id] for user in users]


def _generated_team_tournament(client, make_tournament, users):
    tournament = make_tournament(
        contestant_type=ContestantType.TEAM,
        min_players_in_team=2,
        max_players_in_team=2,
    )
    _form_teams(tournament, users, _participants(tournament, users))
    version = svc.get_board(tournament.id).unwrap().version
    _post_generate(client, tournament, version)
    assert _match_ids(tournament)
    return tournament


def test_a_too_small_team_does_not_hide_the_changed_seeding(
    admin_app, client, make_tournament, users
):
    tournament = _generated_team_tournament(client, make_tournament, users)
    _act(client, tournament, 'swap', p='0', q='1')
    member = _participants(tournament, users)[1]
    removed = tournament_participant_service.admin_remove_participant(
        tournament.id, member.id
    )
    assert removed.is_ok(), removed.unwrap_err()

    context = _context(admin_app, client, _url(tournament))

    assert context['start_gate'].state == 'blocked'
    texts = [item.text for item in context['start_checklist']]
    assert 'The seeding was changed after the generation' in texts
    assert 'Seeding and generated matches agree' not in texts


def test_replay_is_offered_only_while_the_generated_code_fits(
    client, make_tournament, users
):
    tournament = make_tournament()
    version = svc.get_board(tournament.id).unwrap().version
    _post_generate(client, tournament, version)
    board_url = _url(tournament, '/seeding')

    _act(client, tournament, 'swap', p='0', q='1')
    swapped = client.get(board_url).get_data(as_text=True)

    removed = tournament_participant_service.admin_remove_participant(
        tournament.id, _participants(tournament, users)[0].id
    )
    assert removed.is_ok(), removed.unwrap_err()
    _act(client, tournament, 'reseed_keep_tiers')
    reseeded = client.get(board_url).get_data(as_text=True)

    assert 'Use the generated seeding' in swapped
    assert (
        svc.peek_initial_generation_status(tournament.id)
        is svc.GenerationStatus.DIFFERS
    )
    assert 'Use the generated seeding' not in reseeded
    assert len(_Page(reseeded).marked) == 1


def test_deleted_matches_can_be_generated_again_from_the_kept_draft(
    client, admin, make_tournament, make_user, users
):
    tournament = _generated_team_tournament(client, make_tournament, users)
    started = tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, admin.id
    )
    assert started.is_ok(), started.unwrap_err()
    team, _ = tournament_restart_service.create_team_with_restart(
        tournament.id,
        'Start Flow Late Team',
        make_user('AdminStartFlowLate').id,
        reason='A late team.',
        confirm_restart=True,
        initiator_id=admin.id,
    ).unwrap()
    deleted = tournament_team_service.delete_team(
        team.id, initiator_id=admin.id
    )
    assert deleted.is_ok(), deleted.unwrap_err()
    assert not _match_ids(tournament)
    assert (
        svc.peek_initial_generation_status(tournament.id)
        is svc.GenerationStatus.MATCHES
    )

    url = _url(tournament)
    html = client.get(url).get_data(as_text=True)
    for _ in range(3):
        url, html = _press_marked(client, url, html)

    assert _match_ids(tournament)
    assert _status(tournament) is TournamentStatus.ONGOING


DE = (GameFormat.ONE_V_ONE, EliminationMode.DOUBLE_ELIMINATION)
REOPEN = 'Reopen the registration and add participants.'
RESEED = 'The seeding is out of date. Re-seed, then generate.'
REGENERATE = 'The seeding is up to date. Now generate the matches again.'


def _add_participant(tournament, user):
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


def _step(app, client, tournament):
    step = _context(app, client, _url(tournament))['seeding_step']
    return step.kind, step.text


def test_the_overview_says_why_the_seeding_cannot_go_on(
    admin_app, client, make_tournament, users
):
    tournament = make_tournament(mode=DE, participants=3)
    svc.get_board(tournament.id).unwrap()

    kind, text = _step(admin_app, client, tournament)

    assert kind == 'players'
    assert text == (
        f'Double elimination needs at least four contestants. {REOPEN}'
    )
    board = _context(admin_app, client, _url(tournament, '/seeding'))
    assert board['start_shortage'] == (
        'Double elimination needs at least four contestants.'
    )

    for action in ('open_registration', 'close_registration'):
        if action == 'close_registration':
            _add_participant(tournament, users[3])
        client.post(_url(tournament, f'/{action}'))

    assert _step(admin_app, client, tournament) == ('reseed', RESEED)
    board = _context(admin_app, client, _url(tournament, '/seeding'))
    assert board['start_shortage'] is None


def test_the_overview_asks_for_the_generation_after_the_reseed(
    admin_app, client, make_tournament, users
):
    tournament = make_tournament()
    version = svc.get_board(tournament.id).unwrap().version
    _post_generate(client, tournament, version)
    removed = tournament_participant_service.admin_remove_participant(
        tournament.id, _participants(tournament, users)[0].id
    )
    assert removed.is_ok(), removed.unwrap_err()
    assert _step(admin_app, client, tournament) == ('reseed', RESEED)

    _act(client, tournament, 'reseed_keep_tiers')

    assert _step(admin_app, client, tournament) == ('generate', REGENERATE)


def test_too_few_contestants_win_over_existing_matches(
    admin_app, client, make_tournament, users
):
    tournament = make_tournament(participants=2)
    version = svc.get_board(tournament.id).unwrap().version
    _post_generate(client, tournament, version)
    removed = tournament_participant_service.admin_remove_participant(
        tournament.id, _participants(tournament, users[:2])[0].id
    )
    assert removed.is_ok(), removed.unwrap_err()
    assert _match_ids(tournament)

    kind, text = _step(admin_app, client, tournament)

    assert kind == 'players'
    assert text == f'Need at least 2 contestants for a seeding. {REOPEN}'


def _log_count(tournament):
    db.session.rollback()
    return (
        db.session.query(DbTournamentLogEntry)
        .filter_by(tournament_id=tournament.id)
        .count()
    )


def test_the_overview_peek_writes_nothing(admin_app, client, make_tournament):
    tournament = make_tournament(mode=DE, participants=3)
    logged = _log_count(tournament)

    kind, _ = _step(admin_app, client, tournament)

    assert kind == 'players'
    assert _stored(tournament) is None
    assert _log_count(tournament) == logged


def _start_after_another_admin_regenerated(admin_app, client, tournament):
    version = svc.get_board(tournament.id).unwrap().version
    _post_generate(client, tournament, version)
    page_code = _context(admin_app, client, _url(tournament))['generated_code']
    assert page_code == _stored(tournament).generated_seed_code

    _act(client, tournament, 'swap', p='0', q='1')
    _post_generate(client, tournament, _stored(tournament).version)
    return page_code


def test_a_start_from_an_outdated_page_is_refused(
    admin_app, client, make_tournament
):
    tournament = make_tournament()
    page_code = _start_after_another_admin_regenerated(
        admin_app, client, tournament
    )
    start_url = _url(tournament, '/start')

    refused = client.post(start_url, data={'generated_code': page_code})

    assert _location(refused) == _path(tournament)
    assert _status(tournament) is TournamentStatus.REGISTRATION_CLOSED
    assert 'The matches were generated again' in client.get(
        _url(tournament)
    ).get_data(as_text=True)

    code = _context(admin_app, client, _url(tournament))['generated_code']
    client.post(start_url, data={'generated_code': code})

    assert _status(tournament) is TournamentStatus.ONGOING


@pytest.mark.parametrize('data', [{}, {'generated_code': ''}])
def test_a_start_without_the_code_is_refused(
    admin_app, client, make_tournament, data
):
    tournament = make_tournament()
    _start_after_another_admin_regenerated(admin_app, client, tournament)

    client.post(_url(tournament, '/start'), data=data)

    assert _status(tournament) is TournamentStatus.REGISTRATION_CLOSED


def test_the_overview_gets_the_next_planned_action(
    admin_app, client, viewer_client, make_tournament, monkeypatch
):
    tournament = make_tournament()
    due_at = datetime.now(UTC) + timedelta(hours=1)
    action = ScheduledAction(
        id=ScheduledActionID(generate_uuid7()),
        tournament_id=tournament.id,
        kind=ScheduledActionKind.REMIND_START,
        due_at=due_at,
        done_at=None,
        outcome=None,
    )
    monkeypatch.setattr(
        tournament_schedule_service, 'get_actions', lambda _: [action]
    )

    context = _context(admin_app, client, _url(tournament))
    seen = _context(admin_app, viewer_client, _url(tournament))

    assert context['next_planned_action']['due_at'] == due_at
    assert context['next_planned_action']['kind_label']
    assert seen['next_planned_action'] is None
    assert seen['generated_code'] is None
