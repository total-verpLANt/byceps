"""
tests.integration.services.lan_tournament.test_site_match_page_fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    permissions as _permissions,  # noqa: F401 -- registers the permissions
    tournament_orga_service,
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatchID,
)
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestantID,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.util.uuid import uuid7

from tests.helpers import http_client, log_in_user


BASE = '/lan-tournaments'
ENGLISH = {'Accept-Language': 'en'}
RETURN = 'view=due&state=all&sort=urgency&page=2'


def _tournament(party_id, status):
    tournament, _ = tournament_service.create_tournament(
        party_id,
        f'Match page {uuid4().hex[:10]}',
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=status,
        max_players=16,
    ).unwrap()
    return tournament.id


@pytest.fixture(scope='module')
def world(party, make_user):
    suffix = uuid4().hex[:8]
    orga, one, two, outsider = [
        make_user(f'mp{label}{suffix}') for label in 'oabx'
    ]
    for user in (orga, one, two, outsider):
        log_in_user(user.id)

    running = _tournament(party.id, TournamentStatus.ONGOING)
    open_ = _tournament(party.id, TournamentStatus.REGISTRATION_OPEN)
    tournament_orga_service.assign_orga(running, orga.id, orga.id).unwrap()

    now = tournament_repository.get_operation_time()
    match_id = TournamentMatchID(uuid7())
    # A follow-up match keeps the confirmation from ending the tournament.
    final_id = TournamentMatchID(uuid7())
    db.session.add(
        DbTournamentMatch(
            final_id, running, now, match_order=0, round=1, phase=1
        )
    )
    db.session.flush()
    db.session.add(
        DbTournamentMatch(
            match_id,
            running,
            now,
            match_order=0,
            round=0,
            phase=1,
            next_match_id=final_id,
        )
    )
    db.session.flush()
    other_id = TournamentMatchID(uuid7())
    db.session.add(
        DbTournamentMatch(
            other_id,
            running,
            now,
            match_order=1,
            round=0,
            phase=1,
            next_match_id=final_id,
        )
    )
    db.session.flush()
    keys = []
    for user in (one, two):
        participant_id = TournamentParticipantID(uuid7())
        db.session.add(
            DbTournamentParticipant(participant_id, user.id, running, now)
        )
        db.session.flush()
        for semi_id in (match_id, other_id):
            db.session.add(
                DbTournamentMatchToContestant(
                    TournamentMatchToContestantID(uuid7()),
                    semi_id,
                    now,
                    participant_id=participant_id,
                )
            )
        keys.append(str(participant_id))
    db.session.commit()

    return {
        'orga': orga,
        'outsider': outsider,
        'match': match_id,
        'open': open_,
        'keys': keys,
    }


def _assert_return_kept(response):
    parts = urlsplit(response.location)
    assert parts.path.startswith(f'{BASE}/matches/')
    assert (
        dict(parse_qsl(dict(parse_qsl(parts.query))['return']))['page'] == '2'
    )


def test_refused_confirmation_keeps_input_and_way_back(site_app, world):
    match_id = world['match']
    page = f'{BASE}/matches/{match_id}?{urlencode({"return": RETURN})}'
    action = (
        f'{BASE}/orga/matches/{match_id}/confirm_with_scores'
        f'?{urlencode({"return": RETURN})}'
    )
    first, second = world['keys']
    form = {
        f'score_{first}': '7',
        f'score_{second}': '7',
        'comment': 'kept <comment>',
    }

    with http_client(site_app, user_id=world['orga'].id) as client:
        body = client.get(page, headers=ENGLISH).get_data(as_text=True)
        assert re.search(r'confirm_with_scores\?return=', body)
        assert re.search(r'add_comment\?return=', body)

        refused = client.post(action, data=form, headers=ENGLISH)
        assert refused.status_code == 302
        _assert_return_kept(refused)

        body = client.get(refused.location, headers=ENGLISH).get_data(
            as_text=True
        )
        assert 'Error confirming match' in body
        assert 'kept &lt;comment&gt;' in body
        assert len(re.findall(r'value="7" required', body)) == 2
        assert 'Outdated' not in body

        form[f'score_{first}'] = '9'
        confirmed = client.post(action, data=form, headers=ENGLISH)
        _assert_return_kept(confirmed)
        body = client.get(confirmed.location, headers=ENGLISH).get_data(
            as_text=True
        )
        assert 'Match has been confirmed.' in body
        assert 'Outdated' not in body

        corrected = client.post(
            f'{BASE}/orga/matches/{match_id}/correct_result'
            f'?{urlencode({"return": RETURN})}',
            data={
                'reason': 'mixed up',
                f'corrected_score_{first}': '1',
                f'corrected_score_{second}': '2',
                'ack_match_ids': '',
            },
            headers=ENGLISH,
        )
        _assert_return_kept(corrected)
        body = client.get(corrected.location, headers=ENGLISH).get_data(
            as_text=True
        )
        assert 'Outdated' in body
        assert 'kept &lt;comment&gt;' in body


def test_without_ticket_no_join_action(site_app, world):
    with http_client(site_app, user_id=world['outsider'].id) as client:
        response = client.get(f'{BASE}/{world["open"]}', headers=ENGLISH)

    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'Ticket required' in body
    assert '/tickets/mine' in body
    assert f'{world["open"]}/join' not in body
