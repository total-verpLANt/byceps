"""
tests.integration.services.lan_tournament.test_coin_removal_gates
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Removing a contestant above the cut of a confirmed FFA lobby lifts a cut
contestant back in, and their coins bind again. The three removal writers
refuse that when it overbooks someone, unless an admin acknowledges it
with a reason.
"""

# ruff: noqa: F811 -- the fixtures are imported

import re
from uuid import UUID, uuid4

from babel import Locale
from jinja2 import StrictUndefined
from markupsafe import escape
import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_team_service,
)
from byceps.services.lan_tournament.dbmodels.team import DbTournamentTeam
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    account_locks,
    admin,
    extra,
    users,
    world,
)


ADMIN = 'http://admin.acmecon.test/lan-tournaments'
EN = {'Accept-Language': 'en'}
REFUSED = rb.REFUSED


# -------------------------------------------------------------------- #
# helpers


def _members(w, lobby):
    """Return the contestant IDs of the lobby, sorted: first place first."""
    return sorted(
        str(c.participant_id or c.team_id)
        for c in tournament_match_service.get_contestants_for_match(
            w.lobbies[lobby].id
        )
    )


def _top(w, lobby=0):
    """Return the contestant above the cut of the lobby, who placed first."""
    top = _members(w, lobby)[0]
    assert top not in w.tied[lobby]
    return top


def _participant_of(world, w, contestant_id):
    """Return the participant row behind a solo contestant or a one-man team."""
    rows = tournament_repository.get_participants_for_tournament(
        w.tournament.id
    )
    (row,) = [
        p
        for p in rows
        if str(p.id) == contestant_id
        or (p.team_id is not None and str(p.team_id) == contestant_id)
    ]
    return row


def _user_of(world, row):
    (user,) = [u for u in world.users if u.id == row.user_id]
    return user


def _orphan_captain(world, team_id):
    """Make the team's captain somebody outside it.

    The captain cannot be removed, so only a team that holds a lone
    non-captain can be emptied by `remove_team_member`.
    """
    db.session.execute(
        update(DbTournamentTeam)
        .where(DbTournamentTeam.id == team_id)
        .values(captain_user_id=world.extra.id)
    )
    db.session.commit()


def _only_ticket_holders(monkeypatch, *, without):
    """Let every user hold a ticket but the ones in `without`."""
    monkeypatch.setattr(
        tournament_participant_service.ticket_service,
        'select_ticket_users_for_party',
        lambda user_ids, party_id: {u for u in user_ids if u not in without},
    )


def _remove_participant(world, w, participant_id, **kwargs):
    return tournament_participant_service.admin_remove_participant(
        w.tournament.id,
        TournamentParticipantID(UUID(str(participant_id))),
        initiator=world.admin,
        **kwargs,
    )


def _remove_without_tickets(world, w, **kwargs):
    return tournament_participant_service.remove_participants_without_tickets(
        w.tournament.id,
        world.party.id,
        initiator_id=world.admin.id,
        **kwargs,
    )


def _remove_member(world, team_id, user, **kwargs):
    return tournament_team_service.remove_team_member(
        TournamentTeamID(UUID(str(team_id))),
        user.id,
        initiator_id=world.admin.id,
        **kwargs,
    )


def _is_active(w, participant_id):
    row = tournament_repository.find_participant_fresh(
        TournamentParticipantID(UUID(str(participant_id)))
    )
    return row is not None and row.removed_at is None


def _unchanged(world, w, *, participant_id=None):
    """Return the check that a refused removal left everything alone."""

    def check():
        assert rb._out(w.tournament) == dict.fromkeys(
            w.cut, rb.OutReason.FFA_CUT
        )
        assert rb._free(world, w.victim) == rb.FREE_BEFORE
        if participant_id is not None:
            assert _is_active(w, participant_id)

    return check


# -------------------------------------------------------------------- #
# admin_remove_participant


def test_admin_remove_participant_rebind_gated(world):
    w = rb._ffa_world(world)
    top = _top(w)
    first_cut = w.tied[0][1]

    def changed():
        assert not _is_active(w, top)
        assert first_cut not in rb._out(w.tournament)

    rb._check_gate(
        world,
        w,
        lambda **kw: _remove_participant(world, w, top, **kw),
        trigger='admin_remove_participant',
        unchanged=_unchanged(world, w, participant_id=top),
        changed=changed,
    )


def test_admin_remove_participant_of_a_team_rebind_gated(world):
    w = rb._ffa_world(world, teams=True)
    top_team = _top(w)
    row = _participant_of(world, w, top_team)
    first_cut = w.tied[0][1]

    def changed():
        assert not _is_active(w, row.id)
        assert first_cut not in rb._out(w.tournament)

    rb._check_gate(
        world,
        w,
        lambda **kw: _remove_participant(world, w, row.id, **kw),
        trigger='admin_remove_participant',
        unchanged=_unchanged(world, w, participant_id=row.id),
        changed=changed,
    )


def test_admin_remove_participant_without_an_initiator_cannot_acknowledge(
    world,
):
    w = rb._ffa_world(world)
    top = _top(w)

    result = tournament_participant_service.admin_remove_participant(
        w.tournament.id,
        TournamentParticipantID(UUID(top)),
        ack_coin_overbook=True,
        coin_overbook_reason='Fixed at the table.',
    )

    assert result.is_err()
    assert result.unwrap_err() == REFUSED
    _unchanged(world, w, participant_id=top)()
    assert rb._marked(w.tournament) == set()


def test_admin_remove_participant_without_an_overbooking_needs_no_acknowledgement(
    world,
):
    w = rb._ffa_world(world)
    top = _top(w, 1)

    # The cut contestant of the second lobby spent nothing elsewhere.
    result = _remove_participant(world, w, top)

    assert result.is_ok(), result.unwrap_err()
    assert not _is_active(w, top)
    assert w.tied[1][1] not in rb._out(w.tournament)
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []


def test_admin_remove_participant_takes_no_coin_lock_while_coins_are_disabled(
    world, account_locks
):
    w = rb._ffa_world(world, coins_on=False)
    top = _top(w)

    result = _remove_participant(world, w, top)

    assert result.is_ok(), result.unwrap_err()
    assert not _is_active(w, top)
    assert account_locks == []
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []


# -------------------------------------------------------------------- #
# remove_participants_without_tickets


def test_remove_participants_without_tickets_rebind_gated(world, monkeypatch):
    w = rb._ffa_world(world)
    top = _top(w)
    row = _participant_of(world, w, top)
    _only_ticket_holders(monkeypatch, without={row.user_id})
    first_cut = w.tied[0][1]

    def changed():
        assert not _is_active(w, top)
        assert first_cut not in rb._out(w.tournament)

    rb._check_gate(
        world,
        w,
        lambda **kw: _remove_without_tickets(world, w, **kw),
        trigger='remove_participants_without_tickets',
        unchanged=_unchanged(world, w, participant_id=top),
        changed=changed,
    )


def test_remove_participants_without_tickets_of_a_team_rebind_gated(
    world, monkeypatch
):
    w = rb._ffa_world(world, teams=True)
    top_team = _top(w)
    row = _participant_of(world, w, top_team)
    _only_ticket_holders(monkeypatch, without={row.user_id})
    first_cut = w.tied[0][1]

    def changed():
        assert not _is_active(w, row.id)
        assert first_cut not in rb._out(w.tournament)

    rb._check_gate(
        world,
        w,
        lambda **kw: _remove_without_tickets(world, w, **kw),
        trigger='remove_participants_without_tickets',
        unchanged=_unchanged(world, w, participant_id=row.id),
        changed=changed,
    )


def test_remove_participants_without_tickets_without_an_overbooking_needs_no_acknowledgement(
    world, monkeypatch
):
    w = rb._ffa_world(world)
    top = _top(w, 1)
    _only_ticket_holders(
        monkeypatch, without={_participant_of(world, w, top).user_id}
    )

    result = _remove_without_tickets(world, w)

    assert result.is_ok(), result.unwrap_err()
    assert result.unwrap() == 1
    assert not _is_active(w, top)
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []


def test_remove_participants_without_tickets_takes_no_coin_lock_while_coins_are_disabled(
    world, monkeypatch, account_locks
):
    w = rb._ffa_world(world, coins_on=False)
    top = _top(w)
    _only_ticket_holders(
        monkeypatch, without={_participant_of(world, w, top).user_id}
    )

    result = _remove_without_tickets(world, w)

    assert result.is_ok(), result.unwrap_err()
    assert not _is_active(w, top)
    assert account_locks == []
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []


# -------------------------------------------------------------------- #
# remove_team_member


def _emptied_team_world(world, *, lobby=0, coins_on=True):
    """Start the FFA of teams, with a lone non-captain in the top team."""
    w = rb._ffa_world(world, teams=True, coins_on=coins_on)
    team_id = _top(w, lobby)
    member = _user_of(world, _participant_of(world, w, team_id))
    _orphan_captain(world, UUID(team_id))
    return w, team_id, member


def _team_is_active(team_id):
    team = tournament_repository.find_team(TournamentTeamID(UUID(team_id)))
    return team is not None and team.removed_at is None


def test_remove_team_member_rebind_gated(world):
    w, team_id, member = _emptied_team_world(world)
    first_cut = w.tied[0][1]

    def unchanged():
        _unchanged(world, w)()
        assert _team_is_active(team_id)

    def changed():
        assert not _team_is_active(team_id)
        assert first_cut not in rb._out(w.tournament)

    rb._check_gate(
        world,
        w,
        lambda **kw: _remove_member(world, team_id, member, **kw),
        trigger='remove_team_member',
        unchanged=unchanged,
        changed=changed,
    )


def test_remove_team_member_without_an_overbooking_needs_no_acknowledgement(
    world,
):
    w, team_id, member = _emptied_team_world(world, lobby=1)

    result = _remove_member(world, team_id, member)

    assert result.is_ok(), result.unwrap_err()
    assert not _team_is_active(team_id)
    assert w.tied[1][1] not in rb._out(w.tournament)
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []


def test_remove_team_member_takes_no_coin_lock_while_coins_are_disabled(
    world, account_locks
):
    w, team_id, member = _emptied_team_world(world, coins_on=False)

    result = _remove_member(world, team_id, member)

    assert result.is_ok(), result.unwrap_err()
    assert not _team_is_active(team_id)
    assert account_locks == []
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []


# -------------------------------------------------------------------- #
# admin routes


@pytest.fixture(scope='module')
def administrator(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'},
        screen_name=f'RemovalGateAdmin{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


def _client(app, user):
    log_in_user(user.id)
    assert app.jinja_env.undefined is StrictUndefined
    with http_client(app, user_id=user.id) as client:
        return client


def _flashes_of(client) -> list[str]:
    with client.session_transaction() as session:
        return [m['text'] for _, m in session.get('_flashes', [])]


def _shown(html: str, text: str) -> bool:
    return str(escape(text)) in html


def _box_rows(html: str) -> list[str]:
    """Return the user names of the rows of the one acknowledgement box."""
    (box,) = re.findall(r'lt-coin-ack.*?</table>', html, re.S)
    return re.findall(r'<tr>\s*<td>([^<]*)</td>', box)


def test_remove_participant_route_asks_for_the_acknowledgement(
    world, admin_app, administrator
):
    w = rb._ffa_world(world)
    top = _top(w)
    client = _client(admin_app, administrator)
    page_url = f'{ADMIN}/tournaments/{w.tournament.id}/participants'
    url = f'{page_url}/{top}/remove'

    # The plain page carries no box: it renders only for a refused target.
    plain = client.get(page_url, headers=EN)
    assert plain.status_code == 200
    assert 'lt-coin-ack' not in plain.get_data(as_text=True)

    # Without the acknowledgement the removal is refused and the page opens
    # the box of that participant, with the user it brings back.
    response = client.post(url, headers=EN)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _shown(html, REFUSED)
    assert html.count('lt-coin-ack') == 1
    assert 'id="coin-ack-remove-participant-title"' in html
    assert f'form="remove-participant-{top}"' in html
    assert f'id="remove-participant-{top}"' in html
    assert w.victim.screen_name in _box_rows(html)
    _unchanged(world, w, participant_id=top)()
    assert rb._marked(w.tournament) == set()

    # A tick without a reason is no acknowledgement either.
    response = client.post(
        url,
        data={'ack_coin_overbook': 'y', 'coin_overbook_reason': '  '},
        headers=EN,
    )
    assert response.status_code == 200
    assert _shown(
        response.get_data(as_text=True), rb.coins.COIN_REASON_REQUIRED_ERROR
    )
    _unchanged(world, w, participant_id=top)()

    # Posting the box back, with a reason, removes the participant.
    response = client.post(
        url,
        data={
            'ack_coin_overbook': 'y',
            'coin_overbook_reason': 'Agreed at the desk',
        },
        headers=EN,
    )
    assert response.status_code == 302
    assert not _is_active(w, top)
    assert rb._marked(w.tournament) == {w.victim.id}
    (entry,) = rb._overbook_entries(w.tournament)
    assert entry.initiator_id == administrator.id
    assert entry.data['trigger'] == 'admin_remove_participant'
    assert entry.data['reason'] == 'Agreed at the desk'


def test_remove_without_tickets_route_asks_for_the_acknowledgement(
    world, admin_app, administrator, monkeypatch
):
    w = rb._ffa_world(world)
    top = _top(w)
    _only_ticket_holders(
        monkeypatch, without={_participant_of(world, w, top).user_id}
    )
    client = _client(admin_app, administrator)
    page_url = f'{ADMIN}/tournaments/{w.tournament.id}/participants'
    url = f'{page_url}/remove_without_tickets'

    response = client.post(url, headers=EN)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _shown(html, REFUSED)
    assert html.count('lt-coin-ack') == 1
    assert 'id="coin-ack-purge-title"' in html
    assert 'form="remove-without-tickets"' in html
    assert w.victim.screen_name in _box_rows(html)
    _unchanged(world, w, participant_id=top)()
    assert rb._marked(w.tournament) == set()

    response = client.post(
        url,
        data={
            'ack_coin_overbook': 'y',
            'coin_overbook_reason': 'Agreed at the desk',
        },
        headers=EN,
    )
    assert response.status_code == 302
    assert not _is_active(w, top)
    assert rb._marked(w.tournament) == {w.victim.id}
    (entry,) = rb._overbook_entries(w.tournament)
    assert entry.initiator_id == administrator.id
    assert entry.data['trigger'] == 'remove_participants_without_tickets'


def test_remove_team_member_route_asks_for_the_acknowledgement(
    world, admin_app, administrator
):
    w, team_id, member = _emptied_team_world(world)
    client = _client(admin_app, administrator)
    url = f'{ADMIN}/teams/{team_id}/remove_member/{member.id}'

    # The plain page offers the box of the add form only.
    plain = client.get(f'{ADMIN}/teams/{team_id}', headers=EN)
    assert plain.status_code == 200
    assert 'coin-ack-remove-member-title' not in plain.get_data(as_text=True)

    response = client.post(url, headers=EN)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _shown(html, REFUSED)
    assert 'id="coin-ack-remove-member-title"' in html
    assert f'form="remove-member-{member.id}"' in html
    assert f'id="remove-member-{member.id}"' in html
    assert w.victim.screen_name in _box_rows(html)
    _unchanged(world, w)()
    assert _team_is_active(team_id)
    assert rb._marked(w.tournament) == set()

    response = client.post(
        url,
        data={
            'ack_coin_overbook': 'y',
            'coin_overbook_reason': 'Agreed at the desk',
        },
        headers=EN,
    )
    assert response.status_code == 302
    assert not _team_is_active(team_id)
    assert rb._marked(w.tournament) == {w.victim.id}
    (entry,) = rb._overbook_entries(w.tournament)
    assert entry.initiator_id == administrator.id
    assert entry.data['trigger'] == 'remove_team_member'
