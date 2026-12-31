"""
tests.integration.services.lan_tournament.test_admin_view_refusals
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Admin routes refuse bad input, log the deletion of all scores, and read
the FFA standings in one batch.
"""

from datetime import datetime, UTC
from uuid import uuid4

import pytest
from sqlalchemy import event

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_repository,
    tournament_score_service,
    tournament_seeding_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user


ADMIN = 'http://admin.acmecon.test/lan-tournaments'
EN = {'Accept-Language': 'en'}


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


@pytest.fixture(autouse=True)
def _clean_session():
    """Do not let a failed request poison the session of the next test."""
    yield
    db.session.rollback()


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.view',
            'lan_tournament.administrate',
            'lan_tournament.update',
        },
        f'Refusals{uuid4().hex[:8]}',
    )
    log_in_user(user.id)
    return user


@pytest.fixture
def client(make_client, admin_app, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(scope='module')
def players(make_user):
    return [make_user(f'Ref{i}{uuid4().hex[:8]}') for i in range(32)]


def _create(party, status=TournamentStatus.REGISTRATION_CLOSED, **kwargs):
    kwargs.setdefault('contestant_type', ContestantType.SOLO)
    tournament, _ = _ok(
        tournament_service.create_tournament(
            party.id,
            f'Refusals {uuid4().hex[:8]}',
            tournament_status=status,
            **kwargs,
        )
    )
    return tournament


def _join(tournament, users):
    ids = []
    for user in users:
        participant_id = TournamentParticipantID(generate_uuid7())
        tournament_repository.create_participant(
            TournamentParticipant(
                id=participant_id,
                user_id=user.id,
                tournament_id=tournament.id,
                substitute_player=False,
                team_id=None,
                created_at=datetime.now(UTC),
            )
        )
        ids.append(participant_id)
    db.session.commit()
    return ids


@pytest.fixture
def highscore(party, players):
    tournament = _create(
        party,
        TournamentStatus.ONGOING,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
    )
    return tournament, _join(tournament, players[:2])


def _flashes(client):
    with client.session_transaction() as session:
        flashes = session.pop('_flashes', None) or []
    return ' | '.join(str(message) for _, message in flashes)


def _scores(tournament):
    db.session.rollback()
    return tournament_score_service.get_submissions(tournament.id)


@pytest.mark.parametrize(
    ('score', 'note'),
    [
        ('99999999999999999999', ''),
        ('1000000000', ''),
        ('5', 'n' * 201),
    ],
)
def test_highscore_form_refuses_oversize_input(client, highscore, score, note):
    tournament, participant_ids = highscore

    response = client.post(
        f'{ADMIN}/tournaments/{tournament.id}/highscore/submit',
        data={
            'contestant': str(participant_ids[0]),
            'score': score,
            'note': note,
        },
        headers=EN,
    )

    assert response.status_code == 302
    flashed = _flashes(client)
    assert ('Score' if not note else 'Note') in flashed
    assert _scores(tournament) == []


def test_highscore_form_accepts_the_maximum(client, highscore):
    tournament, participant_ids = highscore

    client.post(
        f'{ADMIN}/tournaments/{tournament.id}/highscore/submit',
        data={
            'contestant': str(participant_ids[0]),
            'score': '999999999',
            'note': 'n' * 200,
        },
        headers=EN,
    )

    assert [s.score for s in _scores(tournament)] == [999_999_999]


def test_submit_score_refuses_oversize_score(highscore):
    tournament, participant_ids = highscore

    result = tournament_score_service.submit_score(
        tournament.id, 10**9, participant_id=participant_ids[0]
    )

    assert result.unwrap_err() == 'Score cannot exceed 999,999,999.'


PARTY_ROUTES = [
    ('get', '/for_party/%00'),
    ('get', '/for_party/%00/overview'),
    ('get', '/for_party/%00/dashboard'),
    ('get', '/for_party/%00/dashboard/poll'),
    ('post', f'/for_party/%00/dashboard/matches/{uuid4()}/pin'),
    ('post', f'/for_party/%00/dashboard/matches/{uuid4()}/ack'),
    ('get', '/for_party/%00/coins'),
    ('get', '/for_party/%00/load'),
    ('get', '/for_party/%00/screens'),
    ('get', '/for_party/%00/servers'),
]


@pytest.mark.parametrize(('method', 'path'), PARTY_ROUTES)
def test_nul_byte_in_party_id_is_not_found(client, method, path):
    response = client.open(ADMIN + path, method=method.upper())

    assert response.status_code == 404


def test_deleting_all_scores_is_logged(client, admin, highscore):
    tournament, participant_ids = highscore
    for participant_id in participant_ids:
        _ok(
            tournament_score_service.submit_score(
                tournament.id, 7, participant_id=participant_id
            )
        )
    db.session.commit()

    client.post(
        f'{ADMIN}/tournaments/{tournament.id}/highscore/delete-all',
        headers=EN,
    )

    assert _scores(tournament) == []
    entries = [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if e.event_type == 'score-submissions-deleted'
    ]
    assert [(e.initiator_id, e.data) for e in entries] == [
        (admin.id, {'count': 2})
    ]

    page = client.get(
        f'{ADMIN}/tournaments/{tournament.id}/audit-log', headers=EN
    ).get_data(as_text=True)
    assert 'All score entries deleted' in page
    assert 'Entries deleted: 2' in page


def test_add_team_member_shows_the_reason(client, admin, party, players):
    tournament = _create(
        party,
        TournamentStatus.REGISTRATION_OPEN,
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=4,
    )
    team = _ok(
        tournament_team_service.admin_create_team_with_members(
            tournament.id, 'Reasons', [players[0].id], initiator=admin
        )
    )
    team_id = getattr(team, 'id', None) or team[0].id

    client.post(
        f'{ADMIN}/teams/{team_id}/add_member',
        data={'screen_name': 'NobodyOfThatName'},
        headers=EN,
    )

    assert 'Unknown username' in _flashes(client)


def _ffa_standings_queries(client, party, admin, users):
    tournament = _create(
        party,
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=32,
        group_size_min=2,
        group_size_max=4,
        advancement_count=2,
        point_table=[3, 2, 1, 0],
    )
    _join(tournament, users)
    board = _ok(tournament_seeding_service.get_board(tournament.id))
    _ok(
        tournament_seeding_service.generate_from_seeding(
            tournament.id,
            expected_version=board.version,
            initiator_id=admin.id,
        )
    )
    url = f'{ADMIN}/tournaments/{tournament.id}/ffa_standings'
    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(db.engine, 'before_cursor_execute', record)
    try:
        assert client.get(url, headers=EN).status_code == 200
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)

    return sum('match_contestants' in s for s in statements)


def test_ffa_standings_read_contestants_in_one_batch(
    client, party, admin, players
):
    small = _ffa_standings_queries(client, party, admin, players[:8])
    large = _ffa_standings_queries(client, party, admin, players)

    assert small == large
