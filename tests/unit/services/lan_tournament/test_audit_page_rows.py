"""
tests.unit.services.lan_tournament.test_audit_page_rows
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The subject and the scores of a row on the audit page.
"""

from datetime import datetime, UTC
from types import SimpleNamespace

import pytest

from byceps.services.lan_tournament import (
    audit_view_helpers,
    lan_tournament_view_helpers,
)


WHEN = datetime(2026, 12, 27, 18, 0, tzinfo=UTC)
ANNA = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d01'
BEN = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d02'
MATCH = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d03'
NEXT_MATCH = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d04'


@pytest.fixture(autouse=True)
def plain_translations(monkeypatch):
    for module in (audit_view_helpers, lan_tournament_view_helpers):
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


def _describe(event_type, data):
    users = {
        audit_view_helpers.UUID(user_id): SimpleNamespace(screen_name=name)
        for user_id, name in ((ANNA, 'Anna'), (BEN, 'Ben'))
    }
    names = audit_view_helpers.AuditNames(
        users=users,
        contestants={'a': 'Alpha', 'b': 'Bravo'},
        matches={
            MATCH: audit_view_helpers.AuditMatch(
                label='Round 1, match 1', sides=('a', 'b')
            ),
            NEXT_MATCH: audit_view_helpers.AuditMatch(
                label='Final', sides=('a', 'b')
            ),
        },
        release_codes={},
    )
    entry = SimpleNamespace(
        id=None,
        occurred_at=WHEN,
        event_type=event_type,
        initiator_id=None,
        data=data,
    )
    return audit_view_helpers.describe(entry, names)


def test_one_disqualified_team_member_is_named_with_the_team():
    row = _describe(
        'participant-disqualified',
        {'user_id': ANNA, 'team_name': 'Falcons', 'public_text': 'x'},
    )

    assert row.label == 'Player disqualified'
    assert row.subject == 'Anna (Falcons)'
    assert dict(row.details) == {'Reason': 'x'}


def test_a_disqualified_team_reads_as_a_team():
    row = _describe(
        'participant-disqualified',
        {'user_ids': [ANNA, BEN], 'team_name': 'Falcons', 'public_text': 'x'},
    )

    assert row.label == 'Team disqualified'
    assert row.subject == 'Falcons'
    assert dict(row.details) == {'Users': 'Anna, Ben', 'Reason': 'x'}


def test_lifted_disqualification_names_the_player():
    row = _describe(
        'disqualification-lifted', {'user_id': ANNA, 'team_name': 'Falcons'}
    )

    assert row.label == 'Disqualification lifted'
    assert row.subject == 'Anna (Falcons)'


@pytest.mark.parametrize(
    'event_type',
    [
        'participant-disqualified',
        'disqualification-lifted',
        'participant-left',
        'participant-removed',
        'participant-replacement-added',
        'tournament-orga-assigned',
        'tournament-orga-revoked',
    ],
)
def test_a_single_user_without_a_team_name_is_the_subject(event_type):
    row = _describe(event_type, {'user_id': BEN})

    assert row.subject == 'Ben'


@pytest.mark.parametrize(
    ('kind', 'word'),
    [
        ('defwin', 'Defwin'),
        ('random_defwin', 'Random defwin'),
        ('disqualification', 'Disqualified'),
    ],
)
def test_corrected_decision_shows_the_word_instead_of_the_score(kind, word):
    row = _describe(
        'match-result-corrected',
        {
            'match_id': MATCH,
            'previous_scores': {'a': 1, 'b': 0},
            'new_scores': {'a': 3, 'b': 1},
            'decision_kind': kind,
        },
    )

    assert row.change == (word, '3 : 1')
    assert 'decision_kind' not in dict(row.details)


def test_retracted_decisions_show_the_word():
    row = _describe(
        'match-result-retracted',
        {
            'match_id': MATCH,
            'retracted_scores': {'a': 1, 'b': 0},
            'decision_kind': 'defwin',
            'cascaded_retracted_scores': {NEXT_MATCH: {'a': 1, 'b': 0}},
            'cascaded_decision_kinds': {NEXT_MATCH: 'disqualification'},
        },
    )

    assert dict(row.details) == {
        'Previous score': 'Defwin',
        'Following results removed': 'Final: Disqualified',
    }


def test_old_retraction_keeps_the_scores():
    row = _describe(
        'match-result-retracted',
        {
            'match_id': MATCH,
            'retracted_scores': {'a': 1, 'b': 0},
            'cascaded_retracted_scores': {NEXT_MATCH: {'a': 2, 'b': 0}},
        },
    )

    assert dict(row.details) == {
        'Previous score': '1 : 0',
        'Following results removed': 'Final: 2 : 0',
    }


def test_upheld_dispute_shows_the_score_once_and_names_the_sides():
    row = _describe(
        'match-dispute-resolved',
        {
            'match_id': MATCH,
            'resolution': 'upheld',
            'previous_scores': {'a': 3, 'b': 1},
            'new_scores': {'a': 3, 'b': 1},
        },
    )

    assert row.change == (None, '3 : 1')
    assert row.context == 'Round 1, match 1: Alpha against Bravo'


def test_corrected_dispute_shows_both_scores():
    row = _describe(
        'match-dispute-resolved',
        {
            'match_id': MATCH,
            'resolution': 'corrected',
            'previous_scores': {'a': 3, 'b': 1},
            'new_scores': {'a': 1, 'b': 3},
        },
    )

    assert row.change == ('3 : 1', '1 : 3')


@pytest.mark.parametrize(
    ('event_type', 'data'),
    [
        ('participant-disqualified', {'user_id': ANNA}),
        (
            'participant-disqualified',
            {'user_ids': [ANNA, BEN], 'team_name': 'Falcons'},
        ),
        ('disqualification-lifted', {'user_id': ANNA}),
    ],
)
def test_disqualification_row_has_the_name_once(event_type, data):
    row = _describe(event_type, data)

    assert row.subject
    assert row.context is None


@pytest.mark.parametrize(
    'event_type', ['match-dispute-sent', 'match-dispute-withdrawn']
)
def test_open_dispute_rows_name_the_sides(event_type):
    row = _describe(event_type, {'match_id': MATCH})

    assert row.context == 'Round 1, match 1: Alpha against Bravo'
