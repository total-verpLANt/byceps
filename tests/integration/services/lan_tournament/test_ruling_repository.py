"""
tests.integration.services.lan_tournament.test_ruling_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import dataclasses
from datetime import datetime, timedelta, timezone
from itertools import count

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_repository,
    tournament_ruling_repository as repo,
    tournament_service,
)
from byceps.services.lan_tournament.db_error_helpers import (
    extract_constraint_name,
)
from byceps.services.lan_tournament.dbmodels.match_ruling import (
    DbMatchRuling,
    DbTournamentDisqualification,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.match_ruling import (
    DisputeResolution,
    NewRuling,
    PublicRuling,
    RulingKind,
    RulingReason,
)
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatch,
    TournamentMatchID,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

PARTY_ID = PartyID('lan-party-2024-ruling-repo')
OTHER_PARTY_ID = PartyID('lan-party-2024-ruling-repo-other')
NOW = datetime(2026, 12, 26, 12, 0)
OPEN_DISPUTE_INDEX = 'uq_lan_tournament_match_rulings_open_dispute'
DECISION_INDEX = 'uq_lan_tournament_match_rulings_active_decision'
DISQUALIFICATION_INDEX = 'uq_lan_tournament_disqualifications_active'

_counter = count(1)


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('rulingrepobrand', 'Ruling Repository')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Ruling Repo')


@pytest.fixture(scope='module')
def other_party(make_party, brand):
    return make_party(brand, OTHER_PARTY_ID, 'LAN Party 2024 Ruling Repo 2')


@pytest.fixture(scope='module')
def orga(make_user):
    return make_user('RulingRepoOrga')


@pytest.fixture(scope='module')
def player(make_user):
    return make_user('RulingRepoPlayer')


@pytest.fixture
def make_tournament(party):
    created = []

    def _make(party_id=PARTY_ID):
        result = tournament_service.create_tournament(
            party_id,
            f'Ruling Repo Tournament {next(_counter)}',
            contestant_type=ContestantType.SOLO,
        )
        assert result.is_ok()
        tournament, _ = result.unwrap()
        created.append(tournament)
        return tournament

    yield _make

    db.session.rollback()
    for tournament in created:
        db.session.execute(
            delete(DbTournamentDisqualification).filter_by(
                tournament_id=tournament.id
            )
        )
        tournament_repository.delete_matches_for_tournament(tournament.id)


@pytest.fixture
def tournament(make_tournament):
    return make_tournament()


@pytest.fixture
def make_match():
    def _make(tournament):
        match = TournamentMatch(
            id=TournamentMatchID(generate_uuid7()),
            tournament_id=tournament.id,
            group_order=None,
            match_order=0,
            round=0,
            next_match_id=None,
            confirmed_by=None,
            created_at=NOW,
        )
        tournament_repository.create_match(match)
        db.session.commit()
        return match

    return _make


@pytest.fixture
def match(tournament, make_match):
    return make_match(tournament)


def _new_ruling(match, orga, kind=RulingKind.DISPUTE, **values):
    fields = {
        'tournament_id': match.tournament_id,
        'match_id': match.id,
        'kind': kind,
        'subject_name': 'Frostbyte',
        'created_by': orga.id,
    }
    fields.update(values)
    return NewRuling(**fields)


def _create(match, orga, kind=RulingKind.DISPUTE, *, at=NOW, **values):
    ruling = repo.create_ruling_flush(
        _new_ruling(match, orga, kind, **values), created_at=at
    )
    db.session.commit()
    return ruling


def _close(match, orga, kind=RulingKind.DISPUTE, resolution=None, **values):
    closed = repo.close_active_rulings_flush(
        match.id,
        resolution or DisputeResolution.UPHELD,
        orga.id,
        kinds=(kind,),
        **values,
    )
    db.session.commit()
    return closed


def _violated_constraint(create):
    with pytest.raises(IntegrityError) as exc_info:
        create()
    db.session.rollback()
    return extract_constraint_name(exc_info.value)


def test_second_open_dispute_violates_index(match, orga):
    _create(match, orga)

    assert _violated_constraint(lambda: _create(match, orga)) == (
        OPEN_DISPUTE_INDEX
    )

    # A decision stands beside the dispute, but only one of them.
    _create(match, orga, RulingKind.DEFWIN)
    assert _violated_constraint(
        lambda: _create(match, orga, RulingKind.RANDOM_DEFWIN)
    ) == (DECISION_INDEX)

    _close(match, orga)
    _create(match, orga)


def test_public_ruling_has_no_internal_note(tournament, match, orga):
    names = {field.name for field in dataclasses.fields(PublicRuling)}
    assert not {name for name in names if 'note' in name or 'internal' in name}

    stored = _create(
        match, orga, RulingKind.DEFWIN, internal_note='orga-only-secret'
    )
    assert stored.internal_note == 'orga-only-secret'

    for rulings in (
        repo.get_public_rulings_for_matches([match.id]),
        repo.get_public_rulings_for_tournament(tournament.id),
        repo.get_public_rulings_for_tournaments([tournament.id]),
    ):
        assert match.id in rulings
        assert 'orga-only-secret' not in repr(rulings)


def test_created_ruling_is_read_back_whole(match, orga):
    ruling = _create(
        match,
        orga,
        RulingKind.DISQUALIFICATION,
        reason_code=RulingReason.OTHER,
        public_text='Broke the rules.',
        internal_note='Saw it myself.',
        subject_participant_id=generate_uuid7(),
        subject_team_id=generate_uuid7(),
    )

    assert ruling.kind is RulingKind.DISQUALIFICATION
    assert ruling.reason_code is RulingReason.OTHER
    assert ruling.created_at == NOW
    assert ruling.is_open

    public = repo.get_public_rulings_for_matches([match.id])[match.id].decision
    for field in dataclasses.fields(PublicRuling):
        assert getattr(public, field.name) == getattr(ruling, field.name)

    # Without a given time the database clock is used.
    before = tournament_repository.get_operation_time()
    later = repo.create_ruling_flush(_new_ruling(match, orga))
    assert before <= later.created_at
    assert later.created_at <= tournament_repository.get_operation_time()
    db.session.commit()


def test_public_rulings_hold_active_decision_and_newest_dispute(
    tournament, make_match, make_tournament, orga
):
    match = make_match(tournament)
    only_closed_decision = make_match(tournament)
    without_ruling = make_match(tournament)
    elsewhere = make_match(make_tournament())

    # The newer dispute is stored first: the time counts, not the order.
    _create(match, orga, at=NOW + timedelta(hours=2), public_text='newest')
    _close(match, orga, resolution=DisputeResolution.WITHDRAWN)
    _create(match, orga, at=NOW + timedelta(hours=1), public_text='older')
    _close(match, orga)
    _create(match, orga, RulingKind.DEFWIN, at=NOW)
    _close(match, orga, RulingKind.DEFWIN, DisputeResolution.SUPERSEDED)
    _create(match, orga, RulingKind.RANDOM_DEFWIN, at=NOW)
    _create(only_closed_decision, orga, RulingKind.DEFWIN)
    _close(only_closed_decision, orga, RulingKind.DEFWIN)
    _create(elsewhere, orga)

    match_ids = [match.id, only_closed_decision.id, without_ruling.id]
    rulings = repo.get_public_rulings_for_matches(match_ids)

    assert set(rulings) == {match.id}
    assert rulings[match.id].decision.kind is RulingKind.RANDOM_DEFWIN
    assert rulings[match.id].dispute.public_text == 'newest'
    assert not rulings[match.id].dispute.is_open
    assert rulings[match.id].dispute.resolution is DisputeResolution.WITHDRAWN
    assert repo.get_public_rulings_for_tournament(tournament.id) == rulings
    assert repo.get_public_rulings_for_matches([]) == {}

    both = repo.get_public_rulings_for_tournaments(
        [tournament.id, elsewhere.tournament_id]
    )
    assert set(both) == {match.id, elsewhere.id}
    assert both[match.id] == rulings[match.id]
    assert repo.get_public_rulings_for_tournaments([]) == {}


def test_close_touches_only_open_rulings_of_the_kinds(
    match, make_match, tournament, orga
):
    other_match = make_match(tournament)
    _create(match, orga, public_text='first')
    _close(match, orga, resolution=DisputeResolution.WITHDRAWN)
    dispute = _create(match, orga)
    decision = _create(match, orga, RulingKind.DEFWIN)
    _create(other_match, orga)

    before = tournament_repository.get_operation_time()
    closed = _close(match, orga, resolution_text='The result stands.')

    assert [ruling.id for ruling in closed] == [dispute.id]
    assert closed[0].resolution is DisputeResolution.UPHELD
    assert closed[0].resolution_text == 'The result stands.'
    assert closed[0].closed_by == orga.id
    assert closed[0].closed_at >= before
    public = repo.get_public_rulings_for_matches([match.id])[match.id]
    assert public.decision.is_open
    assert public.dispute.resolution_text == 'The result stands.'
    assert repo.find_open_dispute(match.id) is None
    assert repo.find_open_dispute(other_match.id) is not None
    assert _close(match, orga) == []

    both = repo.close_active_rulings_flush(
        match.id,
        DisputeResolution.SUPERSEDED,
        orga.id,
        kinds=(RulingKind.DEFWIN, RulingKind.DISPUTE),
    )
    assert [ruling.id for ruling in both] == [decision.id]


def test_has_dispute_since(tournament, make_match, orga):
    match = make_match(tournament)
    decided = make_match(tournament)
    _create(match, orga, at=NOW)
    _close(match, orga)
    _create(decided, orga, RulingKind.DEFWIN, at=NOW)

    assert repo.has_dispute_since(match.id, NOW) is True
    assert repo.has_dispute_since(match.id, NOW - timedelta(seconds=1)) is True
    assert repo.has_dispute_since(match.id, NOW + timedelta(seconds=1)) is False
    assert repo.has_dispute_since(decided.id, NOW) is False


def test_open_disputes_of_a_scope(
    make_tournament, make_match, other_party, orga
):
    first = make_tournament()
    second = make_tournament()
    foreign = make_tournament(OTHER_PARTY_ID)
    newer = _create(make_match(first), orga, at=NOW + timedelta(hours=1))
    older = _create(make_match(second), orga, at=NOW)
    resolved = make_match(first)
    _create(resolved, orga)
    _close(resolved, orga)
    _create(make_match(first), orga, RulingKind.DEFWIN)
    _create(make_match(foreign), orga)

    def ids(tournament_ids):
        return [
            ruling.id
            for ruling in repo.get_open_disputes_for_scope(
                PARTY_ID, tournament_ids
            )
        ]

    assert ids(None) == [older.id, newer.id]
    assert ids([second.id]) == [older.id]
    assert ids([]) == []
    assert ids([foreign.id]) == []
    assert repo.count_open_disputes_for_scope(PARTY_ID, None) == 2
    assert repo.count_open_disputes_for_scope(PARTY_ID, [first.id]) == 1
    assert repo.count_open_disputes_for_scope(PARTY_ID, []) == 0
    assert repo.get_open_disputes_for_tournament(first.id) == [newer]


def test_internal_note_belongs_to_the_active_decision(match, orga):
    assert repo.find_internal_note(match.id) is None

    _create(match, orga, RulingKind.DEFWIN, internal_note='old')
    _close(match, orga, RulingKind.DEFWIN, DisputeResolution.SUPERSEDED)
    assert repo.find_internal_note(match.id) is None

    _create(match, orga, internal_note='from the dispute')
    _create(match, orga, RulingKind.DEFWIN, internal_note='current')
    assert repo.find_internal_note(match.id) == 'current'


def test_disqualifications_are_created_and_lifted(
    make_tournament, orga, player
):
    tournament = make_tournament()
    elsewhere = make_tournament()

    def disqualify(user, at, **values):
        created = repo.create_disqualification_flush(
            tournament.id,
            user.id,
            'Cheated.',
            orga.id,
            created_at=at,
            **values,
        )
        db.session.commit()
        return created

    later = disqualify(player, NOW + timedelta(hours=1))
    match_id = TournamentMatchID(generate_uuid7())
    earlier = disqualify(
        orga,
        NOW,
        team_name='Frostbyte',
        match_id=match_id,
        internal_note='Told twice.',
    )

    assert earlier.team_name == 'Frostbyte'
    assert earlier.match_id == match_id
    assert earlier.internal_note == 'Told twice.'
    assert earlier.is_active
    assert repo.find_disqualification(earlier.id) == earlier
    assert repo.find_disqualification(generate_uuid7()) is None
    assert repo.get_active_for_tournament(tournament.id) == [earlier, later]
    assert repo.get_disqualified_user_ids(tournament.id) == {orga.id, player.id}
    assert repo.is_disqualified(tournament.id, player.id) is True
    assert repo.is_disqualified(elsewhere.id, player.id) is False
    assert repo.get_disqualified_user_ids(elsewhere.id) == set()
    assert _violated_constraint(lambda: disqualify(player, NOW)) == (
        DISQUALIFICATION_INDEX
    )

    before = tournament_repository.get_operation_time()
    lifted = repo.lift_disqualification_flush(later.id, orga.id)
    db.session.commit()

    assert lifted.lifted_by == orga.id
    assert lifted.lifted_at >= before
    assert not lifted.is_active
    assert repo.lift_disqualification_flush(later.id, player.id) is None
    assert repo.find_disqualification(later.id) == lifted
    assert repo.get_active_for_tournament(tournament.id) == [earlier]
    assert repo.get_disqualified_user_ids(tournament.id) == {orga.id}
    assert repo.is_disqualified(tournament.id, player.id) is False

    disqualify(player, NOW)
    assert repo.is_disqualified(tournament.id, player.id) is True


def test_reads_see_a_change_of_another_connection(tournament, match, orga):
    dispute = _create(match, orga, public_text='initial')
    disqualification = repo.create_disqualification_flush(
        tournament.id, orga.id, 'initial', orga.id
    )
    db.session.commit()

    def change_elsewhere(value):
        with db.engine.begin() as connection:
            for table in (
                'lan_tournament_match_rulings',
                'lan_tournament_disqualifications',
            ):
                connection.execute(
                    text(
                        f'UPDATE {table} SET public_text = :value '  # noqa: S608
                        'WHERE tournament_id = :tournament_id'
                    ),
                    {'value': value, 'tournament_id': tournament.id},
                )

    # Held rows stay in the identity map of this session, so they go stale
    # unless a read repopulates them.
    held = (
        db.session.get(DbMatchRuling, dispute.id),
        db.session.get(DbTournamentDisqualification, disqualification.id),
    )
    assert [row.public_text for row in held] == ['initial', 'initial']

    reads = {
        'open': lambda: repo.find_open_dispute(match.id),
        'tournament': lambda: repo.get_open_disputes_for_tournament(
            tournament.id
        )[0],
        'scope': lambda: repo.get_open_disputes_for_scope(
            PARTY_ID, [tournament.id]
        )[0],
        'one': lambda: repo.find_disqualification(disqualification.id),
        'active': lambda: repo.get_active_for_tournament(tournament.id)[0],
    }
    for name, read in reads.items():
        change_elsewhere(name)
        assert read().public_text == name


def test_confirmed_at_is_set_and_cleared(match, orga, player):
    def confirmed_at():
        return tournament_repository.get_match(match.id).confirmed_at

    assert confirmed_at() is None

    before = tournament_repository.get_operation_time()
    tournament_repository.confirm_match(match.id, orga.id)
    db.session.commit()
    first = confirmed_at()
    assert before <= first <= tournament_repository.get_operation_time()

    # A repeated confirm does not move the time, not even by another user.
    tournament_repository.confirm_match(
        match.id, player.id, changed_at=first + timedelta(hours=1)
    )
    db.session.commit()
    assert confirmed_at() == first

    tournament_repository.unconfirm_match(match.id)
    db.session.commit()
    assert confirmed_at() is None

    aware = datetime(2026, 12, 26, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    # A session time zone other than UTC would shift an aware value.
    db.session.execute(text("SET LOCAL TIME ZONE 'Europe/Berlin'"))
    tournament_repository.confirm_match(match.id, orga.id, changed_at=aware)
    db.session.commit()
    assert confirmed_at() == NOW
