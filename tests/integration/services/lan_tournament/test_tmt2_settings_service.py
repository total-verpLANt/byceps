"""
tests.integration.services.lan_tournament.test_tmt2_settings_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime

import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_repository,
    tournament_tmt2_repository as repository,
    tournament_tmt2_settings_service as service,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models.tmt2 import (
    SimAnswer,
    Tmt2Mode,
    Tmt2Session,
    Tmt2State,
)
from byceps.services.lan_tournament.models.tournament_match import MatchSide
from byceps.util.uuid import generate_uuid4, generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

URL = 'http://tmt2.example:8080'
TOKEN = 'tmt2-settings-secret-7f3a'


@pytest.fixture(scope='module')
def bot(make_user):
    return make_user()


@pytest.fixture
def party_id():
    return f'tmt2-settings-{generate_uuid4().hex}'


def _save(party_id, bot, **overrides):
    values = {
        'mode': Tmt2Mode.TMT2,
        'base_url': URL,
        'access_token': TOKEN,
        'webhook_base_url': None,
        'log_address': None,
        'bot_user_id': bot.id,
        'expected_revision': None,
        'initiator_id': bot.id,
    }
    return service.save_settings(party_id, **(values | overrides))


def _open_session(party_id, state=Tmt2State.VETO):
    now = datetime(2026, 12, 30, 12, 0)
    session = Tmt2Session(
        id=generate_uuid7(),
        party_id=party_id,
        tournament_id=generate_uuid7(),
        match_id=generate_uuid7(),
        pairing_generation=1,
        contestant_a_id=generate_uuid7(),
        contestant_b_id=generate_uuid7(),
        mode=Tmt2Mode.TMT2,
        state=state,
        problem=None,
        revision=1,
        best_of=1,
        map_pool=('de_nuke',),
        start_side=MatchSide.A,
        steps=(),
        step_deadline=None,
        confirmed_at_a=None,
        confirmed_at_b=None,
        ready_check_since=None,
        alerted_at=None,
        queued_at=None,
        webhook_token_hash=None,
        tmt_match_id=None,
        server_ip=None,
        server_port=None,
        server_password=None,
        assigned_at=None,
        live_at=None,
        polled_at=None,
        maps=(),
        attempts=0,
        next_attempt_at=None,
        last_error=None,
        release_pending=False,
        created_at=now,
        updated_at=now,
        closed_reason=None,
    )
    assert repository.create_session_flush(session)
    tournament_repository.commit_session()
    return session


def test_saves_and_keeps_a_blank_token(party_id, bot):
    first = _save(party_id, bot, webhook_base_url=' https://lan.example ')
    assert first.is_ok()

    second = _save(party_id, bot, access_token='', expected_revision=1)

    saved = second.unwrap()
    assert saved.access_token == TOKEN
    assert saved.revision == 2
    assert saved.webhook_base_url is None
    assert first.unwrap().webhook_base_url == 'https://lan.example'
    assert TOKEN not in repr(saved)
    assert service.get_settings(party_id) == saved


def test_new_address_needs_the_token(party_id, bot):
    assert _save(party_id, bot).is_ok()

    refused = _save(
        party_id,
        bot,
        base_url='http://elsewhere.example',
        access_token='',
        expected_revision=1,
    )

    assert refused.unwrap_err() == service.TOKEN_REQUIRED_ERROR
    assert service.get_settings(party_id).base_url == URL


def test_first_save_needs_the_token(party_id, bot):
    result = _save(party_id, bot, access_token=None)

    assert result.unwrap_err() == service.TOKEN_REQUIRED_ERROR
    assert service.get_settings(party_id) is None


def test_simulator_needs_no_address(party_id, bot):
    result = _save(
        party_id,
        bot,
        mode=Tmt2Mode.SIMULATOR,
        base_url='',
        access_token='',
    )

    saved = result.unwrap()
    assert (saved.base_url, saved.access_token) == (None, None)
    assert (saved.sim_answer, saved.sim_server_count, saved.sim_auto) == (
        SimAnswer.NORMAL,
        2,
        False,
    )


def test_tmt2_needs_an_address(party_id, bot):
    result = _save(party_id, bot, base_url=None)

    assert result.unwrap_err() == service.URL_INVALID_ERROR


@pytest.mark.parametrize(
    'field', ['base_url', 'webhook_base_url', 'log_address']
)
def test_address_with_credentials_is_refused(party_id, bot, field):
    result = _save(party_id, bot, **{field: 'http://user:pw@tmt2.example'})

    assert result.unwrap_err() == service.URL_INVALID_ERROR


def test_token_with_blanks_is_refused(party_id, bot):
    result = _save(party_id, bot, access_token='two words')

    assert result.unwrap_err() == service.TOKEN_INVALID_ERROR


def test_bot_user_must_be_active(party_id, bot, make_user):
    inactive = make_user(initialized=False)

    for user_id in (inactive.id, generate_uuid7()):
        result = _save(party_id, bot, bot_user_id=user_id)
        assert result.unwrap_err() == service.BOT_USER_ERROR


def test_stale_revision_is_refused(party_id, bot):
    assert _save(party_id, bot).is_ok()

    for revision in (None, 7):
        result = _save(party_id, bot, expected_revision=revision)
        assert result.unwrap_err() == service.STALE_SETTINGS_ERROR
    assert service.get_settings(party_id).revision == 1


def test_mode_change_refused_with_open_session(party_id, bot):
    assert _save(party_id, bot).is_ok()
    session = _open_session(party_id)

    refused = _save(party_id, bot, mode=Tmt2Mode.SIMULATOR, expected_revision=1)
    same_mode = _save(party_id, bot, expected_revision=1)

    assert refused.unwrap_err() == service.MODE_CHANGE_ERROR
    assert same_mode.is_ok()
    assert service.get_settings(party_id).mode == Tmt2Mode.TMT2

    closed = replace(session, state=Tmt2State.CLOSED)
    assert repository.update_session_flush(closed) is not None
    tournament_repository.commit_session()

    allowed = _save(party_id, bot, mode=Tmt2Mode.SIMULATOR, expected_revision=2)
    assert allowed.unwrap().mode == Tmt2Mode.SIMULATOR


def test_simulator_settings_keep_the_connection(party_id, bot):
    assert _save(party_id, bot, mode=Tmt2Mode.SIMULATOR).is_ok()

    assert service.save_sim_answer(
        party_id, SimAnswer.UNREACHABLE, initiator_id=bot.id
    ).is_ok()
    saved = service.save_sim_flow(
        party_id, server_count=0, auto=True, initiator_id=bot.id
    ).unwrap()

    assert (saved.sim_answer, saved.sim_server_count, saved.sim_auto) == (
        SimAnswer.UNREACHABLE,
        0,
        True,
    )
    assert (saved.base_url, saved.access_token) == (URL, TOKEN)
    assert service.get_settings(party_id) == saved


@pytest.mark.parametrize('count', [-1, 33])
def test_server_count_is_limited(party_id, bot, count):
    assert _save(party_id, bot).is_ok()

    result = service.save_sim_flow(
        party_id, server_count=count, auto=False, initiator_id=bot.id
    )

    assert result.unwrap_err() == service.SERVER_COUNT_ERROR


def test_simulator_settings_need_saved_settings(party_id, bot):
    result = service.save_sim_answer(
        party_id, SimAnswer.NORMAL, initiator_id=bot.id
    )

    assert result.unwrap_err() == service.NOT_CONFIGURED_ERROR


def test_connection_counts_free_servers(party_id, bot):
    assert service.test_connection(party_id).unwrap_err() == (
        service.NOT_CONFIGURED_ERROR
    )
    assert _save(party_id, bot, mode=Tmt2Mode.SIMULATOR).is_ok()

    assert service.test_connection(party_id).unwrap() == (2, 2)

    assert service.save_sim_answer(
        party_id, SimAnswer.TOKEN_REFUSED, initiator_id=bot.id
    ).is_ok()
    assert service.test_connection(party_id).unwrap_err() == (
        'TMT2 refused the access token.'
    )


def test_address_change_refused_with_open_session(party_id, bot):
    assert _save(party_id, bot).is_ok()
    session = _open_session(party_id)
    other = {'base_url': 'http://other.example', 'expected_revision': 1}

    refused = _save(party_id, bot, **other)

    assert refused.unwrap_err() == service.URL_CHANGE_ERROR
    assert service.get_settings(party_id).base_url == URL

    closed = replace(session, state=Tmt2State.CLOSED)
    assert repository.update_session_flush(closed) is not None
    tournament_repository.commit_session()

    assert _save(party_id, bot, **other).is_ok()


def test_changes_are_audited_without_values(party_id, bot):
    assert _save(party_id, bot).is_ok()
    assert _save(party_id, bot, access_token='new-' + TOKEN, expected_revision=1).is_ok()
    assert service.save_sim_answer(
        party_id, SimAnswer.UNREACHABLE, initiator_id=bot.id
    ).is_ok()
    assert service.save_sim_flow(
        party_id, server_count=4, auto=True, initiator_id=bot.id
    ).is_ok()

    entries = [
        e
        for e in db.session.scalars(
            select(DbTournamentLogEntry)
            .filter(DbTournamentLogEntry.data['party_id'].astext == party_id)
            .order_by(DbTournamentLogEntry.id)
        )
    ]

    assert [(e.event_type, e.data['changed_fields']) for e in entries] == [
        (
            'tmt2-settings-changed',
            [
                'mode',
                'base_url',
                'access_token',
                'bot_user_id',
            ],
        ),
        ('tmt2-settings-changed', ['access_token']),
        ('tmt2-simulator-changed', ['sim_answer']),
        ('tmt2-simulator-changed', ['sim_server_count', 'sim_auto']),
    ]
    assert all(e.tournament_id is None for e in entries)
    assert all(e.initiator_id == bot.id for e in entries)
    assert TOKEN not in str([e.data for e in entries])
