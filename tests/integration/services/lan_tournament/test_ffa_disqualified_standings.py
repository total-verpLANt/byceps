"""
tests.integration.services.lan_tournament.test_ffa_disqualified_standings
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A disqualified player or team goes to the end of the free-for-all
standings, without a rank.
"""

from datetime import datetime, UTC
import re
from uuid import UUID, uuid4

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_disqualification_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    build_ffa_standings,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.match_ops import build_ffa_round
from tests.integration.services.lan_tournament.test_start_check_routes import (
    _bind_site,
)


PARTY_ID = PartyID('lan-party-ffa-dq-standings')

REASON = 'Used forbidden software.'


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('ffadqbrand', 'FFA DQ Brand')
    return make_party(brand, PARTY_ID, 'LAN Party FFA DQ')


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:6]
    return [make_user(f'FfaDq{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'FfaDqAdmin{uuid4().hex[:6]}')


@pytest.fixture
def created(party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


def _create(party, created, contestant_type, **overrides):
    kwargs = {
        'contestant_type': contestant_type,
        'game_format': GameFormat.FREE_FOR_ALL,
        'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
        'score_ordering': ScoreOrdering.HIGHER_IS_BETTER,
        'tournament_status': TournamentStatus.REGISTRATION_OPEN,
        'point_table': [5, 3, 2, 1],
        'group_size_min': 3,
        'group_size_max': 4,
        'advancement_count': 2,
    }
    kwargs.update(overrides)
    tournament, _ = tournament_service.create_tournament(
        party.id, 'FFA DQ ' + uuid4().hex, **kwargs
    ).unwrap()
    created.append(tournament.id)
    return tournament


def _join(tournament, user):
    participant = TournamentParticipant(
        id=TournamentParticipantID(generate_uuid7()),
        user_id=user.id,
        tournament_id=tournament.id,
        substitute_player=False,
        team_id=None,
        created_at=datetime.now(UTC),
    )
    tournament_repository.create_participant(participant)
    db.session.commit()
    return participant


def _start_and_play(tournament, admin):
    """Start, then confirm every lobby in the order of the entry IDs."""
    tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_CLOSED, admin.id
    ).unwrap()
    build_ffa_round(tournament.id, initiator_id=admin.id).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, admin.id
    ).unwrap()
    for match in tournament_repository.get_matches_for_tournament(
        tournament.id
    ):
        entries = tournament_match_service.get_contestants_for_match(match.id)
        cids = sorted(str(c.team_id or c.participant_id) for c in entries)
        tournament_match_service.set_ffa_placements(
            match.id, {cid: i + 1 for i, cid in enumerate(cids)}
        ).unwrap()
        tournament_match_service.confirm_ffa_match(match.id, admin.id).unwrap()


def _disqualify(tournament, admin, **side):
    tournament_disqualification_service.disqualify(
        tournament.id, public_text=REASON, initiator=admin, **side
    ).unwrap()


def _lift_all(tournament, admin, *, only=None):
    for found in tournament_ruling_repository.get_active_for_tournament(
        tournament.id
    ):
        if only is None or found.user_id == only:
            tournament_disqualification_service.lift(
                found.id, admin.id
            ).unwrap()


def _out(tournament):
    db.session.rollback()
    return tournament_service.get_disqualified_contestant_ids(
        tournament_repository.get_tournament(tournament.id, fresh=True)
    )


def _standings(tournament):
    match_data = [
        {
            'match': match,
            'contestants': tournament_match_service.get_contestants_for_match(
                match.id
            ),
        }
        for match in tournament_match_service.get_matches_for_tournament_ordered(
            tournament.id
        )
    ]
    return build_ffa_standings(match_data, disqualified_ids=_out(tournament))


def test_a_disqualified_player_goes_to_the_end_and_back(
    party, users, admin, created
):
    tournament = _create(party, created, ContestantType.SOLO, max_players=8)
    players = {str(p.id): p for p in (_join(tournament, u) for u in users)}
    _start_and_play(tournament, admin)
    before = _standings(tournament)
    leader, leaver = before[0]['contestant_id'], before[1]['contestant_id']
    assert not any(row['disqualified'] for row in before)

    tournament_participant_service.admin_remove_participant(
        tournament.id, players[leaver].id, initiator=admin
    ).unwrap()
    _disqualify(tournament, admin, participant_id=players[leader].id)

    assert _out(tournament) == {leader}
    after = _standings(tournament)
    assert after[-1]['contestant_id'] == leader
    assert after[-1]['disqualified']
    assert after[-1]['total_points'] == before[0]['total_points']
    assert [row['contestant_id'] for row in after[:-1]] == [
        row['contestant_id'] for row in before[1:]
    ]

    _lift_all(tournament, admin)

    assert _out(tournament) == set()
    assert _standings(tournament) == before


def test_only_a_disqualified_team_is_marked(party, users, admin, created):
    tournament = _create(
        party,
        created,
        ContestantType.TEAM,
        max_teams=6,
        group_size_min=2,
        group_size_max=3,
        advancement_count=1,
        min_players_in_team=1,
        max_players_in_team=2,
    )
    participants = [_join(tournament, u) for u in users]
    teams = [
        tournament_team_service.create_team(
            tournament.id, f'DQ team {i}', users[i].id
        ).unwrap()[0]
        for i in range(6)
    ]
    for team, user in zip(teams[:2], users[6:], strict=True):
        tournament_team_service.admin_add_member(team.id, user.id).unwrap()
    _start_and_play(tournament, admin)
    whole, partial, left = teams[0], teams[1], teams[2]

    _disqualify(tournament, admin, team_id=whole.id)
    # One disqualified captain: the team plays on.
    _disqualify(tournament, admin, participant_id=participants[1].id)
    tournament_participant_service.admin_remove_participant(
        tournament.id, participants[2].id, initiator=admin
    ).unwrap()

    assert _out(tournament) == {str(whole.id)}

    # The team that lost a player leaves later, by itself.
    tournament_participant_service.admin_remove_participant(
        tournament.id, participants[7].id, initiator=admin
    ).unwrap()
    for team in (partial, left):
        assert tournament_repository.find_team(team.id).removed_at is not None

    assert _out(tournament) == {str(whole.id)}
    rows = _standings(tournament)
    assert [r['contestant_id'] for r in rows if r['disqualified']] == [
        str(whole.id)
    ]
    assert rows[-1]['contestant_id'] == str(whole.id)

    _lift_all(tournament, admin, only=users[0].id)
    _lift_all(tournament, admin, only=users[6].id)

    assert _out(tournament) == set()


def test_the_podium_leaves_out_a_disqualified_player(
    party, users, admin, created
):
    tournament = _create(party, created, ContestantType.SOLO, max_players=4)
    players = {str(p.id): p for p in (_join(tournament, u) for u in users[:4])}
    _start_and_play(tournament, admin)
    order = sorted(players)
    names = [
        tournament_service._resolve_contestant_name(
            tournament_repository.get_tournament(tournament.id), cid
        )
        for cid in order
    ]
    # Reopened, the orga disqualifies the second and ends it again.
    tournament_service.change_status(
        tournament.id,
        TournamentStatus.ONGOING,
        admin.id,
        allow_completed_reopen=True,
    ).unwrap()
    _disqualify(tournament, admin, participant_id=players[order[1]].id)
    tournament_service.change_status(
        tournament.id, TournamentStatus.COMPLETED, admin.id
    ).unwrap()
    completed = tournament_repository.get_tournament(tournament.id, fresh=True)

    assert tournament_service.resolve_podium_display_names(completed) == {
        'runner_up': names[2],
        'bronze': names[3],
    }


SITES = {
    'generic': ('ffadq-generic', 'ffadq.acmecon.test'),
    'genial-verplant': ('genial-verplant', 'gv-ffadq.acmecon.test'),
}
ADMIN = 'http://admin.acmecon.test/lan-tournaments'


@pytest.fixture(scope='module')
def site_apps(database, make_site_app, party):
    bindings, apps = [], {}
    for name, (site_id, server_name) in SITES.items():
        binding = _bind_site(SiteID(site_id), server_name, party)
        site = next(binding)
        bindings.append(binding)
        apps[name] = (
            make_site_app(site.server_name, site.id),
            f'http://{site.server_name}',
        )

    yield apps

    for binding in bindings:
        next(binding, None)


@pytest.fixture(scope='module')
def web_admin(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.administrate',
            'lan_tournament.view',
        },
        screen_name=f'FfaDqWeb{uuid4().hex[:6]}',
    )
    log_in_user(user.id)
    return user


def _row_of(body, name):
    """Return the first table row or list item that names the side."""
    rows = re.findall(r'<(tr|li)\b[^>]*>(.*?)</\1>', body, flags=re.S)
    return next(row for _, row in rows if name in row)


@pytest.mark.parametrize(
    'contestant_type', [ContestantType.SOLO, ContestantType.TEAM]
)
def test_every_standings_page_marks_the_disqualified_side_last(
    party,
    users,
    admin,
    created,
    admin_app,
    web_admin,
    site_apps,
    contestant_type,
):
    tournament = _create(
        party, created, contestant_type, max_players=8, max_teams=8
    )
    participants = [_join(tournament, u) for u in users]
    if contestant_type == ContestantType.TEAM:
        names = {}
        for i, user in enumerate(users):
            team = tournament_team_service.create_team(
                tournament.id, f'PageTeam{i}', user.id
            ).unwrap()[0]
            names[str(team.id)] = team.name
    else:
        names = {
            str(p.id): u.screen_name
            for p, u in zip(participants, users, strict=True)
        }
    _start_and_play(tournament, admin)
    leader = _standings(tournament)[0]['contestant_id']
    side = (
        'team_id'
        if contestant_type == ContestantType.TEAM
        else ('participant_id')
    )
    _disqualify(tournament, admin, **{side: UUID(leader)})

    pages = {
        name: (app, f'{base}/lan-tournaments/{tournament.id}/bracket', None)
        for name, (app, base) in site_apps.items()
    }
    for page in ('ffa_standings', 'bracket'):
        url = f'{ADMIN}/tournaments/{tournament.id}/{page}'
        pages[f'admin {page}'] = (admin_app, url, web_admin.id)

    for label, (app, url, user_id) in pages.items():
        with http_client(app, user_id=user_id) as client:
            response = client.get(url)
        assert response.status_code == 200, label
        body = response.get_data(as_text=True)
        marked = _row_of(body, names[leader])
        assert re.search('Disqualifi(ed|ziert)', marked), label
        assert re.search(r'>\s*–\s*<', marked), label
        others = [n for cid, n in names.items() if cid != leader]
        assert all(body.find(n) < body.find(names[leader]) for n in others), (
            label
        )
        assert not re.search(
            'Disqualifi(ed|ziert)', _row_of(body, others[0])
        ), label
