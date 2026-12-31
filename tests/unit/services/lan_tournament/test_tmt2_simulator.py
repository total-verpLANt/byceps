"""
tests.unit.services.lan_tournament.test_tmt2_simulator
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from contextlib import nullcontext
from datetime import datetime, timedelta, UTC
from random import Random

import pytest

from byceps.services.lan_tournament import tmt2_simulator as simulator
from byceps.services.lan_tournament.models.tmt2 import (
    SimAnswer,
    Tmt2Mode,
    Tmt2PartySettings,
    Tmt2SimMatch,
)
from byceps.services.lan_tournament.tmt2_client import Tmt2Error
from byceps.services.lan_tournament.tmt2_simulator import SimAction
from byceps.util.uuid import generate_uuid7


NOW = datetime(2026, 12, 30, 12, 0)
PARTY = 'tmt2-sim-party'


def _rng(seed):
    return Random(seed)  # noqa: S311


class _Store:
    """An in-memory stand-in for the simulator table."""

    def __init__(self):
        self.rows = {}

    def lock_settings(self, party_id):
        return None

    def create_sim_match_flush(self, match):
        self.rows[match.id] = match

    def lock_sim_match(self, sim_match_id):
        return self.rows.get(sim_match_id)

    def get_sim_matches(self, party_id, *, passthrough=None):
        return [
            m
            for m in self.rows.values()
            if m.party_id == party_id
            and (passthrough is None or m.passthrough == passthrough)
        ]

    def update_sim_match_flush(self, match):
        self.rows[match.id] = match

    def delete_sim_match_flush(self, sim_match_id):
        del self.rows[sim_match_id]


@pytest.fixture
def store(monkeypatch):
    store = _Store()
    monkeypatch.setattr(simulator, 'tournament_tmt2_repository', store)
    monkeypatch.setattr(simulator, '_own_transaction', nullcontext)
    return store


def _backend(*, answer=SimAnswer.NORMAL, count=2, auto=False):
    return simulator.SimulatorBackend(
        Tmt2PartySettings(
            party_id=PARTY,
            mode=Tmt2Mode.SIMULATOR,
            base_url=None,
            access_token=None,
            webhook_base_url=None,
            log_address=None,
            bot_user_id=generate_uuid7(),
            sim_answer=answer,
            sim_server_count=count,
            sim_auto=auto,
            revision=1,
            updated_at=NOW,
            updated_by=generate_uuid7(),
        )
    )


def _payload(maps=('de_nuke',), passthrough='lt:one'):
    return {
        'passthrough': passthrough,
        'mapPool': list(maps),
        'teamA': {'name': 'Alpha'},
        'teamB': {'name': 'Bravo'},
    }


def _match(maps=('de_nuke',), **overrides):
    values = {
        'id': generate_uuid7(),
        'party_id': PARTY,
        'passthrough': 'lt:one',
        'payload_maps': tuple(maps),
        'team_a_name': 'Alpha',
        'team_b_name': 'Bravo',
        'port': 27015,
        'state': 'MATCH_MAP',
        'is_stopped': False,
        'maps': tuple(simulator._fresh_map(name) for name in maps),
        'auto_next_at': None,
        'created_at': NOW,
    }
    return Tmt2SimMatch(**(values | overrides))


def _play(store, match_id, *actions):
    for action in actions:
        result = simulator.play(match_id, action, _rng(1), party_id=PARTY)
        assert result.is_ok(), result
    return store.rows[match_id]


def _rounds(store, match_id, a, b):
    """Play `b` rounds for side B, then `a` for side A, alternating."""
    both = min(a, b)
    actions = [SimAction.ROUND_A, SimAction.ROUND_B] * both
    actions += [SimAction.ROUND_A] * (a - both)
    actions += [SimAction.ROUND_B] * (b - both)
    return _play(store, match_id, *actions)


def _scores(match):
    return [(m.score_a, m.score_b, m.state) for m in match.maps]


def test_series_ends_when_decided(store):
    match = _match(('de_nuke', 'de_inferno', 'de_mirage'))
    store.create_sim_match_flush(match)

    played = _play(
        store, match.id, SimAction.JOIN, SimAction.MAP_B, SimAction.MAP_B
    )

    assert played.state == 'FINISHED'
    assert _scores(played) == [
        (0, 13, 'FINISHED'),
        (0, 13, 'FINISHED'),
        (0, 0, 'NEXT'),
    ]
    assert simulator.play(
        match.id, SimAction.ROUND_A, _rng(1), party_id=PARTY
    ).unwrap_err() == (simulator.MATCH_OVER_ERROR)


def test_series_continues_at_one_map_each(store):
    match = _match(('de_nuke', 'de_inferno', 'de_mirage'))
    store.create_sim_match_flush(match)

    played = _play(
        store, match.id, SimAction.JOIN, SimAction.MAP_A, SimAction.MAP_B
    )

    assert played.state == 'MATCH_MAP'


def test_map_ends_at_thirteen(store):
    match = _match()
    store.create_sim_match_flush(match)
    _play(store, match.id, SimAction.JOIN)

    played = _rounds(store, match.id, 11, 11)
    played = _play(store, match.id, SimAction.ROUND_A)
    assert _scores(played) == [(12, 11, 'LIVE')]

    played = _play(store, match.id, SimAction.ROUND_A)
    assert _scores(played) == [(13, 11, 'FINISHED')]
    assert played.state == 'FINISHED'


def test_overtime_needs_two_rounds_lead(store):
    match = _match()
    store.create_sim_match_flush(match)
    _play(store, match.id, SimAction.JOIN)

    _rounds(store, match.id, 12, 12)
    played = _play(store, match.id, SimAction.ROUND_A)
    assert _scores(played) == [(13, 12, 'LIVE')]

    played = _play(store, match.id, SimAction.ROUND_A)
    assert _scores(played) == [(14, 12, 'FINISHED')]


def test_map_button_keeps_the_loser_score_in_overtime(store):
    match = _match()
    store.create_sim_match_flush(match)
    _play(store, match.id, SimAction.JOIN)
    _rounds(store, match.id, 12, 12)

    played = _play(store, match.id, SimAction.MAP_B)

    assert _scores(played) == [(12, 14, 'FINISHED')]


def test_rounds_need_joined_players(store):
    match = _match()
    store.create_sim_match_flush(match)

    result = simulator.play(
        match.id, SimAction.ROUND_A, _rng(1), party_id=PARTY
    )

    assert result.unwrap_err() == simulator.NOT_JOINED_ERROR
    assert store.rows[match.id] == match

    _play(store, match.id, SimAction.JOIN)
    assert simulator.play(
        match.id, SimAction.JOIN, _rng(1), party_id=PARTY
    ).unwrap_err() == (simulator.ALREADY_JOINED_ERROR)


def test_crash_loses_the_rounds_of_the_live_map(store):
    match = _match(('de_nuke', 'de_inferno', 'de_mirage'))
    store.create_sim_match_flush(match)
    _play(store, match.id, SimAction.JOIN, SimAction.MAP_A, SimAction.ROUND_B)

    played = _play(store, match.id, SimAction.CRASH)

    assert _scores(played) == [
        (13, 0, 'FINISHED'),
        (0, 0, 'NEXT'),
        (0, 0, 'NEXT'),
    ]


def test_stop_ends_the_match_without_a_result(store):
    match = _match()
    store.create_sim_match_flush(match)

    played = _play(store, match.id, SimAction.STOP)

    assert played.is_stopped
    assert played.state == 'MATCH_MAP'


def test_play_is_bound_to_the_party(store):
    match = _match()
    store.create_sim_match_flush(match)

    result = simulator.play(
        match.id, SimAction.STOP, _rng(1), party_id='another-party'
    )

    assert result.unwrap_err() == simulator.MATCH_NOT_FOUND_ERROR
    assert store.rows[match.id] == match


def test_auto_plays_by_elapsed_time():
    interval = simulator.AUTO_ROUND_INTERVAL
    match = _match(auto_next_at=NOW + interval)

    early = simulator.advance_auto(match, NOW + interval / 2, _rng(3))
    assert early == match

    third = simulator.advance_auto(match, NOW + 3 * interval, _rng(3))
    assert third.maps[0].score_a + third.maps[0].score_b == 3
    assert third.auto_next_at == NOW + 4 * interval
    assert third.maps[0].state == 'LIVE'

    done = simulator.advance_auto(match, NOW + timedelta(hours=1), _rng(3))
    assert done.state == 'FINISHED'
    assert simulator.advance_auto(done, NOW + timedelta(days=1), _rng(3)) == (
        done
    )


def test_manual_match_never_plays_by_itself():
    match = _match()

    assert (
        simulator.advance_auto(match, NOW + timedelta(days=1), _rng(3)) == match
    )


def test_create_gives_the_free_ports_out_once(store):
    backend = _backend()

    first = backend.create_match(_payload()).unwrap()
    second = backend.create_match(_payload(passthrough='lt:two')).unwrap()
    third = backend.create_match(_payload(passthrough='lt:three'))

    assert (first.server_ip, first.server_port) == ('127.0.0.1', 27015)
    assert second.server_port == 27016
    assert third.unwrap_err() == Tmt2Error.NO_FREE_SERVER
    assert [
        (s.port, s.usable, s.tmt_match_id)
        for s in backend.list_game_servers().unwrap()
    ] == [
        (27015, True, first.tmt_match_id),
        (27016, True, second.tmt_match_id),
    ]


def test_auto_setting_applies_to_new_matches(store):
    created = _backend(auto=True).create_match(_payload()).unwrap()
    before = datetime.now(UTC).replace(tzinfo=None)

    (match,) = store.rows.values()
    assert str(match.id) == created.tmt_match_id
    assert before <= match.auto_next_at
    assert match.auto_next_at <= before + simulator.AUTO_ROUND_INTERVAL


def test_poll_plays_the_due_rounds(store):
    backend = _backend()
    interval = simulator.AUTO_ROUND_INTERVAL
    now = datetime.now(UTC).replace(tzinfo=None)
    match = _match(auto_next_at=now - 2 * interval)
    store.create_sim_match_flush(match)

    remote = backend.get_match(str(match.id)).unwrap()

    assert remote.maps[0].score_a + remote.maps[0].score_b == 3
    assert store.rows[match.id].maps == remote.maps


def test_deleted_match_frees_the_server_and_is_not_adopted(store):
    backend = _backend(count=1)
    old = backend.create_match(_payload()).unwrap()
    found = backend.find_match_by_passthrough('lt:one').unwrap()
    assert found.tmt_match_id == old.tmt_match_id

    assert backend.delete_match(old.tmt_match_id).is_ok()

    assert backend.find_match_by_passthrough('lt:one').unwrap() is None
    assert backend.get_match(old.tmt_match_id).unwrap().is_stopped
    new = backend.create_match(_payload()).unwrap()
    assert backend.find_match_by_passthrough(
        'lt:one'
    ).unwrap().tmt_match_id == (new.tmt_match_id)


def test_missing_matches_answer_like_the_client(store):
    backend = _backend()

    for tmt_match_id in ('not-a-uuid', str(generate_uuid7())):
        assert backend.get_match(tmt_match_id).unwrap_err() == (
            Tmt2Error.NOT_FOUND
        )
        assert backend.delete_match(tmt_match_id).is_ok()

    assert backend.find_match_by_passthrough('lt:none').unwrap() is None


def test_server_password(store):
    backend = _backend()

    assert backend.read_server_password('127.0.0.1', 27016).unwrap() == (
        'sv_password = demo'
    )
    assert backend.read_server_password('127.0.0.1', 27099).unwrap_err() == (
        Tmt2Error.REJECTED
    )


@pytest.mark.parametrize(
    ('answer', 'expected'),
    [
        (SimAnswer.UNREACHABLE, Tmt2Error.UNREACHABLE),
        (SimAnswer.TOKEN_REFUSED, Tmt2Error.UNAUTHORIZED),
    ],
)
def test_answers_match_the_client_errors(store, answer, expected):
    backend = _backend(answer=answer)
    match_id = str(generate_uuid7())

    results = [
        backend.create_match(_payload()),
        backend.get_match(match_id),
        backend.find_match_by_passthrough('lt:one'),
        backend.delete_match(match_id),
        backend.read_server_password('127.0.0.1', 27015),
        backend.list_game_servers(),
        backend.put_back_game_server('127.0.0.1', 27015),
    ]

    assert [r.unwrap_err() for r in results] == [expected] * 7
    assert store.rows == {}


def test_silent_server_is_disabled_until_put_back(store):
    silent = _backend(answer=SimAnswer.SERVER_SILENT)

    result = silent.create_match(_payload())

    assert result.unwrap_err() == Tmt2Error.REJECTED
    assert simulator.get_matches(PARTY) == []
    assert silent.find_match_by_passthrough('lt:one').unwrap() is None
    (marker,) = store.rows.values()
    assert simulator.play(
        marker.id, SimAction.STOP, _rng(1), party_id=PARTY
    ).unwrap_err() == (simulator.MATCH_NOT_FOUND_ERROR)

    normal = _backend()
    assert [s.usable for s in normal.list_game_servers().unwrap()] == [
        False,
        True,
    ]
    assert normal.create_match(_payload()).unwrap().server_port == 27016

    assert normal.put_back_game_server('127.0.0.1', 27015).is_ok()
    assert all(s.usable for s in normal.list_game_servers().unwrap())
    assert marker.id not in store.rows


def test_put_back_of_an_unknown_server_is_rejected(store):
    assert _backend().put_back_game_server('10.0.0.1', 27015).unwrap_err() == (
        Tmt2Error.REJECTED
    )


def test_finished_match_frees_its_server(store):
    backend = _backend(count=1)
    created = backend.create_match(_payload()).unwrap()
    (match,) = store.rows.values()
    _play(store, match.id, SimAction.JOIN, SimAction.MAP_A)

    remote = backend.get_match(created.tmt_match_id).unwrap()

    assert (remote.state, remote.is_stopped) == ('FINISHED', False)
    assert backend.list_game_servers().unwrap()[0].tmt_match_id is None
