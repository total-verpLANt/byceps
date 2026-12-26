"""
tests.integration.services.lan_tournament.test_substitution_reason_german
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Reasons of substitutions the system wrote show in German; typed ones stay.
"""

from datetime import datetime, UTC
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from babel import Locale
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from flask_babel import force_locale, get_babel
import pytest
from sqlalchemy import delete

from byceps.database import db
from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as helpers,
    tournament_invitation_service as invitations,
    tournament_participant_service as participant_service,
    tournament_repository,
    tournament_service,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user


TRANSLATIONS_DIR = Path(__file__).resolve().parents[4] / 'byceps/translations'

TYPED = 'Nur 100 % sicher %(name)s %s'
RESTARTED = 'Das Turnier wurde neu gestartet.'
REMOVED = 'Das Team wurde entfernt.'


@pytest.fixture(scope='module')
def german_directory(tmp_path_factory) -> str:
    """Compile the German catalogue outside the repository."""
    target = tmp_path_factory.mktemp('substitution_reason_translations')
    with (TRANSLATIONS_DIR / 'de/LC_MESSAGES/messages.po').open('rb') as f:
        catalog = read_po(f, locale='de')
    mo_path = target / 'de/LC_MESSAGES/messages.mo'
    mo_path.parent.mkdir(parents=True)
    with mo_path.open('wb') as f:
        write_mo(f, catalog)
    return str(target)


def _translated(app, directory):
    babel = get_babel(app)
    babel.default_directories = [directory]
    babel.translation_directories = [directory]
    app.babel_instance.domain_instance.cache.clear()
    return app


@pytest.fixture(scope='module')
def german_site_app(database, make_site_app, site, german_directory):
    app = make_site_app('de-reason.acmecon.test', site.id)
    with app.app_context():
        return _translated(app, german_directory)


@pytest.fixture(scope='module')
def german_admin_app(database, make_admin_app, german_directory):
    app = make_admin_app('de-reason-admin.acmecon.test')
    with app.app_context():
        return _translated(app, german_directory)


@pytest.fixture(scope='module')
def people(make_user, make_admin, make_ticket_category, party):
    suffix = uuid4().hex[:8]
    category = make_ticket_category(party.id, f'Reason {suffix}')
    players = [
        make_user(f'Reason{i}-{suffix}', locale=Locale('de')) for i in range(9)
    ]
    for player in players:
        log_in_user(player.id)
        ticket_creation_service.create_ticket(category, player, user=player)
    admin = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'},
        screen_name=f'ReasonAdmin{suffix}',
        locale=Locale('de'),
    )
    log_in_user(admin.id)
    return SimpleNamespace(players=players, admin=admin)


@pytest.fixture
def world(party, people, monkeypatch):
    """Two teams with substitutions closed by a restart and by an admin."""
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', Mock())
    tournament, _ = tournament_service.create_tournament(
        party.id,
        f'Reason {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_players_in_team=3,
    ).unwrap()

    teams = []
    for captain, member in (people.players[0:2], people.players[2:4]):
        participant_service.admin_add_participant(
            tournament.id, captain.id
        ).unwrap()
        team, _ = team_service.create_team(
            tournament.id, f'Reason {uuid4().hex[:8]}', captain.id
        ).unwrap()
        participant_service.admin_add_participant(
            tournament.id, member.id, team_id=team.id
        ).unwrap()
        teams.append(team)

    db.session.get(
        DbTournament, tournament.id
    ).tournament_status = TournamentStatus.ONGOING.name
    db.session.commit()

    def accepted(captain, outgoing, candidate):
        participant = tournament_repository.find_participant_by_user(
            tournament.id, outgoing.id
        )
        requested = substitutes.request_substitute(
            tournament.id,
            outgoing_participant_id=participant.id,
            candidate_user_id=candidate.id,
            note=None,
            requester=captain,
        ).unwrap()
        substitutes.accept_substitution(
            tournament.id, requested.id, candidate=candidate
        ).unwrap()
        return requested.id

    captain_a, member_a, captain_b, member_b = people.players[0:4]
    substitutes.reject_substitution(
        tournament.id,
        accepted(captain_a, member_a, people.players[4]),
        reviewer=people.admin,
        reason=TYPED,
    ).unwrap()
    substitutes.approve_substitution(
        tournament.id,
        accepted(captain_a, member_a, people.players[5]),
        reviewer=people.admin,
        reason=None,
    ).unwrap()
    accepted(captain_b, member_b, people.players[6])

    substitutes.close_tournament_substitutions_flush(
        tournament.id, now=datetime.now(UTC), initiator_id=people.admin.id
    )
    db.session.commit()

    yield SimpleNamespace(
        tournament=tournament,
        team_a=teams[0],
        team_b=teams[1],
        captain_a=captain_a,
        captain_b=captain_b,
    )

    db.session.rollback()
    tournament_service.delete_tournament(tournament.id)
    db.session.execute(
        delete(DbTournamentLogEntry).where(
            DbTournamentLogEntry.tournament_id == tournament.id
        )
    )
    db.session.commit()


def _get(app, url, user) -> str:
    with http_client(app, user_id=user.id) as client:
        response = client.get(url, headers={'Accept-Language': 'de'})
    assert response.status_code == 200
    return unescape(response.get_data(as_text=True))


def test_site_team_page_translates_system_reasons(german_site_app, world):
    for team, captain in (
        (world.team_a, world.captain_a),
        (world.team_b, world.captain_b),
    ):
        html = _get(
            german_site_app,
            f'http://de-reason.acmecon.test/lan-tournaments/teams/{team.id}',
            captain,
        )
        assert RESTARTED in html
        assert substitutes.SUBSTITUTE_RESTARTED_REASON not in html
        assert (TYPED in html) is (team is world.team_a)


def test_admin_team_page_translates_system_reasons(
    german_admin_app, world, people
):
    for team in (world.team_a, world.team_b):
        html = _get(
            german_admin_app,
            'http://de-reason-admin.acmecon.test/lan-tournaments'
            f'/teams/{team.id}',
            people.admin,
        )
        assert RESTARTED in html
        assert substitutes.SUBSTITUTE_RESTARTED_REASON not in html
        assert (TYPED in html) is (team is world.team_a)


@pytest.mark.parametrize(
    ('reason', 'shown'),
    [
        (substitutes.SUBSTITUTE_RESTARTED_REASON, RESTARTED),
        (substitutes.SUBSTITUTE_TEAM_REMOVED_REASON, REMOVED),
        (TYPED, TYPED),
    ],
)
def test_audit_text_translates_system_reasons(german_site_app, reason, shown):
    with german_site_app.test_request_context(), force_locale('de'):
        details = helpers._substitute_event_details(
            'participant-substitute-returned', {'reason': reason}, {}
        )
    assert details.endswith(f': {shown}')
