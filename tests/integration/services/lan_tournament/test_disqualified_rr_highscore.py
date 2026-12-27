"""
tests.integration.services.lan_tournament.test_disqualified_rr_highscore
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A disqualified player or team goes to the end of the round robin table
and the highscore leaderboard, and takes no place.
"""

from datetime import datetime, UTC
import re
from uuid import UUID, uuid4

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_disqualification_service,
    tournament_match_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_score_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    build_round_robin_standings,
)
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
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.test_start_check_routes import (
    _bind_site,
)


PARTY_ID = PartyID('lan-party-rr-hs-dq')

KINDS = [ContestantType.SOLO, ContestantType.TEAM]
MARK = 'Disqualifi(ed|ziert)'

SITES = {
    'generic': ('rrhsdq-generic', 'rrhsdq.acmecon.test'),
    'genial-verplant': ('genial-verplant', 'gv-rrhsdq.acmecon.test'),
}
ADMIN = 'http://admin.acmecon.test/lan-tournaments/tournaments'


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('rrhsdqbrand', 'RR HS DQ Brand')
    return make_party(brand, PARTY_ID, 'LAN Party RR HS DQ')


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:6]
    return [make_user(f'RhDq{i}x{token}') for i in range(4)]


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.administrate',
            'lan_tournament.view',
        },
        screen_name=f'RhDqAdmin{uuid4().hex[:6]}',
    )
    log_in_user(user.id)
    return user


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


@pytest.fixture
def created(party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


class Field:
    """A started tournament with four sides, in a fixed order."""

    def __init__(self, party, created, users, admin, kind, **overrides):
        kwargs = {
            'contestant_type': kind,
            'tournament_status': TournamentStatus.REGISTRATION_OPEN,
            'max_players': 8,
            'max_teams': 8,
        }
        kwargs.update(overrides)
        tournament, _ = tournament_service.create_tournament(
            party.id, 'RR HS DQ ' + uuid4().hex, **kwargs
        ).unwrap()
        created.append(tournament.id)
        self.id = tournament.id
        self.admin = admin
        self.is_team = kind == ContestantType.TEAM
        self.sides, self.names = [], []
        for i, user in enumerate(users):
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
            if self.is_team:
                team = tournament_team_service.create_team(
                    tournament.id, f'RhTeam{i}', user.id
                ).unwrap()[0]
                self.sides.append(str(team.id))
                self.names.append(team.name)
            else:
                self.sides.append(str(participant.id))
                self.names.append(user.screen_name)

    @property
    def tournament(self):
        db.session.rollback()
        return tournament_repository.get_tournament(self.id, fresh=True)

    def change_status(self, status, **kwargs):
        tournament_service.change_status(
            self.id, status, self.admin.id, **kwargs
        ).unwrap()

    def start(self):
        self.change_status(TournamentStatus.REGISTRATION_CLOSED)
        if self.tournament.game_format != GameFormat.HIGHSCORE:
            tournament_match_service.generate_round_robin_bracket(
                self.id
            ).unwrap()
        self.change_status(TournamentStatus.ONGOING)

    def _side_key(self, cid):
        key = 'team_id' if self.is_team else 'participant_id'
        return {key: UUID(cid)}

    def disqualify(self, index):
        tournament_disqualification_service.disqualify(
            self.id,
            public_text='Used forbidden software.',
            initiator=self.admin,
            **self._side_key(self.sides[index]),
        ).unwrap()

    def lift(self):
        for found in tournament_ruling_repository.get_active_for_tournament(
            self.id
        ):
            tournament_disqualification_service.lift(
                found.id, self.admin.id
            ).unwrap()

    def out(self):
        return tournament_service.get_disqualified_contestant_ids(
            self.tournament
        )

    def play(self, *pairs):
        """Confirm these pairings; the side with the lower index wins."""
        wanted = {frozenset((self.sides[a], self.sides[b])) for a, b in pairs}
        for match in tournament_repository.get_matches_for_tournament(self.id):
            entries = tournament_match_service.get_contestants_for_match(
                match.id
            )
            keys = {str(c.team_id or c.participant_id): c for c in entries}
            if frozenset(keys) not in wanted:
                continue
            winner = min(keys, key=self.sides.index)
            tournament_match_service.admin_set_and_confirm_match(
                match.id,
                self.admin.id,
                {
                    (c.team_id or c.participant_id): 3 if cid == winner else 1
                    for cid, c in keys.items()
                },
            ).unwrap()

    def table(self):
        db.session.rollback()
        match_data = [
            {
                'match': match,
                'contestants': (
                    tournament_match_service.get_contestants_for_match(match.id)
                ),
            }
            for match in tournament_match_service.get_matches_for_tournament(
                self.id
            )
        ]
        return build_round_robin_standings(
            match_data, disqualified_ids=self.out()
        )

    def submit_scores(self):
        for i, cid in enumerate(self.sides):
            tournament_score_service.submit_score(
                self.id, 100 - i, **self._side_key(cid)
            ).unwrap()
            db.session.commit()

    def podium(self):
        return tournament_service.resolve_podium_display_names(self.tournament)


@pytest.fixture
def make_field(party, created, users, admin):
    def _make(kind, **overrides):
        return Field(party, created, users, admin, kind, **overrides)

    return _make


def _round_robin(make_field, kind):
    field = make_field(
        kind,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
    )
    field.start()
    return field


def _highscore(make_field, kind, **overrides):
    kwargs = {
        'game_format': GameFormat.HIGHSCORE,
        'elimination_mode': EliminationMode.NONE,
        'score_ordering': ScoreOrdering.HIGHER_IS_BETTER,
    }
    kwargs.update(overrides)
    field = make_field(kind, **kwargs)
    field.start()
    field.submit_scores()
    return field


ALL_PAIRS = [(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)]


@pytest.mark.parametrize('kind', KINDS)
def test_round_robin_disqualified_side_is_last_and_never_wins(make_field, kind):
    field = _round_robin(make_field, kind)
    field.play(*ALL_PAIRS[:-1])
    before = {row.contestant_id: row.points for row in field.table()}

    field.disqualify(0)
    field.play(ALL_PAIRS[-1])

    table = field.table()
    assert [r.contestant_id for r in table] == [
        field.sides[i] for i in (1, 2, 3, 0)
    ]
    assert table[-1].points == before[field.sides[0]]
    assert table[0].points == before[field.sides[1]]
    completed = field.tournament
    assert completed.tournament_status == TournamentStatus.COMPLETED
    assert (
        tournament_service.resolve_winner_display_name(completed)
        == field.names[1]
    )
    assert field.podium() == {
        'runner_up': field.names[2],
        'bronze': field.names[3],
    }

    field.lift()

    assert field.table()[0].contestant_id == field.sides[0]
    assert (
        tournament_service.resolve_winner_display_name(field.tournament)
        == field.names[1]
    )


def test_round_robin_ended_by_hand_gives_the_disqualified_side_no_place(
    make_field,
):
    field = _round_robin(make_field, ContestantType.SOLO)
    field.play(*ALL_PAIRS[:-1])
    field.disqualify(0)
    field.change_status(TournamentStatus.COMPLETED, ack_open_matches=True)

    assert field.tournament.winner_participant_id is None
    assert field.names[0] not in ' '.join(
        name for name in field.podium().values() if name
    )


@pytest.mark.parametrize('kind', KINDS)
def test_highscore_podium_skips_the_disqualified_side(make_field, kind):
    field = _highscore(make_field, kind)
    field.disqualify(0)
    field.change_status(TournamentStatus.COMPLETED, ack_open_matches=True)

    assert field.tournament.winner_participant_id is None
    assert field.tournament.winner_team_id is None
    assert field.podium() == {
        'runner_up': field.names[2],
        'bronze': field.names[3],
    }

    field.lift()

    assert field.podium() == {
        'runner_up': field.names[1],
        'bronze': field.names[2],
    }


@pytest.mark.parametrize('kind', KINDS)
def test_disqualified_leader_does_not_qualify_for_the_playoffs(
    make_field, admin, kind
):
    field = _highscore(
        make_field,
        kind,
        playoff_game_format=GameFormat.FREE_FOR_ALL,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_qualifier_count=2,
        point_table=[5, 3, 2, 1],
        group_size_min=2,
        group_size_max=4,
        advancement_count=1,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    field.disqualify(0)
    tournament_score_service.close_leaderboard(
        field.id, initiator_id=admin.id
    ).unwrap()

    state = tournament_qualification_service.get_qualification(
        field.id
    ).unwrap()

    assert {q.contestant_id for q in state.qualifiers} == set(field.sides[1:3])


def _rows(body):
    return re.findall(r'<(tr|li)\b[^>]*>(.*?)</\1>', body, flags=re.S)


def _assert_marked_last(body, field, label, order):
    """Expect the sides in `order`, by index, the disqualified one last."""
    names = [field.names[i] for i in order]
    rows = [
        row
        for _, row in _rows(body)
        if any(name in row for name in field.names)
        and re.search(r'<(td|em)\b', row)
    ]
    ranked = rows[: len(names)]
    assert len(ranked) == len(names), label
    for rank, (name, row) in enumerate(zip(names, ranked, strict=True), 1):
        last = rank == len(names)
        assert name in row, label
        assert bool(re.search(MARK, row)) == last, label
        shown = '–' if last else str(rank)
        assert re.search(rf'>\s*{shown}\s*<', row), label


def _get_pages(field, site_apps, admin, admin_app, page, admin_page):
    pages = {
        name: (app, f'{base}/lan-tournaments/{field.id}/{page}', None)
        for name, (app, base) in site_apps.items()
    }
    pages['admin'] = (admin_app, f'{ADMIN}/{field.id}/{admin_page}', admin.id)
    for label, (app, url, user_id) in pages.items():
        with http_client(app, user_id=user_id) as client:
            response = client.get(url)
        assert response.status_code == 200, label
        yield label, response.get_data(as_text=True)


@pytest.mark.parametrize('kind', KINDS)
def test_every_round_robin_page_marks_the_disqualified_side_last(
    make_field, site_apps, admin, admin_app, kind
):
    field = _round_robin(make_field, kind)
    # No two sides may tie: the order of tied sides is not fixed.
    field.play((0, 1), (2, 3))
    field.disqualify(0)
    order = [field.sides.index(r.contestant_id) for r in field.table()]
    assert order[-1] == 0

    for label, body in _get_pages(
        field, site_apps, admin, admin_app, 'bracket', 'bracket'
    ):
        _assert_marked_last(body, field, label, order)


@pytest.mark.parametrize('kind', KINDS)
def test_every_highscore_page_marks_the_disqualified_side_last(
    make_field, site_apps, admin, admin_app, kind
):
    field = _highscore(make_field, kind)
    field.disqualify(0)

    for label, body in _get_pages(
        field, site_apps, admin, admin_app, 'highscore', 'highscore'
    ):
        # The score entries below the leaderboard are a log, not a ranking.
        ranking = body.split('lt-score-entries', 1)[0]
        _assert_marked_last(ranking, field, label, [1, 2, 3, 0])

    # The side stays off the roster after the lift, but keeps its name.
    field.lift()
    for label, body in _get_pages(
        field, site_apps, admin, admin_app, 'highscore', 'highscore'
    ):
        ranking = body.split('lt-score-entries', 1)[0]
        assert field.names[0] in ranking, label
        assert not re.search(rf'>\s*{field.sides[0]}\s*<', ranking), label
        assert not re.search(MARK, ranking), label
