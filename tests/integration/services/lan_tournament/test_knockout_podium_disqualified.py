"""
tests.integration.services.lan_tournament.test_knockout_podium_disqualified
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A disqualified side takes no medal in a knockout bracket, and the next
finisher moves up.
"""

from datetime import datetime, UTC
from uuid import UUID, uuid4

from flask import template_rendered
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_disqualification_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_ruling_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.match_ruling import RulingKind
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament import (
    test_one_group_playoffs as groups,
)
from tests.integration.services.lan_tournament.test_start_check_routes import (
    _bind_site,
    ADMIN,
    SITES,
)


PARTY_ID = PartyID('lan-party-podium-dq')

S = TournamentStatus
SE = EliminationMode.SINGLE_ELIMINATION
DE = EliminationMode.DOUBLE_ELIMINATION
P3 = Bracket.THIRD_PLACE
KINDS = [ContestantType.SOLO, ContestantType.TEAM]


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('podiumdqbrand', 'Podium DQ Brand')
    return make_party(brand, PARTY_ID, 'LAN Party Podium DQ')


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:6]
    return [make_user(f'PoDq{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'}
    )
    log_in_user(user.id)
    return user


@pytest.fixture
def created(party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


class Knockout:
    def __init__(
        self, created, users, admin, kind, mode, count, *, third_place=True
    ):
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID,
            f'Podium DQ {uuid4().hex}',
            contestant_type=kind,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=mode,
            tournament_status=S.REGISTRATION_OPEN,
            max_players=16,
            max_teams=16,
        ).unwrap()
        created.append(tournament.id)
        self.id = tournament.id
        self.admin = admin
        self.is_team = kind == ContestantType.TEAM
        self.names = {}
        for i, user in enumerate(users[:count]):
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
                team, _ = tournament_team_service.create_team(
                    tournament.id, f'PoDqTeam{i}', user.id
                ).unwrap()
                self.names[str(team.id)] = team.name
            else:
                self.names[str(participant.id)] = user.screen_name
        self.status(S.REGISTRATION_CLOSED)
        generate = (
            tournament_match_service.generate_single_elimination_bracket
            if mode is SE
            else tournament_match_service.generate_double_elimination_bracket
        )
        generate(self.id).unwrap()
        if not third_place:
            self._drop_third_place()
        self.status(S.ONGOING)

    def _drop_third_place(self):
        (p3,) = self.matches(Bracket.THIRD_PLACE)
        for match in tournament_repository.get_matches_for_tournament(self.id):
            if match.loser_next_match_id == p3.id:
                db.session.execute(
                    db.text(
                        'UPDATE lan_tournament_matches'
                        ' SET loser_next_match_id = NULL WHERE id = :id'
                    ),
                    {'id': str(match.id)},
                )
        db.session.commit()
        tournament_repository.delete_match(p3.id)
        db.session.commit()

    @property
    def tournament(self):
        db.session.rollback()
        return tournament_repository.get_tournament(self.id, fresh=True)

    def status(self, status, **kwargs):
        tournament_service.change_status(
            self.id, status, self.admin.id, **kwargs
        ).unwrap()

    def matches(self, bracket):
        db.session.rollback()
        return sorted(
            (
                m
                for m in tournament_repository.get_matches_for_tournament(
                    self.id
                )
                if m.bracket == bracket
            ),
            key=lambda m: (m.round or 0, m.match_order or 0),
        )

    def sides(self, match):
        return [
            str(c.team_id or c.participant_id)
            for c in tournament_match_service.get_contestants_for_match(
                match.id
            )
        ]

    def _open(self):
        db.session.rollback()
        order = list(self.names)
        for match in tournament_repository.get_matches_for_tournament(self.id):
            sides = self.sides(match)
            if match.confirmed_by is None and len(sides) == 2:
                yield match, sorted(sides, key=order.index)

    def play_until(self, *brackets):
        """Play all matches except those in the given brackets' last round."""
        held = {self.matches(bracket)[-1].id for bracket in brackets}
        while todo := [o for o in self._open() if o[0].id not in held]:
            match, (winner, loser) = todo[0]
            self._decide(match, winner, loser)

    def _decide(self, match, winner, loser):
        tournament_match_service.admin_set_and_confirm_match(
            match.id, self.admin.id, {UUID(winner): 3, UUID(loser): 1}
        ).unwrap()

    def take_out(self, side_id, *, ban=True, complete=True):
        """Take a side out while the tournament runs."""
        if ban:
            key = 'team_id' if self.is_team else 'participant_id'
            tournament_disqualification_service.disqualify(
                self.id,
                public_text='Used forbidden software.',
                initiator=self.admin,
                **{key: UUID(side_id)},
            ).unwrap()
        else:
            tournament_participant_service.admin_remove_participant(
                self.id, UUID(side_id), initiator=self.admin
            ).unwrap()
        if complete and self.tournament.tournament_status is not S.COMPLETED:
            self.status(S.COMPLETED, ack_open_matches=True)

    def play(self, *, ruled=None):
        """Play everything; the earlier side wins.

        The match of the bracket `ruled` is decided by a ruling against its
        later side instead.
        """
        while open_matches := list(self._open()):
            match, (winner, loser) = open_matches[0]
            if ruled is not None and match.bracket == ruled:
                tournament_ruling_service.decide_match(
                    match.id,
                    self.admin.id,
                    kind=RulingKind.DISQUALIFICATION,
                    subject_id=UUID(loser),
                    public_text='Used forbidden software.',
                ).unwrap()
                continue
            tournament_match_service.admin_set_and_confirm_match(
                match.id,
                self.admin.id,
                {UUID(winner): 3, UUID(loser): 1},
            ).unwrap()
        assert self.tournament.tournament_status is S.COMPLETED

    def _side(self, match, *, loser):
        order = list(self.names)
        return sorted(self.sides(match), key=order.index)[1 if loser else 0]

    def loser(self, bracket, index=-1):
        return self._side(self.matches(bracket)[index], loser=True)

    def winner(self, bracket, index=-1):
        return self._side(self.matches(bracket)[index], loser=False)

    def disqualify(self, *side_ids):
        self.status(S.ONGOING, allow_completed_reopen=True)
        key = 'team_id' if self.is_team else 'participant_id'
        for side_id in side_ids:
            tournament_disqualification_service.disqualify(
                self.id,
                public_text='Used forbidden software.',
                initiator=self.admin,
                **{key: UUID(side_id)},
            ).unwrap()
        if self.tournament.tournament_status is not S.COMPLETED:
            self.status(S.COMPLETED, ack_open_matches=True)

    def assert_podium(self, second, third):
        assert tournament_service.resolve_podium_display_names(
            self.tournament
        ) == {
            'runner_up': self.names[second] if second else None,
            'bronze': self.names[third] if third else None,
        }


@pytest.fixture
def make_knockout(party, created, users, admin):
    def _make(kind, mode=SE, count=4, **kwargs):
        return Knockout(created, users, admin, kind, mode, count, **kwargs)

    return _make


def _se_places(k):
    final_loser = k.loser(None) if k.matches(None) else k.loser(Bracket.WINNERS)
    third = k.winner(Bracket.THIRD_PLACE)
    fourth = k.loser(Bracket.THIRD_PLACE)
    return final_loser, third, fourth


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('out', [0, 1, 2])
def test_single_elimination_with_third_place(make_knockout, kind, out):
    k = make_knockout(kind)
    k.play()
    places = list(_se_places(k))
    k.assert_podium(places[0], places[1])

    k.disqualify(places[out])

    del places[out]
    k.assert_podium(places[0], places[1])


@pytest.mark.parametrize('kind', KINDS)
def test_two_disqualified_leave_one_place_empty(make_knockout, kind):
    k = make_knockout(kind)
    k.play()
    final_loser, third, fourth = _se_places(k)

    k.disqualify(final_loser, third)

    k.assert_podium(fourth, None)


@pytest.mark.parametrize('kind', KINDS)
def test_single_elimination_without_third_place(make_knockout, kind):
    k = make_knockout(kind, third_place=False)
    k.play()
    final_loser = _final_loser(k)
    k.assert_podium(final_loser, None)

    k.disqualify(final_loser)

    k.assert_podium(None, None)


def _final_loser(k):
    bracket = None if k.matches(None) else Bracket.WINNERS
    return k.loser(bracket)


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('out', [0, 1])
def test_bracket_of_three(make_knockout, kind, out):
    k = make_knockout(kind, count=3)
    k.play()
    places = [k.winner(Bracket.THIRD_PLACE), k.loser(Bracket.THIRD_PLACE)]
    k.assert_podium(places[0], places[1])

    k.disqualify(places[out])

    del places[out]
    k.assert_podium(places[0], None)


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('count', [4, 8])
@pytest.mark.parametrize('out', [0, 1])
def test_double_elimination(make_knockout, kind, count, out):
    k = make_knockout(kind, DE, count)
    k.play()
    places = [
        k.loser(Bracket.GRAND_FINAL, 0),
        k.loser(Bracket.LOSERS, -1),
        k.loser(Bracket.LOSERS, -2),
    ]
    k.assert_podium(places[0], places[1])

    k.disqualify(places[out])

    del places[out]
    k.assert_podium(places[0], places[1])


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('out', [0, 1])
def test_disqualified_before_the_final_moves_the_third_up(
    make_knockout, kind, out
):
    k = make_knockout(kind)
    final_bracket = None if k.matches(None) else Bracket.WINNERS
    k.play_until(final_bracket)
    final = k.matches(final_bracket)[-1]
    finalists = sorted(k.sides(final), key=list(k.names).index)
    third = k.winner(Bracket.THIRD_PLACE)
    fourth = k.loser(Bracket.THIRD_PLACE)

    k.take_out(finalists[out])

    k.assert_podium(third, fourth)


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('out', [0, 1])
def test_disqualified_before_the_grand_final_moves_the_third_up(
    make_knockout, kind, out
):
    k = make_knockout(kind, DE)
    k.play_until(Bracket.GRAND_FINAL)
    finalists = sorted(
        k.sides(k.matches(Bracket.GRAND_FINAL)[0]), key=list(k.names).index
    )
    places = [k.loser(Bracket.LOSERS, -1), k.loser(Bracket.LOSERS, -2)]

    k.take_out(finalists[out])

    k.assert_podium(places[0], places[1])


@pytest.mark.parametrize(
    ('kind', 'ban'),
    [
        (ContestantType.SOLO, True),
        (ContestantType.SOLO, False),
        (ContestantType.TEAM, True),
    ],
)
def test_walkover_in_the_third_place_match_gives_bronze(
    make_knockout, kind, ban
):
    k = make_knockout(kind)
    k.play_until(None if k.matches(None) else Bracket.WINNERS, P3)
    gone, third = k.sides(k.matches(P3)[0])

    k.take_out(gone, ban=ban, complete=False)
    k.play()

    k.assert_podium(_final_loser(k), third)


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('out', [0, 1])
def test_disqualified_before_the_losers_final_moves_the_fourth_up(
    make_knockout, kind, out
):
    k = make_knockout(kind, DE)
    k.play_until(Bracket.GRAND_FINAL, Bracket.LOSERS)
    lb_final = k.matches(Bracket.LOSERS)[-1]
    fourth = k.loser(Bracket.LOSERS, -2)

    k.take_out(k.sides(lb_final)[out], complete=False)
    k.play()

    k.assert_podium(k.loser(Bracket.GRAND_FINAL, 0), fourth)


def test_disqualified_before_the_bracket_reset_moves_the_third_up(
    make_knockout,
):
    k = make_knockout(ContestantType.SOLO, DE)
    k.play_until(Bracket.GRAND_FINAL)
    first = k.matches(Bracket.GRAND_FINAL)[0]
    wb_champion, lb_champion = sorted(k.sides(first), key=list(k.names).index)
    places = [k.loser(Bracket.LOSERS, -1), k.loser(Bracket.LOSERS, -2)]
    k._decide(first, lb_champion, wb_champion)
    assert len(k.matches(Bracket.GRAND_FINAL)) == 2

    k.take_out(wb_champion)

    k.assert_podium(places[0], places[1])


def test_removed_before_the_final_leaves_the_second_place_empty(make_knockout):
    k = make_knockout(ContestantType.SOLO)
    final_bracket = None if k.matches(None) else Bracket.WINNERS
    k.play_until(final_bracket)
    finalist = k.sides(k.matches(final_bracket)[-1])[0]
    third = k.winner(Bracket.THIRD_PLACE)

    k.take_out(finalist, ban=False)

    k.assert_podium(None, third)


@pytest.mark.parametrize('kind', KINDS)
def test_a_match_only_ruling_changes_nothing(make_knockout, kind):
    k = make_knockout(kind)

    k.play(ruled=Bracket.THIRD_PLACE)

    final_loser, third, _ = _se_places(k)
    k.assert_podium(final_loser, third)


@pytest.mark.parametrize('kind', KINDS)
def test_a_removed_side_keeps_its_medal(make_knockout, users, kind):
    k = make_knockout(kind)
    k.play()
    final_loser, third, _ = _se_places(k)
    k.status(S.ONGOING, allow_completed_reopen=True)
    removed = [
        p.id
        for p in tournament_repository.get_participants_for_tournament(k.id)
        if final_loser in (str(p.id), str(p.team_id))
    ]
    for participant_id in removed:
        tournament_participant_service.admin_remove_participant(
            k.id, participant_id, initiator=k.admin
        ).unwrap()
    if k.tournament.tournament_status is not S.COMPLETED:
        k.status(S.COMPLETED, ack_open_matches=True)

    k.assert_podium(final_loser, third)


@pytest.fixture(scope='module')
def site_app(database, make_site_app, party):
    site_id, server_name = SITES['generic']
    binding = _bind_site(site_id, f'podq-{server_name}', party)
    site = next(binding)
    yield (
        make_site_app(site.server_name, site.id),
        f'http://{site.server_name}/lan-tournaments',
    )
    next(binding, None)


def test_the_pages_show_the_moved_up_names(
    make_knockout, admin_app, admin, site_app
):
    k = make_knockout(ContestantType.SOLO)
    k.play()
    final_loser, third, fourth = _se_places(k)
    k.disqualify(final_loser)
    app, url = site_app

    for page_app, page_url, user in (
        (admin_app, f'{ADMIN}/tournaments/{k.id}', admin),
        (app, f'{url}/{k.id}', admin),
    ):
        captured = []

        def _record(sender, template, context, sink=captured, **extra):
            sink.append(context)

        with template_rendered.connected_to(_record, page_app):
            with http_client(page_app, user_id=user.id) as client:
                response = client.get(page_url)

        assert response.status_code == 200
        assert captured[0]['runner_up_name'] == k.names[third]
        assert captured[0]['bronze_name'] == k.names[fourth]


@pytest.mark.parametrize('out', [1, 2])
def test_group_table_bronze_leaves_out_disqualified(
    party, created, users, monkeypatch, out
):
    monkeypatch.setattr(groups, 'PARTY_ID', PARTY_ID)
    admin = users[0]
    tournament, _ = groups._create(
        tournament_status=S.REGISTRATION_CLOSED,
        min_players=4,
        playoff_elimination_mode=SE,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=groups.MANUAL,
    ).unwrap()
    created.append(tournament.id)
    for user in users[:4]:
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
    ids = groups._participant_ids(tournament, users[:4])
    groups._play_to_the_final(tournament, admin, groups._stronger_wins(ids))
    tournament_service.change_status(
        tournament.id, S.ONGOING, admin.id, allow_completed_reopen=True
    ).unwrap()
    # Index 1 is the loser of the final, index 2 the group's third.
    tournament_disqualification_service.disqualify(
        tournament.id,
        participant_id=UUID(ids[out]),
        public_text='Used forbidden software.',
        initiator=admin,
    ).unwrap()
    found = tournament_repository.get_tournament(tournament.id, fresh=True)
    if found.tournament_status is not S.COMPLETED:
        tournament_service.change_status(
            tournament.id, S.COMPLETED, admin.id, ack_open_matches=True
        ).unwrap()

    podium = tournament_service.resolve_podium_display_names(
        tournament_repository.get_tournament(tournament.id, fresh=True)
    )

    if out == 1:
        assert podium == {'runner_up': None, 'bronze': None}
    else:
        assert podium == {
            'runner_up': users[1].screen_name,
            'bronze': users[3].screen_name,
        }
