"""
tests.integration.services.lan_tournament.test_coin_rebind_paths
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The engine paths that put an eliminated contestant back in bind their
coins again. They refuse that when it overbooks someone, unless an admin
acknowledges it with a reason.
"""

from dataclasses import replace
from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_repository,
    tournament_coin_service as coins,
    tournament_elimination_service,
    tournament_log_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_seeding_service,
    tournament_service,
    tournament_substitute_repository,
    tournament_team_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionSource,
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


NOT_OUT = OutReason.NOT_OUT
COST = 5
ELSEWHERE_COST = 8
# Every user owns 10 coins. Spent in another tournament, 2 are left; the
# cost of this one binds 5 more and leaves -3.
FREE_BEFORE = 2
FREE_AFTER = -3
REFUSED = coins.COIN_OVERBOOK_ACK_REQUIRED_ERROR


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'CoinRebind{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'CoinRebindAdmin{uuid4().hex[:8]}')


@pytest.fixture(scope='module')
def extra(make_user):
    return make_user(f'CoinRebindExtra{uuid4().hex[:8]}')


@pytest.fixture
def world(make_brand, make_party, users, admin, extra):
    """Make a party of its own: coins are settings and accounts per party."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'rebind{suffix}', f'Coin Rebind Brand {suffix}')
    party = make_party(
        brand,
        PartyID(f'lan-party-rebind-{suffix}'),
        f'LAN Party Coin Rebind {suffix}',
    )
    created = []
    yield SimpleNamespace(
        party=party, users=users, admin=admin, extra=extra, created=created
    )
    db.session.rollback()
    for tournament_id in created:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def account_locks(monkeypatch):
    """Record every call that locks coin accounts."""
    calls = []
    original = tournament_coin_repository.lock_accounts_flush

    def spy(party_id, user_ids):
        calls.append((party_id, tuple(user_ids)))
        return original(party_id, user_ids)

    monkeypatch.setattr(tournament_coin_repository, 'lock_accounts_flush', spy)
    return calls


# -------------------------------------------------------------------- #
# helpers


def _tournament(world, label, *, cost=COST, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    result = tournament_service.create_tournament(
        world.party.id,
        f'Rebind {label} {uuid4().hex[:8]}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    world.created.append(tournament.id)
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(coin_cost=cost)
    )
    db.session.commit()
    return tournament_repository.get_tournament(tournament.id, fresh=True)


def _join(tournament, user, snapshot=0, team_id=None):
    participant = TournamentParticipant(
        id=TournamentParticipantID(generate_uuid7()),
        user_id=user.id,
        tournament_id=tournament.id,
        substitute_player=False,
        team_id=team_id,
        created_at=datetime.now(UTC),
        coin_cost_bound=snapshot,
    )
    tournament_repository.create_participant(participant)
    db.session.commit()
    return participant


def _start(world, tournament):
    started = tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, world.admin.id
    )
    assert started.is_ok(), started.unwrap_err()


def _enable(world):
    """Turn coins on; every user owns 10: 9 by default and 1 granted.

    The granting also creates the account rows, so that a lock probe of a
    second connection sees them.
    """
    enabled = coins.set_party_coin_settings(
        world.party.id,
        enabled=True,
        default_coins=9,
        expected_revision=0,
        confirm_overbook=False,
        initiator=world.admin,
    )
    assert enabled.is_ok(), enabled.unwrap_err()
    for user in world.users:
        adjusted = coins.adjust_user_coins(
            world.party.id,
            user.id,
            1,
            expected_adjustment=0,
            reason='granted',
            confirm_overbook=False,
            initiator=world.admin,
        )
        assert adjusted.is_ok(), adjusted.unwrap_err()


def _spend_elsewhere(world, user):
    """Let the user bind coins in another tournament of the party."""
    elsewhere = _tournament(world, 'Elsewhere', cost=ELSEWHERE_COST)
    _join(elsewhere, user, ELSEWHERE_COST)


def _free(world, user):
    return coins.get_balance(world.party.id, user.id).free


def _out_states(tournament):
    return tournament_elimination_service.get_out_states(tournament.id)


def _out(tournament):
    """Return the contestants that are out, with their reasons."""
    return {
        cid: reason
        for cid, reason in _out_states(tournament).items()
        if reason is not NOT_OUT
    }


def _overbook_entries(tournament):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if e.event_type == 'participant-coin-overbooked'
    ]


def _participant(tournament, user):
    """Return the row of the user, a removed one included."""
    (row,) = [
        p
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id, include_removed=True
        )
        if p.user_id == user.id
    ]
    return row


def _marked(tournament):
    """Return the users that are marked as administratively overbooked."""
    return {
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id, include_removed=True
        )
        if p.coin_overbooked_at is not None
    }


def _account_unlocked(world, user):
    """Tell if a connection of its own can lock the user's account row."""
    with db.engine.connect() as connection:
        try:
            connection.execute(
                text(
                    'SELECT 1 FROM lan_tournament_coin_accounts'
                    ' WHERE party_id = :p AND user_id = :u'
                    ' FOR UPDATE NOWAIT'
                ),
                {'p': world.party.id, 'u': user.id},
            )
        except DBAPIError:
            return False
    return True


def _owners(world, tournament):
    by_id = {u.id: u for u in world.users}
    return {
        str(p.id): by_id[p.user_id]
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }


def _play_1v1(match, admin):
    """Confirm the match for its first side; return winner and loser."""
    sides = tournament_match_service.get_contestants_for_match(match.id)
    first, second = (c.participant_id or c.team_id for c in sides)
    confirmed = tournament_match_service.admin_set_and_confirm_match(
        match.id, admin.id, {first: 2, second: 1}
    )
    assert confirmed.is_ok(), confirmed.unwrap_err()
    return first, second


def _round_zero(tournament):
    matches = tournament_repository.get_matches_for_tournament_ordered(
        tournament.id
    )
    return [m for m in matches if m.round == 0]


def _scores(match):
    return {
        c.participant_id or c.team_id: c.score
        for c in tournament_match_service.get_contestants_for_match(match.id)
    }


def _confirmed(match):
    return tournament_repository.get_match(match.id).confirmed_by is not None


def _check_gate(world, w, act, *, trigger, unchanged, changed):
    """Run the path three times: refused, refused for a reason, done.

    `act(**kwargs)` calls the path. `w.victim` is the user it overbooks.
    After a refusal nothing is changed, nothing is marked and the locks
    are released. The acknowledgement marks the user and audits it.
    """
    refused = act()
    assert refused.is_err()
    assert refused.unwrap_err() == REFUSED
    unchanged()
    assert _marked(w.tournament) == set()
    assert _overbook_entries(w.tournament) == []
    assert _account_unlocked(world, w.victim)

    for reason in (None, '   '):
        blank = act(ack_coin_overbook=True, coin_overbook_reason=reason)
        assert blank.is_err()
        assert blank.unwrap_err() == coins.COIN_REASON_REQUIRED_ERROR
        unchanged()
        assert _marked(w.tournament) == set()
        assert _account_unlocked(world, w.victim)

    done = act(
        ack_coin_overbook=True, coin_overbook_reason='  Fixed at the table.  '
    )
    assert done.is_ok(), done.unwrap_err()
    changed()
    assert _marked(w.tournament) == {w.victim.id}
    row = _participant(w.tournament, w.victim)
    assert row.coin_overbooked_by == world.admin.id
    assert row.coin_overbook_reason == 'Fixed at the table.'
    (entry,) = _overbook_entries(w.tournament)
    assert entry.initiator_id == world.admin.id
    assert entry.data == {
        'participant_id': str(row.id),
        'user_id': str(w.victim.id),
        'free_before': FREE_BEFORE,
        'free_after': FREE_AFTER,
        'trigger': trigger,
        'reason': 'Fixed at the table.',
    }
    assert _free(world, w.victim) == FREE_AFTER


# -------------------------------------------------------------------- #
# single elimination: unconfirm and correct


def _se_world(world, *, coins_on=True):
    """Start an eight-player bracket and play both first-round matches.

    The loser of the first match is out and spends coins elsewhere.
    """
    admin = world.admin
    tournament = _tournament(
        world,
        'SE',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    for user in world.users:
        _join(tournament, user)
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(world, tournament)
    first, second = _round_zero(tournament)[:2]
    winner, loser = _play_1v1(first, admin)
    other_winner, other_loser = _play_1v1(second, admin)
    victim = _owners(world, tournament)[str(loser)]
    if coins_on:
        _enable(world)
        _spend_elsewhere(world, victim)
    return SimpleNamespace(
        tournament=tournament,
        match=first,
        other=second,
        winner=winner,
        loser=loser,
        other_winner=other_winner,
        other_loser=other_loser,
        victim=victim,
    )


def _unconfirm(world, w, match=None, **kwargs):
    return tournament_match_service.unconfirm_match(
        (match or w.match).id,
        world.admin.id,
        reason='Wrong result.',
        **kwargs,
    )


def _correct(world, w, match=None, **kwargs):
    match = match or w.match
    first, second = _scores(match)
    return tournament_match_service.correct_match_result(
        match.id,
        world.admin.id,
        reason='Sides swapped.',
        corrected_scores={first: 1, second: 2},
        **kwargs,
    )


def test_unconfirm_match_rebind_gated(world):
    w = _se_world(world)
    assert _out(w.tournament) == {
        str(w.loser): OutReason.BRACKET_LOSS,
        str(w.other_loser): OutReason.BRACKET_LOSS,
    }
    assert _free(world, w.victim) == FREE_BEFORE

    def unchanged():
        assert _confirmed(w.match)
        assert _scores(w.match) == {w.winner: 2, w.loser: 1}
        assert str(w.loser) in _out(w.tournament)
        assert _free(world, w.victim) == FREE_BEFORE

    def changed():
        assert not _confirmed(w.match)
        assert str(w.loser) not in _out(w.tournament)

    _check_gate(
        world,
        w,
        lambda **kw: _unconfirm(world, w, **kw),
        trigger='unconfirm_match',
        unchanged=unchanged,
        changed=changed,
    )


def test_unconfirm_match_without_an_overbooking_needs_no_acknowledgement(
    world,
):
    w = _se_world(world)

    # The other loser spent nothing elsewhere: 5 of 10 are bound again.
    result = _unconfirm(world, w, w.other)

    assert result.is_ok(), result.unwrap_err()
    assert not _confirmed(w.other)
    assert str(w.other_loser) not in _out(w.tournament)
    assert _marked(w.tournament) == set()
    assert _overbook_entries(w.tournament) == []


def test_correct_match_result_rebind_gated(world):
    w = _se_world(world)

    def unchanged():
        assert _confirmed(w.match)
        assert _scores(w.match) == {w.winner: 2, w.loser: 1}
        assert str(w.loser) in _out(w.tournament)
        assert _free(world, w.victim) == FREE_BEFORE

    def changed():
        assert _confirmed(w.match)
        assert _scores(w.match) == {w.winner: 1, w.loser: 2}
        assert _out(w.tournament)[str(w.winner)] is OutReason.BRACKET_LOSS
        assert str(w.loser) not in _out(w.tournament)

    _check_gate(
        world,
        w,
        lambda **kw: _correct(world, w, **kw),
        trigger='correct_match_result',
        unchanged=unchanged,
        changed=changed,
    )


def test_correct_match_result_without_an_overbooking_needs_no_acknowledgement(
    world,
):
    w = _se_world(world)

    result = _correct(world, w, w.other)

    assert result.is_ok(), result.unwrap_err()
    assert _scores(w.other) == {w.other_winner: 1, w.other_loser: 2}
    assert _marked(w.tournament) == set()
    assert _overbook_entries(w.tournament) == []


# -------------------------------------------------------------------- #
# playoffs: unrelease and regeneration


def _playoff_world(world, *, coins_on=True):
    """Release the playoffs of two groups; four contestants are left out.

    One of them spends coins elsewhere.
    """
    admin = world.admin
    tournament = _tournament(
        world,
        'Playoffs',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    for user in world.users:
        _join(tournament, user)
    generated = tournament_match_service.generate_round_robin_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(world, tournament)
    _play_groups(tournament, admin)
    _release(tournament, admin)
    left_out = _out(tournament)
    assert len(left_out) == 4
    assert set(left_out.values()) == {OutReason.NOT_QUALIFIED}
    victim = _owners(world, tournament)[min(left_out, key=str)]
    if coins_on:
        _enable(world)
        _spend_elsewhere(world, victim)
    return SimpleNamespace(
        tournament=tournament, left_out=left_out, victim=victim
    )


def _play_groups(tournament, admin):
    """Play every group match; the lower ID always wins."""
    matches = tournament_repository.get_matches_for_tournament(tournament.id)
    sides = tournament_repository.get_contestants_for_tournament(tournament.id)
    members: dict[int, list] = {}
    for match in matches:
        members.setdefault(match.group_order, []).extend(
            c.participant_id for c in sides[match.id]
        )
    for match in matches:
        group_top = min(members[match.group_order], key=str)
        ids = [c.participant_id for c in sides[match.id]]
        low, high = sorted(ids, key=str)
        margin = 10 if match.group_order == 0 and low == group_top else 1
        confirmed = tournament_match_service.admin_set_and_confirm_match(
            match.id, admin.id, {low: margin, high: 0}
        )
        assert confirmed.is_ok(), confirmed.unwrap_err()


def _release(tournament, admin):
    board = tournament_seeding_service.ensure_playoff_draft(
        tournament.id
    ).unwrap()
    released = tournament_qualification_service.release_playoffs(
        tournament.id, expected_version=board.version, initiator_id=admin.id
    )
    assert released.is_ok(), released.unwrap_err()


def _phase_two(tournament):
    return [
        m
        for m in tournament_repository.get_matches_for_tournament(tournament.id)
        if m.phase == 2
    ]


def _unrelease(world, w, **kwargs):
    return tournament_qualification_service.unrelease_playoffs(
        w.tournament.id,
        reason='The seeding was wrong.',
        initiator_id=world.admin.id,
        **kwargs,
    )


def test_unrelease_playoffs_rebind_gated(world):
    w = _playoff_world(world)
    assert _free(world, w.victim) == FREE_BEFORE

    def unchanged():
        released = tournament_repository.get_tournament(
            w.tournament.id, fresh=True
        )
        assert released.playoff_released_at is not None
        assert _phase_two(w.tournament)
        assert _out(w.tournament) == w.left_out
        assert _free(world, w.victim) == FREE_BEFORE

    def changed():
        unreleased = tournament_repository.get_tournament(
            w.tournament.id, fresh=True
        )
        assert unreleased.playoff_released_at is None
        assert not _phase_two(w.tournament)
        assert _out(w.tournament) == {}

    _check_gate(
        world,
        w,
        lambda **kw: _unrelease(world, w, **kw),
        trigger='unrelease_playoffs',
        unchanged=unchanged,
        changed=changed,
    )


def test_unrelease_playoffs_without_an_overbooking_needs_no_acknowledgement(
    world,
):
    w = _playoff_world(world, coins_on=False)
    _enable(world)

    result = _unrelease(world, w)

    assert result.is_ok(), result.unwrap_err()
    assert _out(w.tournament) == {}
    assert _marked(w.tournament) == set()
    assert _overbook_entries(w.tournament) == []


def _replacement_world(world, *, spend=True):
    """Release the playoffs, remove a qualifier and re-seed.

    The next-ranked contestant, who the release left out, is a qualifier
    now: regenerating the playoffs takes them back in. With `spend` they
    bind coins in another tournament.
    """
    w = _playoff_world(world, coins_on=False)
    admin = world.admin
    owners = _owners(world, w.tournament)
    qualifiers = {
        q.contestant_id
        for q in tournament_qualification_service.get_qualification(
            w.tournament.id
        )
        .unwrap()
        .qualifiers
    }
    removed = tournament_participant_service.admin_remove_participant(
        w.tournament.id, sorted(qualifiers)[0], initiator=admin
    )
    assert removed.is_ok(), removed.unwrap_err()
    target = tournament_seeding_service.PLAYOFF_TARGET
    board = tournament_seeding_service.get_board(
        w.tournament.id, target
    ).unwrap()
    assert board.stale
    reseeded = tournament_seeding_service.apply_action(
        w.tournament.id,
        target,
        tournament_seeding_service.ReseedKeepTiers(),
        expected_version=board.version,
        initiator_id=admin.id,
    ).unwrap()
    (replacement,) = set(reseeded.state.roster) - qualifiers
    assert replacement in w.left_out
    victim = owners[replacement]
    _enable(world)
    if spend:
        _spend_elsewhere(world, victim)
    return SimpleNamespace(
        tournament=w.tournament,
        left_out=w.left_out,
        replacement=replacement,
        victim=victim,
        target=target,
        version=reseeded.version,
    )


def _regenerate(world, w, **kwargs):
    return tournament_seeding_service.generate_from_seeding(
        w.tournament.id,
        w.target,
        expected_version=w.version,
        initiator_id=world.admin.id,
        **kwargs,
    )


def _phase_two_ids(tournament):
    return {m.id for m in _phase_two(tournament)}


def test_playoff_regeneration_after_qualifier_removal_out_states(world):
    w = _replacement_world(world)
    assert _free(world, w.victim) == FREE_BEFORE
    assert w.replacement in _out(w.tournament)
    phase_two = _phase_two_ids(w.tournament)
    left_out = set(w.left_out) - {w.replacement}

    # The regeneration puts the replacement back in and binds their coins
    # again: 5 more on top of the 8 spent elsewhere.
    def unchanged():
        assert _phase_two_ids(w.tournament) == phase_two
        assert w.replacement in _out(w.tournament)
        assert _free(world, w.victim) == FREE_BEFORE

    def changed():
        assert _phase_two_ids(w.tournament) != phase_two
        assert w.replacement not in _out(w.tournament)
        # The others the release left out stay out.
        assert set(_out(w.tournament)) == left_out

    _check_gate(
        world,
        w,
        lambda **kw: _regenerate(world, w, **kw),
        trigger='generate_from_seeding',
        unchanged=unchanged,
        changed=changed,
    )


def test_playoff_regeneration_without_an_overbooking_needs_no_acknowledgement(
    world,
):
    w = _replacement_world(world, spend=False)

    # The replacement spent nothing elsewhere: 5 of 10 are bound again.
    result = _regenerate(world, w)

    assert result.is_ok(), result.unwrap_err()
    assert w.replacement not in _out(w.tournament)
    assert _marked(w.tournament) == set()
    assert _overbook_entries(w.tournament) == []


def test_initial_and_ffa_round_generation_take_no_coin_lock(
    world, account_locks
):
    ffa = _ffa_world(world)
    initial = _tournament(
        world,
        'Initial',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    for user in world.users:
        _join(initial, user)
    board = tournament_seeding_service.get_board(initial.id).unwrap()
    account_locks.clear()

    generated = tournament_seeding_service.generate_from_seeding(
        initial.id, expected_version=board.version, initiator_id=world.admin.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    assert account_locks == []

    # The next lobby round keeps the cut of the earlier one.
    cut = _out(ffa.tournament)
    target = tournament_seeding_service.prepare_ffa_round_draft(
        ffa.tournament.id, initiator_id=world.admin.id
    ).unwrap()
    board = tournament_seeding_service.get_board(
        ffa.tournament.id, target
    ).unwrap()
    account_locks.clear()
    generated = tournament_seeding_service.generate_from_seeding(
        ffa.tournament.id,
        target,
        expected_version=board.version,
        initiator_id=world.admin.id,
    )
    assert generated.is_ok(), generated.unwrap_err()
    assert account_locks == []
    assert _out(ffa.tournament) == cut


# -------------------------------------------------------------------- #
# free-for-all: withdraw a tie decision


def _ffa_world(world, *, coins_on=True, teams=False, held=False):
    """Start two lobbies of four that cut at 3 and decide both ties.

    Places 3 and 4 tie in each lobby, and the fourth place is cut. The cut
    contestant of the first lobby spends coins elsewhere. With `teams`
    every user leads a team of one, and the teams play. With `held` that
    user is also the original of a substitution (teams only).
    """
    admin = world.admin
    settings = {}
    if teams:
        settings = {
            'contestant_type': ContestantType.TEAM,
            'min_players_in_team': 1,
            'max_players_in_team': 2,
        }
    tournament = _tournament(
        world,
        'FFA',
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=16,
        group_size_min=2,
        group_size_max=6,
        advancement_count=3,
        point_table=[3, 2, 1, 1],
        **settings,
    )
    contestant_owner = {}
    for user in world.users:
        row = _join(tournament, user)
        if teams:
            team, _ = tournament_team_service.create_team(
                tournament.id, f'RebindFfaTeam{uuid4().hex[:8]}', user.id
            ).unwrap()
            contestant_owner[str(team.id)] = user
        else:
            contestant_owner[str(row.id)] = user
    generated = tournament_match_service.generate_ffa_round(
        tournament.id, initiator_id=admin.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(world, tournament)
    lobbies = sorted(
        tournament_repository.get_matches_for_tournament(tournament.id),
        key=lambda m: m.group_order or 0,
    )
    assert len(lobbies) == 2
    tied = []
    for lobby in lobbies:
        sides = tournament_match_service.get_contestants_for_match(lobby.id)
        members = sorted(str(c.participant_id or c.team_id) for c in sides)
        placed = tournament_match_service.set_ffa_placements(
            lobby.id, {cid: i + 1 for i, cid in enumerate(members)}
        )
        assert placed.is_ok(), placed.unwrap_err()
        confirmed = tournament_match_service.confirm_ffa_match(
            lobby.id, admin.id
        )
        assert confirmed.is_ok(), confirmed.unwrap_err()
        tied.append(members[2:])
    for lobby, members in zip(lobbies, tied, strict=True):
        saved = tournament_qualification_service.save_decision(
            tournament.id,
            tournament_match_service.ffa_lobby_scope(lobby),
            members,
            reason='Decided at the table.',
            initiator_id=admin.id,
        )
        assert saved.is_ok(), saved.unwrap_err()
    cut = {members[1] for members in tied}
    assert _out(tournament) == dict.fromkeys(cut, OutReason.FFA_CUT)
    victim = contestant_owner[tied[0][1]]
    if held:
        _hold_the_original(world, tournament, UUID(tied[0][1]), victim)
    if coins_on:
        _enable(world)
        _spend_elsewhere(world, victim)
    return SimpleNamespace(
        tournament=tournament,
        lobbies=lobbies,
        tied=tied,
        cut=cut,
        victim=victim,
    )


def _withdraw(world, w, lobby=0, **kwargs):
    return tournament_qualification_service.withdraw_decision(
        w.tournament.id,
        tournament_match_service.ffa_lobby_scope(w.lobbies[lobby]),
        contestant_ids=w.tied[lobby],
        reason='Withdrawn at the table.',
        initiator_id=world.admin.id,
        **kwargs,
    )


def _check_withdraw_gate(world, *, teams):
    w = _ffa_world(world, teams=teams)
    first_cut, second_cut = w.tied[0][1], w.tied[1][1]
    assert _free(world, w.victim) == FREE_BEFORE

    def unchanged():
        assert _out(w.tournament) == dict.fromkeys(w.cut, OutReason.FFA_CUT)
        assert _free(world, w.victim) == FREE_BEFORE

    def changed():
        assert _out(w.tournament) == {second_cut: OutReason.FFA_CUT}

    _check_gate(
        world,
        w,
        lambda **kw: _withdraw(world, w, **kw),
        trigger='withdraw_decision',
        unchanged=unchanged,
        changed=changed,
    )
    assert first_cut not in _out(w.tournament)


def test_withdraw_ffa_decision_rebind_gated(world):
    _check_withdraw_gate(world, teams=False)


def test_withdraw_ffa_decision_of_teams_rebind_gated(world):
    _check_withdraw_gate(world, teams=True)


def test_withdraw_ffa_decision_leaves_a_substituted_player_alone(world):
    w = _ffa_world(world, teams=True, held=True)

    result = _withdraw(world, w)

    assert result.is_ok(), result.unwrap_err()
    assert w.tied[0][1] not in _out(w.tournament)
    assert _free(world, w.victim) == FREE_BEFORE


def test_withdraw_ffa_decision_without_an_overbooking_needs_no_acknowledgement(
    world,
):
    w = _ffa_world(world)

    # The cut contestant of the second lobby spent nothing elsewhere.
    result = _withdraw(world, w, 1)

    assert result.is_ok(), result.unwrap_err()
    assert _out(w.tournament) == {w.tied[0][1]: OutReason.FFA_CUT}
    assert _marked(w.tournament) == set()
    assert _overbook_entries(w.tournament) == []


# -------------------------------------------------------------------- #
# teams: add a member, delete a team


def _team_world(world, *, teams=4, size=2):
    """Register the users, make the teams and start the bracket."""
    tournament = _tournament(
        world,
        'Teams',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    rows = [_join(tournament, user) for user in world.users]
    made = []
    for i in range(teams):
        group = rows[i * size : (i + 1) * size]
        team, _ = tournament_team_service.create_team(
            tournament.id,
            f'RebindTeam{uuid4().hex[:8]}',
            world.users[i * size].id,
        ).unwrap()
        for member in group[1:]:
            tournament_repository.update_participant(
                replace(member, team_id=team.id)
            )
        made.append(team)
    db.session.commit()
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    return tournament, made


def _roster_world(world, *, started=True, coins_on=True):
    """Take a member off a team of a running tournament.

    The member has no team, so they are out and their coins are free.
    Before the start they are registered and hold their coins.
    """
    tournament, teams = _team_world(world)
    if started:
        _start(world, tournament)
    team = teams[0]
    user = world.users[1]
    removed = tournament_team_service.remove_team_member(
        team.id, user.id, initiator_id=world.admin.id
    )
    assert removed.is_ok(), removed.unwrap_err()
    if not started:
        # The removal signed the member off; an orga adds them without a team.
        added = tournament_participant_service.admin_add_participant(
            tournament.id, user.id
        )
        assert added.is_ok(), added.unwrap_err()
    if coins_on:
        _enable(world)
        _spend_elsewhere(world, user)
    return SimpleNamespace(tournament=tournament, team=team, victim=user)


def _add_member(world, w, **kwargs):
    return tournament_team_service.admin_add_member(
        w.team.id, w.victim.id, initiator_id=world.admin.id, **kwargs
    )


def test_add_member_mid_tournament_rebind_gated(world):
    w = _roster_world(world)
    assert _participant(w.tournament, w.victim).team_id is None
    assert _free(world, w.victim) == FREE_BEFORE

    def unchanged():
        assert _participant(w.tournament, w.victim).team_id is None
        assert _free(world, w.victim) == FREE_BEFORE

    def changed():
        assert _participant(w.tournament, w.victim).team_id == w.team.id

    _check_gate(
        world,
        w,
        lambda **kw: _add_member(world, w, **kw),
        trigger='admin_add_member',
        unchanged=unchanged,
        changed=changed,
    )


def test_add_member_without_an_initiator_cannot_acknowledge(world):
    w = _roster_world(world)

    result = tournament_team_service.admin_add_member(
        w.team.id,
        w.victim.id,
        ack_coin_overbook=True,
        coin_overbook_reason='Fixed at the table.',
    )

    assert result.is_err()
    assert result.unwrap_err() == REFUSED
    assert _participant(w.tournament, w.victim).team_id is None
    assert _marked(w.tournament) == set()


def test_add_member_before_the_start_takes_no_coin_lock(world, account_locks):
    w = _roster_world(world, started=False)
    account_locks.clear()

    # Nobody is out before the start: the teamless member held their coins.
    result = _add_member(world, w)

    assert result.is_ok(), result.unwrap_err()
    assert _participant(w.tournament, w.victim).team_id == w.team.id
    assert account_locks == []
    assert _marked(w.tournament) == set()


def _hold_the_original(world, tournament, team_id, original):
    """Substitute the original: their removed row stays bound to the team."""
    substitute = world.extra
    original_row = _participant(tournament, original)
    substitute_row = _join(tournament, substitute, team_id=team_id)
    substitution = tournament_substitute_repository.create_substitution_flush(
        tournament_id=tournament.id,
        team_id=team_id,
        outgoing_participant_id=original_row.id,
        outgoing_user_id=original.id,
        outgoing_was_captain=False,
        candidate_user_id=substitute.id,
        source=SubstitutionSource.REQUEST,
        requested_by=original.id,
        requested_at=datetime.now(UTC),
    )
    assert tournament_substitute_repository.transition_status_flush(
        substitution.id,
        expected=SubstitutionStatus.REQUESTED,
        new=SubstitutionStatus.ACTIVE,
        substitute_participant_id=substitute_row.id,
    )
    tournament_repository.soft_delete_participants_by_ids(
        {original_row.id}, datetime.now(UTC)
    )
    db.session.commit()


def _delete_team_world(world, *, coins_on=True, held=False):
    """Start a bracket of eight teams and play the first match.

    The loser is out and spends coins elsewhere; the winner's team is the
    one to delete. The other first-round match is played too. With `held`
    the loser is the original of a substitution: a new member plays for
    the team and the loser's removed row stays held.
    """
    tournament, teams = _team_world(world, teams=8, size=1)
    _start(world, tournament)
    first, second = _round_zero(tournament)[:2]
    winner, loser = _play_1v1(first, world.admin)
    other_winner, other_loser = _play_1v1(second, world.admin)
    by_team = {t.id: u for t, u in zip(teams, world.users, strict=True)}
    victim = by_team[loser]
    if held:
        _hold_the_original(world, tournament, loser, victim)
    if coins_on:
        _enable(world)
        _spend_elsewhere(world, victim)
    return SimpleNamespace(
        tournament=tournament,
        match=first,
        winner=winner,
        loser=loser,
        other_winner=other_winner,
        other_loser=other_loser,
        victim=victim,
    )


def _delete_team(world, w, team_id=None, **kwargs):
    return tournament_team_service.delete_team(
        team_id or w.winner, initiator_id=world.admin.id, **kwargs
    )


def _delete_team_checks(world, w):
    def unchanged():
        assert tournament_repository.find_team(w.winner) is not None
        assert _scores(w.match) == {w.winner: 2, w.loser: 1}
        assert _out(w.tournament)[str(w.loser)] is OutReason.BRACKET_LOSS
        assert _free(world, w.victim) == FREE_BEFORE

    def changed():
        assert tournament_repository.find_team(w.winner) is None
        assert _scores(w.match) == {w.loser: 1}
        assert str(w.loser) not in _out(w.tournament)

    return unchanged, changed


def test_delete_team_mid_tournament_out_states(world):
    w = _delete_team_world(world)
    assert _out(w.tournament) == {
        str(w.loser): OutReason.BRACKET_LOSS,
        str(w.other_loser): OutReason.BRACKET_LOSS,
    }

    # Deleting the winner leaves the opponent's match without a winner:
    # the loss is gone, so the opponent is back in and binds coins again.
    unchanged, changed = _delete_team_checks(world, w)
    _check_gate(
        world,
        w,
        lambda **kw: _delete_team(world, w, **kw),
        trigger='delete_team',
        unchanged=unchanged,
        changed=changed,
    )


@pytest.mark.parametrize('change', [_delete_team, _correct])
def test_reinstated_team_leaves_a_substituted_player_alone(world, change):
    w = _delete_team_world(world, held=True)
    assert _participant(w.tournament, w.victim).removed_at is not None

    result = change(world, w)

    assert result.is_ok(), result.unwrap_err()
    assert str(w.loser) not in _out(w.tournament)
    assert _free(world, w.victim) == FREE_BEFORE


def test_delete_team_without_an_overbooking_needs_no_acknowledgement(world):
    w = _delete_team_world(world)

    # The other loser spent nothing elsewhere: 5 of 10 are bound again.
    result = _delete_team(world, w, w.other_winner)

    assert result.is_ok(), result.unwrap_err()
    assert str(w.other_loser) not in _out(w.tournament)
    assert _marked(w.tournament) == set()
    assert _overbook_entries(w.tournament) == []


# -------------------------------------------------------------------- #
# coins disabled


def _unconfirm_path(world):
    w = _se_world(world, coins_on=False)
    return lambda: _unconfirm(world, w)


def _correct_path(world):
    w = _se_world(world, coins_on=False)
    return lambda: _correct(world, w)


def _unrelease_path(world):
    w = _playoff_world(world, coins_on=False)
    return lambda: _unrelease(world, w)


def _withdraw_path(world):
    w = _ffa_world(world, coins_on=False)
    return lambda: _withdraw(world, w)


def _add_member_path(world):
    w = _roster_world(world, coins_on=False)
    return lambda: _add_member(world, w)


def _delete_team_path(world):
    w = _delete_team_world(world, coins_on=False)
    return lambda: _delete_team(world, w)


@pytest.mark.parametrize(
    'prepare',
    [
        _unconfirm_path,
        _correct_path,
        _unrelease_path,
        _withdraw_path,
        _add_member_path,
        _delete_team_path,
    ],
)
def test_rebind_paths_take_no_coin_lock_while_coins_are_disabled(
    world, account_locks, prepare
):
    act = prepare(world)
    account_locks.clear()

    result = act()

    assert result.is_ok(), result.unwrap_err()
    assert not coins.is_enabled(world.party.id)
    assert account_locks == []
