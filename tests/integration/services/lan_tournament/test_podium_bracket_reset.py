"""
tests.integration.services.lan_tournament.test_podium_bracket_reset
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The podium of a double elimination takes places 2 and 3 from the right
games, with and without a second grand final match.
"""

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from tests.integration.services.lan_tournament import (
    test_de_correction_bracket_reset as de,
)


PARTY_ID = PartyID('lan-party-podium-reset')


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('podiumresetbrand', 'Podium Reset Brand')
    return make_party(brand, PARTY_ID, 'LAN Party Podium Reset')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'PodiumReset{i}') for i in range(4)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('PodiumResetAdmin')


@pytest.fixture(scope='module')
def grant_ticket(party, make_ticket_category):
    category = make_ticket_category(party.id, 'Podium Reset Entry')

    def _grant(user):
        return ticket_creation_service.create_ticket(category, user, user=user)

    return _grant


def _play(match_id, admin, winner_key):
    contestants = de._real_contestants(match_id)
    scores = {
        de._contestant_key(c): 10 if de._contestant_key(c) == winner_key else 1
        for c in contestants
    }
    tournament_match_service.admin_set_and_confirm_match(
        match_id, admin.id, scores
    ).unwrap()


def _name(tournament, key):
    return tournament_service._resolve_contestant_name(tournament, str(key))


@pytest.mark.parametrize(
    ('first_winner', 'second_winner'),
    [('lb', 'wb'), ('lb', 'lb'), ('wb', None)],
)
def test_podium_of_a_double_elimination(
    party, users, admin, grant_ticket, monkeypatch, first_winner, second_winner
):
    monkeypatch.setattr(de, 'PARTY_ID', PARTY_ID)
    tournament = de._build_started_de_tournament(users, grant_ticket)
    try:
        grand_final = de._play_bracket_up_to_grand_final(tournament, admin)
        lb_final = max(
            (
                m
                for m in tournament_match_service.get_matches_for_tournament(
                    tournament.id
                )
                if m.bracket is Bracket.LOSERS
            ),
            key=lambda m: m.round,
        )
        lb_final_entries = sorted(
            de._real_contestants(lb_final.id), key=lambda c: c.score
        )
        bronze_key = de._contestant_key(lb_final_entries[0])
        keys = {'lb': de._contestant_key(lb_final_entries[1])}
        (keys['wb'],) = [
            de._contestant_key(c)
            for c in de._real_contestants(grand_final.id)
            if de._contestant_key(c) != keys['lb']
        ]

        _play(grand_final.id, admin, keys[first_winner])
        if second_winner is not None:
            (second,) = [
                m
                for m in tournament_match_service.get_matches_for_tournament(
                    tournament.id
                )
                if m.bracket is Bracket.GRAND_FINAL and m.match_order == 1
            ]
            _play(second.id, admin, keys[second_winner])

        completed = tournament_repository.get_tournament(
            tournament.id, fresh=True
        )
        assert completed.tournament_status == TournamentStatus.COMPLETED
        champion = keys[second_winner or first_winner]
        runner_up = keys['wb' if champion == keys['lb'] else 'lb']

        # The rows have no fixed order; the first grand final comes first.
        read = tournament_match_service.get_matches_for_tournament
        monkeypatch.setattr(
            tournament_match_service,
            'get_matches_for_tournament',
            lambda tournament_id: sorted(
                read(tournament_id), key=lambda m: m.match_order or 0
            ),
        )

        assert tournament_service.resolve_winner_display_name(
            completed
        ) == _name(completed, champion)
        assert tournament_service.resolve_podium_display_names(completed) == {
            'runner_up': _name(completed, runner_up),
            'bronze': _name(completed, bronze_key),
        }
    finally:
        db.session.rollback()
        tournament_service.delete_tournament(tournament.id)
