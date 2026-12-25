"""
tests.integration.blueprints.site.genial_verplant.conftest
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Iterator
from dataclasses import asdict
from datetime import datetime, timedelta, UTC
from pathlib import Path
from types import SimpleNamespace

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from flask_babel import get_babel
import pytest

from byceps.byceps_app import BycepsApp
from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
    tournament_participant_service,
    tournament_qualification_service,
    tournament_request_service,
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
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.party import party_service
from byceps.services.party.models import Party, PartyID
from byceps.services.site import site_service
from byceps.services.site.models import Site, SiteID
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
)

from tests.helpers import create_site, log_in_user


SEC_FETCH_SITE = {'Sec-Fetch-Site': 'same-origin'}
BASE = '/lan-tournaments'

TRANSLATIONS_DIR = Path(__file__).resolve().parents[5] / 'byceps/translations'


def update_site(site_id, **changes):
    site = asdict(site_service.get_site(site_id))
    fields = (
        'title',
        'server_name',
        'party_id',
        'enabled',
        'user_account_creation_enabled',
        'login_enabled',
        'board_id',
        'storefront_id',
        'is_intranet',
        'check_in_on_login',
        'archived',
    )
    site_service.update_site(
        site_id, **({name: site[name] for name in fields} | changes)
    )


def update_party(party, **changes):
    fields = (
        'title',
        'starts_at',
        'ends_at',
        'max_ticket_quantity',
        'ticket_management_enabled',
        'seat_management_enabled',
        'hidden',
        'canceled',
        'archived',
    )
    values = {name: getattr(party, name) for name in fields}
    party_service.update_party(party.id, **(values | changes))


@pytest.fixture(scope='package')
def gv_party(make_party, brand) -> Party:
    return make_party(brand, PartyID('gv-kontur-party'), 'genial verpLANt #37')


@pytest.fixture(scope='package')
def gv_site(gv_party: Party) -> Iterator[Site]:
    """The real on-disk `template_overrides` id, bound to our party."""
    site = create_site(
        SiteID('genial-verplant'),
        gv_party.brand_id,
        server_name='gv-kontur.test',
        party_id=gv_party.id,
    )
    yield site
    site_service.delete_site(site.id)


@pytest.fixture(scope='package')
def german_translations(tmp_path_factory) -> Path:
    """Compile `messages.po` into a temporary catalogue (no `.mo` in the repo)."""
    target = tmp_path_factory.mktemp('gv_kontur_translations')
    for po_path in sorted(TRANSLATIONS_DIR.glob('*/LC_MESSAGES/messages.po')):
        locale = po_path.parent.parent.name
        with po_path.open('rb') as f:
            catalog = read_po(f, locale=locale)
        mo_path = target / locale / 'LC_MESSAGES' / 'messages.mo'
        mo_path.parent.mkdir(parents=True)
        with mo_path.open('wb') as f:
            write_mo(f, catalog)
    return target


@pytest.fixture(scope='package')
def gv_app(
    database, make_site_app, gv_site: Site, german_translations: Path
) -> BycepsApp:
    app = make_site_app(gv_site.server_name, gv_site.id)
    babel = get_babel(app)
    babel.default_directories = [str(german_translations)]
    babel.translation_directories = [str(german_translations)]
    app.babel_instance.domain_instance.cache.clear()
    with app.app_context():
        return app


def _german(client):
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    return client


@pytest.fixture
def anonymous(make_client, gv_app):
    return _german(make_client(gv_app))


@pytest.fixture
def reader(make_user, make_client, gv_app):
    user = make_user()
    log_in_user(user.id)
    return user, _german(make_client(gv_app, user_id=user.id))


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _status(tournament, status):
    _ok(tournament_service.change_status(tournament.id, status))


def _matches(tournament):
    return tournament_match_service.get_matches_for_tournament_ordered(
        tournament.id
    )


def _contestants(match):
    return tournament_match_service.get_contestants_for_match(match.id)


def _playable(tournament):
    """Return the matches that already have two contestants."""
    return [m for m in _matches(tournament) if len(_contestants(m)) >= 2]


def _confirm(match, initiator, scores=(3, 1)):
    contestants = _contestants(match)
    _ok(
        tournament_match_service.admin_set_and_confirm_match(
            match.id,
            initiator.id,
            {
                c.participant_id: score
                for c, score in zip(contestants, scores, strict=True)
            },
        )
    )


def _create(party, name, **kwargs):
    kwargs.setdefault('contestant_type', ContestantType.SOLO)
    tournament, _ = _ok(
        tournament_service.create_tournament(party.id, name, **kwargs)
    )
    return tournament


def _fill(tournament, users):
    _status(tournament, TournamentStatus.REGISTRATION_OPEN)
    for user in users:
        _ok(
            tournament_participant_service.join_tournament(
                tournament.id, user.id
            )
        )
    _status(tournament, TournamentStatus.REGISTRATION_CLOSED)


def _generate(tournament, initiator):
    """Generate from the seeding board, which keeps its draft viewable."""
    board = _ok(tournament_seeding_service.get_board(tournament.id))
    _ok(
        tournament_seeding_service.generate_from_seeding(
            tournament.id,
            expected_version=board.version,
            initiator_id=initiator.id,
        )
    )


def _elimination(party, name, users, mode):
    tournament = _create(
        party,
        name,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=mode,
        max_players=8,
    )
    _fill(tournament, users)
    _generate(tournament, users[0])
    _status(tournament, TournamentStatus.ONGOING)
    return tournament


def _groups(party, name, users):
    tournament = _create(
        party,
        name,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        max_players=8,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    _fill(tournament, users)
    _generate(tournament, users[0])
    _status(tournament, TournamentStatus.ONGOING)
    return tournament


def _release_playoffs(tournament, initiator):
    """Play the groups (the lower ID wins), then release phase 2."""
    for match in _matches(tournament):
        first, second = (str(c.participant_id) for c in _contestants(match))
        margin = match.group_order + 1
        _confirm(
            match,
            initiator,
            (margin, 0) if first < second else (0, margin),
        )
    db.session.rollback()
    state = _ok(
        tournament_qualification_service.get_qualification(tournament.id)
    )
    for block in state.blockers:
        _ok(
            tournament_qualification_service.save_decision(
                tournament.id,
                block.scope,
                list(block.contestant_ids),
                reason='Coin toss.',
                initiator_id=initiator.id,
            )
        )
    board = _ok(tournament_seeding_service.ensure_playoff_draft(tournament.id))
    _ok(
        tournament_qualification_service.release_playoffs(
            tournament.id,
            expected_version=board.version,
            initiator_id=initiator.id,
        )
    )


@pytest.fixture(scope='package')
def lan(
    gv_app,
    gv_party,
    make_user,
    make_ticket_category,
    make_client,
):
    category = make_ticket_category(gv_party.id, 'Entry GV Matrix')
    players = [make_user(f'GvMatrix{i}') for i in range(8)]
    orga = make_user('GvMatrixOrga')
    tickets = [
        ticket_creation_service.create_ticket(category, user, user=user)
        for user in players
    ]
    for user in [orga, *players]:
        log_in_user(user.id)
    captain = players[0]

    tournaments = []

    def keep(tournament):
        tournaments.append(tournament)
        return tournament

    single = keep(
        _elimination(
            gv_party,
            'Matrix Single <gv-x>',
            players[:4],
            EliminationMode.SINGLE_ELIMINATION,
        )
    )
    double = keep(
        _elimination(
            gv_party,
            'Matrix Double',
            players[:4],
            EliminationMode.DOUBLE_ELIMINATION,
        )
    )
    played, waiting = _playable(single)
    _confirm(played, captain)

    ffa = keep(
        _create(
            gv_party,
            'Matrix FFA',
            game_format=GameFormat.FREE_FOR_ALL,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            max_players=8,
            group_size_min=2,
            group_size_max=4,
            advancement_count=2,
            point_table=[10, 6, 3, 1],
        )
    )
    _fill(ffa, players)
    _generate(ffa, captain)
    _status(ffa, TournamentStatus.ONGOING)
    ffa_done, ffa_open = _matches(ffa)[:2]
    _ok(
        tournament_match_service.set_ffa_placements(
            ffa_done.id,
            {
                str(c.participant_id): place
                for place, c in enumerate(_contestants(ffa_done), start=1)
            },
        )
    )
    _ok(tournament_match_service.confirm_ffa_match(ffa_done.id, captain.id))

    groups_one = keep(_groups(gv_party, 'Matrix Groups Phase 1', players))
    groups_two = keep(_groups(gv_party, 'Matrix Groups Phase 2', players))
    _release_playoffs(groups_two, captain)

    closed = keep(
        _create(
            gv_party,
            'Matrix Closed',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            max_players=8,
        )
    )
    _fill(closed, players[:4])

    teams = keep(
        _create(
            gv_party,
            'Matrix Teams',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            contestant_type=ContestantType.TEAM,
            max_teams=4,
            min_players_in_team=1,
            max_players_in_team=3,
            details=TournamentDetails(team_search=True),
        )
    )
    _status(teams, TournamentStatus.REGISTRATION_OPEN)
    _ok(tournament_participant_service.join_tournament(teams.id, captain.id))
    team, _ = _ok(
        tournament_team_service.create_team(teams.id, 'Team <gv-x>', captain.id)
    )
    # Only a registered player without a team may open the create form.
    _ok(tournament_participant_service.join_tournament(teams.id, players[1].id))

    highscore = keep(
        _create(
            gv_party,
            'Matrix Highscore',
            game_format=GameFormat.HIGHSCORE,
            elimination_mode=EliminationMode.NONE,
            score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        )
    )
    _fill(highscore, players[:2])
    _status(highscore, TournamentStatus.ONGOING)
    participant = next(
        p
        for p in tournament_participant_service.get_participants_for_tournament(
            highscore.id
        )
        if p.user_id == captain.id
    )
    _ok(
        tournament_score_service.submit_score(
            highscore.id, 4711, participant_id=participant.id
        )
    )

    for tournament in tournaments:
        _ok(
            tournament_orga_service.assign_orga(tournament.id, orga.id, orga.id)
        )

    now = datetime.now(UTC)
    request, _ = _ok(
        tournament_request_service.submit_request(
            gv_party.id,
            captain.id,
            party_capacity=None,
            name='Matrix Request <gv-x>',
            game='Some Game',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            team_size=1,
            participant_limit=8,
            preferred_start_time=now + timedelta(days=1),
            preferred_end_time=now + timedelta(days=1, hours=4),
            description='A friendly cup.',
        )
    )

    orga_client = make_client(gv_app, user_id=orga.id)
    orga_client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    response = orga_client.get(f'{BASE}/orga-dashboard')
    assert response.status_code == 200
    with orga_client.session_transaction() as session:
        token = next(
            value['token']
            for value in session.values()
            if isinstance(value, dict) and 'token' in value
        )
    response = orga_client.post(
        f'{BASE}/orga-dashboard/matches/{waiting.id}/pin',
        data={'csrf_token': token, 'revision': '0', 'pinned': 'true'},
        headers=SEC_FETCH_SITE | {'Accept': 'application/json'},
    )
    assert response.status_code == 200, response.get_data(as_text=True)

    player_client = make_client(gv_app, user_id=captain.id)
    player_client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    anonymous_client = make_client(gv_app)
    anonymous_client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    teamless_client = make_client(gv_app, user_id=players[1].id)
    teamless_client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'

    yield SimpleNamespace(
        clients={
            'anonymous': anonymous_client,
            'player': player_client,
            'teamless': teamless_client,
            'orga': orga_client,
        },
        captain=captain,
        orga=orga,
        single=single,
        double=double,
        ffa=ffa,
        groups_one=groups_one,
        groups_two=groups_two,
        closed=closed,
        teams=teams,
        highscore=highscore,
        team=team,
        request=request,
        played=played,
        waiting=waiting,
        ffa_done=ffa_done,
        ffa_open=ffa_open,
        groups_match=_matches(groups_one)[0],
        playoff_match=next(m for m in _playable(groups_two) if m.phase == 2),
    )

    db.session.rollback()
    for tournament in tournaments:
        tournament_service.delete_tournament(tournament.id)
    for ticket in tickets:
        ticket_revocation_service.revoke_ticket(ticket.id, orga)
