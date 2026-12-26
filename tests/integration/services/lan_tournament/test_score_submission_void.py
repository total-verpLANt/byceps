"""
tests.integration.services.lan_tournament.test_score_submission_void
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An orga or admin can void a single highscore entry. The row stays, and
the next best entry of the contestant counts.
"""

from datetime import datetime, UTC

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_orga_service,
    tournament_repository,
    tournament_score_service,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user


ADMIN_URL = 'http://admin.acmecon.test/lan-tournaments'
SITE_URL = 'http://www.acmecon.test/lan-tournaments'
EVENT = 'score-submission-voided'


def _logged_in(user):
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def orga(make_user):
    return _logged_in(make_user(f'VoidOrga{str(generate_uuid7())[-10:]}'))


@pytest.fixture(scope='module')
def foreign_orga(make_user):
    return _logged_in(make_user(f'VoidForeign{str(generate_uuid7())[-10:]}'))


@pytest.fixture(scope='module')
def admin(make_admin):
    return _logged_in(
        make_admin(
            {
                'admin.access',
                'lan_tournament.administrate',
                'lan_tournament.view',
            }
        )
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    return _logged_in(make_admin({'admin.access', 'lan_tournament.view'}))


@pytest.fixture(scope='module')
def players(make_user):
    suffix = str(generate_uuid7())[-10:]
    return [
        _logged_in(make_user(f'VoidP{suffix}{index}')) for index in range(2)
    ]


def _create(party, orga, players):
    tournament, _ = tournament_service.create_tournament(
        party.id,
        f'Void Scores {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        tournament_status=TournamentStatus.ONGOING,
        point_table=[2, 1],
        group_size_min=2,
        group_size_max=2,
        advancement_count=1,
        playoff_game_format=GameFormat.FREE_FOR_ALL,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_qualifier_count=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    ).unwrap()
    tournament_orga_service.assign_orga(
        tournament.id, orga.id, orga.id
    ).unwrap()
    for user in players:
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


@pytest.fixture
def tournament(party, orga, players):
    yield _create(party, orga, players)
    db.session.rollback()


@pytest.fixture
def entries(tournament, players):
    """Return the first player's two entries and the second one's."""
    first, second = (
        tournament_repository.find_participant_by_user(tournament.id, u.id).id
        for u in players
    )
    return tuple(
        tournament_score_service.submit_score(
            tournament.id,
            score,
            participant_id=participant_id,
            submitted_by=players[0].id,
        ).unwrap()
        for participant_id, score in ((first, 900), (first, 500), (second, 700))
    )


def _void(tournament, entry, user, reason='Cheated'):
    return tournament_score_service.void_score_submission(
        tournament.id, entry.id, initiator_id=user.id, reason=reason
    )


def _board(tournament):
    return [
        s.score
        for s in tournament_score_service.get_leaderboard(
            tournament.id
        ).unwrap()
    ]


def _rows(tournament):
    return {
        s.score: s.is_official
        for s in tournament_score_service.get_submissions(tournament.id)
    }


def _log(tournament):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if e.event_type == EVENT
    ]


def test_void_keeps_row_and_next_best_entry_counts(tournament, entries, orga):
    assert _board(tournament) == [900, 700]

    assert _void(tournament, entries[0], orga).is_ok()

    assert _board(tournament) == [700, 500]
    values = tournament_score_service.get_qualification_values(
        tournament.id
    ).unwrap()
    assert sorted(values.values()) == [500, 700]
    assert _rows(tournament) == {900: False, 500: True, 700: True}
    [entry] = _log(tournament)
    assert entry.initiator_id == orga.id
    assert entry.data == {
        'submission_id': str(entries[0].id),
        'contestant_id': str(entries[0].participant_id),
        'score': 900,
        'reason': 'Cheated',
    }


def test_voiding_the_only_entry_removes_the_contestant(
    tournament, entries, orga
):
    assert _void(tournament, entries[2], orga).is_ok()

    assert _board(tournament) == [900]


def test_void_twice_is_refused(tournament, entries, orga):
    _void(tournament, entries[0], orga).unwrap()

    result = _void(tournament, entries[0], orga)

    assert result.unwrap_err() == 'This score entry is already void.'
    assert len(_log(tournament)) == 1


def test_void_refuses_foreign_and_unknown_entry(
    party, orga, players, tournament, entries
):
    other = _create(party, orga, players)

    foreign = _void(other, entries[0], orga)
    unknown = tournament_score_service.void_score_submission(
        tournament.id, generate_uuid7(), initiator_id=orga.id, reason='x'
    )

    assert foreign.unwrap_err() == 'Score entry not found.'
    assert unknown.unwrap_err() == 'Score entry not found.'
    assert _rows(tournament)[900] is True


@pytest.mark.parametrize('reason', ['', '  \n ', 'x' * 501, 'a\x00b'])
def test_void_needs_a_storable_reason(tournament, entries, orga, reason):
    assert _void(tournament, entries[0], orga, reason).is_err()

    assert _rows(tournament)[900] is True
    assert _log(tournament) == []


@pytest.mark.parametrize('state', ['closed', 'released', 'completed'])
def test_void_refused_when_scores_are_locked(tournament, entries, orga, state):
    if state == 'closed':
        tournament_score_service.close_leaderboard(
            tournament.id, initiator_id=orga.id
        ).unwrap()
    elif state == 'released':
        tournament_repository.set_playoff_release(
            tournament.id,
            released_at=datetime.now(UTC).replace(tzinfo=None),
            released_by=orga.id,
        )
        db.session.commit()
    else:
        db.session.get(
            DbTournament, tournament.id
        ).tournament_status = TournamentStatus.COMPLETED.name
        db.session.commit()

    assert _void(tournament, entries[0], orga).is_err()

    assert _rows(tournament)[900] is True
    assert _log(tournament) == []


# -- routes --


def _post(app, user, url, data):
    with http_client(app, user_id=user.id if user else None) as client:
        response = client.post(url, data=data)
        with client.session_transaction() as session:
            flashes = session.get('_flashes') or []
    return response, ' | '.join(str(message) for _, message in flashes)


def _get(app, user, url):
    with http_client(app, user_id=user.id if user else None) as client:
        return client.get(url)


def _site_url(tournament_id, submission_id):
    return (
        f'{SITE_URL}/orga/tournaments/{tournament_id}'
        f'/highscore/submissions/{submission_id}/void'
    )


def _admin_url(tournament_id, submission_id):
    return (
        f'{ADMIN_URL}/tournaments/{tournament_id}'
        f'/highscore/submissions/{submission_id}/void'
    )


@pytest.fixture(params=['site', 'admin'])
def surface(request, site_app, admin_app, orga, admin):
    if request.param == 'site':
        return site_app, orga, _site_url
    return admin_app, admin, _admin_url


def test_route_voids_the_entry(tournament, entries, surface):
    app, user, url = surface

    response, _ = _post(
        app, user, url(tournament.id, entries[0].id), {'reason': 'Cheated'}
    )

    assert response.status_code == 302
    assert response.location.endswith(f'/{tournament.id}/highscore')
    assert _board(tournament) == [700, 500]
    assert _log(tournament)[0].initiator_id == user.id


@pytest.mark.parametrize('bad', ['submission', 'tournament', 'unknown'])
def test_route_answers_404_for_bad_ids(tournament, entries, surface, bad):
    app, user, url = surface
    ids = {
        'submission': (tournament.id, 'nope'),
        'tournament': ('nope', entries[0].id),
        'unknown': (generate_uuid7(), entries[0].id),
    }[bad]

    response, _ = _post(app, user, url(*ids), {'reason': 'x'})

    # Site orgas have no rights on a tournament that does not exist.
    expected = {403, 404} if bad == 'unknown' else {404}
    assert response.status_code in expected
    assert _rows(tournament)[900] is True


@pytest.mark.parametrize('case', ['wrong-tournament', 'double', 'closed'])
def test_route_flashes_the_refusal(
    party, orga, players, tournament, entries, surface, case
):
    app, user, url = surface
    target = tournament
    if case == 'wrong-tournament':
        target = _create(party, orga, players)
    elif case == 'double':
        _void(tournament, entries[0], orga).unwrap()
    else:
        tournament_score_service.close_leaderboard(
            tournament.id, initiator_id=orga.id
        ).unwrap()
    before = _rows(tournament)

    response, flashes = _post(
        app, user, url(target.id, entries[0].id), {'reason': 'x'}
    )

    assert response.status_code == 302
    expected = {
        'wrong-tournament': ('Score entry not found', 'nicht gefunden'),
        'double': ('already void', 'bereits'),
        'closed': ('Scores are locked', 'gesperrt'),
    }[case]
    assert any(text in flashes for text in expected), flashes
    assert _rows(tournament) == before


def test_site_route_refuses_foreign_orga_and_participant(
    site_app, party, orga, foreign_orga, players, tournament, entries
):
    other = _create(party, orga, players)
    tournament_orga_service.assign_orga(
        other.id, foreign_orga.id, orga.id
    ).unwrap()

    for user in foreign_orga, players[0]:
        response, _ = _post(
            site_app,
            user,
            _site_url(tournament.id, entries[0].id),
            {'reason': 'x'},
        )
        assert response.status_code == 403

    assert _rows(tournament)[900] is True


def test_admin_route_needs_administrate(admin_app, viewer, tournament, entries):
    response, _ = _post(
        admin_app,
        viewer,
        _admin_url(tournament.id, entries[0].id),
        {'reason': 'x'},
    )

    assert response.status_code == 403
    assert _rows(tournament)[900] is True


@pytest.mark.parametrize('surface_name', ['site', 'admin'])
def test_highscore_page_lists_all_entries(
    site_app, admin_app, orga, admin, tournament, entries, surface_name
):
    app, user, url, page = (
        (site_app, orga, _site_url, f'{SITE_URL}/{tournament.id}/highscore')
        if surface_name == 'site'
        else (
            admin_app,
            admin,
            _admin_url,
            f'{ADMIN_URL}/tournaments/{tournament.id}/highscore',
        )
    )
    _void(tournament, entries[0], orga, '<b>bad & wrong</b>').unwrap()

    html = _get(app, user, page).get_data(as_text=True)

    assert html.count('data-score-entry') == 3
    assert f'{url(tournament.id, entries[0].id)}'.split('.test')[1] not in html
    for entry in entries[1:]:
        assert url(tournament.id, entry.id).split('.test')[1] in html
    assert '&lt;b&gt;bad &amp; wrong&lt;/b&gt;' in html
    assert '<b>bad' not in html

    tournament_score_service.close_leaderboard(
        tournament.id, initiator_id=orga.id
    ).unwrap()
    closed = _get(app, user, page).get_data(as_text=True)

    assert closed.count('data-score-entry') == 3
    assert '/void' not in closed


def test_participant_sees_no_entry_list(site_app, players, tournament, entries):
    page = f'{SITE_URL}/{tournament.id}/highscore'

    for user in None, players[0]:
        response = _get(site_app, user, page)
        assert response.status_code == 200
        assert 'data-score-entry' not in response.get_data(as_text=True)


@pytest.mark.parametrize('surface_name', ['site', 'admin'])
def test_qualification_log_shows_the_void(
    site_app, admin_app, orga, admin, tournament, entries, surface_name
):
    _void(tournament, entries[0], orga, 'Cheated twice').unwrap()
    app, user, page = (
        (
            site_app,
            orga,
            f'{SITE_URL}/orga/tournaments/{tournament.id}/qualification',
        )
        if surface_name == 'site'
        else (
            admin_app,
            admin,
            f'{ADMIN_URL}/tournaments/{tournament.id}/qualification',
        )
    )

    html = _get(app, user, page).get_data(as_text=True)

    assert f'data-event="{EVENT}"' in html
    assert 'Cheated twice' in html
    assert 'Other action' not in html
