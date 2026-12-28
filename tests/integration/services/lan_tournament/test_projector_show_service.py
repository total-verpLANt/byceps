"""
tests.integration.services.lan_tournament.test_projector_show_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, UTC
from unittest.mock import patch
from uuid import UUID

from flask_babel import force_locale
import pytest
from sqlalchemy import event, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from byceps.database import db
from byceps.services.lan_tournament import (
    projector_pages,
    tournament_dispute_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_projector_repository,
    tournament_projector_show_service as show,
    tournament_qualification_service,
    tournament_repository,
    tournament_score_service,
    tournament_seeding_service,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.match_readiness import MatchSide
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.projector_screen import (
    ProjectorScreen,
    ProjectorScreenID,
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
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


@pytest.fixture(scope='module')
def brand(make_brand, admin_app):
    return make_brand('projectorshowbrand', 'Projector Show Brand')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'ShowUser{i:02d}') for i in range(16)]


@pytest.fixture(scope='module')
def admin(users):
    return users[0]


@pytest.fixture
def make_show_party(make_party, brand):
    def _wrapper():
        party_id = PartyID(f'show-{generate_uuid7().hex}')
        return make_party(brand, party_id, f'Show {party_id}')

    return _wrapper


@pytest.fixture
def party(make_show_party):
    return make_show_party()


@pytest.fixture(autouse=True)
def _english():
    # There is no request, so the app's locale selector has no user.
    with force_locale('en'):
        yield
    db.session.rollback()


# -------------------------------------------------------------------- #
# set-up


def _tournament(party, users, name, *, size=4, **args):
    args.setdefault('game_format', GameFormat.ONE_V_ONE)
    args.setdefault('elimination_mode', EliminationMode.SINGLE_ELIMINATION)
    args.setdefault('tournament_status', TournamentStatus.REGISTRATION_CLOSED)
    tournament, _ = tournament_service.create_tournament(
        party.id,
        f'{name} {generate_uuid7().hex[-10:]}',
        contestant_type=ContestantType.SOLO,
        **args,
    ).unwrap()
    for user in users[:size]:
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


def _start(tournament, admin):
    board = tournament_seeding_service.get_board(
        tournament.id, initiator_id=admin.id
    ).unwrap()
    tournament_seeding_service.generate_from_seeding(
        tournament.id, expected_version=board.version, initiator_id=admin.id
    ).unwrap()
    _set_status(tournament, admin, TournamentStatus.ONGOING)


def _set_status(tournament, admin, status):
    tournament_service.change_status(tournament.id, status, admin.id).unwrap()


def _running(party, users, admin, name, **args):
    tournament = _tournament(party, users, name, **args)
    _start(tournament, admin)
    return tournament


def _force_status(tournament, status):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status=status.name)
    )
    db.session.commit()


def _open_matches(tournament):
    result = []
    for match in tournament_repository.get_matches_for_tournament(
        tournament.id
    ):
        contestants = tournament_repository.get_contestants_for_match(match.id)
        if match.confirmed_by is None and len(contestants) >= 2:
            result.append((match, contestants))
    return result


def _confirm(match, contestants, admin):
    # The lower ID wins. The margin differs per group, so that no two
    # group winners tie for a seed.
    ordered = sorted(str(c.participant_id) for c in contestants)
    tournament_match_service.admin_set_and_confirm_match(
        match.id,
        admin.id,
        {UUID(ordered[0]): 2 + (match.group_order or 0), UUID(ordered[1]): 1},
    ).unwrap()


def _play_all(tournament, admin):
    for _ in range(10):
        ready = _open_matches(tournament)
        if not ready:
            return
        for match, contestants in ready:
            _confirm(match, contestants, admin)


def _play_lobby(tournament, admin):
    ((match, contestants),) = _open_matches(tournament)
    order = sorted(str(c.participant_id) for c in contestants)
    tournament_match_service.set_ffa_placements(
        match.id, {cid: i + 1 for i, cid in enumerate(order)}
    ).unwrap()
    tournament_match_service.confirm_ffa_match(match.id, admin.id).unwrap()


def _ffa(party, users, admin, name, *, size=4):
    return _running(
        party,
        users,
        admin,
        name,
        size=size,
        game_format=GameFormat.FREE_FOR_ALL,
        point_table=[5, 3, 2, 1],
        group_size_min=2,
        group_size_max=4,
        advancement_count=1,
    )


def _highscore(party, users, name, *, size=4, scored=True):
    tournament = _tournament(
        party,
        users,
        name,
        size=size,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        tournament_status=TournamentStatus.ONGOING,
    )
    participants = tournament_repository.get_participants_for_tournament(
        tournament.id
    )
    for points, participant in enumerate(
        participants if scored else (), start=1
    ):
        tournament_score_service.submit_score(
            tournament.id, points * 100, participant_id=participant.id
        ).unwrap()
    return tournament


def _upcoming(party, users, name, *, hours=1):
    return _tournament(
        party,
        users,
        name,
        size=2,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        start_time=datetime.now(UTC) + timedelta(hours=hours),
        max_players=4,
    )


def _screen(party, **settings):
    now = datetime.now(UTC)
    return ProjectorScreen(
        id=ProjectorScreenID(generate_uuid7()),
        party_id=party.id,
        slug='halle',
        name='Halle',
        settings=ScreenSettings(**settings),
        revision=1,
        created_at=now,
        updated_at=now,
        updated_by=generate_uuid7(),
    )


def _build(party, *, now=None, **settings):
    db.session.rollback()
    return show.build_pages(
        _screen(party, **settings), now or datetime.now(UTC)
    )


def _of_kind(pages, kind):
    return [page for page in pages if page.kind == kind]


def _screen_name(users, participant_id):
    participant = tournament_participant_service.find_participant(
        participant_id
    )
    return next(u.screen_name for u in users if u.id == participant.user_id)


def _winner_name(users, tournament):
    found = tournament_repository.get_tournament(tournament.id)
    assert found.tournament_status is TournamentStatus.COMPLETED
    return _screen_name(users, found.winner_participant_id)


@contextmanager
def _statements():
    recorded = []

    def record(conn, cursor, statement, parameters, context, executemany):
        recorded.append(statement)

    event.listen(Engine, 'before_cursor_execute', record)
    try:
        yield recorded
    finally:
        event.remove(Engine, 'before_cursor_execute', record)


# -------------------------------------------------------------------- #
# what is shown


def test_drafts_and_other_parties_never_appear(
    party, make_show_party, users, admin
):
    other_party = make_show_party()
    shown = _running(party, users, admin, 'Shown')
    draft = _running(party, users, admin, 'Draft')
    _confirm(*_open_matches(draft)[0], admin)
    _force_status(draft, TournamentStatus.DRAFT)
    cancelled = _running(party, users, admin, 'Cancelled')
    _set_status(cancelled, admin, TournamentStatus.CANCELLED)
    foreign = _running(other_party, users, admin, 'Foreign')
    _confirm(*_open_matches(foreign)[0], admin)
    foreign_done = _running(other_party, users, admin, 'ForeignDone')
    _play_all(foreign_done, admin)
    hidden_upcoming = _upcoming(party, users, 'DraftStart')
    _force_status(hidden_upcoming, TournamentStatus.DRAFT)
    hidden = [draft, cancelled, foreign, foreign_done, hidden_upcoming]

    pages = _build(party)

    assert {p.kind for p in pages} == {'now', 'bracket'}
    assert shown.name in repr(pages)
    for tournament in hidden:
        assert tournament.name not in repr(pages)
    matches_only = _build(party, mode=ScreenMode.MATCHES)
    assert shown.name in repr(matches_only)
    for tournament in hidden:
        assert tournament.name not in repr(matches_only)
        single = _build(
            party,
            mode=ScreenMode.BRACKET,
            bracket_tournament_id=tournament.id,
        )
        assert [p.kind for p in single] == ['idle']
        assert tournament.name not in repr(single)


def test_selection_limits_every_view(party, users, admin):
    def make_set(prefix):
        running = _running(party, users, admin, f'{prefix}Run')
        _confirm(*_open_matches(running)[0], admin)
        done = _running(party, users, admin, f'{prefix}Done')
        _play_all(done, admin)
        upcoming = _upcoming(party, users, f'{prefix}Next')
        return running, done, upcoming

    chosen = make_set('Chosen')
    left_out = make_set('LeftOut')

    pages = _build(party, tournament_ids=tuple(t.id for t in chosen))

    kinds = {p.kind for p in pages}
    assert kinds == {'now', 'results', 'starts', 'winners', 'bracket'}
    running, done, upcoming = chosen
    for kind, tournament in (
        ('now', running),
        ('results', running),
        ('starts', upcoming),
        ('winners', done),
        ('bracket', running),
    ):
        assert tournament.name in repr(_of_kind(pages, kind)), kind
    for tournament in left_out:
        assert tournament.name not in repr(pages)

    everything = repr(_build(party))
    for tournament in chosen + left_out:
        assert tournament.name in everything


def test_bracket_mode_ignores_the_selection_of_the_show(party, users, admin):
    chosen = _running(party, users, admin, 'Selected')
    other = _running(party, users, admin, 'Bracketed')

    pages = _build(
        party,
        mode=ScreenMode.BRACKET,
        tournament_ids=(chosen.id,),
        bracket_tournament_id=other.id,
    )

    assert [p.kind for p in pages] == ['bracket']
    assert pages[0].title == other.name


def test_completed_bracket_stays_on_a_bracket_screen(party, users, admin):
    done = _running(party, users, admin, 'Finished')
    _play_all(done, admin)

    pages = _build(
        party, mode=ScreenMode.BRACKET, bracket_tournament_id=done.id
    )

    assert [p.kind for p in pages] == ['bracket']


def test_both_ready_and_removed_names(party, users, admin):
    tournament = _running(party, users, admin, 'Ready')
    (first, contestants), (second, others) = _open_matches(tournament)
    for side, contestant in zip(MatchSide, contestants, strict=True):
        match = tournament_repository.find_match(first.id)
        participant = tournament_participant_service.find_participant(
            contestant.participant_id
        )
        tournament_match_service.claim_ready(
            first.id,
            side,
            participant.user_id,
            expected_pairing_generation=match.pairing_generation,
            expected_readiness_revision=match.readiness_revision,
        ).unwrap()
        db.session.commit()
    _confirm(second, others, admin)
    loser = max(str(c.participant_id) for c in others)
    removed_name = _screen_name(users, TournamentParticipantID(UUID(loser)))
    db.session.execute(
        db.text(
            'UPDATE lan_tournament_participants SET removed_at = now() '
            'WHERE id = :id'
        ),
        {'id': loser},
    )
    db.session.commit()

    pages = _build(party, views=(ScreenView.NOW, ScreenView.RESULTS))

    (match,) = _of_kind(pages, 'now')[0].body
    assert match.both_ready
    (row,) = _of_kind(pages, 'results')[0].body
    assert removed_name in (row.left, row.right)


@pytest.mark.parametrize('kind', ['bracket', 'ffa'])
def test_automatic_ending_shows_the_winner(party, users, admin, kind):
    if kind == 'bracket':
        tournament = _running(party, users, admin, 'Auto')
        _play_all(tournament, admin)
    else:
        tournament = _ffa(party, users, admin, 'AutoFfa')
        _play_lobby(tournament, admin)
    winner = _winner_name(users, tournament)
    # The premise: an automatic ending writes no log entry of its own.
    assert (
        tournament_projector_repository.get_completion_log_times(
            [tournament.id]
        )
        == {}
    )

    pages = _build(party, views=(ScreenView.WINNERS,))

    (page,) = pages
    assert page.key == f'winners:{tournament.id}'
    assert page.body.first == winner
    assert page.body.second is not None
    assert page.body.entrants == 4


def test_highscore_ending_uses_the_log(party, users, admin):
    tournament = _highscore(party, users, 'Highscore')
    _set_status(tournament, admin, TournamentStatus.COMPLETED)
    ended = tournament_projector_repository.get_completion_log_times(
        [tournament.id]
    )[tournament.id]
    settings = {'views': (ScreenView.WINNERS,)}

    # Ending a highscore by hand stores no champion; the leaderboard counts.
    entries = tournament_score_service.get_leaderboard(tournament.id).unwrap()
    best = [e.participant_id for e in entries]
    (page,) = _build(
        party, now=ended + timedelta(hours=11, minutes=59), **settings
    )
    (later,) = _build(
        party, now=ended + timedelta(hours=12, minutes=1), **settings
    )

    assert [page.body.first, page.body.second, page.body.third] == [
        _screen_name(users, participant_id) for participant_id in best[:3]
    ]
    assert later.kind == 'idle'

    with patch.object(
        tournament_service,
        'get_disqualified_contestant_ids',
        return_value={str(best[0])},
    ):
        (page,) = _build(party, now=ended, **settings)

    assert [page.body.first, page.body.second, page.body.third] == [
        _screen_name(users, participant_id) for participant_id in best[1:4]
    ]


def test_highscore_without_scores_has_no_winners(party, users, admin):
    tournament = _highscore(party, users, 'Empty highscore', scored=False)
    _set_status(tournament, admin, TournamentStatus.COMPLETED)

    (page,) = _build(party, views=(ScreenView.WINNERS,))

    assert page.kind == 'idle'


def _confirm_and_dispute(match, contestants):
    """Let the winner confirm the match and the loser dispute it."""
    winner, loser = (
        tournament_participant_service.find_participant(c.participant_id)
        for c in sorted(contestants, key=lambda c: str(c.participant_id))
    )
    tournament_match_service.admin_set_and_confirm_match(
        match.id,
        winner.user_id,
        {winner.id: 2, loser.id: 1},
    ).unwrap()
    db.session.rollback()
    tournament_dispute_service.send_dispute(
        match.id, loser.user_id, 'Wrong score.'
    ).unwrap()


def _uphold(match, admin):
    db.session.rollback()
    tournament_dispute_service.uphold_result(
        match.id, admin.id, 'It stands.'
    ).unwrap()


def test_disputed_semifinal_takes_the_final_off_the_board(party, users, admin):
    tournament = _running(party, users, admin, 'Locked')
    first, second = _open_matches(tournament)
    _confirm(*second, admin)
    _confirm_and_dispute(*first)

    def shown():
        now = _build(party, mode=ScreenMode.MATCHES)
        (tree,) = _build(
            party,
            mode=ScreenMode.BRACKET,
            bracket_tournament_id=tournament.id,
        )
        return (
            [len(p.body) for p in _of_kind(now, 'now')],
            tree.body[-1].matches[0].live,
        )

    assert shown() == ([], False)

    _uphold(first[0], admin)

    # The final and the match for third place.
    assert shown() == ([2], True)


def test_no_winners_while_a_dispute_is_open(party, users, admin):
    tournament = _running(party, users, admin, 'Contested', size=2)
    (final,) = _open_matches(tournament)
    _confirm_and_dispute(*final)
    _winner_name(users, tournament)
    settings = {'views': (ScreenView.WINNERS,)}

    assert [p.kind for p in _build(party, **settings)] == ['idle']

    _uphold(final[0], admin)

    assert [p.kind for p in _build(party, **settings)] == ['winners']


def test_winners_leave_after_twelve_hours(party, users, admin):
    tournament = _running(party, users, admin, 'Old')
    _play_all(tournament, admin)
    last = max(
        m.confirmed_at
        for m in tournament_repository.get_matches_for_tournament(tournament.id)
    )
    last = last.replace(tzinfo=UTC) if last.tzinfo is None else last
    settings = {'views': (ScreenView.WINNERS,)}

    before = _build(
        party, now=last + timedelta(hours=12, seconds=-1), **settings
    )
    after = _build(party, now=last + timedelta(hours=12, seconds=1), **settings)

    assert [p.kind for p in before] == ['winners']
    assert [p.kind for p in after] == ['idle']


def test_groups_then_playoffs(party, users, admin):
    tournament = _running(
        party,
        users,
        admin,
        'Groups',
        size=8,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    settings = {'views': (ScreenView.STANDINGS,)}

    (unplayed,) = _build(party, **settings)
    assert [len(t.rows) for t in unplayed.body] == [4, 4]

    _play_all(tournament, admin)
    (page,) = _build(party, **settings)

    assert page.kind == 'table'
    assert [t.heading for t in page.body] == ['Group A', 'Group B']
    for table in page.body:
        assert table.qualified_count == 2
        assert [row[0] for row in table.rows] == ['1', '2', '3', '4']
        assert [row[2] for row in table.rows] == ['3'] * 4
        assert [row[-1] for row in table.rows] == ['9', '6', '3', '0']

    draft = tournament_seeding_service.ensure_playoff_draft(
        tournament.id
    ).unwrap()
    tournament_qualification_service.release_playoffs(
        tournament.id, expected_version=draft.version, initiator_id=admin.id
    ).unwrap()
    released = _build(party, **settings)

    assert {p.kind for p in released} == {'bracket'}
    assert [c.heading for c in released[0].body] == ['Semifinal', 'Final']


def test_ffa_standings_and_leaderboard(party, users, admin):
    ffa = _ffa(party, users, admin, 'Lobby', size=8)
    for match, contestants in _open_matches(ffa):
        order = sorted(str(c.participant_id) for c in contestants)
        tournament_match_service.set_ffa_placements(
            match.id, {cid: i + 1 for i, cid in enumerate(order)}
        ).unwrap()
        tournament_match_service.confirm_ffa_match(match.id, admin.id).unwrap()
    highscore = _highscore(party, users, 'Board', size=3)

    pages = _build(party, views=(ScreenView.STANDINGS,))

    tables = {p.title: p.body[0] for p in _of_kind(pages, 'table')}
    lobby = tables[ffa.name]
    assert len(lobby.rows) == 8
    assert [row[-1] for row in lobby.rows] == list('55332211')
    board = tables[highscore.name]
    assert [(row[0], row[2]) for row in board.rows] == [
        ('1', '300'),
        ('2', '200'),
        ('3', '100'),
    ]
    assert all(row[1].startswith('ShowUser') for row in board.rows)


def test_statement_count_does_not_grow_with_matches(
    make_show_party, users, admin
):
    tree = {}
    table = {'elimination_mode': EliminationMode.ROUND_ROBIN}

    def party_with(running_args, size):
        party = make_show_party()
        for number, args in enumerate(running_args):
            running = _running(
                party, users, admin, f'Run{number}', size=size, **args
            )
            for found in _open_matches(running)[: size // 2]:
                _confirm(*found, admin)
        done = _running(party, users, admin, 'Done', size=size)
        _play_all(done, admin)
        _upcoming(party, users, 'Next')
        return party

    def count(party, **settings):
        screen = _screen(party, **settings)
        db.session.rollback()
        with _statements() as recorded:
            pages = show.build_pages(screen, datetime.now(UTC))
        return len(recorded), {p.kind for p in pages}

    small = party_with([tree, table], 4)
    large = party_with([tree, table], 16)
    small_count, small_kinds = count(small)
    large_count, large_kinds = count(large)

    every_kind = {'now', 'results', 'starts', 'winners', 'bracket', 'table'}
    assert small_kinds == large_kinds == every_kind
    assert large_count == small_count

    # A round robin costs the most of all running tournaments.
    one_count, _ = count(party_with([table], 4))
    three_count, _ = count(party_with([table] * 3, 4))
    print(f'statements: one running={one_count} three running={three_count}')
    assert three_count - one_count <= 2 * 5

    matches_only = [
        count(p, mode=ScreenMode.MATCHES)[0] for p in (small, large)
    ]
    assert matches_only[0] == matches_only[1]


def test_broken_view_leaves_the_others(party, users, admin):
    running = _running(party, users, admin, 'Solid')
    _confirm(*_open_matches(running)[0], admin)

    with patch.object(
        projector_pages, 'build_results_page', side_effect=ValueError('boom')
    ):
        pages = _build(party)

    assert [p.kind for p in pages] == ['now', 'bracket']


def test_database_error_is_not_swallowed(party, users, admin):
    _running(party, users, admin, 'Down')

    with (
        patch.object(
            projector_pages,
            'build_now_pages',
            side_effect=SQLAlchemyError('down'),
        ),
        pytest.raises(SQLAlchemyError),
    ):
        _build(party)


def test_disqualified_come_last_without_rank(party, users, admin):
    tournament = _highscore(party, users, 'Out', size=3)
    best = tournament_repository.get_participants_for_tournament(tournament.id)[
        -1
    ]

    with patch.object(
        tournament_service,
        'get_disqualified_contestant_ids',
        return_value={str(best.id)},
    ):
        (page,) = _build(party, views=(ScreenView.STANDINGS,))

    assert [(row[0], row[2]) for row in page.body[0].rows] == [
        ('1', '200'),
        ('2', '100'),
        ('\u2013', '300'),
    ]


# -------------------------------------------------------------------- #
# the match for third place


def _play_the_final_first(party, users, admin):
    tournament = _running(party, users, admin, 'ThirdPlace')
    for found in _open_matches(tournament):
        _confirm(*found, admin)
    (final,), (third,) = (
        [
            f
            for f in _open_matches(tournament)
            if (f[0].bracket == Bracket.THIRD_PLACE) is third_place
        ]
        for third_place in (False, True)
    )
    _confirm(*final, admin)
    _winner_name(users, tournament)
    return tournament, third


def _due(party, **kwargs):
    pages = _build(party, **kwargs)
    return [m.label for p in _of_kind(pages, 'now') for m in p.body]


def _live(party, tournament, **kwargs):
    (tree,) = _build(
        party,
        mode=ScreenMode.BRACKET,
        bracket_tournament_id=tournament.id,
        **kwargs,
    )
    return [m.is_third_place for c in tree.body for m in c.matches if m.live]


def test_open_third_place_match_stays_on_the_board(party, users, admin):
    tournament, third = _play_the_final_first(party, users, admin)

    for settings in ({}, {'mode': ScreenMode.MATCHES}):
        assert _due(party, **settings) == ['Third-place match']
    assert _live(party, tournament) == [True]
    # The show has no bracket of a tournament that ended.
    assert not _of_kind(_build(party), 'bracket')

    later = datetime.now(UTC) + timedelta(hours=13)
    assert _due(party, now=later, mode=ScreenMode.MATCHES) == []
    assert _live(party, tournament, now=later) == []

    _confirm(*third, admin)

    assert _due(party) == []
    assert _live(party, tournament) == []


def test_no_third_place_match_after_an_end_by_hand(party, users, admin):
    tournament = _running(party, users, admin, 'CutShort')
    for found in _open_matches(tournament):
        _confirm(*found, admin)
    assert len(_due(party)) == 2
    _end_by_hand(tournament, admin)

    assert _due(party) == []
    assert _due(party, mode=ScreenMode.MATCHES) == []
    assert _live(party, tournament) == []


# -------------------------------------------------------------------- #
# winners after an end by hand


def _end_by_hand(tournament, admin):
    tournament_service.change_status(
        tournament.id,
        TournamentStatus.COMPLETED,
        admin.id,
        ack_open_matches=True,
    ).unwrap()


def _podium(party):
    pages = _build(party, views=(ScreenView.WINNERS,))
    if [p.kind for p in pages] == ['idle']:
        return None
    (page,) = pages
    return [page.body.first, page.body.second, page.body.third]


def _end(tournament, admin):
    _end_by_hand(tournament, admin)
    found = tournament_repository.get_tournament(tournament.id)
    assert found.winner_participant_id is None


def _ids_and_names(tournament, users):
    """Return the entrants in the order in which `_confirm` lets them win."""
    participants = sorted(
        tournament_repository.get_participants_for_tournament(tournament.id),
        key=lambda p: str(p.id),
    )
    return [str(p.id) for p in participants], [
        _screen_name(users, p.id) for p in participants
    ]


def _round_robin(party, users, admin, name, **args):
    args.setdefault('elimination_mode', EliminationMode.ROUND_ROBIN)
    return _running(party, users, admin, name, **args)


def _play_between(tournament, admin, pairs):
    for match, contestants in _open_matches(tournament):
        if {str(c.participant_id) for c in contestants} in pairs:
            _confirm(match, contestants, admin)


def _disqualified(*ids):
    return patch.object(
        tournament_service,
        'get_disqualified_contestant_ids',
        return_value=set(ids),
    )


def test_round_robin_ended_by_hand(party, users, admin):
    tournament = _round_robin(party, users, admin, 'Table')
    ids, names = _ids_and_names(tournament, users)
    a, b, c, _ = ids
    _play_between(tournament, admin, [{a, b}, {a, c}, {b, c}])
    _end(tournament, admin)

    # The fourth entrant has no result at all.
    assert _podium(party) == names[:3]
    with _disqualified(a):
        assert _podium(party) == [names[1], names[2], None]


def test_round_robin_with_an_undecided_tie(party, users, admin):
    tournament = _round_robin(party, users, admin, 'Tie')
    ids, names = _ids_and_names(tournament, users)
    a, b, c, d = ids
    # Two matches with the same score: two winners, two losers.
    _play_between(tournament, admin, [{a, b}, {c, d}])
    _end(tournament, admin)

    first, second, third = _podium(party)

    assert sorted(first.split(' / ')) == sorted([names[0], names[2]])
    assert second is None
    assert sorted(third.split(' / ')) == sorted([names[1], names[3]])


def test_round_robin_without_results_has_no_winners(party, users, admin):
    tournament = _round_robin(party, users, admin, 'Unplayed')
    _end(tournament, admin)

    assert _podium(party) is None


def test_several_groups_have_no_common_winners(party, users, admin):
    tournament = _round_robin(party, users, admin, 'TwoGroups', size=8)
    _play_all_but_one(tournament, admin)
    _end(tournament, admin)
    matches = tournament_repository.get_matches_for_tournament(tournament.id)
    assert _podium(party) is not None
    # A plain round robin is generated as one group; split it by hand.
    db.session.execute(
        update(DbTournamentMatch)
        .where(DbTournamentMatch.id == matches[0].id)
        .values(group_order=1)
    )
    db.session.commit()

    assert _podium(party) is None


def _play_all_but_one(tournament, admin):
    for found in _open_matches(tournament)[:-1]:
        _confirm(*found, admin)


def _confirm_lobby(match, contestants, admin):
    order = sorted(str(c.participant_id) for c in contestants)
    tournament_match_service.set_ffa_placements(
        match.id, {cid: i + 1 for i, cid in enumerate(order)}
    ).unwrap()
    tournament_match_service.confirm_ffa_match(match.id, admin.id).unwrap()


def test_ffa_ended_by_hand_after_a_lone_lobby(party, users, admin):
    tournament = _ffa(party, users, admin, 'Lone')
    ids, names = _ids_and_names(tournament, users)
    # A confirmed lone lobby completes the tournament by itself.
    _play_lobby(tournament, admin)
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(winner_participant_id=None)
    )
    db.session.commit()

    assert _podium(party) == names[:3]
    with _disqualified(ids[1]):
        assert _podium(party) == [names[0], names[2], names[3]]


def test_ffa_ended_by_hand_counts_the_points(party, users, admin):
    tournament = _ffa(party, users, admin, 'Points', size=8)
    lobbies = _open_matches(tournament)
    assert len(lobbies) == 2
    for match, contestants in lobbies:
        _confirm_lobby(match, contestants, admin)
    _end(tournament, admin)
    winners, seconds = (
        [
            _screen_name(
                users,
                sorted(contestants, key=lambda c: str(c.participant_id))[
                    place
                ].participant_id,
            )
            for _, contestants in lobbies
        ]
        for place in (0, 1)
    )

    first, second, third = _podium(party)

    assert sorted(first.split(' / ')) == sorted(winners)
    assert second is None
    assert third in seconds


def test_ffa_double_elimination_needs_its_grand_final(party, users, admin):
    tournament = _ffa(party, users, admin, 'Lobbies', size=8)
    lobbies = _open_matches(tournament)
    for match, contestants in lobbies:
        _confirm_lobby(match, contestants, admin)
    _end(tournament, admin)

    def set_match(match, **values):
        db.session.execute(
            update(DbTournamentMatch)
            .where(DbTournamentMatch.id == match.id)
            .values(**values)
        )
        db.session.commit()

    (winners_lobby, _), (losers_lobby, _) = lobbies
    set_match(winners_lobby, bracket=Bracket.WINNERS.value)
    set_match(losers_lobby, bracket=Bracket.LOSERS.value, round=1)
    assert _podium(party) is None

    set_match(winners_lobby, bracket=Bracket.GRAND_FINAL.value)
    assert len(_podium(party)) == 3


def test_ffa_playoffs_ended_by_hand(party, users, admin):
    tournament = _highscore_with_playoffs(party, users, 'Playoffs')
    tournament_score_service.close_leaderboard(
        tournament.id, initiator_id=admin.id
    ).unwrap()
    draft = tournament_seeding_service.ensure_playoff_draft(
        tournament.id
    ).unwrap()
    tournament_qualification_service.release_playoffs(
        tournament.id, expected_version=draft.version, initiator_id=admin.id
    ).unwrap()
    ((match, contestants),) = _open_matches(tournament)
    _confirm_lobby(match, contestants, admin)
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(
            tournament_status=TournamentStatus.COMPLETED.name,
            winner_participant_id=None,
        )
    )
    db.session.commit()
    order = sorted(str(c.participant_id) for c in contestants)

    assert _podium(party) == [
        _screen_name(users, TournamentParticipantID(UUID(i))) for i in order[:3]
    ]


def test_playoffs_ended_in_phase_one_have_no_winners(party, users, admin):
    tournament = _highscore_with_playoffs(party, users, 'PhaseOne')
    _end(tournament, admin)

    assert _podium(party) is None


def _highscore_with_playoffs(party, users, name):
    tournament = _tournament(
        party,
        users,
        name,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        tournament_status=TournamentStatus.ONGOING,
        playoff_game_format=GameFormat.FREE_FOR_ALL,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_qualifier_count=4,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
        point_table=[5, 3, 2, 1],
        group_size_min=2,
        group_size_max=4,
        advancement_count=1,
    )
    for points, participant in enumerate(
        tournament_repository.get_participants_for_tournament(tournament.id),
        start=1,
    ):
        tournament_score_service.submit_score(
            tournament.id, points * 100, participant_id=participant.id
        ).unwrap()
    return tournament


def test_knockout_ended_before_its_final_has_no_champion(party, users, admin):
    tournament = _running(party, users, admin, 'NoFinal')
    for found in _open_matches(tournament):
        _confirm(*found, admin)
    _end(tournament, admin)

    assert _podium(party) is None
