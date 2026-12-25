"""
tests.integration.services.lan_tournament.test_team_waitlist_mails
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Mails, check-in and reminders of waiting teams against the real
database, with the real default texts and signal handlers.
"""

from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from uuid import uuid4

from babel import Locale
from flask_babel import get_locale
import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    notification_handlers,
    tournament_checkin_service as checkin,
    tournament_coin_service as coins,
    tournament_notification_service as notif,
    tournament_repository,
    tournament_service,
    tournament_waitlist_repository,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    NoShowRule,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.services.snippet import snippet_service
from byceps.services.snippet.models import SnippetScope
from byceps.services.ticketing import ticket_creation_service
from byceps.services.user import user_service
from byceps.util.uuid import generate_uuid7


COST = 3

TEAM_PAIRS = [
    (f'email_team_{kind}_{part}', language_code)
    for kind in (
        'waitlist_promoted',
        'waitlist_skipped',
        'invitation',
        'invitation_accepted',
    )
    for part in ('body', 'subject')
    for language_code in ('en', 'de')
]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'TeamMailsAdmin{uuid4().hex[:8]}')


@pytest.fixture(scope='module')
def mail_brand(make_brand, make_email_config, admin):
    """A brand with an email config, the default snippets and a footer."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'teammails{suffix}', f'Team Mails Brand {suffix}')
    make_email_config(
        brand.id,
        sender_address=f'{brand.id}@team-mails.test',
        sender_name='Team Mails',
    )
    notif.create_match_ready_email_snippets(brand, admin)
    scope = SnippetScope.for_brand(brand.id)
    for language_code in ('en', 'de'):
        snippet_service.create_snippet(
            scope,
            'email_footer',
            language_code,
            admin,
            f'FOOTER-{language_code}',
        )
    return brand


@pytest.fixture
def sent(monkeypatch):
    """Capture the messages that would have been enqueued."""
    messages = []
    monkeypatch.setattr(notif.email_service, 'enqueue_message', messages.append)
    # Idempotent: the app has usually connected them already.
    notification_handlers.enable_match_notifications()
    return messages


@pytest.fixture
def make_world(mail_brand, make_party, make_user, make_ticket_category, admin):
    """Build a team tournament with `max_teams=1` and open registration."""
    created = []

    def _make(*, auto=True, **details):
        suffix = uuid4().hex[:8]
        party = make_party(
            mail_brand,
            PartyID(f'lan-party-teammails-{suffix}'),
            f'LAN Party Team Mails {suffix}',
        )
        category = make_ticket_category(party.id, 'Team Mails Entry')

        def user(*, ticket=True, language='en'):
            u = make_user(locale=Locale(language))
            if ticket:
                ticket_creation_service.create_ticket(category, u, user=u)
            return u

        result = tournament_service.create_tournament(
            party.id,
            f'Cup {{x}} 100% <b> {suffix}',
            contestant_type=ContestantType.TEAM,
            min_players_in_team=1,
            max_players_in_team=3,
            max_teams=1,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            details=TournamentDetails(waitlist_auto_promote=auto, **details),
        )
        assert result.is_ok(), result.unwrap_err()
        tournament = result.unwrap()[0]
        created.append(tournament.id)
        db.session.execute(
            update(DbTournament)
            .where(DbTournament.id == tournament.id)
            .values(coin_cost=COST)
        )
        db.session.commit()

        assert coins.set_party_coin_settings(
            party.id,
            enabled=True,
            default_coins=10,
            expected_revision=0,
            confirm_overbook=False,
            initiator=admin,
        ).is_ok()

        return SimpleNamespace(
            party=party,
            tournament=tournament,
            tournament_id=tournament.id,
            user=user,
        )

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


def _team(world, name, users, *, waiting=False):
    team = TournamentTeam(
        id=TournamentTeamID(generate_uuid7()),
        tournament_id=world.tournament_id,
        name=name,
        tag=uuid4().hex[:4].upper(),
        description=None,
        image_url=None,
        captain_user_id=users[0].id,
        join_code=None,
        created_at=datetime.now(UTC),
    )
    tournament_repository.create_team(team)
    members = []
    for u in users:
        participant = TournamentParticipant(
            id=TournamentParticipantID(generate_uuid7()),
            user_id=u.id,
            tournament_id=world.tournament_id,
            substitute_player=False,
            team_id=team.id,
            created_at=datetime.now(UTC),
            coin_cost_bound=0 if waiting else COST,
        )
        tournament_repository.create_participant(participant)
        members.append(participant)

    if waiting:
        tournament = tournament_repository.get_tournament_for_update(
            world.tournament_id
        )
        waitlist.queue_team_flush(tournament, team, datetime.now(UTC), None)
    db.session.commit()

    return SimpleNamespace(team=team, users=users, members=members)


def _free_place(seated):
    """Drop a regular team without any hook."""
    tournament_repository.delete_participants_by_ids(
        {m.id for m in seated.members}
    )
    tournament_repository.delete_team_flush(seated.team.id)
    db.session.commit()


def _promote(world):
    return waitlist.promote_pending(world.tournament_id, initiator_id=None)


def _address(user):
    return user_service.find_email_address(user.id)


def _by_recipient(messages):
    assert all(len(m.recipients) == 1 for m in messages)
    return {m.recipients[0]: m for m in messages}


def test_team_snippet_pairs_are_required_and_created(mail_brand):
    assert len(TEAM_PAIRS) == 16
    assert set(TEAM_PAIRS) <= set(notif._REQUIRED_SNIPPET_PAIRS)
    scope = SnippetScope.for_brand(mail_brand.id)
    for name, language_code in TEAM_PAIRS:
        version = snippet_service.find_current_version_of_snippet_with_name(
            scope, name, language_code
        )
        assert version is not None, (name, language_code)


def test_all_members_get_promotion_mail(make_world, sent):
    world = make_world()
    seated = _team(world, 'Alpha', [world.user()])
    users = [world.user(), world.user(language='de')]
    _team(world, 'Team {0} %s <i>&', users, waiting=True)
    _free_place(seated)

    _promote(world)

    messages = _by_recipient(sent)
    assert set(messages) == {_address(u) for u in users}
    english, german = (messages[_address(u)] for u in users)
    for message in messages.values():
        assert world.tournament.name in message.subject
        assert world.tournament.name in message.body
        assert 'Team {0} %s <i>&' in message.body
    prefix = f'[{world.tournament.name}]'
    assert english.subject == (
        f'{prefix} Your team Team {{0}} %s <i>& moved up from the waitlist!'
        ' \U0001f389'
    )
    assert german.subject == (
        f'{prefix} Dein Team Team {{0}} %s <i>& ist von der Warteliste'
        ' nachger\u00fcckt! \U0001f389'
    )
    assert 'moved up from the waitlist' in english.body
    assert english.body.rstrip().endswith('FOOTER-en')
    assert 'von der Warteliste nachgerückt' in german.body
    assert german.body.rstrip().endswith('FOOTER-de')


def test_skip_mail_names_no_member(make_world, sent, monkeypatch):
    # The test run has no compiled catalogue; tag the recipient locale.
    monkeypatch.setattr(
        notif, 'gettext', lambda msgid: f'[{get_locale()}] {msgid}'
    )
    world = make_world()
    seated = _team(world, 'Alpha', [world.user()])
    users = [world.user(), world.user(ticket=False, language='de')]
    waiting = _team(world, 'Charlie {reason}', users, waiting=True)
    _free_place(seated)

    outcome = _promote(world)

    assert [r for _, r in outcome.skipped_teams] == [
        waitlist.TEAM_SKIP_NO_TICKET
    ]
    messages = _by_recipient(sent)
    assert set(messages) == {_address(u) for u in users}
    english, german = (messages[_address(u)] for u in users)
    assert f'Reason: [en] {waitlist.TEAM_SKIP_NO_TICKET}' in english.body
    assert f'Grund: [de] {waitlist.TEAM_SKIP_NO_TICKET}' in german.body
    prefix = f'[{world.tournament.name}]'
    assert english.subject == (
        f'{prefix} We could not move your team Charlie {{reason}}'
        ' up from the waitlist'
    )
    assert german.subject == (
        f'{prefix} Wir konnten dein Team Charlie {{reason}} nicht'
        ' nachr\u00fccken lassen'
    )
    for message in messages.values():
        text = message.subject + message.body
        for u in users:
            assert u.screen_name not in text
        assert str(waiting.members[1].user_id) not in text


def test_internal_skip_reason_is_not_mailed(make_world, sent):
    world = make_world()
    team = _team(world, 'Charlie', [world.user()]).team

    notification_handlers._on_team_promotion_skipped(
        None,
        event=SimpleNamespace(
            tournament_id=world.tournament_id,
            team_id=team.id,
            reason=waitlist.SKIP_ACCOUNT_INACTIVE,
        ),
    )

    assert sent == []


def test_invitation_mails_reach_player_and_captain(make_world, sent):
    world = make_world()
    captain, member, player = world.user(), world.user(), world.user()
    team = _team(world, 'Braces {team_name} <b>', [captain, member]).team

    notif.send_team_invitation_email(world.tournament_id, team.id, player.id)
    notif.send_team_invitation_accepted_email(
        world.tournament_id, team.id, player.id
    )

    invitation, accepted = sent
    assert invitation.recipients == [_address(player)]
    assert 'Braces {team_name} <b>' in invitation.subject
    assert world.tournament.name in invitation.body
    assert accepted.recipients == [_address(captain)]
    assert player.screen_name in accepted.subject
    assert player.screen_name in accepted.body
    assert 'Braces {team_name} <b>' in accepted.body


def test_invitation_senders_ignore_foreign_team(make_world, sent):
    world, other = make_world(), make_world()
    player = world.user()
    team = _team(other, 'Foreign', [other.user()]).team

    notif.send_team_invitation_email(world.tournament_id, team.id, player.id)
    notif.send_team_invitation_accepted_email(
        world.tournament_id, team.id, player.id
    )

    assert sent == []


def _checkin_details(mode=CheckinMode.EVERYONE, *, closes_at):
    return {
        'checkin_mode': mode,
        'checkin_opens_at': _naive_now() - timedelta(hours=1),
        'checkin_closes_at': closes_at,
        'no_show_rule': NoShowRule.REMOVE,
        'reminders': True,
    }


def _naive_now():
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


@pytest.mark.parametrize('mode', [CheckinMode.EVERYONE, CheckinMode.CAPTAIN])
def test_waiting_team_gets_no_reminder(make_world, mode):
    world = make_world(
        **_checkin_details(mode, closes_at=_naive_now() + timedelta(hours=1))
    )
    regular = _team(world, 'Alpha', [world.user()])
    waiting = _team(
        world, 'Charlie', [world.user(), world.user()], waiting=True
    )

    expected = [regular.users[0].id]
    assert (
        notif.get_checkin_reminder_recipients(world.tournament_id) == expected
    )
    assert notif.get_start_reminder_recipients(world.tournament_id) == expected
    for u in waiting.users:
        result = checkin.check_in(world.tournament_id, u.id)
        assert result.unwrap_err() == checkin.TEAM_WAITING_ERROR
    assert checkin.check_in(world.tournament_id, expected[0]).unwrap() == 1


def test_waiting_team_is_no_no_show(make_world):
    closes_at = _naive_now() + timedelta(hours=1)
    world = make_world(auto=False, **_checkin_details(closes_at=closes_at))
    regular = _team(world, 'Alpha', [world.user()])
    waiting = _team(
        world, 'Charlie', [world.user(), world.user()], waiting=True
    )

    removed = checkin.remove_no_shows(
        world.tournament_id, closes_at.replace(tzinfo=UTC)
    )

    assert removed == 1
    assert (
        tournament_repository.find_participant_by_user(
            world.tournament_id, regular.users[0].id
        )
        is None
    )
    assert len(
        tournament_repository.get_participants_for_team(waiting.team.id)
    ) == len(waiting.users)
    assert tournament_waitlist_repository.get_waiting_team_ids(
        world.tournament_id
    ) == {waiting.team.id}


def test_orga_cannot_check_in_waiting_team(make_world, admin):
    world = make_world(
        **_checkin_details(closes_at=_naive_now() + timedelta(hours=1))
    )
    regular = _team(world, 'Alpha', [world.user()])
    waiting = _team(world, 'Charlie', [world.user()], waiting=True)
    both = [regular.members[0].id, waiting.members[0].id]

    refused = checkin.set_by_orga(world.tournament_id, both, True, admin.id)

    assert refused.unwrap_err() == checkin.WAITING_TEAM_ORGA_ERROR
    assert not any(
        p.checked_in_at
        for p in tournament_repository.get_participants_for_tournament(
            world.tournament_id
        )
    )
    # Undoing stays possible.
    tournament_repository.set_checked_in_flush(
        [waiting.members[0].id], at=datetime.now(UTC), by=admin.id
    )
    db.session.commit()
    undone = checkin.set_by_orga(world.tournament_id, both, False, admin.id)
    assert undone.unwrap() == 1


@pytest.mark.parametrize(
    ('mode', 'reminded'),
    [(CheckinMode.EVERYONE, 2), (CheckinMode.CAPTAIN, 1)],
)
def test_promoted_team_gets_open_checkin_reminder(
    make_world, sent, mode, reminded
):
    world = make_world(
        **_checkin_details(mode, closes_at=_naive_now() + timedelta(hours=1))
    )
    seated = _team(world, 'Alpha', [world.user()])
    users = [world.user(), world.user()]
    _team(world, 'Charlie', users, waiting=True)
    _free_place(seated)

    _promote(world)

    reminders = [m for m in sent if 'Check in now' in m.subject]
    assert sorted(m.recipients[0] for m in reminders) == sorted(
        _address(u) for u in users[:reminded]
    )
