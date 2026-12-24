"""
tests.integration.services.lan_tournament.test_reminder_mails
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta, UTC
from uuid import uuid4

from babel import Locale
from flask_babel import force_locale, format_datetime
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_notification_service as notif,
    tournament_repository as repo,
    tournament_schedule_service as schedule,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.dbmodels.team import DbTournamentTeam
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    NoShowRule,
    TournamentDetails,
)
from byceps.services.lan_tournament.tournament_details_domain_service import (
    details_to_json,
)
from byceps.services.party.models import PartyID
from byceps.services.snippet import snippet_service
from byceps.services.snippet.models import SnippetScope
from byceps.services.user import user_service
from byceps.util.uuid import uuid7


NOW = datetime(2026, 12, 1, 12)
CLOSES_AT = datetime(2026, 12, 24, 13, 30)
STARTS_AT = datetime(2026, 12, 24, 14, 45)
NAME = 'Cup {0} {x} }{ 100% %s'

NEW_NAMES = (
    notif.SNIPPET_NAME_CHECKIN_REMINDER_BODY,
    notif.SNIPPET_NAME_CHECKIN_REMINDER_REMOVAL_BODY,
    notif.SNIPPET_NAME_CHECKIN_REMINDER_OPEN_END_BODY,
    notif.SNIPPET_NAME_CHECKIN_REMINDER_SUBJECT,
    notif.SNIPPET_NAME_START_REMINDER_BODY,
    notif.SNIPPET_NAME_START_REMINDER_SUBJECT,
)
NEW_PAIRS = {(name, lang) for name in NEW_NAMES for lang in ('en', 'de')}


@pytest.fixture(scope='module')
def creator(make_user):
    return make_user('ReminderMailsCreator')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(locale=Locale('en')) for _ in range(5)]


@pytest.fixture(scope='module')
def mail_brand(make_brand, make_email_config, creator):
    brand = make_brand()
    make_email_config(
        brand.id,
        sender_address=f'{brand.id}@reminder-mails.test',
        sender_name='Reminder Mails',
    )
    notif.create_match_ready_email_snippets(brand, creator)
    scope = SnippetScope.for_brand(brand.id)
    for language_code in ('en', 'de'):
        snippet_service.create_snippet(
            scope,
            'email_footer',
            language_code,
            creator,
            f'FOOTER-{language_code}',
        )
    return brand


@pytest.fixture(scope='module')
def party(make_party, mail_brand):
    return make_party(
        mail_brand,
        PartyID(f'reminder-mails-{uuid4().hex[:8]}'),
        'Reminder Mails Party',
    )


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(notif.email_service, 'enqueue_message', messages.append)
    return messages


def make_tournament(party, *, name=None, start_time=STARTS_AT, **details):
    tournament = DbTournament(
        uuid7(),
        party.id,
        name or f'Reminder {uuid7()}',
        NOW,
        start_time=start_time,
        game_format='ONE_V_ONE',
        tournament_status='REGISTRATION_OPEN',
        details=details_to_json(TournamentDetails(**details)) or None,
    )
    db.session.add(tournament)
    db.session.commit()
    return tournament.id


def add_participant(tournament_id, user, *, team_id=None, checked_in=False):
    participant = DbTournamentParticipant(
        uuid7(), user.id, tournament_id, NOW, team_id=team_id
    )
    db.session.add(participant)
    db.session.flush()
    if checked_in:
        repo.set_checked_in_flush([participant.id], at=NOW, by=user.id)
    db.session.commit()
    return participant


def add_team(tournament_id, captain):
    team = DbTournamentTeam(
        uuid7(), tournament_id, f'Team {uuid7()}', captain.id, NOW
    )
    db.session.add(team)
    db.session.commit()
    return team.id


def address(user):
    return user_service.find_email_address(user.id)


def recipients_of(messages):
    return sorted(m.recipients[0] for m in messages)


def test_checkin_reminder_goes_to_unchecked_players(party, users, sent):
    unchecked, checked, removed, other_unchecked = users[:4]
    tournament_id = make_tournament(party, checkin_mode=CheckinMode.EVERYONE)
    team_id = add_team(tournament_id, checked)
    add_participant(tournament_id, checked, team_id=team_id, checked_in=True)
    add_participant(tournament_id, other_unchecked, team_id=team_id)
    add_participant(tournament_id, unchecked)
    gone = add_participant(tournament_id, removed)
    gone.removed_at = NOW
    db.session.commit()

    user_ids = notif.get_checkin_reminder_recipients(tournament_id)
    assert set(user_ids) == {unchecked.id, other_unchecked.id}

    notif.send_checkin_reminder_emails(tournament_id, user_ids)

    assert recipients_of(sent) == sorted(
        [address(unchecked), address(other_unchecked)]
    )


def test_captain_mode_mails_captains_only(party, users, sent):
    captain, member, done_captain, done_member, solo = users
    tournament_id = make_tournament(party, checkin_mode=CheckinMode.CAPTAIN)
    team_id = add_team(tournament_id, captain)
    add_participant(tournament_id, captain, team_id=team_id)
    add_participant(tournament_id, member, team_id=team_id)
    done_team_id = add_team(tournament_id, done_captain)
    add_participant(
        tournament_id, done_captain, team_id=done_team_id, checked_in=True
    )
    add_participant(tournament_id, done_member, team_id=done_team_id)
    add_participant(tournament_id, solo)

    user_ids = notif.get_checkin_reminder_recipients(tournament_id)
    notif.send_checkin_reminder_emails(tournament_id, user_ids)

    assert set(user_ids) == {captain.id, solo.id}
    assert recipients_of(sent) == sorted([address(captain), address(solo)])


@pytest.mark.parametrize('mode', [None, CheckinMode.OFF])
def test_no_checkin_reminder_recipients_without_a_checkin(party, users, mode):
    tournament_id = make_tournament(party, checkin_mode=mode)
    add_participant(tournament_id, users[0])

    assert notif.get_checkin_reminder_recipients(tournament_id) == []


def test_start_reminder_goes_to_everyone(party, users, sent):
    captain, member, solo, removed, outsider = users
    tournament_id = make_tournament(party, checkin_mode=CheckinMode.CAPTAIN)
    team_id = add_team(tournament_id, captain)
    add_participant(tournament_id, captain, team_id=team_id, checked_in=True)
    add_participant(tournament_id, member, team_id=team_id)
    add_participant(tournament_id, solo)
    gone = add_participant(tournament_id, removed)
    gone.removed_at = NOW
    db.session.commit()

    user_ids = notif.get_start_reminder_recipients(tournament_id)
    assert set(user_ids) == {captain.id, member.id, solo.id}

    # Duplicates, removed players and outsiders get nothing extra.
    notif.send_start_reminder_emails(
        tournament_id, user_ids + user_ids + [removed.id, outsider.id]
    )

    assert recipients_of(sent) == sorted(
        [address(captain), address(member), address(solo)]
    )


@pytest.mark.parametrize(
    ('language', 'subject', 'phrase'),
    [
        ('en', 'Check in now', 'Check-in ends: '),
        ('de', 'Jetzt einchecken', 'Ende des Check-ins: '),
    ],
)
@pytest.mark.parametrize(
    ('rule', 'closes_at', 'removal', 'has_end'),
    [
        (NoShowRule.ORGA_DECIDES, CLOSES_AT, False, True),
        (None, CLOSES_AT, False, True),
        (NoShowRule.REMOVE, CLOSES_AT, True, True),
        (NoShowRule.REMOVE, None, False, False),
    ],
)
def test_checkin_reminder_text(
    party,
    make_user,
    sent,
    language,
    subject,
    phrase,
    rule,
    closes_at,
    removal,
    has_end,
):
    user = make_user(locale=Locale(language))
    tournament_id = make_tournament(
        party,
        name=NAME,
        checkin_mode=CheckinMode.EVERYONE,
        checkin_closes_at=closes_at,
        no_show_rule=rule,
    )
    add_participant(tournament_id, user)

    notif.send_checkin_reminder_emails(tournament_id, [user.id])

    assert len(sent) == 1
    message = sent[0]
    assert message.subject.strip() == f'[{NAME}] {subject}'
    assert NAME in message.body
    assert message.body.rstrip().endswith(f'FOOTER-{language}')
    removal_text = {'en': 'are removed', 'de': 'entfernt'}[language]
    assert (removal_text in message.body) is removal
    assert (phrase in message.body) is has_end
    if has_end:
        with force_locale(language):
            expected = format_datetime(closes_at, 'short')
        assert f'{phrase}{expected}\n' in message.body


@pytest.mark.parametrize(
    ('language', 'subject', 'phrase'),
    [
        ('en', 'Starting soon', 'starts soon'),
        ('de', 'Gleich geht es los', 'beginnt bald'),
    ],
)
def test_start_reminder_text(party, make_user, sent, language, subject, phrase):
    user = make_user(locale=Locale(language))
    tournament_id = make_tournament(party, name=NAME)
    add_participant(tournament_id, user)

    notif.send_start_reminder_emails(tournament_id, [user.id])

    assert len(sent) == 1
    message = sent[0]
    with force_locale(language):
        expected = format_datetime(STARTS_AT, 'short')
    assert message.subject.strip() == f'[{NAME}] {subject}'
    assert f'{NAME} {phrase}' in message.body
    assert f'Start: {expected}\n' in message.body
    assert message.body.rstrip().endswith(f'FOOTER-{language}')


def test_start_reminder_without_start_time_sends_nothing(party, users, sent):
    tournament_id = make_tournament(party, start_time=None)
    add_participant(tournament_id, users[0])

    notif.send_start_reminder_emails(tournament_id, [users[0].id])

    assert sent == []


def test_one_failing_recipient_does_not_stop_the_others(
    party, users, sent, monkeypatch
):
    tournament_id = make_tournament(party)
    for user in users[:2]:
        add_participant(tournament_id, user)
    broken = min(users[:2], key=lambda u: str(u.id))
    real = user_service.find_email_address

    def find(user_id):
        if user_id == broken.id:
            raise RuntimeError('boom')
        return real(user_id)

    monkeypatch.setattr(notif.user_service, 'find_email_address', find)

    notif.send_start_reminder_emails(tournament_id, [u.id for u in users[:2]])

    assert len(sent) == 1


@pytest.mark.parametrize(
    'send',
    [notif.send_checkin_reminder_emails, notif.send_start_reminder_emails],
)
def test_reminder_senders_never_raise(users, sent, send):
    send(uuid7(), [users[0].id])

    assert sent == []


def test_setup_creates_the_new_snippets(make_brand, creator):
    """A brand set up before gets the new pairs; texts an orga edited
    stay, and a second run creates nothing.
    """
    brand = make_brand()
    scope = SnippetScope.for_brand(brand.id)
    for name, language_code in notif._REQUIRED_SNIPPET_PAIRS:
        if (name, language_code) not in NEW_PAIRS:
            snippet_service.create_snippet(
                scope, name, language_code, creator, 'orga-edited text'
            )

    assert set(notif._find_missing_snippets(brand)) == NEW_PAIRS
    assert notif.email_templates_exist(brand) is False

    assert notif.create_match_ready_email_snippets(brand, creator) is True
    assert notif.email_templates_exist(brand) is True

    edited = snippet_service.find_current_version_of_snippet_with_name(
        scope, notif.SNIPPET_NAME_START_REMINDER_BODY, 'de'
    )
    snippet_service.update_snippet(edited.snippet_id, creator, 'mine')

    assert notif.create_match_ready_email_snippets(brand, creator) is False

    for name, language_code, body in (
        (notif.SNIPPET_NAME_START_REMINDER_BODY, 'de', 'mine'),
        (notif.SNIPPET_NAME_BODY, 'en', 'orga-edited text'),
    ):
        version = snippet_service.find_current_version_of_snippet_with_name(
            scope, name, language_code
        )
        assert version.body.strip() == body


# -------------------------------------------------------------------- #
# through the schedule


DUE_AT = datetime(2027, 3, 1, 10, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch):
    """Set the time the schedule service sees; nothing is queued."""
    monkeypatch.setattr(schedule.jobqueue, 'enqueue_at', lambda *args: None)

    def _set(moment):
        monkeypatch.setattr(schedule, '_now', lambda: moment)

    return _set


def plan(tournament_id):
    """Plan the actions as a save before the set times would."""
    schedule.sync_flush(
        repo.get_tournament(tournament_id, fresh=True),
        DUE_AT - timedelta(days=30),
    )
    db.session.commit()


def make_planned(party, user, *, reminders=True):
    """Make a tournament with both reminders due at `DUE_AT`."""
    opens_at = DUE_AT.replace(tzinfo=None)
    tournament_id = make_tournament(
        party,
        start_time=opens_at + timedelta(minutes=60),
        checkin_mode=CheckinMode.EVERYONE,
        checkin_opens_at=opens_at,
        reminders=reminders,
    )
    add_participant(tournament_id, user)
    plan(tournament_id)
    return tournament_id


def outcomes(tournament_id):
    return [a.outcome for a in schedule.get_actions(tournament_id)]


def test_reminder_is_sent_once(party, users, sent, clock):
    tournament_id = make_planned(party, users[0])
    clock(DUE_AT)

    schedule.run_due(tournament_id)
    schedule.run_due(tournament_id)
    plan(tournament_id)
    schedule.run_due(tournament_id)

    # One check-in reminder and one start reminder.
    assert recipients_of(sent) == [address(users[0])] * 2
    assert outcomes(tournament_id) == ['done', 'done']


def test_reminder_is_recorded_before_it_is_mailed(
    party, users, clock, monkeypatch
):
    tournament_id = make_planned(party, users[0])
    clock(DUE_AT)
    seen = []

    def _send(tournament_id_, user_ids):
        with db.engine.connect() as connection:
            seen.append(
                connection.exec_driver_sql(
                    'SELECT count(*) FROM lan_tournament_scheduled_actions '
                    'WHERE tournament_id = %(id)s AND done_at IS NOT NULL',
                    {'id': str(tournament_id_)},
                ).scalar()
            )

    monkeypatch.setattr(notif, 'send_checkin_reminder_emails', _send)
    monkeypatch.setattr(notif, 'send_start_reminder_emails', _send)

    schedule.run_due(tournament_id)

    assert seen == [1, 2]


@pytest.mark.parametrize(
    ('delay', 'outcome', 'mails'),
    [
        (timedelta(minutes=30), 'done', 2),
        (timedelta(minutes=30, seconds=1), 'skipped_late', 0),
    ],
)
def test_late_reminder_is_dropped(
    party, users, sent, clock, delay, outcome, mails
):
    tournament_id = make_planned(party, users[0])
    clock(DUE_AT + delay)

    schedule.run_due(tournament_id)

    assert outcomes(tournament_id) == [outcome, outcome]
    assert len(sent) == mails


def test_no_mail_without_the_switch(party, users, sent, clock):
    switched_off = make_planned(party, users[0], reminders=False)
    cancelled = make_planned(party, users[1])
    repo.set_tournament_status_flush(cancelled, TournamentStatus.CANCELLED)
    db.session.commit()
    clock(DUE_AT)

    schedule.run_due(switched_off)
    schedule.run_due(cancelled)

    assert outcomes(switched_off) == []
    assert outcomes(cancelled) == ['skipped_status'] * 2
    assert sent == []


def test_switching_reminders_off_drops_them(party, users, clock):
    tournament_id = make_planned(party, users[0])
    stored = repo.get_tournament(tournament_id, fresh=True)

    result = tournament_service.update_tournament(
        tournament_id,
        name=stored.name,
        start_time=stored.start_time,
        game_format=stored.game_format,
        details=TournamentDetails(checkin_mode=CheckinMode.EVERYONE),
    )

    assert result.is_ok(), result.unwrap_err()
    assert outcomes(tournament_id) == []


# -------------------------------------------------------------------- #
# moved up from the waitlist


def make_promoted(party, user, *, checked_in=False, **details):
    """Make a tournament open for check-in since `DUE_AT`, with the user."""
    details.setdefault('checkin_mode', CheckinMode.EVERYONE)
    details.setdefault('checkin_opens_at', DUE_AT.replace(tzinfo=None))
    details.setdefault('reminders', True)
    tournament_id = make_tournament(party, start_time=None, **details)
    add_participant(tournament_id, user, checked_in=checked_in)
    return tournament_id


@pytest.mark.parametrize('mode', [CheckinMode.EVERYONE, CheckinMode.CAPTAIN])
def test_promoted_during_the_checkin_is_reminded(
    party, users, sent, clock, mode
):
    tournament_id = make_promoted(party, users[0], checkin_mode=mode)
    add_participant(tournament_id, users[1])
    clock(DUE_AT)

    schedule.remind_promoted(tournament_id, users[0].id, DUE_AT)

    assert recipients_of(sent) == [address(users[0])]


@pytest.mark.parametrize(
    ('offset', 'kwargs'),
    [
        (timedelta(seconds=-1), {}),
        (timedelta(hours=1), {}),
        (timedelta(), {'reminders': False}),
        (timedelta(), {'checkin_mode': None}),
        (timedelta(), {'checkin_mode': CheckinMode.OFF}),
        (timedelta(), {'checked_in': True}),
        (timedelta(), {'checkin_opens_at': None}),
    ],
    ids=[
        'before',
        'ended',
        'reminders-off',
        'no-mode',
        'off',
        'checked-in',
        'no-start-time',
    ],
)
def test_promoted_without_an_open_checkin_is_not_reminded(
    party, users, sent, clock, offset, kwargs
):
    closes_at = (DUE_AT + timedelta(hours=1)).replace(tzinfo=None)
    tournament_id = make_promoted(
        party, users[0], checkin_closes_at=closes_at, **kwargs
    )
    clock(DUE_AT + offset)

    schedule.remind_promoted(tournament_id, users[0].id, DUE_AT + offset)

    assert sent == []


def test_late_reminder_run_mails_the_promoted_player_once(
    party, users, sent, clock
):
    tournament_id = make_promoted(party, users[0])
    plan(tournament_id)
    clock(DUE_AT + timedelta(minutes=10))

    schedule.remind_promoted(
        tournament_id, users[0].id, DUE_AT + timedelta(minutes=10)
    )
    assert sent == []

    schedule.run_due(tournament_id)

    assert recipients_of(sent) == [address(users[0])]


@pytest.mark.parametrize(
    ('promoted_after_run', 'mails'),
    [(timedelta(minutes=-1), 1), (timedelta(minutes=1), 2)],
    ids=['run-saw-the-player', 'run-was-earlier'],
)
def test_finished_reminder_run_and_promotion(
    party, users, sent, clock, promoted_after_run, mails
):
    tournament_id = make_promoted(party, users[0])
    plan(tournament_id)
    clock(DUE_AT)
    schedule.run_due(tournament_id)
    clock(DUE_AT + timedelta(minutes=5))

    schedule.remind_promoted(
        tournament_id, users[0].id, DUE_AT + promoted_after_run
    )

    assert recipients_of(sent) == [address(users[0])] * mails


@pytest.mark.parametrize('finished', [False, True])
def test_reminder_run_that_is_too_late_does_not_cover(
    party, users, sent, clock, finished
):
    tournament_id = make_promoted(party, users[0])
    plan(tournament_id)
    later = DUE_AT + timedelta(hours=2)
    clock(later)
    if finished:
        schedule.run_due(tournament_id)
        assert outcomes(tournament_id) == ['skipped_late']

    schedule.remind_promoted(
        tournament_id, users[0].id, later - timedelta(hours=1)
    )

    assert recipients_of(sent) == [address(users[0])]


def test_reminding_a_promoted_player_never_raises(
    party, users, sent, clock, monkeypatch
):
    tournament_id = make_promoted(party, users[0])
    clock(DUE_AT)

    def _fail(*args):
        raise RuntimeError('boom')

    monkeypatch.setattr(notif, 'get_checkin_reminder_recipients', _fail)

    schedule.remind_promoted(tournament_id, users[0].id, DUE_AT)

    assert sent == []
