"""
tests.unit.services.lan_tournament.test_audit_event_details
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The Details cell of the qualification and release audit rows, and that
the audit tables show the orga's reason text escaped.
"""

import ast
from datetime import datetime, UTC
import json
from pathlib import Path
import re
from types import SimpleNamespace
from uuid import UUID

import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as helpers,
)


NAMES = {'a': 'Alice', 'b': 'Bob', 'c': 'Carol'}
USERS = {'u1': SimpleNamespace(screen_name='Ohrwurm')}
WHEN = datetime(2026, 9, 30, 16, 42, tzinfo=UTC)
WAITLISTED_ID = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d01'
UNKNOWN_ID = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d02'
NAMELESS_ID = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d03'
WAITLIST_USERS = {
    **USERS,
    UUID(WAITLISTED_ID): SimpleNamespace(screen_name='Bob'),
    UUID(NAMELESS_ID): SimpleNamespace(screen_name=None),
}


@pytest.fixture(autouse=True)
def plain_translations(monkeypatch):
    monkeypatch.setattr(
        helpers,
        'gettext',
        lambda message, **params: message % params if params else message,
    )
    monkeypatch.setattr(
        helpers,
        'ngettext',
        lambda singular, plural, num, **params: (
            (singular if num == 1 else plural) % {**params, 'num': num}
        ),
    )


def _row(event_type, data, names=NAMES):
    entry = SimpleNamespace(
        occurred_at=WHEN, event_type=event_type, initiator_id='u1', data=data
    )
    [row] = helpers.seeding_audit_rows([entry], USERS, names=names)
    return row


def _waitlist_row(event_type, data):
    entry = SimpleNamespace(
        occurred_at=WHEN, event_type=event_type, initiator_id='u1', data=data
    )
    [row] = helpers.seeding_audit_rows([entry], WAITLIST_USERS, names=NAMES)
    return row


def test_tie_decided_shows_scope_order_and_reason():
    row = _row(
        'qualification-tie-decided',
        {'scope': 'group:1', 'contestant_ids': ['b', 'a'], 'reason': 'Stechen'},
    )

    assert row['details'] == 'Group B: Bob, Alice · Reason: Stechen'


@pytest.mark.parametrize(
    'event_type', ['qualification-tie-decided', 'qualification-tie-withdrawn']
)
def test_tie_events_with_a_first_place_number_the_order(event_type):
    row = _row(
        event_type,
        {
            'scope': 'group:1',
            'contestant_ids': ['b', 'a'],
            'rank_from': 3,
            'rank_to': 4,
            'reason': 'Stechen',
        },
    )

    assert row['details'] == 'Group B: 3. Bob, 4. Alice · Reason: Stechen'


def test_tie_event_without_a_first_place_keeps_the_names_only_order():
    row = _row(
        'qualification-tie-decided',
        {'scope': 'group:1', 'contestant_ids': ['b', 'a'], 'reason': 'x'},
    )

    assert row['details'] == 'Group B: Bob, Alice · Reason: x'


def test_tie_decided_in_an_ffa_lobby_names_the_round_and_lobby():
    row = _row(
        'qualification-tie-decided',
        {'scope': 'ffa:WB:1:2', 'contestant_ids': ['a'], 'reason': 'x'},
    )

    assert row['details'].startswith('Winners Pool · Round 2 · Lobby 3: Alice')


@pytest.mark.parametrize(
    ('scope', 'label'),
    [('leaderboard', 'Leaderboard'), ('winner', 'Tournament win')],
)
def test_tie_decided_labels_the_other_scopes(scope, label):
    row = _row(
        'qualification-tie-decided',
        {'scope': scope, 'contestant_ids': ['a', 'b'], 'reason': 'x'},
    )

    assert row['details'] == f'{label}: Alice, Bob · Reason: x'


def test_tie_withdrawn_shows_both_reasons():
    row = _row(
        'qualification-tie-withdrawn',
        {
            'scope': 'group:0',
            'contestant_ids': ['a', 'b'],
            'reason': 'Wrong table',
            'decision_reason': 'Stechen',
        },
    )

    assert row['details'] == (
        'Group A: Alice, Bob · Reason: Wrong table · Original reason: Stechen'
    )


def test_playoffs_released_shows_mode_and_match_count():
    manual = _row('playoffs-released', {'mode': 'manual', 'match_count': 7})
    auto = _row('playoffs-released', {'mode': 'automatic', 'match_count': 1})

    assert manual['details'] == 'Manual · 7 matches'
    assert auto['details'] == 'Automatic · 1 match'


def test_playoffs_unreleased_shows_the_reason_and_the_suspension():
    plain = _row(
        'playoffs-unreleased',
        {'reason': 'Wrong qualifiers', 'auto_release_suspended': False},
    )
    suspended = _row(
        'playoffs-unreleased',
        {'reason': 'Wrong qualifiers', 'auto_release_suspended': True},
    )

    assert plain['details'] == 'Reason: Wrong qualifiers'
    assert suspended['details'] == (
        'Reason: Wrong qualifiers · Automatic release suspended'
    )


def test_tournament_restarted_shows_reason_results_and_team():
    many = _row(
        'tournament-restarted',
        {
            'reason': 'Late team',
            'confirmed_result_count': 3,
            'team_name': 'Falcons',
        },
    )
    one = _row(
        'tournament-restarted',
        {
            'reason': 'Late team',
            'confirmed_result_count': 1,
            'team_name': 'Falcons',
        },
    )

    assert many['label'] == 'Tournament restarted'
    assert many['details'] == (
        'Reason: Late team · 3 results deleted · New team Falcons'
    )
    assert one['details'] == (
        'Reason: Late team · 1 result deleted · New team Falcons'
    )


def test_tournament_restarted_without_lost_results_shows_only_the_reason():
    row = _row(
        'tournament-restarted',
        {'reason': 'Late team', 'confirmed_result_count': 0},
    )

    assert row['details'] == 'Reason: Late team'


def test_tournament_restarted_shows_the_deleted_highscore_entries():
    row = _row(
        'tournament-restarted',
        {
            'reason': 'Late team',
            'confirmed_result_count': 0,
            'score_entry_count': 5,
        },
    )

    assert row['details'] == 'Reason: Late team · Entries deleted: 5'


def test_tournament_restarted_belongs_on_the_seeding_audit_log():
    entry = SimpleNamespace(event_type='tournament-restarted', data={})

    assert helpers.is_seeding_audit_entry(entry)


# fmt: off
@pytest.mark.parametrize(
    'event_type, data, label',
    [
        ('participant-waitlisted', {}, 'Joined the waitlist'),
        ('participant-waitlist-left', {}, 'Left the waitlist'),
        (
            'participant-waitlist-prioritized',
            {'entry_id': 'e1', 'user_id': 'u2', 'reason': 'Late'},
            'Moved to the head of the waitlist',
        ),
        (
            'participant-waitlist-removed',
            {'entry_id': 'e1', 'user_id': 'u2', 'reason': 'No show'},
            'Removed from the waitlist',
        ),
        ('participant-waitlist-expired', {'count': 3}, 'Waitlist ended'),
        (
            'participant-promoted',
            {'entry_id': 'e1', 'user_id': 'u2', 'participant_id': 'p1'},
            'Moved up from the waitlist',
        ),
        (
            'participant-promotion-skipped',
            {'entry_id': 'e1', 'user_id': 'u2', 'reason': 'No ticket'},
            'Promotion skipped',
        ),
    ],
)
# fmt: on
def test_waitlist_events_have_a_label_and_stay_on_the_audit_log(
    event_type, data, label
):
    row = _row(event_type, data)

    assert row['label'] == label
    assert helpers.is_seeding_audit_entry(
        SimpleNamespace(event_type=event_type, data=data)
    )


# fmt: off
@pytest.mark.parametrize(
    'event_type, data, details',
    [
        (
            'participant-waitlisted',
            {'entry_id': 'e1', 'user_id': WAITLISTED_ID},
            'Bob',
        ),
        (
            'participant-waitlist-left',
            {'entry_id': 'e1', 'user_id': WAITLISTED_ID},
            'Bob',
        ),
        (
            'participant-waitlist-prioritized',
            {'entry_id': 'e1', 'user_id': WAITLISTED_ID, 'reason': 'Late'},
            'Bob · Reason: Late',
        ),
        (
            'participant-waitlist-removed',
            {'entry_id': 'e1', 'user_id': WAITLISTED_ID, 'reason': 'No show'},
            'Bob · Reason: No show',
        ),
        (
            'participant-waitlist-expired',
            {'count': 3},
            '3 waitlist entries closed',
        ),
        (
            'participant-waitlist-expired',
            {'count': 1},
            '1 waitlist entry closed',
        ),
        (
            'participant-promoted',
            {'entry_id': 'e1', 'user_id': WAITLISTED_ID, 'participant_id': 'p1'},
            'Bob',
        ),
        (
            'participant-promotion-skipped',
            {'entry_id': 'e1', 'user_id': WAITLISTED_ID, 'reason': 'No ticket'},
            'Bob · Reason: No ticket',
        ),
    ],
)
# fmt: on
def test_waitlist_events_show_the_affected_user_and_the_reason(
    event_type, data, details
):
    assert _waitlist_row(event_type, data)['details'] == details


# fmt: off
@pytest.mark.parametrize(
    'event_type',
    [
        'participant-waitlisted',
        'participant-waitlist-left',
        'participant-waitlist-prioritized',
        'participant-waitlist-removed',
        'participant-waitlist-expired',
        'participant-promoted',
        'participant-promotion-skipped',
    ],
)
@pytest.mark.parametrize(
    'data, details',
    [
        ({}, ''),
        ({'user_id': 7, 'reason': ['x'], 'count': 'many'}, ''),
        ({'user_id': 'not-a-uuid', 'count': True}, ''),
        ({'user_id': UNKNOWN_ID, 'count': 0}, ''),
        ({'user_id': NAMELESS_ID, 'count': -2}, ''),
        ({'reason': ''}, ''),
    ],
)
# fmt: on
def test_waitlist_events_with_missing_or_malformed_keys_do_not_raise(
    event_type, data, details
):
    assert _waitlist_row(event_type, data)['details'] == details


def test_waitlist_event_keeps_the_reason_when_the_user_is_unknown():
    row = _waitlist_row(
        'participant-waitlist-removed',
        {'user_id': UNKNOWN_ID, 'reason': 'No show'},
    )

    assert row['details'] == 'Reason: No show'


def test_waitlist_event_without_a_reason_shows_only_the_user():
    row = _waitlist_row(
        'participant-promotion-skipped', {'user_id': WAITLISTED_ID}
    )

    assert row['details'] == 'Bob'


def test_the_skip_reason_is_translated_but_the_orga_reason_is_not(
    monkeypatch,
):
    monkeypatch.setattr(
        helpers,
        'gettext',
        lambda message, **params: {'No ticket': 'Kein Ticket'}.get(
            message, message
        ),
    )
    data = {'user_id': WAITLISTED_ID, 'reason': 'No ticket'}

    skipped = _waitlist_row('participant-promotion-skipped', data)
    removed = _waitlist_row('participant-waitlist-removed', data)

    assert skipped['details'] == 'Bob · Reason: Kein Ticket'
    assert removed['details'] == 'Bob · Reason: No ticket'


def test_the_audit_context_looks_up_the_affected_users_in_one_call(
    monkeypatch,
):
    requested = []

    def fetch_users(user_ids):
        requested.append(set(user_ids))
        return {i: u for i, u in WAITLIST_USERS.items() if i in user_ids}

    entries = [
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='participant-waitlist-removed',
            initiator_id='u1',
            data={'user_id': WAITLISTED_ID, 'reason': 'No show'},
        ),
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='participant-promoted',
            initiator_id=None,
            data={'user_id': WAITLISTED_ID, 'participant_id': 'p1'},
        ),
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='participant-waitlist-expired',
            initiator_id=None,
            data={'count': 2},
        ),
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='seeding-drawn',
            initiator_id='u1',
            data={'user_id': UNKNOWN_ID},
        ),
    ]
    monkeypatch.setattr(
        helpers.tournament_log_service,
        'get_recent_entries_for_tournament',
        lambda *args, **kwargs: entries,
    )
    monkeypatch.setattr(
        helpers.user_service, 'get_users_indexed_by_id', fetch_users
    )

    context = helpers.seeding_audit_context('tournament', NAMES)

    assert requested == [{'u1', UUID(WAITLISTED_ID)}]
    assert [row['details'] for row in context['audit_rows']] == [
        'Bob · Reason: No show',
        'Bob',
        '2 waitlist entries closed',
        '',
    ]


def test_leaderboard_closed_names_the_leaderboard():
    row = _row('qualification-leaderboard-closed', {})

    assert row['details'] == 'Leaderboard'


@pytest.mark.parametrize(
    'event_type',
    [
        'qualification-tie-decided',
        'qualification-tie-withdrawn',
        'playoffs-released',
        'playoffs-unreleased',
    ],
)
def test_missing_data_keeps_the_neutral_fallback(event_type):
    assert _row(event_type, {})['details'] == ''


def test_unknown_event_has_no_details():
    assert _row('qualification-brand-new', {'reason': 'x'})['details'] == ''


def test_folded_swaps_build_no_cycle():
    entries = [
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='seeding-swapped',
            initiator_id='u1',
            data={},
        )
        for _ in range(2)
    ]
    rows = helpers.seeding_audit_rows(entries, USERS, names=NAMES)

    json.dumps(rows, default=str)
    assert len(rows) == 1
    assert len(rows[0]['children']) == 2
    assert rows[0]['children'][0]['children'] == []
    assert rows[0]['children'][0]['children'] is not rows[0]['children']


def test_unknown_contestant_falls_back_to_its_id():
    row = _row(
        'qualification-tie-decided',
        {'scope': 'group:0', 'contestant_ids': ['zz'], 'reason': 'x'},
        names={},
    )

    assert 'zz' in row['details']


@pytest.mark.parametrize('count', [0, 199, 200, 201])
def test_seeding_audit_context_flags_a_cut_log(monkeypatch, count):
    from unittest.mock import Mock

    entries = [
        SimpleNamespace(initiator_id='u1', event_type='seeding-drawn', data={})
        for _ in range(count)
    ]
    fetch = Mock(return_value=entries)
    monkeypatch.setattr(
        helpers.tournament_log_service,
        'get_recent_entries_for_tournament',
        fetch,
    )
    users = Mock(return_value=USERS)
    monkeypatch.setattr(
        helpers.user_service, 'get_users_indexed_by_id', users
    )
    rows = Mock(side_effect=lambda selected, users, names: selected)
    monkeypatch.setattr(helpers, 'seeding_audit_rows', rows)
    context = helpers.seeding_audit_context('tournament', NAMES)
    assert len(context['audit_rows']) == min(count, 200)
    assert context['audit_limit'] == (200 if count > 200 else None)
    fetch.assert_called_once_with(
        'tournament',
        (*helpers.SEEDING_LOG_PREFIXES, *helpers._ROSTER_LOG_PREFIXES),
        limit=201,
        registration_statuses=tuple(helpers._REGISTRATION_STATUS_LABELS),
    )
    users.assert_called_once_with({'u1'} if count else set())
    assert rows.call_args.args[2] == NAMES


OUTGOING_ID = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d11'
CANDIDATE_ID = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d12'
SUBSTITUTE_USERS = {
    **USERS,
    UUID(OUTGOING_ID): SimpleNamespace(screen_name='Dora'),
    UUID(CANDIDATE_ID): SimpleNamespace(screen_name='Eli'),
    UUID(NAMELESS_ID): SimpleNamespace(screen_name=None),
}
SUBSTITUTE_DATA = {
    'substitution_id': 's1',
    'team_id': 't1',
    'outgoing_participant_id': 'p1',
    'outgoing_user_id': OUTGOING_ID,
    'candidate_user_id': CANDIDATE_ID,
}
SUBSTITUTE_EVENT_TYPES = [
    'participant-substitute-requested',
    'participant-substitute-accepted',
    'participant-substitute-declined',
    'participant-substitute-cancelled',
    'participant-substitute-rejected',
    'participant-substitute-approved',
    'participant-substitute-inserted',
    'participant-substitute-returned',
]


def _substitute_row(event_type, extra=None, users=SUBSTITUTE_USERS):
    entry = SimpleNamespace(
        occurred_at=WHEN,
        event_type=event_type,
        initiator_id='u1',
        data={**SUBSTITUTE_DATA, **(extra or {})},
    )
    [row] = helpers.seeding_audit_rows([entry], users, names=NAMES)
    return row


# fmt: off
@pytest.mark.parametrize(
    'event_type, extra, label, details',
    [
        (
            'participant-substitute-requested',
            {'source': 'request', 'note': 'Sick'},
            'Substitute requested',
            'Dora → Eli · Note: Sick',
        ),
        (
            'participant-substitute-requested',
            {'source': 'request'},
            'Substitute requested',
            'Dora → Eli',
        ),
        (
            'participant-substitute-requested',
            {'source': 'admin_direct', 'note': 'Captain asked'},
            'Substitute requested',
            'Dora → Eli · Reason: Captain asked',
        ),
        (
            'participant-substitute-accepted',
            {},
            'Substitute accepted',
            'Dora → Eli',
        ),
        (
            'participant-substitute-declined',
            {'reason': 'No time'},
            'Substitute declined',
            'Dora → Eli · Reason: No time',
        ),
        (
            'participant-substitute-declined',
            {},
            'Substitute declined',
            'Dora → Eli',
        ),
        (
            'participant-substitute-cancelled',
            {},
            'Substitute request cancelled',
            'Dora → Eli',
        ),
        (
            'participant-substitute-rejected',
            {'reason': 'Too strong'},
            'Substitution rejected',
            'Dora → Eli · Reason: Too strong',
        ),
        (
            'participant-substitute-approved',
            {'reason': 'Fine'},
            'Substitution approved',
            'Dora → Eli · Reason: Fine',
        ),
        (
            'participant-substitute-approved',
            {},
            'Substitution approved',
            'Dora → Eli',
        ),
        (
            'participant-substitute-inserted',
            {},
            'Substitute inserted',
            'Dora → Eli',
        ),
        (
            'participant-substitute-returned',
            {'reason': 'Back from the doctor'},
            'Original returned',
            'Dora → Eli · Reason: Back from the doctor',
        ),
    ],
)
# fmt: on
def test_substitute_events_show_the_pair_and_the_reason(
    event_type, extra, label, details
):
    row = _substitute_row(event_type, extra)

    assert row['label'] == label
    assert row['details'] == details


@pytest.mark.parametrize('event_type', SUBSTITUTE_EVENT_TYPES)
def test_substitute_events_stay_on_the_audit_log(event_type):
    entry = SimpleNamespace(event_type=event_type, data=SUBSTITUTE_DATA)

    assert helpers.is_seeding_audit_entry(entry)


# fmt: off
@pytest.mark.parametrize('event_type', SUBSTITUTE_EVENT_TYPES)
@pytest.mark.parametrize(
    'data',
    [
        {},
        {
            'outgoing_user_id': 7,
            'candidate_user_id': ['x'],
            'reason': ['x'],
            'note': 3,
        },
        {'outgoing_user_id': 'not-a-uuid', 'candidate_user_id': None},
        {'outgoing_user_id': UNKNOWN_ID, 'candidate_user_id': UNKNOWN_ID},
        {'outgoing_user_id': NAMELESS_ID, 'candidate_user_id': NAMELESS_ID},
        {'reason': '', 'note': ''},
    ],
)
# fmt: on
def test_substitute_events_with_missing_or_malformed_keys_do_not_raise(
    event_type, data
):
    entry = SimpleNamespace(
        occurred_at=WHEN, event_type=event_type, initiator_id='u1', data=data
    )

    [row] = helpers.seeding_audit_rows(
        [entry], SUBSTITUTE_USERS, names=NAMES
    )

    assert row['details'] == ''


# fmt: off
@pytest.mark.parametrize(
    'extra, details',
    [
        ({'outgoing_user_id': UNKNOWN_ID}, 'Unknown → Eli · Reason: R'),
        ({'candidate_user_id': UNKNOWN_ID}, 'Dora → Unknown · Reason: R'),
        ({'candidate_user_id': NAMELESS_ID}, 'Dora → Unknown · Reason: R'),
        ({'outgoing_user_id': 7, 'candidate_user_id': 7}, 'Reason: R'),
    ],
)
# fmt: on
def test_substitute_event_names_an_unknown_player_and_keeps_the_reason(
    extra, details
):
    row = _substitute_row(
        'participant-substitute-returned', {**extra, 'reason': 'R'}
    )

    assert row['details'] == details


def test_the_substitute_reason_is_not_translated(monkeypatch):
    monkeypatch.setattr(
        helpers,
        'gettext',
        lambda message, **params: {'Reason': 'Grund', 'R': 'X'}.get(
            message, message
        ),
    )

    row = _substitute_row('participant-substitute-returned', {'reason': 'R'})

    assert row['details'] == 'Dora → Eli · Grund: R'


def test_the_audit_context_looks_up_the_substitute_players_in_one_call(
    monkeypatch,
):
    requested = []

    def fetch_users(user_ids):
        requested.append(set(user_ids))
        return {
            i: u
            for i, u in {**WAITLIST_USERS, **SUBSTITUTE_USERS}.items()
            if i in user_ids
        }

    entries = [
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='participant-substitute-approved',
            initiator_id='u1',
            data={**SUBSTITUTE_DATA, 'reason': 'Fine'},
        ),
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='participant-waitlist-removed',
            initiator_id='u1',
            data={'user_id': WAITLISTED_ID, 'reason': 'No show'},
        ),
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='seeding-drawn',
            initiator_id='u1',
            data={
                'outgoing_user_id': UNKNOWN_ID,
                'candidate_user_id': UNKNOWN_ID,
            },
        ),
    ]
    monkeypatch.setattr(
        helpers.tournament_log_service,
        'get_recent_entries_for_tournament',
        lambda *args, **kwargs: entries,
    )
    monkeypatch.setattr(
        helpers.user_service, 'get_users_indexed_by_id', fetch_users
    )

    context = helpers.seeding_audit_context('tournament', NAMES)

    assert requested == [
        {
            'u1',
            UUID(WAITLISTED_ID),
            UUID(OUTGOING_ID),
            UUID(CANDIDATE_ID),
        }
    ]
    assert [row['details'] for row in context['audit_rows']] == [
        'Dora → Eli · Reason: Fine',
        'Bob · Reason: No show',
        '',
    ]


COIN_EVENT = 'participant-coin-overbooked'
COIN_DATA = {
    'participant_id': 'p1',
    'user_id': WAITLISTED_ID,
    'free_before': 3,
    'free_after': -2,
    'trigger': 'unconfirm_match',
    'reason': 'Orga decision',
}


def _coin_row(data, users=WAITLIST_USERS):
    entry = SimpleNamespace(
        occurred_at=WHEN, event_type=COIN_EVENT, initiator_id='u1', data=data
    )
    [row] = helpers.seeding_audit_rows([entry], users, names=NAMES)
    return row


# fmt: off
@pytest.mark.parametrize(
    'extra, details',
    [
        ({}, 'Bob · Free coins 3 → -2 · Reason: Orga decision'),
        ({'reason': ''}, 'Bob · Free coins 3 → -2'),
        ({'free_before': None}, 'Bob · Reason: Orga decision'),
        ({'free_after': True}, 'Bob · Reason: Orga decision'),
        ({'free_before': '3', 'free_after': 'x'}, 'Bob · Reason: Orga decision'),
        ({'user_id': UNKNOWN_ID}, 'Free coins 3 → -2 · Reason: Orga decision'),
        ({'user_id': NAMELESS_ID}, 'Free coins 3 → -2 · Reason: Orga decision'),
        ({'user_id': 7}, 'Free coins 3 → -2 · Reason: Orga decision'),
        ({'reason': ['x']}, 'Bob · Free coins 3 → -2'),
    ],
)
# fmt: on
def test_coin_overbooking_shows_the_user_the_free_coins_and_the_reason(
    extra, details
):
    row = _coin_row({**COIN_DATA, **extra})

    assert row['label'] == 'Coin overbooking'
    assert row['details'] == details


def test_coin_overbooking_without_any_data_has_no_details():
    assert _coin_row({})['details'] == ''


def test_the_coin_overbooking_trigger_is_not_shown():
    row = _coin_row(COIN_DATA)

    assert 'unconfirm_match' not in row['details']


def test_coin_overbooking_stays_on_the_audit_log():
    entry = SimpleNamespace(event_type=COIN_EVENT, data=COIN_DATA)

    assert helpers.is_seeding_audit_entry(entry)


def test_the_audit_context_looks_up_the_overbooked_user_in_the_one_call(
    monkeypatch,
):
    requested = []

    def fetch_users(user_ids):
        requested.append(set(user_ids))
        return {i: u for i, u in WAITLIST_USERS.items() if i in user_ids}

    entries = [
        SimpleNamespace(
            occurred_at=WHEN,
            event_type=COIN_EVENT,
            initiator_id='u1',
            data=COIN_DATA,
        ),
        SimpleNamespace(
            occurred_at=WHEN,
            event_type='seeding-drawn',
            initiator_id='u1',
            data={'user_id': UNKNOWN_ID},
        ),
    ]
    monkeypatch.setattr(
        helpers.tournament_log_service,
        'get_recent_entries_for_tournament',
        lambda *args, **kwargs: entries,
    )
    monkeypatch.setattr(
        helpers.user_service, 'get_users_indexed_by_id', fetch_users
    )

    context = helpers.seeding_audit_context('tournament', NAMES)

    assert requested == [{'u1', UUID(WAITLISTED_ID)}]
    assert context['audit_rows'][0]['details'] == (
        'Bob · Free coins 3 → -2 · Reason: Orga decision'
    )


SERVICE_DIR = Path(helpers.__file__).parent
LOG_CALL = re.compile(r'create_log_entry|_stage_\w*log_entry')
TEAM_ID = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d21'


def _logged_event_types(module_name):
    """Return the event names that the module passes to a log call."""
    tree = ast.parse((SERVICE_DIR / f'{module_name}.py').read_text())
    event_types = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        name = getattr(node.func, 'attr', getattr(node.func, 'id', ''))
        if not LOG_CALL.fullmatch(name):
            continue
        event_types.update(
            leaf.value
            for leaf in ast.walk(node.args[0])
            if isinstance(leaf, ast.Constant) and isinstance(leaf.value, str)
        )
    return event_types


def _assert_labelled_and_listed(event_types):
    for event_type in sorted(event_types):
        label = helpers.seeding_event_label(event_type)
        assert label != 'Other action', event_type
        assert helpers.is_seeding_audit_entry(
            SimpleNamespace(event_type=event_type, data={})
        ), event_type


def test_every_team_waitlist_event_has_a_label():
    event_types = _logged_event_types('tournament_waitlist_service')

    assert event_types >= {
        'team-waitlisted',
        'team-promoted',
        'team-promotion-skipped',
        'team-waitlist-expired',
        'team-waitlist-removed',
        'team-waitlist-prioritized',
        'participant-promoted',
    }
    _assert_labelled_and_listed(event_types)


def test_every_team_search_event_has_a_label():
    event_types = _logged_event_types('tournament_team_search_service')

    assert event_types >= {
        'team-search-post-set',
        'team-search-post-cleared',
        'team-invitation-sent',
        'team-invitation-withdrawn',
        'team-invitation-declined',
        'team-invitation-accepted',
    }
    _assert_labelled_and_listed(event_types)


# fmt: off
@pytest.mark.parametrize(
    'event_type, extra, details',
    [
        ('team-waitlisted', {}, 'Owls'),
        ('team-promoted', {}, 'Owls'),
        ('team-promoted', {'reason': None}, 'Owls'),
        ('team-promoted', {'reason': 'Late'}, 'Owls · Reason: Late'),
        ('team-waitlist-removed', {'reason': 'x', 'member_ids': [WAITLISTED_ID], 'member_names': ['Bob']}, 'Owls · Reason: x'),
        ('team-promotion-skipped', {'reason': 'account_inactive'}, 'Owls · Reason: A member of the team has an inactive account.'),
        ('team-promotion-skipped', {'reason': 'held_original'}, 'Owls · Reason: A member of the team was substituted out.'),
        ('team-promotion-skipped', {'reason': 'No ticket'}, 'Owls · Reason: No ticket'),
    ],
)
# fmt: on
def test_team_waitlist_events_name_the_team_and_no_member(
    event_type, extra, details
):
    data = {'entry_id': 'e1', 'team_id': TEAM_ID, 'team_name': 'Owls', **extra}

    assert _waitlist_row(event_type, data)['details'] == details


# fmt: off
@pytest.mark.parametrize(
    'reason, details',
    [
        ('account_inactive', 'Bob · Reason: The account is not active.'),
        ('held_original', 'Bob · Reason: Substituted out of this tournament.'),
    ],
)
# fmt: on
def test_an_internal_skip_code_of_a_player_is_readable(reason, details):
    row = _waitlist_row(
        'participant-promotion-skipped',
        {'user_id': WAITLISTED_ID, 'reason': reason},
    )

    assert row['details'] == details


def test_the_audit_context_names_search_teams_and_solo_players(monkeypatch):
    entries = [
        SimpleNamespace(
            occurred_at=WHEN,
            event_type=event_type,
            initiator_id='u1',
            data=data,
        )
        for event_type, data in [
            (
                'team-invitation-sent',
                {'user_id': UNKNOWN_ID, 'team_id': TEAM_ID},
            ),
            ('team-search-post-set', {'user_id': WAITLISTED_ID}),
        ]
    ]
    requested_prefixes = []
    requested_users = []

    def get_entries(tournament_id, prefixes, **kwargs):
        requested_prefixes.extend(prefixes)
        return entries

    def get_teams(tournament_id, **kwargs):
        assert kwargs == {'include_removed': True, 'include_waiting': True}
        return [SimpleNamespace(id=TEAM_ID, name='Owls')]

    def fetch_users(user_ids):
        requested_users.append(set(user_ids))
        return WAITLIST_USERS

    monkeypatch.setattr(
        helpers.tournament_log_service,
        'get_recent_entries_for_tournament',
        get_entries,
    )
    monkeypatch.setattr(
        helpers.tournament_repository, 'get_teams_for_tournament', get_teams
    )
    monkeypatch.setattr(
        helpers.user_service, 'get_users_indexed_by_id', fetch_users
    )

    context = helpers.seeding_audit_context('tournament', NAMES)

    assert [row['details'] for row in context['audit_rows']] == ['Owls', 'Bob']
    assert requested_users == [{'u1', UUID(WAITLISTED_ID)}]
    for entry in entries:
        assert entry.event_type.startswith(tuple(requested_prefixes))
