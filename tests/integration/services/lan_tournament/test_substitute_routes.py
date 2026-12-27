"""
tests.integration.services.lan_tournament.test_substitute_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the substitute routes of the site, the tournament orgas and the admin
through the real apps, templates and database.
"""

from collections.abc import Iterator
from datetime import datetime, UTC
from gettext import NullTranslations
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from babel import Locale
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
from flask_babel import get_babel
from jinja2 import StrictUndefined
import pytest
from sqlalchemy import delete

from byceps.byceps_app import BycepsApp
from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_repository,
    tournament_coin_service,
    tournament_disqualification_service as disqualifications,
    tournament_invitation_service as invitations,
    tournament_orga_service,
    tournament_participant_service as participant_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_service,
    tournament_substitute_repository,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.match_readiness import (
    DbMatchInvitation,
    DbMatchPairing,
)
from byceps.services.lan_tournament.dbmodels.substitution import (
    DbTournamentSubstitution,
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
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionSource,
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.site import site_service
from byceps.services.site.models import Site, SiteID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7

from tests.helpers import create_site, http_client, log_in_user


SITE = '/lan-tournaments'
ADMIN_HOST = 'http://admin.acmecon.test'
TRANSLATIONS_DIR = Path(__file__).resolve().parents[4] / 'byceps/translations'

EN = {'Accept-Language': 'en'}
DE = {'Accept-Language': 'de'}

S = SubstitutionStatus
NOT_ALLOWED = substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR
NOT_ELIGIBLE = substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
NOT_FOUND = substitutes.SUBSTITUTION_NOT_FOUND_ERROR

# 0 captains team A with 1 and 2, 3 captains team B with 4; 5, 6 and 8 are free
# candidates with a ticket, 7 has none.
CAPTAIN_A, MEMBER_A1, MEMBER_A2, CAPTAIN_B, MEMBER_B = range(5)
CANDIDATE, OTHER_CANDIDATE, TICKETLESS, BYSTANDER = 5, 6, 7, 8


# -------------------------------------------------------------------- apps


def _bound_to(site: Site, party_id) -> Site:
    return site_service.update_site(
        site.id,
        site.title,
        site.server_name,
        party_id,
        site.enabled,
        site.user_account_creation_enabled,
        site.login_enabled,
        site.board_id,
        site.storefront_id,
        site.is_intranet,
        site.check_in_on_login,
        site.archived,
    )


def _bind_site(site_id: SiteID, server_name: str, party) -> Iterator[Site]:
    """Bind the real on-disk site to the shared party, then undo it."""
    previous = site_service.find_site(site_id)
    if previous is None:
        site = create_site(
            site_id,
            party.brand_id,
            server_name=server_name,
            party_id=party.id,
        )
    else:
        site = _bound_to(previous, party.id)

    yield site

    if previous is None:
        site_service.delete_site(site_id)
    else:
        _bound_to(previous, previous.party_id)


@pytest.fixture(scope='module')
def tv36_site(party) -> Iterator[Site]:
    yield from _bind_site(
        SiteID('totalverplant-36'), 'tv36-substitutes.acmecon.test', party
    )


@pytest.fixture(scope='module')
def gv_site(party) -> Iterator[Site]:
    yield from _bind_site(
        SiteID('genial-verplant'), 'gv-substitutes.acmecon.test', party
    )


@pytest.fixture(scope='module')
def tv36_app(database, make_site_app, tv36_site: Site) -> BycepsApp:
    app = make_site_app(tv36_site.server_name, tv36_site.id)
    with app.app_context():
        return app


@pytest.fixture(scope='module')
def gv_app(database, make_site_app, gv_site: Site) -> BycepsApp:
    app = make_site_app(gv_site.server_name, gv_site.id)
    with app.app_context():
        return app


@pytest.fixture(
    scope='module', params=['generic', 'totalverplant-36', 'genial-verplant']
)
def any_site_app(request, site_app, tv36_app, gv_app) -> BycepsApp:
    """Provide each site app that renders the tournament templates."""
    app = {
        'generic': site_app,
        'totalverplant-36': tv36_app,
        'genial-verplant': gv_app,
    }[request.param]
    assert app.jinja_env.undefined is StrictUndefined
    return app


@pytest.fixture(scope='module')
def strict_admin_app(admin_app) -> BycepsApp:
    assert admin_app.jinja_env.undefined is StrictUndefined
    return admin_app


@pytest.fixture(scope='module')
def german_translations(tmp_path_factory) -> Path:
    """Compile `messages.po` into a temporary catalogue (no `.mo` in the repo)."""
    target = tmp_path_factory.mktemp('substitute_routes_translations')
    for po_path in sorted(TRANSLATIONS_DIR.glob('*/LC_MESSAGES/messages.po')):
        locale = po_path.parent.parent.name
        with po_path.open('rb') as f:
            catalog = read_po(f, locale=locale)
        mo_path = target / locale / 'LC_MESSAGES' / 'messages.mo'
        mo_path.parent.mkdir(parents=True)
        with mo_path.open('wb') as f:
            write_mo(f, catalog)
    return target


@pytest.fixture(scope='module')
def german(german_translations: Path) -> NullTranslations:
    return Translations.load(str(german_translations), ['de'])


@pytest.fixture(scope='module')
def german_site_app(
    database, make_site_app, site: Site, german_translations: Path
) -> BycepsApp:
    app = make_site_app('de-substitutes.acmecon.test', site.id)
    babel = get_babel(app)
    babel.default_directories = [str(german_translations)]
    babel.translation_directories = [str(german_translations)]
    app.babel_instance.domain_instance.cache.clear()
    with app.app_context():
        return app


# ------------------------------------------------------------------- users


@pytest.fixture(scope='module')
def users(make_user, make_ticket_category, party):
    suffix = uuid4().hex[:8]
    created = [
        make_user(f'SubRt{i}-{suffix}', locale=Locale('en')) for i in range(9)
    ]
    category = make_ticket_category(party.id, f'Substitute Routes {suffix}')
    for index, user in enumerate(created):
        log_in_user(user.id)
        if index != TICKETLESS:
            ticket_creation_service.create_ticket(category, user, user=user)
    return created


def _make_logged_in(make_user, name, **kwargs):
    user = make_user(f'{name}-{uuid4().hex[:8]}', **kwargs)
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def orga(make_user):
    """Orga of one tournament of a test."""
    return _make_logged_in(make_user, 'SubOrga', locale=Locale('en'))


@pytest.fixture(scope='module')
def other_orga(make_user):
    """Orga of another tournament, holding no right here."""
    return _make_logged_in(make_user, 'SubOther', locale=Locale('en'))


@pytest.fixture(scope='module')
def german_user(make_user):
    return _make_logged_in(make_user, 'SubDe')


@pytest.fixture(scope='module')
def administrator(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.administrate',
            'lan_tournament.view',
        },
        screen_name=f'SubAdmin{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def view_only_admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.view'},
        screen_name=f'SubViewer{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


# ------------------------------------------------------------------- world


def _set_status(tournament_id, status):
    db.session.get(DbTournament, tournament_id).tournament_status = status.name
    db.session.commit()


def _add_match(tournament_id, teams):
    now = datetime.now(UTC).replace(tzinfo=None)
    match = DbTournamentMatch(
        generate_uuid7(), tournament_id, now, match_order=0, round=0
    )
    db.session.add(match)
    db.session.flush()
    for team in teams:
        db.session.add(
            DbTournamentMatchToContestant(
                generate_uuid7(), match.id, now, team_id=team.id
            )
        )
    db.session.commit()


def _purge(tournament_id):
    db.session.rollback()
    if tournament_repository.find_tournament(tournament_id) is not None:
        tournament_service.delete_tournament(tournament_id)
    for model in (DbMatchInvitation, DbMatchPairing, DbTournamentLogEntry):
        db.session.execute(
            delete(model).where(model.tournament_id == tournament_id)
        )
    db.session.commit()


@pytest.fixture
def world(party, users, monkeypatch):
    """Build running team tournaments: two teams, one match between them."""
    created = []
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', Mock())

    def build(*, orga=None):
        result = tournament_service.create_tournament(
            party.id,
            f'Substitute routes {generate_uuid7()}',
            contestant_type=ContestantType.TEAM,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            max_players_in_team=3,
        )
        assert result.is_ok(), result.unwrap_err()
        tournament, _ = result.unwrap()
        created.append(tournament.id)

        teams = []
        for captain, *members in (users[:3], users[3:5]):
            added = participant_service.admin_add_participant(
                tournament.id, captain.id
            )
            assert added.is_ok(), added.unwrap_err()
            created_team = team_service.create_team(
                tournament.id, f'Team {generate_uuid7()}', captain.id
            )
            assert created_team.is_ok(), created_team.unwrap_err()
            team, _ = created_team.unwrap()
            for member in members:
                added = participant_service.admin_add_participant(
                    tournament.id, member.id, team_id=team.id
                )
                assert added.is_ok(), added.unwrap_err()
            teams.append(team)

        if orga is not None:
            assigned = tournament_orga_service.assign_orga(
                tournament.id, orga.id, orga.id
            )
            assert assigned.is_ok(), assigned.unwrap_err()

        _set_status(tournament.id, TournamentStatus.ONGOING)
        _add_match(tournament.id, teams)
        return SimpleNamespace(
            tournament=tournament, team_a=teams[0], team_b=teams[1]
        )

    yield build
    for tournament_id in created:
        _purge(tournament_id)


# ----------------------------------------------------------------- service


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _participant(world, user):
    return tournament_repository.find_participant_by_user(
        world.tournament.id, user.id
    )


def _row(world, substitution):
    return tournament_substitute_repository.find_substitution(
        world.tournament.id, substitution.id
    )


def _rows(team):
    return tournament_substitute_repository.get_substitutions_for_team(team.id)


def _roster(team):
    return {m.user_id for m in team_service.get_team_members(team.id)}


def _request(world, users, outgoing, candidate, *, requester=None):
    requester = CAPTAIN_A if requester is None else requester
    return _ok(
        substitutes.request_substitute(
            world.tournament.id,
            outgoing_participant_id=_participant(world, users[outgoing]).id,
            candidate_user_id=users[candidate].id,
            note=None,
            requester=users[requester],
        )
    )


def _accepted(world, users, outgoing, candidate, *, requester=None):
    requested = _request(world, users, outgoing, candidate, requester=requester)
    return _ok(
        substitutes.accept_substitution(
            world.tournament.id, requested.id, candidate=users[candidate]
        )
    )


def _active(world, users, outgoing, candidate, reviewer, *, requester=None):
    accepted = _accepted(world, users, outgoing, candidate, requester=requester)
    return _ok(
        substitutes.approve_substitution(
            world.tournament.id, accepted.id, reviewer=reviewer, reason=None
        )
    )


# ------------------------------------------------------------------ client


def _get(app, path, user=None, *, headers=EN) -> str:
    with http_client(app, user_id=None if user is None else user.id) as client:
        response = client.get(path, headers=headers)
    assert response.status_code == 200, (path, response.status_code)
    return response.get_data(as_text=True)


def _post(app, user, path, *, headers=EN, **data):
    """Return the response and the flashed messages as `(category, text)`."""
    with http_client(app, user_id=None if user is None else user.id) as client:
        response = client.post(path, data=data, headers=headers)
        with client.session_transaction() as session:
            flashes = [
                (message['category'], message['text'])
                for _, message in session.get('_flashes', [])
            ]
    return response, flashes


def _forms(html: str) -> set[str]:
    """Return the target of every form and every button of the page."""
    return set(re.findall(r'(?<![\w-])(?:form)?action="([^"]*)"', html))


def _request_path(world) -> str:
    return (
        f'{SITE}/{world.tournament.id}/teams/{world.team_a.id}'
        '/substitutions/request'
    )


def _sub_path(world, substitution, verb) -> str:
    return (
        f'{SITE}/{world.tournament.id}/substitutions/{substitution.id}/{verb}'
    )


def _orga_path(world, substitution, verb) -> str:
    return (
        f'{SITE}/orga/tournaments/{world.tournament.id}'
        f'/substitutions/{substitution.id}/{verb}'
    )


def _admin_target(team, tail) -> str:
    return f'{SITE}/teams/{team.id}/substitutions/{tail}'


def _admin_path(team, tail) -> str:
    return f'{ADMIN_HOST}{_admin_target(team, tail)}'


# -------------------------------------------------------------------- site


def test_captain_request_route_requires_captain_or_self(
    any_site_app, world, users
):
    app = any_site_app
    w = world()
    path = _request_path(w)
    team_page = f'{SITE}/teams/{w.team_a.id}'
    outgoing = {
        i: str(_participant(w, users[i]).id)
        for i in (CAPTAIN_A, MEMBER_A1, MEMBER_A2)
    }
    option = {i: f'<option value="{pid}">' for i, pid in outgoing.items()}
    candidate = users[CANDIDATE]

    # The captain may ask for every member, a member only for themself, and
    # nobody else is offered the form.
    page = _get(app, team_page, users[CAPTAIN_A])
    assert path in _forms(page)
    assert all(tag in page for tag in option.values())
    page = _get(app, team_page, users[MEMBER_A2])
    assert path in _forms(page)
    assert option[MEMBER_A2] in page
    assert option[MEMBER_A1] not in page and option[CAPTAIN_A] not in page
    for viewer in (users[CAPTAIN_B], users[BYSTANDER], None):
        assert path not in _forms(_get(app, team_page, viewer))

    # A third member, the other captain and a bystander cannot ask for a
    # replacement of somebody else, whatever identity the form claims.
    for user in (MEMBER_A2, CAPTAIN_B, BYSTANDER):
        response, flashes = _post(
            app,
            users[user],
            path,
            outgoing_participant_id=outgoing[MEMBER_A1],
            screen_name=candidate.screen_name,
            requester_id=str(users[CAPTAIN_A].id),
            user_id=str(users[CAPTAIN_A].id),
        )
        assert response.status_code == 302
        assert flashes == [
            ('danger', f'Could not request the substitute: {NOT_ALLOWED}')
        ], users[user].screen_name
    assert _rows(w.team_a) == []

    # The captain asks for a member, a member for themself.
    response, flashes = _post(
        app,
        users[CAPTAIN_A],
        path,
        outgoing_participant_id=outgoing[MEMBER_A1],
        screen_name=candidate.screen_name,
        note=' Has to leave ',
    )
    assert response.status_code == 302
    assert response.headers['Location'].endswith(team_page)
    assert flashes == [
        (
            'success',
            f'A substitute request has been sent to {candidate.screen_name}.',
        )
    ]
    other = users[OTHER_CANDIDATE]
    response, flashes = _post(
        app,
        users[MEMBER_A2],
        path,
        outgoing_participant_id=outgoing[MEMBER_A2],
        screen_name=other.screen_name,
    )
    assert flashes == [
        (
            'success',
            f'A substitute request has been sent to {other.screen_name}.',
        )
    ]

    rows = {row.outgoing_user_id: row for row in _rows(w.team_a)}
    assert set(rows) == {users[MEMBER_A1].id, users[MEMBER_A2].id}
    by_captain, by_member = rows[users[MEMBER_A1].id], rows[users[MEMBER_A2].id]
    assert (
        by_captain.status,
        by_captain.source,
        by_captain.requested_by,
        by_captain.candidate_user_id,
        by_captain.note,
    ) == (
        S.REQUESTED,
        SubstitutionSource.REQUEST,
        users[CAPTAIN_A].id,
        candidate.id,
        'Has to leave',
    )
    assert (by_member.status, by_member.requested_by) == (
        S.REQUESTED,
        users[MEMBER_A2].id,
    )
    assert _rows(w.team_b) == []


def test_accept_route_only_for_candidate(any_site_app, world, users):
    app = any_site_app
    w = world()
    candidate = users[CANDIDATE]
    substitution = _request(w, users, MEMBER_A1, CANDIDATE)
    accept = _sub_path(w, substitution, 'accept')
    decline = _sub_path(w, substitution, 'decline')
    tournament_page = f'{SITE}/{w.tournament.id}'

    # Only the candidate is offered the answer.
    page = _get(app, tournament_page, candidate)
    assert {accept, decline} <= _forms(page)
    for viewer in (
        users[CAPTAIN_A],
        users[MEMBER_A1],
        users[MEMBER_A2],
        users[CAPTAIN_B],
        users[OTHER_CANDIDATE],
        users[BYSTANDER],
        None,
    ):
        shown = _forms(_get(app, tournament_page, viewer))
        assert not {accept, decline} & shown, viewer

    # Nobody else can accept, not the requester, not the outgoing member, and
    # a forged candidate field changes nothing.
    for user in (CAPTAIN_A, MEMBER_A1, CAPTAIN_B, OTHER_CANDIDATE, BYSTANDER):
        response, flashes = _post(
            app,
            users[user],
            accept,
            candidate_id=str(candidate.id),
            candidate_user_id=str(candidate.id),
            user_id=str(candidate.id),
        )
        assert response.status_code == 302
        assert flashes == [
            ('danger', f'Could not accept the offer: {NOT_ALLOWED}')
        ], users[user].screen_name
        assert _row(w, substitution).status == S.REQUESTED
    assert _participant(w, candidate) is None

    # The candidate accepts: the request waits for the orga.
    response, flashes = _post(app, candidate, accept)
    assert response.status_code == 302
    assert response.headers['Location'].endswith(tournament_page)
    assert flashes == [
        (
            'success',
            (
                'You accepted the offer. An orga reviews the request before'
                ' you join the team.'
            ),
        )
    ]
    accepted = _row(w, substitution)
    assert accepted.status == S.ACCEPTED
    assert accepted.candidate_responded_at is not None
    assert _participant(w, candidate) is None
    assert _participant(w, users[MEMBER_A1]) is not None
    assert accept not in _forms(_get(app, tournament_page, candidate))

    # An answered offer cannot be answered again.
    response, flashes = _post(app, candidate, accept)
    assert flashes == [
        (
            'danger',
            (
                'Could not accept the offer:'
                f' {substitutes.SUBSTITUTION_STATUS_ERROR}'
            ),
        )
    ]


def test_orga_return_original_route_scoped(
    any_site_app, world, users, orga, other_orga
):
    app = any_site_app
    w = world(orga=orga)
    world(orga=other_orga)
    outgoing, candidate = users[MEMBER_A1], users[CANDIDATE]
    substitution = _active(w, users, MEMBER_A1, CANDIDATE, orga)
    path = _orga_path(w, substitution, 'return')
    tournament_page = f'{SITE}/{w.tournament.id}'

    # The orga panel offers the return to the orga of this tournament only.
    assert path in _forms(_get(app, tournament_page, orga))
    for viewer in (
        users[CAPTAIN_A],
        users[MEMBER_A2],
        outgoing,
        candidate,
        users[BYSTANDER],
        other_orga,
        None,
    ):
        assert path not in _forms(_get(app, tournament_page, viewer)), viewer

    # Nobody else may return the original: not a bystander, a captain, the
    # outgoing or the substituting player, and not the orga of another
    # tournament.
    for user in (
        users[BYSTANDER],
        users[CAPTAIN_A],
        outgoing,
        candidate,
        other_orga,
    ):
        response, flashes = _post(app, user, path, reason='Back')
        assert response.status_code == 403, user.screen_name
        assert _row(w, substitution).status == S.ACTIVE
    assert _participant(w, outgoing) is None
    assert _participant(w, candidate) is not None

    # The orga must give a reason.
    response, flashes = _post(app, orga, path, reason='')
    assert [category for category, _ in flashes] == ['danger']
    assert substitutes.SUBSTITUTE_REASON_REQUIRED_ERROR in flashes[0][1]
    assert _row(w, substitution).status == S.ACTIVE

    # The orga of the tournament brings the original back.
    response, flashes = _post(app, orga, path, reason='  Back again ')
    assert response.status_code == 302
    assert response.headers['Location'].endswith(tournament_page)
    assert flashes == [
        ('success', 'The original player has returned to the team.')
    ]
    returned = _row(w, substitution)
    assert returned.status == S.RETURNED
    assert returned.return_reason == 'Back again'
    assert returned.returned_by == orga.id
    assert _participant(w, outgoing) is not None
    assert _participant(w, candidate) is None
    assert path not in _forms(_get(app, tournament_page, orga))


def test_orga_panel_hides_the_return_while_the_original_is_disqualified(
    any_site_app, world, users, orga
):
    app = any_site_app
    w = world(orga=orga)
    outgoing = users[MEMBER_A1]
    original = _participant(w, outgoing)
    substitution = _active(w, users, MEMBER_A1, CANDIDATE, orga)
    path = _orga_path(w, substitution, 'return')
    tournament_page = f'{SITE}/{w.tournament.id}'
    reason_field = f'orga_substitution_reason_{substitution.id}'

    _ok(
        disqualifications.disqualify(
            w.tournament.id,
            participant_id=original.id,
            public_text='Cheating',
            initiator=orga,
        )
    )

    page = _get(app, tournament_page, orga)
    assert path not in _forms(page)
    assert reason_field not in page
    assert 'The original player is disqualified.' in page

    (ban,) = tournament_ruling_repository.get_active_for_tournament(
        w.tournament.id
    )
    _ok(disqualifications.lift(ban.id, orga.id))

    page = _get(app, tournament_page, orga)
    assert path in _forms(page)
    assert reason_field in page
    assert 'The original player is disqualified.' not in page


def test_site_rows_do_not_call_a_disqualified_substitute_active(
    any_site_app, world, users, orga
):
    app = any_site_app
    w = world(orga=orga)
    _active(w, users, MEMBER_A1, CANDIDATE, orga)
    tournament_page = f'{SITE}/{w.tournament.id}'
    team_page = f'{SITE}/teams/{w.team_a.id}'
    active = re.compile(r'ov-stamp--success">Active<')
    assert active.search(_get(app, tournament_page, orga))
    assert active.search(_get(app, team_page, users[CAPTAIN_A]))

    _ok(
        disqualifications.disqualify(
            w.tournament.id,
            participant_id=_participant(w, users[CANDIDATE]).id,
            public_text='Cheating',
            initiator=orga,
        )
    )

    for page in (
        _get(app, tournament_page, orga),
        _get(app, team_page, users[CAPTAIN_A]),
    ):
        assert not active.search(page)
        assert 'Substitute disqualified' in page

    (ban,) = tournament_ruling_repository.get_active_for_tournament(
        w.tournament.id
    )
    _ok(disqualifications.lift(ban.id, orga.id))

    for page in (
        _get(app, tournament_page, orga),
        _get(app, team_page, users[CAPTAIN_A]),
    ):
        assert not active.search(page)
        assert 'Substitute no longer in the team' in page


def _build_row_for(verb, world, users, reviewer):
    """Build a row the orga route of the verb can act on."""
    if verb == 'approve':
        return _accepted(world, users, MEMBER_A1, CANDIDATE)
    if verb == 'reject':
        return _request(world, users, MEMBER_A1, CANDIDATE)
    return _active(world, users, MEMBER_A1, CANDIDATE, reviewer)


ORGA_VERBS = {
    'approve': (
        'Could not approve the substitution: %s',
        'The substitution has been approved.',
    ),
    'reject': (
        'Could not reject the substitution: %s',
        'The substitution has been rejected.',
    ),
    'return': (
        'Could not return the original player: %s',
        'The original player has returned to the team.',
    ),
}


@pytest.mark.parametrize('verb', list(ORGA_VERBS))
def test_orga_of_other_tournament_cannot_act_on_substitution(
    verb, site_app, world, users, orga, other_orga
):
    frame, success = ORGA_VERBS[verb]
    own = world(orga=orga)
    foreign = world(orga=other_orga)
    own_row = _build_row_for(verb, own, users, orga)
    foreign_row = _build_row_for(verb, foreign, users, other_orga)
    foreign_roster = _roster(foreign.team_a)

    # The id of a row of another tournament is not found under the URL of the
    # orga's own tournament, and the other tournament's row stays as it was.
    response, flashes = _post(
        site_app,
        orga,
        _orga_path(own, foreign_row, verb),
        reason='Wrong tournament',
    )
    assert response.status_code == 302
    assert flashes == [('danger', frame % NOT_FOUND)]
    assert _row(foreign, foreign_row) == foreign_row
    assert _roster(foreign.team_a) == foreign_roster
    assert _row(own, own_row) == own_row

    # The orga holds no right in the other tournament.
    response, flashes = _post(
        site_app,
        orga,
        _orga_path(foreign, foreign_row, verb),
        reason='Wrong tournament',
    )
    assert response.status_code == 403
    assert flashes == []
    assert _row(foreign, foreign_row) == foreign_row
    assert _roster(foreign.team_a) == foreign_roster

    # The same call works on the row of the orga's own tournament.
    response, flashes = _post(
        site_app, orga, _orga_path(own, own_row, verb), reason='Own tournament'
    )
    assert response.status_code == 302
    assert flashes == [('success', success)]
    assert _row(own, own_row).status != own_row.status
    assert _row(foreign, foreign_row) == foreign_row


def test_decline_and_cancel_routes(any_site_app, world, users):
    app = any_site_app
    w = world()
    candidate, captain = users[CANDIDATE], users[CAPTAIN_A]
    team_page = f'{SITE}/teams/{w.team_a.id}'

    declined = _request(w, users, MEMBER_A1, CANDIDATE)
    decline = _sub_path(w, declined, 'decline')
    for user in (captain, users[MEMBER_A1], users[BYSTANDER]):
        response, flashes = _post(app, user, decline, reason='No')
        assert flashes == [
            ('danger', f'Could not decline the offer: {NOT_ALLOWED}')
        ], user.screen_name
    assert _row(w, declined).status == S.REQUESTED

    response, flashes = _post(app, candidate, decline, reason=' No time ')
    assert response.status_code == 302
    assert response.headers['Location'].endswith(f'{SITE}/{w.tournament.id}')
    assert flashes == [('success', 'You declined the offer.')]
    row = _row(w, declined)
    assert (row.status, row.decline_reason) == (S.DECLINED, 'No time')
    assert _participant(w, candidate) is None

    # Only the requester may withdraw an open request.
    open_row = _request(w, users, MEMBER_A2, OTHER_CANDIDATE)
    cancel = _sub_path(w, open_row, 'cancel')
    assert cancel in _forms(_get(app, team_page, captain))
    for viewer in (users[MEMBER_A2], users[MEMBER_A1], users[OTHER_CANDIDATE]):
        assert cancel not in _forms(_get(app, team_page, viewer))
        response, flashes = _post(app, viewer, cancel)
        assert flashes == [
            ('danger', f'Could not cancel the request: {NOT_ALLOWED}')
        ], viewer.screen_name
    assert _row(w, open_row).status == S.REQUESTED

    # The id of a row of another tournament is not found.
    foreign = world()
    foreign_row = _request(foreign, users, MEMBER_A2, OTHER_CANDIDATE)
    response, flashes = _post(app, captain, _sub_path(w, foreign_row, 'cancel'))
    assert response.status_code == 404
    assert _row(foreign, foreign_row).status == S.REQUESTED

    response, flashes = _post(app, captain, cancel)
    assert response.status_code == 302
    assert response.headers['Location'].endswith(team_page)
    assert flashes == [('success', 'The request has been cancelled.')]
    assert _row(w, open_row).status == S.CANCELLED
    assert cancel not in _forms(_get(app, team_page, captain))


def test_unknown_and_ineligible_names_get_the_same_refusal(
    site_app, world, users, orga
):
    w = world(orga=orga)
    outgoing = str(_participant(w, users[MEMBER_A1]).id)
    insert = f'{SITE}/orga/tournaments/{w.tournament.id}/substitutions/insert'
    names = [
        f'NoSuchUser-{uuid4().hex[:8]}',
        users[TICKETLESS].screen_name,
        users[MEMBER_A2].screen_name,
        users[CAPTAIN_B].screen_name,
    ]

    for path, user, data, frame in (
        (
            _request_path(w),
            users[CAPTAIN_A],
            {},
            'Could not request the substitute: %s',
        ),
        (
            insert,
            orga,
            {'reason': 'Illness'},
            'Could not insert the substitute: %s',
        ),
    ):
        texts = set()
        for name in names:
            response, flashes = _post(
                site_app,
                user,
                path,
                outgoing_participant_id=outgoing,
                screen_name=name,
                **data,
            )
            assert response.status_code == 302
            assert [category for category, _ in flashes] == ['danger']
            texts.add(flashes[0][1])
        assert texts == {frame % NOT_ELIGIBLE}, path
    assert _rows(w.team_a) == []


def test_orga_insert_route_creates_an_offer(any_site_app, world, users, orga):
    app = any_site_app
    w = world(orga=orga)
    tournament_page = f'{SITE}/{w.tournament.id}'
    insert = f'{SITE}/orga/tournaments/{w.tournament.id}/substitutions/insert'
    outgoing = users[MEMBER_A1]
    outgoing_id = str(_participant(w, outgoing).id)
    candidate = users[CANDIDATE]
    data = {
        'outgoing_participant_id': outgoing_id,
        'screen_name': candidate.screen_name,
        'reason': ' Illness, confidential ',
    }

    # The form is the orga's; everybody else gets none and no access.
    assert insert in _forms(_get(app, tournament_page, orga))
    for viewer in (users[CAPTAIN_A], candidate, users[BYSTANDER], None):
        assert insert not in _forms(_get(app, tournament_page, viewer))
    for user in (users[CAPTAIN_A], users[BYSTANDER]):
        response, flashes = _post(app, user, insert, **data)
        assert response.status_code == 403
    for missing in ('reason', 'screen_name', 'outgoing_participant_id'):
        response, flashes = _post(
            app, orga, insert, **{k: v for k, v in data.items() if k != missing}
        )
        assert [category for category, _ in flashes] == ['danger'], missing
    response, flashes = _post(app, orga, insert, **{**data, 'reason': '  '})
    assert [category for category, _ in flashes] == ['danger']
    assert _rows(w.team_a) == []

    # It creates an offer: nobody is swapped before the candidate accepts.
    response, flashes = _post(app, orga, insert, **data)
    assert response.status_code == 302
    assert response.headers['Location'].endswith(tournament_page)
    assert flashes == [
        (
            'success',
            f'A substitute offer has been sent to {candidate.screen_name}.',
        )
    ]
    (offer,) = _rows(w.team_a)
    assert (offer.status, offer.source) == (
        S.REQUESTED,
        SubstitutionSource.ADMIN_DIRECT,
    )
    assert offer.requested_by == orga.id
    assert _participant(w, outgoing) is not None
    assert _participant(w, candidate) is None

    # The candidate sees the offer, not the orga's reason, and joining the
    # team takes no review.
    accept = _sub_path(w, offer, 'accept')
    page = _get(app, tournament_page, candidate)
    assert accept in _forms(page)
    assert 'confidential' not in page
    response, flashes = _post(app, candidate, accept)
    assert flashes == [
        ('success', 'You accepted the offer and joined the team.')
    ]
    assert _row(w, offer).status == S.ACTIVE
    assert _participant(w, outgoing) is None
    assert _participant(w, candidate).team_id == w.team_a.id


def test_substitute_routes_refuse_anonymous_and_non_orga(
    site_app, strict_admin_app, world, users, orga
):
    w = world(orga=orga)
    substitution = _request(w, users, MEMBER_A1, CANDIDATE)
    insert = f'{SITE}/orga/tournaments/{w.tournament.id}/substitutions/insert'
    orga_posts = [
        _orga_path(w, substitution, 'approve'),
        _orga_path(w, substitution, 'reject'),
        _orga_path(w, substitution, 'return'),
        insert,
    ]
    site_posts = orga_posts + [
        _request_path(w),
        _sub_path(w, substitution, 'accept'),
        _sub_path(w, substitution, 'decline'),
        _sub_path(w, substitution, 'cancel'),
    ]
    data = {
        'reason': 'Reason',
        'outgoing_participant_id': str(_participant(w, users[MEMBER_A2]).id),
        'screen_name': users[OTHER_CANDIDATE].screen_name,
    }

    # Anonymous visitors are sent to the log-in, and nothing happens.
    for path in site_posts:
        response, flashes = _post(site_app, None, path, **data)
        assert response.status_code == 302, path
        assert '/authentication/log_in' in response.headers['Location'], path
        assert not [text for _, text in flashes if 'ubstitut' in text]

    # Logged-in users without a right in this tournament get no access.
    for user in (users[BYSTANDER], users[CAPTAIN_A], users[CANDIDATE]):
        for path in orga_posts:
            response, _ = _post(site_app, user, path, **data)
            assert response.status_code == 403, (user.screen_name, path)

    # The admin routes want a login as well.
    for tail in ('insert', f'{substitution.id}/approve'):
        response, _ = _post(
            strict_admin_app, None, _admin_path(w.team_a, tail), **data
        )
        assert response.status_code == 403, tail

    assert _row(w, substitution).status == S.REQUESTED
    assert [r.id for r in _rows(w.team_a)] == [substitution.id]


def test_site_substitute_errors_are_translated(
    german_site_app, german, world, users, german_user
):
    w = world()
    substitution = _request(w, users, MEMBER_A1, CANDIDATE)
    outgoing = str(_participant(w, users[MEMBER_A2]).id)

    def translated(msgid, **values):
        text = german.gettext(msgid) % values
        assert text != msgid % values, msgid
        return text

    # The frame and the service message are both translated.
    for path, data, frame, error in (
        (
            _sub_path(w, substitution, 'accept'),
            {},
            'Could not accept the offer: %(error)s',
            NOT_ALLOWED,
        ),
        (
            _sub_path(w, substitution, 'cancel'),
            {},
            'Could not cancel the request: %(error)s',
            NOT_ALLOWED,
        ),
        (
            _request_path(w),
            {
                'outgoing_participant_id': outgoing,
                'screen_name': f'NoSuchUser-{uuid4().hex[:8]}',
            },
            'Could not request the substitute: %(error)s',
            NOT_ELIGIBLE,
        ),
    ):
        response, flashes = _post(
            german_site_app, german_user, path, headers=DE, **data
        )
        assert response.status_code == 302
        assert flashes == [
            ('danger', translated(frame, error=translated(error)))
        ], path
    assert _row(w, substitution).status == S.REQUESTED


# ------------------------------------------------------------------- admin


def test_admin_approve_route_permission(
    strict_admin_app, world, users, administrator, view_only_admin
):
    app = strict_admin_app
    w = world()
    team_a_page = f'{ADMIN_HOST}{SITE}/teams/{w.team_a.id}'
    team_b_page = f'{ADMIN_HOST}{SITE}/teams/{w.team_b.id}'
    accepted = _accepted(w, users, MEMBER_A1, CANDIDATE)
    requested = _request(w, users, MEMBER_A2, OTHER_CANDIDATE)
    active = _active(
        w,
        users,
        MEMBER_B,
        BYSTANDER,
        administrator,
        requester=CAPTAIN_B,
    )
    calls = [
        (w.team_a, 'approve', accepted),
        (w.team_a, 'reject', requested),
        (w.team_b, 'return', active),
    ]

    def snapshot():
        return [_row(w, row) for _, _, row in calls], _rows(w.team_a)

    before = snapshot()
    rosters = (_roster(w.team_a), _roster(w.team_b))

    # A user who may only view sees the rows, no control, and gets 403 on
    # every substitute POST, as does an anonymous visitor.
    for actor in (view_only_admin, None):
        for team, verb, row in calls:
            response, flashes = _post(
                app,
                actor,
                _admin_path(team, f'{row.id}/{verb}'),
                reason='Not allowed',
            )
            assert response.status_code == 403, (verb, actor)
        response, flashes = _post(
            app,
            actor,
            _admin_path(w.team_a, 'insert'),
            outgoing_participant_id=str(_participant(w, users[MEMBER_A1]).id),
            screen_name=users[CANDIDATE].screen_name,
            reason='Not allowed',
        )
        assert response.status_code == 403
    assert snapshot() == before
    assert (_roster(w.team_a), _roster(w.team_b)) == rosters
    page = _get(app, team_a_page, view_only_admin)
    assert users[MEMBER_A1].screen_name in page
    assert not [url for url in _forms(page) if '/substitutions/' in url]

    # The administrator is offered each control for the rows it fits.
    page = _get(app, team_a_page, administrator)
    approve = _admin_target(w.team_a, f'{accepted.id}/approve')
    assert approve in _forms(page)
    assert _admin_target(w.team_a, f'{requested.id}/reject') in _forms(page)
    assert _admin_target(w.team_a, f'{requested.id}/approve') not in _forms(
        page
    )
    assert _admin_target(w.team_b, f'{active.id}/return') in _forms(
        _get(app, team_b_page, administrator)
    )

    # Approving a row that awaits its candidate is refused, even through a
    # crafted POST.
    response, flashes = _post(
        app,
        administrator,
        _admin_path(w.team_a, f'{requested.id}/approve'),
        reason='',
    )
    assert response.status_code == 302
    assert flashes == [
        (
            'danger',
            (
                'Could not approve the substitution:'
                f' {substitutes.SUBSTITUTE_AWAITING_CANDIDATE_ERROR}'
            ),
        )
    ]
    assert _row(w, requested) == requested

    # The administrator approves, rejects and returns.
    response, flashes = _post(
        app,
        administrator,
        _admin_path(w.team_a, f'{accepted.id}/approve'),
        reason='  Looks fine ',
    )
    assert response.status_code == 302
    assert response.headers['Location'].endswith(f'/teams/{w.team_a.id}')
    assert flashes == [('success', 'The substitution has been approved.')]
    row = _row(w, accepted)
    assert (row.status, row.reviewed_by, row.review_reason) == (
        S.ACTIVE,
        administrator.id,
        'Looks fine',
    )
    assert _participant(w, users[MEMBER_A1]) is None
    assert _participant(w, users[CANDIDATE]).team_id == w.team_a.id

    response, flashes = _post(
        app,
        administrator,
        _admin_path(w.team_a, f'{requested.id}/reject'),
        reason='Not needed',
    )
    assert flashes == [('success', 'The substitution has been rejected.')]
    assert _row(w, requested).status == S.REJECTED

    response, flashes = _post(
        app,
        administrator,
        _admin_path(w.team_b, f'{active.id}/return'),
        reason='Back again',
    )
    assert flashes == [('success', 'The original player is back in the team.')]
    row = _row(w, active)
    assert (row.status, row.returned_by) == (S.RETURNED, administrator.id)
    assert _participant(w, users[MEMBER_B]) is not None
    assert _participant(w, users[BYSTANDER]) is None


def test_admin_insert_route_creates_an_offer(
    strict_admin_app, site_app, world, users, administrator
):
    w = world()
    path = _admin_path(w.team_a, 'insert')
    outgoing = users[MEMBER_A1]
    data = {
        'outgoing_participant_id': str(_participant(w, outgoing).id),
        'screen_name': users[CANDIDATE].screen_name,
        'reason': 'Captain asked',
    }
    foreign_member = str(_participant(w, users[MEMBER_B]).id)

    # The form is the administrator's.
    page = _get(
        strict_admin_app,
        f'{ADMIN_HOST}{SITE}/teams/{w.team_a.id}',
        administrator,
    )
    assert _admin_target(w.team_a, 'insert') in _forms(page)

    # The form refuses what the form cannot take, the service what it must not.
    for refused in (
        {'reason': ''},
        {'screen_name': f'NoSuchUser-{uuid4().hex[:8]}'},
        {'outgoing_participant_id': foreign_member},
        {'outgoing_participant_id': str(uuid4())},
    ):
        response, flashes = _post(
            strict_admin_app, administrator, path, **{**data, **refused}
        )
        assert response.status_code == 302
        assert [category for category, _ in flashes] == ['danger'], refused
    response, flashes = _post(
        strict_admin_app, administrator, path, **{**data, 'reason': '   '}
    )
    assert [category for category, _ in flashes] == ['danger']
    assert substitutes.SUBSTITUTE_REASON_REQUIRED_ERROR in flashes[0][1]
    response, flashes = _post(
        strict_admin_app,
        administrator,
        path,
        **{**data, 'screen_name': users[TICKETLESS].screen_name},
    )
    assert flashes == [
        ('danger', f'Could not insert a substitute: {NOT_ELIGIBLE}')
    ]
    assert _rows(w.team_a) == []

    # It creates an offer: nobody is swapped before the candidate accepts.
    response, flashes = _post(strict_admin_app, administrator, path, **data)
    assert response.status_code == 302
    assert response.headers['Location'].endswith(f'/teams/{w.team_a.id}')
    assert flashes == [
        (
            'success',
            f'{users[CANDIDATE].screen_name} has been offered the place.',
        )
    ]
    (offer,) = _rows(w.team_a)
    assert (offer.status, offer.source, offer.requested_by) == (
        S.REQUESTED,
        SubstitutionSource.ADMIN_DIRECT,
        administrator.id,
    )
    assert _participant(w, outgoing) is not None
    assert _participant(w, users[CANDIDATE]) is None

    # A second open offer for the same member is refused.
    response, flashes = _post(
        strict_admin_app,
        administrator,
        path,
        **{**data, 'screen_name': users[OTHER_CANDIDATE].screen_name},
    )
    assert flashes == [
        (
            'danger',
            f'Could not insert a substitute: {substitutes.SUBSTITUTION_OPEN_ERROR}',
        )
    ]
    assert len(_rows(w.team_a)) == 1

    # The offer reaches the candidate on the site, and accepting it takes
    # the place at once.
    accept = _sub_path(w, offer, 'accept')
    assert accept in _forms(
        _get(site_app, f'{SITE}/{w.tournament.id}', users[CANDIDATE])
    )
    response, flashes = _post(site_app, users[CANDIDATE], accept)
    assert flashes == [
        ('success', 'You accepted the offer and joined the team.')
    ]
    assert _row(w, offer).status == S.ACTIVE
    assert _participant(w, outgoing) is None
    assert _participant(w, users[CANDIDATE]).team_id == w.team_a.id


def test_admin_substitute_routes_find_only_rows_of_the_team(
    strict_admin_app, world, users, administrator
):
    app = strict_admin_app
    w = world()
    other = world()
    own_row = _request(w, users, MEMBER_A1, CANDIDATE)
    team_b_row = _request(
        w, users, MEMBER_B, OTHER_CANDIDATE, requester=CAPTAIN_B
    )
    other_row = _request(other, users, MEMBER_A1, CANDIDATE)
    before = (
        _row(w, own_row),
        _row(w, team_b_row),
        _row(other, other_row),
    )

    # A row of another team or tournament, a malformed id and an unknown id
    # are not found, and the service does not even run.
    for verb in ('approve', 'reject', 'return'):
        for team, substitution_id in (
            (w.team_a, team_b_row.id),
            (w.team_b, own_row.id),
            (w.team_a, other_row.id),
            (other.team_a, own_row.id),
            (w.team_a, 'not-a-uuid'),
            (w.team_a, uuid4()),
        ):
            response, flashes = _post(
                app,
                administrator,
                _admin_path(team, f'{substitution_id}/{verb}'),
                reason='Wrong team',
            )
            assert response.status_code == 404, (verb, team.id, substitution_id)
            assert flashes == []

    response, flashes = _post(
        app,
        administrator,
        f'{ADMIN_HOST}{SITE}/teams/{uuid4()}/substitutions/insert',
        reason='Unknown team',
    )
    assert response.status_code == 404
    assert (
        _row(w, own_row),
        _row(w, team_b_row),
        _row(other, other_row),
    ) == before


# ------------------------------------------------------------------- hints


OFFER_HINT = 'The substitution binds 3 coins, you have 2 free.'
ORGA_HINT = 'Too few coins'


@pytest.fixture
def coins(party, administrator):
    """Set the party's coins, and switch them off again afterwards."""

    def _set(default, *, enabled=True):
        current = tournament_coin_repository.find_settings(party.id)
        changed = tournament_coin_service.set_party_coin_settings(
            party.id,
            enabled=enabled,
            default_coins=default,
            expected_revision=0 if current is None else current.revision,
            confirm_overbook=True,
            initiator=administrator,
        )
        assert changed.is_ok(), changed.unwrap_err()

    yield _set
    _set(0, enabled=False)


def _set_cost(world, cost):
    db.session.get(DbTournament, world.tournament.id).coin_cost = cost
    db.session.commit()


def test_offer_warns_only_the_candidate_who_lacks_coins(
    any_site_app, world, users, coins
):
    app = any_site_app
    w = world()
    _set_cost(w, 3)
    coins(2)
    _request(w, users, MEMBER_A1, CANDIDATE)
    page_url = f'{SITE}/{w.tournament.id}'
    team_url = f'{SITE}/teams/{w.team_a.id}'
    candidate = users[CANDIDATE]

    page = _get(app, page_url, candidate)
    assert OFFER_HINT in page
    assert any(path.endswith('/accept') for path in _forms(page))
    # Nobody else learns the standing of the candidate.
    for viewer in (users[CAPTAIN_A], users[MEMBER_A1]):
        for url in (page_url, team_url):
            html = _get(app, url, viewer)
            assert 'data-coin-substitute' not in html
            assert ORGA_HINT not in html

    for default, enabled in ((3, True), (2, False)):
        coins(default, enabled=enabled)
        assert 'data-coin-substitute' not in _get(app, page_url, candidate)
    coins(2)
    _set_cost(w, 0)
    assert 'data-coin-substitute' not in _get(app, page_url, candidate)


@pytest.mark.parametrize('accepted', [False, True])
def test_orga_views_mark_a_candidate_who_lacks_coins(
    any_site_app,
    strict_admin_app,
    world,
    users,
    orga,
    administrator,
    coins,
    accepted,
):
    w = world(orga=orga)
    _set_cost(w, 3)
    coins(2)
    build = _accepted if accepted else _request
    build(w, users, MEMBER_A1, CANDIDATE)
    views = [
        (any_site_app, f'{SITE}/{w.tournament.id}', orga),
        (
            strict_admin_app,
            f'{ADMIN_HOST}{SITE}/teams/{w.team_a.id}',
            administrator,
        ),
    ]

    for app, url, viewer in views:
        assert ORGA_HINT in _get(app, url, viewer)
    coins(3)
    for app, url, viewer in views:
        assert ORGA_HINT not in _get(app, url, viewer)


@pytest.mark.parametrize('surface', ['orga', 'admin'])
def test_approval_refused_for_coins_names_the_candidate(
    site_app,
    strict_admin_app,
    world,
    users,
    orga,
    administrator,
    coins,
    surface,
):
    w = world(orga=orga)
    _set_cost(w, 3)
    coins(2)
    substitution = _accepted(w, users, MEMBER_A1, CANDIDATE)
    app, user, path = (
        (site_app, orga, _orga_path(w, substitution, 'approve'))
        if surface == 'orga'
        else (
            strict_admin_app,
            administrator,
            _admin_path(w.team_a, f'{substitution.id}/approve'),
        )
    )

    response, flashes = _post(app, user, path, reason='')

    assert response.status_code == 302
    assert flashes == [
        (
            'danger',
            (
                f'Could not approve the substitution of'
                f' {users[CANDIDATE].screen_name}: Not enough free coins.'
            ),
        )
    ]
    assert _row(w, substitution).status == S.ACCEPTED


# ------------------------------------------------------------- create team


def test_create_team_is_offered_only_when_it_can_succeed(
    any_site_app, party, users, make_user
):
    app = any_site_app
    result = tournament_service.create_tournament(
        party.id,
        f'Create link {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_teams=1,
        max_players_in_team=3,
        # With a waitlist, a full tournament still offers a team that waits.
        details=TournamentDetails(waitlist_enabled=False),
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    teams_url = f'{SITE}/{tournament.id}/teams'
    create_url = f'{teams_url}/create'
    view_url = f'{SITE}/{tournament.id}'
    outsider, teamless, captain, ticketless = (
        users[BYSTANDER],
        users[CANDIDATE],
        users[CAPTAIN_A],
        users[TICKETLESS],
    )

    def offered(user):
        return f'href="{create_url}"' in _get(app, teams_url, user)

    def refused(user, message):
        with http_client(app, user_id=user.id) as client:
            response = client.get(create_url, headers=EN)
            assert response.status_code == 302
            assert response.headers['Location'].endswith(view_url)
            with client.session_transaction() as session:
                texts = [m['text'] for _, m in session.pop('_flashes')]
        assert texts == [message]

    try:
        for user in (teamless, captain):
            added = participant_service.admin_add_participant(
                tournament.id, user.id
            )
            assert added.is_ok(), added.unwrap_err()

        assert offered(outsider)
        assert not offered(ticketless)
        assert offered(teamless)
        assert offered(captain)
        assert f'href="{create_url}"' not in _get(app, teams_url)
        no_ticket = 'You must have a valid ticket for this party to join.'
        refused(ticketless, no_ticket)
        response, flashes = _post(app, ticketless, create_url, name='Nope')
        assert response.headers['Location'].endswith(view_url)
        assert [text for _, text in flashes] == [
            f'Could not create team: {no_ticket}'
        ]

        created = team_service.create_team(
            tournament.id, f'Link {generate_uuid7()}', captain.id
        )
        assert created.is_ok(), created.unwrap_err()
        assert not offered(captain)
        refused(captain, 'You are already in a team in this tournament.')
        assert not offered(teamless)
        refused(teamless, 'Maximum number of teams reached.')
        assert not offered(outsider)
        refused(outsider, 'Maximum number of teams reached.')
    finally:
        _purge(tournament.id)


def test_tournament_page_says_why_no_team_can_be_founded(
    any_site_app, party, users, coins
):
    app = any_site_app
    result = tournament_service.create_tournament(
        party.id,
        f'Coin reason {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_teams=4,
        max_players_in_team=3,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    view_url = f'{SITE}/{tournament.id}'
    link = f'href="{view_url}/teams/create"'
    reason = 'Not enough free coins.'
    outsider = users[BYSTANDER]

    try:
        _set_cost(SimpleNamespace(tournament=tournament), 3)
        coins(2)
        page = _get(app, view_url, outsider)
        assert link not in page
        assert page.count(reason) == 1
        page = _get(app, view_url, users[TICKETLESS])
        assert reason not in page

        coins(3)
        page = _get(app, view_url, outsider)
        assert link in page
        assert reason not in page

        # Another refusal does not blame the coins.
        row = db.session.get(DbTournament, tournament.id)
        row.details = (row.details or {}) | {'onsite_only': True}
        db.session.commit()
        page = _get(app, view_url, outsider)
        assert link not in page
        assert reason not in page
    finally:
        _purge(tournament.id)


def test_tournament_page_offers_one_step_team_creation(
    any_site_app, party, users
):
    app = any_site_app
    result = tournament_service.create_tournament(
        party.id,
        f'One step {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_teams=1,
        max_players_in_team=3,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    view_url = f'{SITE}/{tournament.id}'
    link = f'href="{view_url}/teams/create"'
    will_wait = 'Your team will be put on the waitlist.'
    outsider, other = users[BYSTANDER], users[CANDIDATE]

    try:
        page = _get(app, view_url, outsider)
        assert page.count(link) == 1
        assert f'{view_url}/join' not in _forms(page)
        assert f'href="{view_url}/teams"' in page
        assert will_wait not in page
        assert link not in _get(app, view_url, users[TICKETLESS])
        assert link not in _get(app, view_url)

        response, flashes = _post(
            app, outsider, f'{view_url}/teams/create', name='One step'
        )
        assert response.status_code == 302
        assert [category for category, _ in flashes] == ['success']
        participant = tournament_repository.find_participant_by_user(
            tournament.id, outsider.id
        )
        assert participant.team_id is not None

        # A full tournament takes a waiting team.
        page = _get(app, view_url, other)
        assert page.count(link) == 1
        assert page.count(will_wait) == 1

        closed = tournament_service.change_status(
            tournament.id, TournamentStatus.REGISTRATION_CLOSED
        )
        assert closed.is_ok(), closed.unwrap_err()
        assert link not in _get(app, view_url, other)
    finally:
        _purge(tournament.id)


# ---------------------------------------------------------- like invitations


def _enable_team_search(world):
    db.session.get(DbTournament, world.tournament.id).details = {
        'team_search': True
    }
    db.session.commit()


def _location(response) -> str:
    return response.headers['Location'].removeprefix('http://www.acmecon.test')


def _box_of(html, substitution) -> str:
    start = html.index(f'id="substitute-offer-{substitution.id}"')
    return html[start : html.index('Accept</button>', start)]


def test_offer_shows_like_an_invitation_on_the_five_pages(
    any_site_app, world, users
):
    app = any_site_app
    w = world()
    _enable_team_search(w)
    substitution = _request(w, users, MEMBER_A1, CANDIDATE)
    tid = w.tournament.id
    accept = _sub_path(w, substitution, 'accept')
    decline = _sub_path(w, substitution, 'decline')
    pages = {
        'list': f'{SITE}/',
        'mine': f'{SITE}/mine',
        'overview': f'{SITE}/{tid}',
        'teams': f'{SITE}/{tid}/teams',
        'search': f'{SITE}/{tid}/team-search',
    }
    line = f'Substitute request for {w.team_a.name}'

    for next_name, url in pages.items():
        html = _get(app, url, users[CANDIDATE])
        assert {accept, decline} <= _forms(html), next_name
        box = _box_of(html, substitution)
        assert 'gv-note--act' in html
        assert f'<b>{w.team_a.name}</b> asks you to take the place of' in box
        assert f'<b>{users[MEMBER_A1].screen_name}</b> as a substitute' in box
        assert 'Decline invitation' in box
        assert 'class="button secondary gv-btn"' in box
        assert f'name="next" value="{next_name}"' in box
        assert f'name="tournament_id" value="{tid}"' in box
        assert 'an orga reviews' in box
        assert 'name="reason"' not in html
        is_list = next_name in ('list', 'mine')
        assert (f'href="{SITE}/{tid}">{w.tournament.name}</a>' in box) == (
            is_list
        )
        if next_name == 'list':
            assert line in html

        for viewer in (users[CAPTAIN_A], users[BYSTANDER]):
            shown = _forms(_get(app, url, viewer))
            assert not {accept, decline} & shown, (next_name, viewer)


def test_offer_is_hidden_where_it_can_only_fail(
    any_site_app, world, users, make_party, brand
):
    app = any_site_app
    w = world()
    candidate = users[CANDIDATE]
    substitution = _request(w, users, MEMBER_A1, CANDIDATE)
    accept = _sub_path(w, substitution, 'accept')
    line = f'Substitute request for {w.team_a.name}'

    def shown():
        html = _get(app, f'{SITE}/', candidate)
        assert (accept in _forms(html)) == (line in html)
        return accept in _forms(html)

    assert shown()
    for status in (TournamentStatus.DRAFT, TournamentStatus.COMPLETED):
        _set_status(w.tournament.id, status)
        assert not shown(), status
    _set_status(w.tournament.id, TournamentStatus.PAUSED)
    assert shown()

    # A candidate who joined a team meanwhile cannot accept anymore.
    _ok(
        participant_service.admin_add_participant(
            w.tournament.id, candidate.id, team_id=w.team_b.id
        )
    )
    assert not shown()

    other = make_party(brand, title=f'Other {uuid4().hex[:8]}')
    second = world()
    _request(second, users, MEMBER_A1, OTHER_CANDIDATE)
    url = f'{SITE}/'
    name = f'Substitute request for {second.team_a.name}'
    assert name in _get(app, url, users[OTHER_CANDIDATE])
    db.session.get(DbTournament, second.tournament.id).party_id = other.id
    db.session.commit()
    assert name not in _get(app, url, users[OTHER_CANDIDATE])
    db.session.get(
        DbTournament, second.tournament.id
    ).party_id = second.tournament.party_id
    db.session.commit()


def test_admin_offer_names_the_orga_team_and_hides_its_note(
    any_site_app, world, users, orga
):
    w = world(orga=orga)
    _ok(
        substitutes.admin_insert_substitute(
            w.tournament.id,
            outgoing_participant_id=_participant(w, users[MEMBER_A1]).id,
            candidate_user_id=users[CANDIDATE].id,
            reason='INTERNAL-REASON',
            initiator=orga,
        )
    )

    html = _get(any_site_app, f'{SITE}/{w.tournament.id}', users[CANDIDATE])

    assert 'The orga team offers you the place of' in html
    assert f'in <b>{w.team_a.name}</b>.' in html
    assert 'you join the team right away' in html
    assert 'INTERNAL-REASON' not in html


@pytest.mark.parametrize('verb', ['accept', 'decline'])
def test_answer_returns_to_the_page_it_came_from(
    any_site_app, world, users, verb
):
    app = any_site_app
    w = world()
    tid = w.tournament.id
    for next_name, target in (
        ('list', f'{SITE}/'),
        ('mine', f'{SITE}/mine'),
        ('teams', f'{SITE}/{tid}/teams'),
        ('search', f'{SITE}/{tid}/team-search'),
        ('https://evil.example', f'{SITE}/'),
    ):
        substitution = _request(w, users, MEMBER_A1, CANDIDATE)
        response, flashes = _post(
            app,
            users[CANDIDATE],
            _sub_path(w, substitution, verb),
            next=next_name,
            tournament_id=str(tid),
        )
        assert _location(response) == target, next_name
        assert flashes[0][0] == 'success', flashes
        db.session.execute(
            delete(DbTournamentSubstitution).filter_by(id=substitution.id)
        )
        db.session.commit()


def test_team_page_lists_open_requests_with_the_invitations(
    any_site_app, world, users
):
    app = any_site_app
    w = world()
    team_page = f'{SITE}/teams/{w.team_a.id}'
    by_captain = _request(w, users, MEMBER_A1, CANDIDATE)
    by_member = _request(
        w, users, MEMBER_A2, OTHER_CANDIDATE, requester=MEMBER_A2
    )
    cancel_captain = _sub_path(w, by_captain, 'cancel')
    cancel_member = _sub_path(w, by_member, 'cancel')

    def lists(user):
        html = _get(app, team_page, users[user])
        invites, _, history = html.partition('id="substitutes"')
        return invites, history, html

    # Team search is off, the list shows anyway.
    invites, history, html = lists(CAPTAIN_A)
    assert cancel_captain in _forms(invites)
    assert cancel_captain not in _forms(history)
    assert html.count(cancel_captain) == 1
    assert 'gv-invites-title' in invites
    assert f'As a substitute for {users[MEMBER_A1].screen_name}' in invites
    assert cancel_member not in _forms(html)
    assert users[OTHER_CANDIDATE].screen_name in history

    invites, history, html = lists(MEMBER_A2)
    assert cancel_member in _forms(invites)
    assert html.count(cancel_member) == 1
    assert cancel_captain not in _forms(html)

    for viewer in (BYSTANDER, CAPTAIN_B):
        html = _get(app, team_page, users[viewer])
        assert not {cancel_captain, cancel_member} & _forms(html)
        assert 'gv-invites-title' not in html

    # Accepted requests wait for the orga and stay in the history.
    _ok(
        substitutes.accept_substitution(
            w.tournament.id, by_captain.id, candidate=users[CANDIDATE]
        )
    )
    invites, history, html = lists(CAPTAIN_A)
    assert cancel_captain not in _forms(invites)
    assert cancel_captain in _forms(history)
    assert 'gv-invites-title' not in html
