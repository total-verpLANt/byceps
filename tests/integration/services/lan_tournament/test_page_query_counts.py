"""
tests.integration.services.lan_tournament.test_page_query_counts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Queries of the match page, the orga page, "Meine Turniere" and the
on-site check must not grow with the number of rows.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, event
from sqlalchemy.engine import Engine

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_checkin_service,
    tournament_invitation_service as invitations,
    tournament_log_service,
    tournament_orga_service,
    tournament_participant_service as participant_service,
    tournament_repository,
    tournament_schedule_service,
    tournament_service,
    tournament_substitute_repository,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.blueprints.site import views as site_views
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_match_comment import (
    MatchCommentContext,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user


SITE = 'http://www.acmecon.test/lan-tournaments'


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


@pytest.fixture(scope='module')
def category(make_ticket_category, party):
    return make_ticket_category(party.id, f'Query Counts {uuid4().hex[:8]}')


@pytest.fixture
def make_player(make_user, category):
    def make(*, ticket=True):
        user = make_user(f'QC-{uuid4().hex[:10]}')
        if ticket:
            ticket_creation_service.create_ticket(category, user, user=user)
        return user

    return make


@pytest.fixture
def make_tournament(party, monkeypatch):
    created = []
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', Mock())

    def make(contestant_type=ContestantType.SOLO, **kwargs):
        tournament, _ = tournament_service.create_tournament(
            party.id,
            f'Query counts {generate_uuid7()}',
            contestant_type=contestant_type,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            **kwargs,
        ).unwrap()
        created.append(tournament.id)
        return tournament

    yield make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)
        db.session.execute(
            delete(DbTournamentLogEntry).where(
                DbTournamentLogEntry.tournament_id == tournament_id
            )
        )
    db.session.commit()


# ------------------------------------------------------------- match page


def test_outdated_marks_follow_corrections_and_retractions(make_tournament):
    tournament = make_tournament()
    corrected, retracted, untouched = [generate_uuid7() for _ in range(3)]
    for event_type, match_id in (
        ('match-result-corrected', corrected),
        ('match-result-retracted', retracted),
        ('participant-added', untouched),
    ):
        tournament_log_service.create_log_entry(
            event_type,
            tournament.id,
            None,
            data={'match_id': str(match_id)},
            commit=False,
        )
    db.session.commit()
    before = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)

    def marked(match_id):
        comments = [
            SimpleNamespace(
                id=name,
                context=MatchCommentContext.ORGA_CONFIRMATION,
                created_at=created_at,
            )
            for name, created_at in (
                ('old', before),
                ('new', before + timedelta(hours=2)),
            )
        ]
        match = SimpleNamespace(
            id=match_id, tournament_id=tournament.id, confirmed_by=uuid4()
        )
        with patch.object(
            tournament_log_service, 'get_entries_for_tournament'
        ) as full_log:
            result = site_views._outdated_comment_ids(match, comments)
        full_log.assert_not_called()
        return result

    assert marked(corrected) == {'old'}
    assert marked(retracted) == {'old'}
    assert marked(untouched) == {'old'}

    # A change after the newest confirmation outdates that one too.
    for event_type, match_id in (
        ('match-result-corrected', corrected),
        ('match-result-retracted', retracted),
    ):
        entry = db.session.query(DbTournamentLogEntry).filter(
            DbTournamentLogEntry.tournament_id == tournament.id,
            DbTournamentLogEntry.event_type == event_type,
        )
        entry.one().occurred_at = before + timedelta(hours=3)
        db.session.commit()
        assert marked(match_id) == {'old', 'new'}


# ---------------------------------------------------------------- on site


def test_missing_on_site_asks_once(make_user, make_player, category, party):
    def add_ticket(user, *, checked_in=False, revoked=False):
        ticket = ticket_creation_service.create_ticket(
            category, user, user=user
        )
        ticket.user_checked_in = checked_in
        ticket.revoked = revoked
        db.session.commit()

    present, twice, revoked, absent, ticketless = [
        make_player(ticket=False) for _ in range(5)
    ]
    add_ticket(present, checked_in=True)
    add_ticket(twice)
    add_ticket(twice, checked_in=True)
    add_ticket(revoked, checked_in=True, revoked=True)
    add_ticket(revoked)
    add_ticket(absent)

    def check(users):
        user_ids = [user.id for user in users]
        with _statements() as recorded:
            missing = tournament_checkin_service.get_missing_on_site(
                party.id, user_ids
            )
        return missing, len(recorded)

    everyone = [present, twice, revoked, absent, ticketless]
    missing, queries = check(everyone)

    assert missing == {revoked.id, absent.id, ticketless.id}
    assert queries == check([present])[1] == 1
    assert check([]) == (set(), 0)


# -------------------------------------------------------------- orga page


def _team_world(make_tournament, make_player, team_count):
    """Return a running team tournament with one active substitution per
    team.
    """
    tournament = make_tournament(ContestantType.TEAM, max_players_in_team=3)
    orga = make_player()
    log_in_user(orga.id)
    pairs = []
    for index in range(team_count):
        captain, member, candidate = [make_player() for _ in range(3)]
        participant_service.admin_add_participant(
            tournament.id, captain.id
        ).unwrap()
        team, _ = team_service.create_team(
            tournament.id, f'QC {index} {uuid4().hex[:6]}', captain.id
        ).unwrap()
        participant_service.admin_add_participant(
            tournament.id, member.id, team_id=team.id
        ).unwrap()
        pairs.append((team, captain, member, candidate))
    tournament_orga_service.assign_orga(
        tournament.id, orga.id, orga.id
    ).unwrap()
    db.session.get(
        DbTournament, tournament.id
    ).tournament_status = TournamentStatus.ONGOING.name
    db.session.commit()

    for _, captain, member, candidate in pairs:
        outgoing = tournament_repository.find_participant_by_user(
            tournament.id, member.id
        )
        requested = substitutes.request_substitute(
            tournament.id,
            outgoing_participant_id=outgoing.id,
            candidate_user_id=candidate.id,
            note=None,
            requester=captain,
        ).unwrap()
        substitutes.accept_substitution(
            tournament.id, requested.id, candidate=candidate
        ).unwrap()
        substitutes.approve_substitution(
            tournament.id, requested.id, reviewer=orga, reason=None
        ).unwrap()

    return tournament, orga, [team for team, *_ in pairs]


def _count_get(app, make_client, user, url):
    client = make_client(app, user_id=user.id)
    # The search for lost jobs runs once a minute, so in a random request.
    with (
        patch.object(tournament_schedule_service, 'repair_queue'),
        _statements() as recorded,
    ):
        response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True), recorded


def test_orga_page_queries_do_not_grow_with_the_teams(
    make_tournament, make_player, make_client, site_app
):
    counts = {}
    for team_count in (1, 4):
        tournament, orga, teams = _team_world(
            make_tournament, make_player, team_count
        )
        with patch.object(
            site_views,
            '_substitution_rows',
            wraps=site_views._substitution_rows,
        ) as rows:
            _, recorded = _count_get(
                site_app, make_client, orga, f'{SITE}/{tournament.id}'
            )
        counts[team_count] = len(recorded)

        # Same rows as one query per team, in the order of the teams.
        expected = [
            substitution.id
            for team in team_service.get_teams_for_tournament(
                tournament.id, include_waiting=True
            )
            for substitution in (
                tournament_substitute_repository.get_substitutions_for_team(
                    team.id
                )
            )
        ]
        assert len(expected) == team_count
        assert [s.id for s in rows.call_args.args[0]] == expected

    assert counts[4] == counts[1], counts


# --------------------------------------------------------- Meine Turniere


def test_my_tournaments_queries_do_not_grow_with_the_waitlist_entries(
    make_tournament, make_player, make_client, site_app
):
    user = make_player()
    other = make_player()
    log_in_user(user.id)
    queued = []

    def queue_up():
        tournament = make_tournament()
        now = datetime.now(UTC).replace(tzinfo=None)
        for user_id in (other.id, user.id):
            tournament_waitlist_repository.create_entry_flush(
                tournament.id, user_id, now
            )
        db.session.commit()
        queued.append(tournament.id)

    def show():
        _, recorded = _count_get(site_app, make_client, user, f'{SITE}/mine')
        return [s for s in recorded if 'lan_tournament_waitlist_entries' in s]

    queue_up()
    one = len(show())
    for _ in range(3):
        queue_up()

    assert len(show()) == one

    party_id = tournament_service.get_tournament(queued[0]).party_id
    found = site_views._get_personal_waitlist_entries(party_id, user.id)
    assert {w.tournament.id: w.position for w in found} == dict.fromkeys(
        queued, 2
    )


# ------------------------------------------------------ substitute offers


@pytest.mark.parametrize('path', ['/', '/mine'])
def test_list_page_asks_once_for_the_substitute_offers(
    make_tournament, make_player, make_client, site_app, path
):
    candidate = make_player()
    log_in_user(candidate.id)
    offers = []

    def offer():
        tournament = make_tournament(ContestantType.TEAM, max_players_in_team=3)
        captain, member = make_player(), make_player()
        participant_service.admin_add_participant(
            tournament.id, captain.id
        ).unwrap()
        team, _ = team_service.create_team(
            tournament.id, f'QC {uuid4().hex[:8]}', captain.id
        ).unwrap()
        outgoing, _ = participant_service.admin_add_participant(
            tournament.id, member.id, team_id=team.id
        ).unwrap()
        db.session.get(
            DbTournament, tournament.id
        ).tournament_status = TournamentStatus.ONGOING.name
        db.session.commit()
        substitutes.request_substitute(
            tournament.id,
            outgoing_participant_id=outgoing.id,
            candidate_user_id=candidate.id,
            note=None,
            requester=captain,
        ).unwrap()
        offers.append(team.name)

    def show():
        html, recorded = _count_get(
            site_app, make_client, candidate, f'{SITE}{path}'
        )
        assert all(name in html for name in offers)
        return [
            s for s in recorded if 'lan_tournament_substitutions' in s
        ]

    offer()
    one = len(show())
    for _ in range(2):
        offer()

    assert len(show()) == one == 1
