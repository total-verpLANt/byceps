"""
tests.integration.services.lan_tournament.test_disqualification_substituted_out
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Disqualify a player whom a substitute replaced, and a substitute.
"""

# ruff: noqa: F811 -- the fixtures are imported

import html as htmllib
import re
from uuid import uuid4

import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_disqualification_service as disqualifications,
    tournament_log_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_substitute_repository,
    tournament_substitute_service as substitutes,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.test_readiness_concurrency import (
    Race,
)
from tests.integration.services.lan_tournament.test_substitute_service import (  # noqa: F401
    CANDIDATE,
    enqueue,
    MEMBER_A1,
    MEMBER_A2,
    TICKETLESS,
    users,
    world,
)


ADMIN = 'http://admin.acmecon.test/lan-tournaments'
EN = {'Accept-Language': 'en'}
REASON = 'Unerlaubte Software.'
NOT_FOUND = 'Participant not found.'
DISQUALIFIED = 'This user is disqualified from this tournament.'


@pytest.fixture(autouse=True)
def _session(admin_app):
    yield
    db.session.rollback()


@pytest.fixture(scope='module')
def boss(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.administrate',
            'lan_tournament.view',
        },
        screen_name=f'SubDqAdmin{uuid4().hex[:8]}',
    )
    log_in_user(user.id)
    return user


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _row(world, user):
    db.session.rollback()
    (row,) = [
        p
        for p in tournament_repository.get_participants_for_tournament(
            world.tournament.id, include_removed=True
        )
        if p.user_id == user.id
    ]
    return row


def _substitute(world, outgoing=MEMBER_A1, candidate=CANDIDATE):
    """Let the candidate take the place of a member of team A."""
    reviewer = world.users[TICKETLESS]
    offered = _ok(
        substitutes.admin_insert_substitute(
            world.tournament.id,
            outgoing_participant_id=_row(world, world.users[outgoing]).id,
            candidate_user_id=world.users[candidate].id,
            initiator=reviewer,
            reason='Krank',
        )
    )
    return _ok(
        substitutes.accept_substitution(
            world.tournament.id,
            offered.id,
            candidate=world.users[candidate],
        )
    )


def _substitution(world, substitution):
    db.session.rollback()
    return tournament_substitute_repository.find_substitution(
        world.tournament.id, substitution.id
    )


def _disqualify(world, participant_id, initiator, **kwargs):
    return disqualifications.disqualify(
        world.tournament.id,
        participant_id=participant_id,
        public_text=REASON,
        initiator=initiator,
        **kwargs,
    )


def _active(world):
    db.session.rollback()
    return tournament_ruling_repository.get_active_for_tournament(
        world.tournament.id
    )


def _return(world, substitution):
    return substitutes.return_original(
        world.tournament.id,
        substitution.id,
        initiator=world.users[TICKETLESS],
        reason='Wieder gesund',
    )


def _members(world):
    db.session.rollback()
    return {
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            world.tournament.id
        )
    }


def _log_types(world):
    db.session.rollback()
    return list(
        db.session.scalars(
            select(DbTournamentLogEntry.event_type).filter_by(
                tournament_id=world.tournament.id
            )
        )
    )


def _page(app, user, path):
    with http_client(app, user_id=user.id) as client:
        response = client.get(f'{ADMIN}{path}', headers=EN)
    assert response.status_code == 200, response.status_code
    return htmllib.unescape(response.get_data(as_text=True))


def _post(app, user, path, **data):
    with http_client(app, user_id=user.id) as client:
        response = client.post(f'{ADMIN}{path}', data=data, headers=EN)
        with client.session_transaction() as session:
            flashes = [m['text'] for _, m in session.pop('_flashes', [])]
    return response, flashes


def _substitution_table(html):
    return re.search(
        r'<table class="itemlist[^"]*substitution-list">(.*?)</table>',
        html,
        re.S,
    )[1]


def test_substituted_out_player_is_disqualified(world, boss):
    w = world()
    substitution = _substitute(w)
    original = _row(w, w.users[MEMBER_A1])
    before = _members(w)

    _ok(_disqualify(w, original.id, boss))

    assert [d.user_id for d in _active(w)] == [w.users[MEMBER_A1].id]
    assert _active(w)[0].team_name == w.team_a.name
    assert _members(w) == before
    assert _row(w, w.users[MEMBER_A1]).removed_at == original.removed_at
    assert _substitution(w, substitution).status is SubstitutionStatus.ACTIVE
    assert 'participant-disqualified' in _log_types(w)


def test_disqualifying_twice_is_refused(admin_app, world, boss):
    w = world()
    _substitute(w)
    original = _row(w, w.users[MEMBER_A1])
    _ok(_disqualify(w, original.id, boss))

    result = _disqualify(w, original.id, boss)

    assert result.unwrap_err() == DISQUALIFIED
    assert _log_types(w).count('participant-disqualified') == 1

    response, flashes = _post(
        admin_app,
        boss,
        f'/tournaments/{w.tournament.id}/participants/{original.id}/disqualify',
        public_text=REASON,
    )
    assert response.status_code == 200
    page = htmllib.unescape(response.get_data(as_text=True))
    assert f'Could not disqualify: {DISQUALIFIED}' in page
    assert _log_types(w).count('participant-disqualified') == 1


def test_return_is_refused_until_the_ban_is_lifted(world, boss):
    w = world()
    substitution = _substitute(w)
    _ok(_disqualify(w, _row(w, w.users[MEMBER_A1]).id, boss))

    assert _return(w, substitution).unwrap_err() == DISQUALIFIED

    _ok(disqualifications.lift(_active(w)[0].id, boss.id))
    _ok(_return(w, substitution))
    assert w.users[MEMBER_A1].id in _members(w)


def test_player_removed_for_another_reason_stays_refused(world, boss):
    w = world()
    substitution = _substitute(w)
    _ok(_return(w, substitution))
    substitute = _row(w, w.users[CANDIDATE])
    assert substitute.removed_at is not None

    result = _disqualify(w, substitute.id, boss)

    assert result.unwrap_err() == NOT_FOUND
    assert _active(w) == []


def test_substituted_out_player_takes_no_match_decision(world, boss):
    w = world()
    _substitute(w)

    result = _disqualify(
        w, _row(w, w.users[MEMBER_A1]).id, boss, match_id=w.match_id
    )

    assert result.unwrap_err() == NOT_FOUND
    assert _active(w) == []


def test_team_page_offers_it_and_the_form_opens(admin_app, world, boss):
    w = world()
    _substitute(w)
    original = _row(w, w.users[MEMBER_A1])
    base = f'/tournaments/{w.tournament.id}'
    link = f'{base}/participants?disqualify={original.id}#disqualify'

    assert link in _page(admin_app, boss, f'/teams/{w.team_a.id}')

    page = _page(
        admin_app, boss, f'{base}/participants?disqualify={original.id}'
    )
    form = re.search(r'id="disqualify">(.*?)</form>', page, re.S)[1]
    assert f'{base}/participants/{original.id}/disqualify' in form
    assert 'value="team"' not in form


def test_route_disqualifies_and_hides_the_return(admin_app, world, boss):
    w = world()
    substitution = _substitute(w)
    original = _row(w, w.users[MEMBER_A1])
    base = f'/tournaments/{w.tournament.id}'
    team_path = f'/teams/{w.team_a.id}'
    assert 'Return original' in _substitution_table(
        _page(admin_app, boss, team_path)
    )

    _, flashes = _post(
        admin_app,
        boss,
        f'{base}/participants/{original.id}/disqualify',
        public_text=REASON,
    )

    assert any('has been disqualified' in f for f in flashes), flashes
    table = _substitution_table(_page(admin_app, boss, team_path))
    assert 'Return original' not in table
    assert f'{substitution.id}/return' not in table
    assert 'The original player is disqualified.' in table
    assert f'disqualify={original.id}' not in table


def test_route_refuses_the_team_scope(admin_app, world, boss):
    w = world()
    _substitute(w)
    original = _row(w, w.users[MEMBER_A1])

    response, _ = _post(
        admin_app,
        boss,
        f'/tournaments/{w.tournament.id}/participants/{original.id}/disqualify',
        public_text=REASON,
        scope='team',
    )

    assert response.status_code == 400
    assert _active(w) == []
    assert w.users[MEMBER_A2].id in _members(w)


def test_disqualified_substitute_is_not_shown_as_active(admin_app, world, boss):
    w = world()
    _substitute(w)
    team_path = f'/teams/{w.team_a.id}'
    table = _substitution_table(_page(admin_app, boss, team_path))
    assert '>Active<' in table

    _ok(_disqualify(w, _row(w, w.users[CANDIDATE]).id, boss))

    table = _substitution_table(_page(admin_app, boss, team_path))
    assert '>Active<' not in table
    assert 'Substitute disqualified' in table
    assert 'Return original' in table


@pytest.mark.parametrize('first', ['return', 'disqualify'])
def test_return_racing_a_disqualification(
    admin_app, monkeypatch, world, boss, first
):
    w = world()
    substitution = _substitute(w)
    original_id = _row(w, w.users[MEMBER_A1]).id
    calls = {
        'return': lambda: _outcome(_return(w, substitution)),
        'disqualify': lambda: _outcome(_disqualify(w, original_id, boss)),
    }
    second = 'disqualify' if first == 'return' else 'return'

    with Race(admin_app, monkeypatch) as race:
        if first == 'return':
            seam = race.seam(
                tournament_substitute_repository,
                'find_substitution',
                only=first,
            )
        else:
            seam = race.seam(
                tournament_log_service, 'create_log_entry', only=first
            )
        holder, waiter, blocked = race.hold_and_wait(
            seam, calls[first], calls[second], second
        )
        seam.release.set()
        results = {first: race.join(holder), second: race.join(waiter)}

    assert blocked
    assert results['disqualify'] is None
    assert results['return'] == (None if first == 'return' else DISQUALIFIED)
    assert w.users[MEMBER_A1].id not in _members(w)
    assert [d.user_id for d in _active(w)] == [w.users[MEMBER_A1].id]


def _outcome(result):
    return result.unwrap_err() if result.is_err() else None
