"""
tests.unit.services.lan_tournament.test_audit_gone_names
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Deleted contestants, nested keys, rounds and pools on the audit page and
in the seeding log.
"""

from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import UUID

import pytest

from byceps.services.lan_tournament import (
    audit_view_helpers,
    lan_tournament_view_helpers as helpers,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)


WHEN = datetime(2026, 12, 27, 18, 0, tzinfo=UTC)
TEAM = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d01'
PLAYER = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d02'
USER = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d03'
MATCH = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d04'


@pytest.fixture(autouse=True)
def plain_translations(monkeypatch):
    for module in (audit_view_helpers, helpers):
        monkeypatch.setattr(
            module,
            'gettext',
            lambda message, **params: message % params if params else message,
        )
        monkeypatch.setattr(
            module,
            'ngettext',
            lambda singular, plural, num, **params: (
                (singular if num == 1 else plural) % {**params, 'num': num}
            ),
        )


def _entry(event_type, data):
    return SimpleNamespace(
        id=None,
        occurred_at=WHEN,
        event_type=event_type,
        initiator_id=None,
        data=data,
    )


@pytest.fixture
def history(monkeypatch):
    """Set the log entries and tournament the name lookup reads."""
    entries = []
    state = {'contestant_type': ContestantType.SOLO}
    monkeypatch.setattr(
        helpers.tournament_log_service,
        'get_recent_entries_for_tournament',
        lambda *args, **kwargs: entries,
    )
    monkeypatch.setattr(
        helpers.tournament_repository,
        'find_tournament',
        lambda tournament_id: SimpleNamespace(**state),
    )
    monkeypatch.setattr(
        helpers.user_service,
        'get_users_indexed_by_id',
        lambda ids: {UUID(USER): SimpleNamespace(screen_name='Anna')},
    )
    return entries, state


def _gone(*entries, known=()):
    return helpers.gone_contestant_names('tournament', entries, known)


@pytest.mark.parametrize(
    'logged',
    [
        {'team_id': TEAM, 'team_name': 'Falcons'},
        {'team_id': TEAM, 'name': 'Falcons'},
    ],
)
def test_a_deleted_team_is_named_from_the_log(history, logged):
    history[0].append(_entry('team-waitlisted', logged))

    assert _gone(_entry('participant-left', {'team_id': TEAM})) == {
        TEAM: 'Falcons'
    }


@pytest.mark.parametrize(
    'logged',
    [
        {'participant_id': PLAYER, 'user_id': USER},
        {'participant_ids': [PLAYER], 'user_ids': [USER]},
        {'outgoing_participant_id': PLAYER, 'outgoing_user_id': USER},
    ],
)
def test_a_deleted_participant_is_named_from_the_log(history, logged):
    history[0].append(_entry('participant-removed', logged))

    entry = _entry('seeding-roster-reseeded', {'leaver_ids': [PLAYER]})

    assert _gone(entry) == {PLAYER: 'Anna'}


@pytest.mark.parametrize(
    ('contestant_type', 'data', 'word'),
    [
        (ContestantType.SOLO, {'team_id': TEAM}, 'Deleted team'),
        (ContestantType.TEAM, {'participant_id': TEAM}, 'Deleted participant'),
        (ContestantType.TEAM, {'leaver_ids': [TEAM]}, 'Deleted team'),
        (ContestantType.SOLO, {'sides': [TEAM]}, 'Deleted participant'),
        (ContestantType.SOLO, {'scores': {TEAM: 1}}, 'Deleted participant'),
        (
            ContestantType.SOLO,
            {'placements': {TEAM: {}}},
            'Deleted participant',
        ),
        (
            ContestantType.SOLO,
            {'cascaded_retracted_scores': {MATCH: {TEAM: 1}}},
            'Deleted participant',
        ),
    ],
)
def test_without_history_the_kind_is_said(history, contestant_type, data, word):
    history[1]['contestant_type'] = contestant_type

    assert _gone(_entry('x', data)) == {TEAM: word}


def test_known_and_non_uuid_ids_need_no_lookup(monkeypatch):
    monkeypatch.setattr(
        helpers.tournament_log_service,
        'get_recent_entries_for_tournament',
        lambda *args, **kwargs: pytest.fail('looked up'),
    )

    entry = _entry('x', {'leaver_ids': ['zz', TEAM]})

    assert _gone(entry, known={TEAM}) == {}


def _names(**overrides):
    values = {
        'users': {},
        'contestants': {'a': 'Alpha', 'b': 'Bravo'},
        'matches': {},
        'release_codes': {},
    }
    return audit_view_helpers.AuditNames(**{**values, **overrides})


def _row(event_type, data, **names):
    return audit_view_helpers.describe(
        _entry(event_type, data), _names(**names)
    )


def test_an_unknown_id_never_reaches_the_audit_page():
    row = _row('match-result-entered', {'scores': {TEAM: 1}, 'x': PLAYER})

    assert TEAM not in str(row)
    assert PLAYER not in str(row)
    assert 'Deleted entry' in str(row)


def test_a_deleted_following_match_is_said_in_words():
    row = _row(
        'match-result-retracted',
        {'cascaded_retracted_scores': {MATCH: {'a': 1, 'b': 0}}},
    )

    assert dict(row.details)['Following results removed'] == (
        'Deleted match: 1 : 0'
    )


@pytest.mark.parametrize('key', ['placements', 'retracted_placements'])
def test_placements_and_points_have_words(key):
    row = _row(
        'ffa-match-confirmed', {key: {'a': {'placement': 1, 'points': 7}}}
    )

    value = list(dict(row.details).values())[0]
    assert value == 'Alpha: Placement: 1, Points: 7'


def test_an_empty_previous_score_is_left_out():
    row = _row(
        'match-result-retracted',
        {'retracted_scores': {'a': None, 'b': None}, 'reason': 'x'},
    )

    assert dict(row.details) == {'Reason': 'x'}


@pytest.mark.parametrize(
    'event_type',
    ['match-lobby-announced', 'bracket-lobby-bye', 'bracket-lobby-undersized'],
)
def test_round_counts_from_one(event_type):
    row = _row(event_type, {'round': 0})

    assert dict(row.details).get('Round', '1') == '1'


@pytest.mark.parametrize(
    ('phase', 'word'), [(1, 'Group phase'), (2, 'Playoffs')]
)
def test_phase_is_said_in_words(phase, word):
    row = _row('bracket-cleared', {'phase': phase})

    assert dict(row.details)['Phase'] == word


def test_phase_is_left_out_beside_the_match_line():
    match = audit_view_helpers.AuditMatch(label='Playoffs', sides=())

    row = _row(
        'match-lobby-announced',
        {'match_id': MATCH, 'phase': 2, 'round': 0},
        matches={MATCH: match},
    )

    assert dict(row.details) == {'Round': '1'}


@pytest.mark.parametrize(
    ('data', 'text'),
    [
        (
            {'pool': 'LB', 'round': 0},
            'Bye: Alpha waits in the losers pool, round 1.',
        ),
        ({'pool': 'SE', 'round': 1}, 'Bye: Alpha waits, round 2.'),
        (
            {'pool': 'WB', 'round': 1},
            (
                'Alpha won the winners bracket, round 1, and waits for the'
                ' Grand Final.'
            ),
        ),
    ],
)
def test_bye_text(data, text):
    data = {**data, 'contestant': 'a'}

    assert (
        helpers._seeding_event_details(
            'bracket-lobby-bye', data, {'a': 'Alpha'}
        )
        == text
    )


def test_survivor_round_counts_from_one():
    text = helpers._seeding_event_details(
        'bracket-single-survivor',
        {'contestant': 'a', 'round': 1},
        {'a': 'Alpha'},
    )

    assert text.endswith('round 1.')


@pytest.mark.parametrize(
    ('pool', 'phrase'),
    [
        ('WB', 'leaves the winners pool'),
        ('LB', 'leaves the losers pool'),
        ('SE', 'leaves this round'),
    ],
)
def test_advancement_notice_names_the_pool(monkeypatch, pool, phrase):
    monkeypatch.setattr(
        helpers.tournament_match_service, 'ffa_pool_token', lambda _: pool
    )
    shortfall = SimpleNamespace(
        pool=None,
        natural_shortfall=True,
        count=2,
        lobbies=(2,),
        minimum=3,
    )

    assert phrase in helpers._undersized_notice(shortfall)


def test_deleted_team_row():
    row = _row(
        'team-deleted',
        {'team_id': TEAM, 'team_name': 'Falcons', 'user_ids': [USER]},
        users={UUID(USER): SimpleNamespace(screen_name='Anna')},
    )

    assert row.area == 'Teams'
    assert row.label == 'Team deleted'
    assert row.subject == 'Falcons'
    assert row.context is None
    assert dict(row.details) == {'Users': 'Anna'}


@pytest.mark.parametrize(
    'event_type', ['participant-disqualified', 'disqualification-lifted']
)
@pytest.mark.parametrize(
    ('match_id', 'term'), [(None, 'Reason'), (MATCH, 'Public text')]
)
def test_disqualification_text_label(event_type, match_id, term):
    data = {'user_id': USER, 'public_text': 'x'}
    if match_id:
        data['match_id'] = match_id

    assert dict(_row(event_type, data).details)[term] == 'x'
