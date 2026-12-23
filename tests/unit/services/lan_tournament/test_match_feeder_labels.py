from dataclasses import dataclass

import pytest

from byceps.services.lan_tournament import match_feeder_labels


@dataclass(frozen=True)
class Match:
    id: str
    next_match_id: str | None = None
    loser_next_match_id: str | None = None
    confirmed_by: str | None = None


@dataclass(frozen=True)
class Contestant:
    participant_id: str | None = None
    team_id: str | None = None


@pytest.fixture(autouse=True)
def plain_gettext(monkeypatch):
    monkeypatch.setattr(match_feeder_labels, 'gettext', lambda s: s)


def _sides(**counts):
    return {
        match_id: [
            Contestant(participant_id=f'{match_id}{i}') for i in range(n)
        ]
        for match_id, n in counts.items()
    }


def _labels(matches, sides):
    return match_feeder_labels.open_slot_labels(matches, sides, lambda m: m.id)


def test_both_slots_name_their_open_feeder():
    matches = [
        Match('a', next_match_id='f'),
        Match('b', next_match_id='f'),
        Match('f'),
    ]

    assert _labels(matches, _sides(a=2, b=2)) == {'f': ['Winner a', 'Winner b']}


def test_arrived_entrant_leaves_the_label_of_the_open_feeder():
    matches = [
        Match('a', next_match_id='f'),
        Match('b', next_match_id='f', confirmed_by='orga'),
        Match('f'),
    ]

    assert _labels(matches, _sides(a=2, b=2, f=1)) == {'f': ['Winner a']}


@pytest.mark.parametrize('entrants', [0, 1])
def test_bye_or_dead_feeder_gives_no_label(entrants):
    matches = [Match('a', next_match_id='f'), Match('f')]

    assert _labels(matches, _sides(a=entrants)) == {}


def test_match_behind_an_open_feeder_is_open_too():
    matches = [
        Match('a', next_match_id='b'),
        Match('b', next_match_id='f'),
        Match('f'),
    ]

    assert _labels(matches, _sides(a=2)) == {
        'b': ['Winner a'],
        'f': ['Winner b'],
    }


@pytest.mark.parametrize(
    ('entrants', 'expected'),
    [(2, {'l': ['Loser a'], 'w': ['Winner a']}), (1, {})],
)
def test_a_bye_promises_no_loser(entrants, expected):
    matches = [
        Match('a', next_match_id='w', loser_next_match_id='l'),
        Match('w'),
        Match('l'),
    ]

    assert _labels(matches, _sides(a=entrants)) == expected


def test_confirmed_match_has_no_labels():
    matches = [Match('a', next_match_id='f'), Match('f', confirmed_by='orga')]

    assert _labels(matches, _sides(a=2)) == {}


def test_unplayed_matches_exclude_byes_and_confirmed_ones():
    matches = [
        Match('bye', next_match_id='f'),
        Match('done', next_match_id='f', confirmed_by='orga'),
        Match('dead'),
        Match('open', next_match_id='g'),
        Match('other', next_match_id='g'),
        Match('f'),
        Match('g'),
    ]

    found = match_feeder_labels.unplayed_match_ids(
        matches, _sides(bye=1, done=2, open=2, other=2, f=1)
    )

    assert found == {'open', 'other', 'g'}
