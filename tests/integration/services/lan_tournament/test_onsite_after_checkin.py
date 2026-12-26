"""
tests.integration.services.lan_tournament.test_onsite_after_checkin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Sign-up for on-site players only, before and after the check-in closed.
"""

# Imported fixtures are also parameter names.
# ruff: noqa: F811

from dataclasses import replace
from datetime import datetime, timedelta, UTC

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_checkin_service as checkins,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_team_search_service as search,
    tournament_team_service as teams,
    tournament_waitlist_repository as waitlist_repository,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus as S,
)
from byceps.services.lan_tournament.tournament_details_domain_service import (
    details_to_json,
)
from byceps.services.party.models import PartyID

from tests.integration.services.lan_tournament.test_late_signup import (
    _add_without_team,
    _create_team,
    _join,
    _join_team,
    _ok,
    _row,
    _tournament,
    make_player,  # noqa: F401
    NOT_ON_SITE,
)


PARTY_ID = PartyID('lan-party-2026-onsite-after-checkin')


@pytest.fixture(scope='module')
def onsite_party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 On Site')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, onsite_party):
    return make_ticket_category(onsite_party.id, 'On Site Entry')


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def _checkin(closes, **kwargs):
    tournament = _tournament(
        party_id=PARTY_ID,
        status=S.REGISTRATION_OPEN,
        onsite_only=True,
        checkin=CheckinMode.EVERYONE,
        **kwargs,
    )
    details = replace(
        tournament.details, checkin_closes_at=closes, team_search=True
    )
    db.session.get(DbTournament, tournament.id).details = details_to_json(
        details
    )
    db.session.commit()
    return tournament_repository.get_tournament(tournament.id, fresh=True)


def _past():
    return _now() - timedelta(hours=1)


@pytest.mark.parametrize(
    'closes', [None, timedelta(hours=1)], ids=['no end', 'still open']
)
def test_open_check_in_blocks_nothing_at_sign_up(make_player, closes):
    tournament = _checkin(None if closes is None else _now() + closes)

    _ok(_join(tournament, make_player()))


def test_closed_check_in_judges_the_solo_join_and_the_waitlist(make_player):
    tournament = _checkin(_past(), max_players=1)
    away, here, waiting = (
        make_player(),
        make_player(on_site=True),
        make_player(),
    )

    assert _join(tournament, away).unwrap_err() == NOT_ON_SITE
    assert _row(tournament, away) is None
    _ok(_join(tournament, here))
    refused = waitlist.join_waitlist(tournament.id, waiting.id)
    assert refused.unwrap_err() == NOT_ON_SITE


def test_closed_check_in_judges_the_team_actions(make_player):
    tournament = _checkin(_past(), team=True)
    captain, away, newcomer = (
        make_player(on_site=True),
        make_player(),
        make_player(),
    )
    _ok(_add_without_team(tournament, away))

    team, _ = _ok(_create_team(tournament, captain))

    assert _create_team(tournament, newcomer).unwrap_err() == NOT_ON_SITE
    assert _join_team(tournament, away, team).unwrap_err() == NOT_ON_SITE
    result = teams.join_team_by_user(team.id, newcomer.id)
    assert result.unwrap_err() == NOT_ON_SITE
    assert _row(tournament, newcomer) is None


def test_closed_check_in_judges_the_invitation(make_player):
    tournament = _checkin(_past(), team=True)
    captain, away = make_player(on_site=True), make_player()
    team, _ = _ok(_create_team(tournament, captain))
    _ok(search.set_player_post(tournament.id, away.id, 'Hi'))
    invitation = _ok(search.invite(team.id, captain.id, away.id))

    result = search.accept(invitation.id, away.id, party_id=tournament.party_id)

    assert result.unwrap_err() == NOT_ON_SITE
    assert _row(tournament, away) is None


def _close_checkin(tournament, closes=None):
    db_tournament = db.session.get(DbTournament, tournament.id)
    details = replace(
        tournament.details, checkin_closes_at=closes or _past()
    )
    db_tournament.details = details_to_json(details)
    db.session.commit()


def _open_checkin(**kwargs):
    return _checkin(_now() + timedelta(hours=1), **kwargs)


def _wait(tournament, user):
    entry, _ = _ok(waitlist.join_waitlist(tournament.id, user.id))
    return entry


def _entry(tournament, entry):
    db.session.expire_all()
    return waitlist_repository.find_open_entry(tournament.id, entry.id)


def _full_queue(make_player, *on_site, **kwargs):
    """Fill the one place and queue a player for each flag in `on_site`."""
    tournament = _open_checkin(max_players=1, **kwargs)
    holder = make_player(on_site=True)
    participant, _ = _ok(_join(tournament, holder))
    users = [make_player(on_site=flag) for flag in on_site]
    entries = [_wait(tournament, user) for user in users]
    return tournament, participant, users, entries


def _leave(tournament, participant):
    _ok(participants.leave_tournament(tournament.id, participant.id))


def test_free_place_skips_the_off_site_player(make_player):
    tournament, holder, (away, here), (first, _) = _full_queue(
        make_player, False, True
    )
    _close_checkin(tournament)

    _leave(tournament, holder)

    assert _row(tournament, away) is None
    assert _row(tournament, here) is not None
    skipped = _entry(tournament, first)
    assert skipped.last_skip_reason == waitlist.SKIP_NOT_ON_SITE


def test_open_check_in_promotes_the_off_site_player(make_player):
    tournament, holder, (away, _), _ = _full_queue(make_player, False, True)

    _leave(tournament, holder)

    assert _row(tournament, away) is not None


def test_without_the_on_site_rule_the_queue_order_holds(
    make_player, monkeypatch
):
    tournament = _tournament(
        party_id=PARTY_ID, status=S.REGISTRATION_OPEN, max_players=1
    )
    holder, _ = _ok(_join(tournament, make_player()))
    away = make_player()
    _wait(tournament, away)
    calls = _count_on_site_reads(monkeypatch)

    _leave(tournament, holder)

    assert _row(tournament, away) is not None
    assert calls == []


def test_admin_moves_an_off_site_player_up_by_hand(make_player):
    tournament, holder, (away,), (entry,) = _full_queue(make_player, False)
    _close_checkin(tournament)
    _leave(tournament, holder)
    assert _row(tournament, away) is None

    promoted = waitlist.admin_promote_entry(
        tournament.id, entry.id, reason=None, initiator=away
    )

    _ok(promoted)
    assert _row(tournament, away) is not None


def _count_on_site_reads(monkeypatch):
    calls = []
    original = checkins.get_missing_on_site

    def _record(party_id, user_ids):
        calls.append(set(user_ids))
        return original(party_id, user_ids)

    monkeypatch.setattr(checkins, 'get_missing_on_site', _record)
    return calls


@pytest.mark.parametrize('queued', [1, 4])
def test_one_on_site_read_per_pass(make_player, monkeypatch, queued):
    flags = [False] * queued
    tournament, holder, users, _ = _full_queue(make_player, *flags)
    _close_checkin(tournament)
    calls = _count_on_site_reads(monkeypatch)

    _leave(tournament, holder)

    assert calls == [{user.id for user in users}]


def test_free_team_place_skips_a_team_with_an_off_site_member(make_player):
    tournament = _open_checkin(team=True, max_teams=1)
    holder, _ = _ok(_create_team(tournament, make_player(on_site=True)))
    blocked, _ = _ok(_create_team(tournament, make_player(on_site=True)))
    away = make_player()
    _ok(_add_without_team(tournament, away))
    _ok(_join_team(tournament, away, blocked))
    ready, _ = _ok(_create_team(tournament, make_player(on_site=True)))
    _close_checkin(tournament)

    _ok(teams.delete_team(holder.id))

    db.session.expire_all()
    waiting = waitlist_repository.get_waiting_team_ids(tournament.id)
    assert waiting == {blocked.id}
    assert ready.id not in waiting
    (entry,) = waitlist_repository.get_open_entries(tournament.id)
    assert entry.last_skip_reason == waitlist.TEAM_SKIP_NOT_ON_SITE
