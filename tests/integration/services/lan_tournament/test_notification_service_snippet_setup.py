"""
tests.integration.services.lan_tournament.test_notification_service_snippet_setup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Integration coverage for the email-snippet setup race fix: proves the
real Postgres unique-constraint violation is an `IntegrityError` and
that `_create_missing_snippets`'s rollback actually leaves the session
usable afterwards -- neither of which a mocked `snippet_service` can
show.

It also covers the waitlist and substitution mails: their snippets, the
senders rendered against the real default texts, and the signal wiring.
"""

from dataclasses import replace
from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from babel import Locale
from flask import g
from flask_babel import get_locale
import pytest
from sqlalchemy.exc import IntegrityError
import structlog

from byceps.database import db
from byceps.services.lan_tournament import (
    events,
    notification_handlers,
    signals,
    tournament_invitation_service,
    tournament_notification_service as notif,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_substitute_repository,
    tournament_substitute_service,
    tournament_team_service,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionSource,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistEntryID,
)
from byceps.services.party.models import PartyID
from byceps.services.snippet import snippet_service
from byceps.services.snippet.models import SnippetScope
from byceps.services.ticketing import ticket_creation_service
from byceps.services.user import user_service
from byceps.util.result import Ok


@pytest.fixture(scope='module')
def creator(make_user):
    return make_user('SnippetSetupRaceCreator')


def test_create_snippet_raises_integrity_error_on_duplicate(brand, creator):
    """A second `create_snippet` call for the same scope/name/language
    hits the real unique constraint and raises `IntegrityError` -- the
    exact exception type `_create_missing_snippets` catches.
    """
    scope = SnippetScope.for_brand(brand.id)

    snippet_service.create_snippet(
        scope, 'email_race_dup_test', 'en', creator, 'first'
    )

    try:
        with pytest.raises(IntegrityError):
            snippet_service.create_snippet(
                scope, 'email_race_dup_test', 'en', creator, 'second'
            )
    finally:
        # `create_snippet` itself never rolls back on failure (that is
        # exactly the gap the production fix closes) -- do it here so
        # this test doesn't leave the shared session broken for the
        # next one, as `_create_missing_snippets` now does for real.
        db.session.rollback()


def test_create_missing_snippets_recovers_from_real_race(brand, creator):
    """Simulate the TOCTOU gap a real concurrent setup produces: the
    pair already exists (another request won the race) but
    `_find_missing_snippets` is forced to still report it as missing,
    so `create_snippet` hits the real unique constraint.

    `_create_missing_snippets` must roll back and continue rather than
    leaving the session's transaction broken (a `PendingRollbackError`
    on the very next query would prove a missing `db.session.rollback()`
    -- a mock can't catch that, only a live session can).
    """
    scope = SnippetScope.for_brand(brand.id)
    pair = ('email_race_recovery_test', 'en')

    snippet_service.create_snippet(
        scope, pair[0], pair[1], creator, 'already there'
    )

    with patch.object(notif, '_find_missing_snippets', return_value=[pair]):
        created = notif._create_missing_snippets(
            brand, creator, {pair: 'a concurrent setup would have sent this'}
        )

    assert created is False

    # The session must still be usable -- this query would raise
    # `PendingRollbackError` if the failed INSERT's transaction had
    # not actually been rolled back.
    still_there = snippet_service.find_current_version_of_snippet_with_name(
        scope, pair[0], pair[1]
    )
    assert still_there is not None
    assert still_there.body.strip() == 'already there'


def test_create_missing_snippets_raises_on_fk_violation(brand, creator):
    """A real config error -- an unknown language code, which violates
    the FK to `languages.code` -- is not a concurrent-setup race. The
    recheck after rollback still finds the pair missing, so the
    original `IntegrityError` must propagate instead of being logged
    and swallowed as a truthy-looking `created_any=False` return.
    """
    pair = ('email_fk_violation_test', 'xx-unknown-language')

    with pytest.raises(IntegrityError):
        notif._create_missing_snippets(
            brand, creator, {pair: 'this should never be inserted'}
        )

    # The session must still be usable -- `_create_missing_snippets`
    # rolls back before re-raising, so this query must not raise
    # `PendingRollbackError`.
    still_missing = snippet_service.find_current_version_of_snippet_with_name(
        SnippetScope.for_brand(brand.id), pair[0], pair[1]
    )
    assert still_missing is None


# -- waitlist mails --------------------------------------------------

WAITLIST_PAIRS = [
    (name, language_code)
    for name in (
        notif.SNIPPET_NAME_WAITLIST_PROMOTED_BODY,
        notif.SNIPPET_NAME_WAITLIST_PROMOTED_SUBJECT,
        notif.SNIPPET_NAME_WAITLIST_SKIPPED_BODY,
        notif.SNIPPET_NAME_WAITLIST_SKIPPED_SUBJECT,
    )
    for language_code in ('en', 'de')
]


def test_waitlist_snippets_created_in_both_languages(make_brand, creator):
    brand = make_brand()
    scope = SnippetScope.for_brand(brand.id)

    assert notif.email_templates_exist(brand) is False
    assert set(WAITLIST_PAIRS) <= set(notif._find_missing_snippets(brand))

    created_match_ready = notif.create_match_ready_email_snippets(
        brand, creator
    )
    notif.create_tournament_request_email_snippets(brand, creator)

    assert created_match_ready is True
    for name, language_code in WAITLIST_PAIRS:
        version = snippet_service.find_current_version_of_snippet_with_name(
            scope, name, language_code
        )
        assert version is not None, (name, language_code)
        assert version.body.strip(), (name, language_code)
    assert notif._find_missing_snippets(brand) == []
    assert notif.email_templates_exist(brand) is True


def test_waitlist_snippets_are_added_to_a_brand_set_up_before(
    make_brand, creator
):
    """A brand with every older pair, edited by an admin, is not
    configured until the setup adds the waitlist pairs -- and the setup
    leaves the admin's texts alone.
    """
    brand = make_brand()
    scope = SnippetScope.for_brand(brand.id)
    for name, language_code in notif._REQUIRED_SNIPPET_PAIRS:
        if (name, language_code) not in WAITLIST_PAIRS:
            snippet_service.create_snippet(
                scope, name, language_code, creator, 'admin-edited text'
            )

    assert notif.email_templates_exist(brand) is False

    assert notif.create_match_ready_email_snippets(brand, creator) is True
    assert notif.create_tournament_request_email_snippets(brand, creator) is (
        False
    )

    assert notif.email_templates_exist(brand) is True
    kept = snippet_service.find_current_version_of_snippet_with_name(
        scope, notif.SNIPPET_NAME_BODY, 'en'
    )
    assert kept.body.strip() == 'admin-edited text'


@pytest.fixture(scope='module')
def mail_brand(make_brand, make_email_config, creator):
    """A brand with an email config, the default snippets and a footer."""
    brand = make_brand()
    make_email_config(
        brand.id,
        sender_address=f'{brand.id}@waitlist-mails.test',
        sender_name='Waitlist Mails',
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
def tournament(make_party, mail_brand):
    party = make_party(
        mail_brand,
        PartyID(f'waitlist-mails-{uuid4().hex[:8]}'),
        'Waitlist Mails Party',
    )
    result = tournament_service.create_tournament(
        party.id, f'Waitlist Mails {uuid4().hex[:8]}'
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    return tournament


@pytest.fixture
def sent(monkeypatch):
    """Capture the messages that would have been enqueued."""
    messages = []
    monkeypatch.setattr(notif.email_service, 'enqueue_message', messages.append)
    # Idempotent: the app has usually connected them already.
    notification_handlers.enable_match_notifications()
    return messages


def _promoted_event(tournament, user):
    return events.ParticipantPromotedEvent(
        occurred_at=datetime.now(UTC),
        initiator=None,
        tournament_id=tournament.id,
        entry_id=WaitlistEntryID(uuid4()),
        user_id=user.id,
        participant_id=TournamentParticipantID(uuid4()),
    )


def _skipped_event(tournament, user, reason):
    return events.WaitlistPromotionSkippedEvent(
        occurred_at=datetime.now(UTC),
        initiator=None,
        tournament_id=tournament.id,
        entry_id=WaitlistEntryID(uuid4()),
        user_id=user.id,
        reason=reason,
    )


@pytest.mark.parametrize(
    ('locale', 'subject_part', 'body_part'),
    [
        (Locale('en'), 'You moved up from the waitlist', 'moved up from'),
        (Locale('de'), 'von der Warteliste nachger', 'von der Warteliste'),
    ],
)
def test_promoted_signal_mails_the_user_in_their_language(
    make_user, tournament, sent, locale, subject_part, body_part
):
    user = make_user(locale=locale)

    signals.participant_promoted.send(
        None, event=_promoted_event(tournament, user)
    )

    assert len(sent) == 1
    message = sent[0]
    assert message.recipients == [user_service.find_email_address(user.id)]
    assert tournament.name in message.subject
    assert subject_part in message.subject
    assert body_part in message.body
    assert tournament.name in message.body
    assert message.body.rstrip().endswith(f'FOOTER-{locale.language}')


def test_skipped_signal_mails_the_reason_in_the_users_language(
    admin_app, make_user, tournament, sent, monkeypatch
):
    """The reason is translated with the recipient's locale, not the
    locale of whoever triggered the promotion.
    """
    monkeypatch.setattr(
        notif, 'gettext', lambda msgid: f'[{get_locale()}] {msgid}'
    )
    user = make_user(locale=Locale('de'))

    with admin_app.test_request_context():
        g.user = SimpleNamespace(locale=Locale('en'))
        signals.waitlist_promotion_skipped.send(
            None,
            event=_skipped_event(
                tournament, user, tournament_waitlist_service.SKIP_NO_TICKET
            ),
        )

    assert len(sent) == 1
    message = sent[0]
    assert tournament.name in message.subject
    assert 'nicht von der Warteliste' in message.subject
    assert 'Grund: [de] No valid ticket for this party.' in message.body


def test_skipped_signal_does_not_mail_an_internal_reason(
    make_user, tournament, sent
):
    user = make_user()

    signals.waitlist_promotion_skipped.send(
        None,
        event=_skipped_event(
            tournament,
            user,
            tournament_waitlist_service.SKIP_ACCOUNT_INACTIVE,
        ),
    )

    assert sent == []


def test_skip_handler_ignores_every_internal_reason(make_user, tournament):
    """Whatever the engine adds to its internal reasons stays unmailed,
    even if the dispatch ever lets one through.
    """
    user = make_user()

    with (
        patch.object(notif, 'send_waitlist_skipped_email') as send,
        patch.object(
            tournament_waitlist_service,
            '_INTERNAL_SKIP_REASONS',
            frozenset({'account_inactive', 'held_original'}),
        ),
    ):
        for reason in ('account_inactive', 'held_original'):
            notification_handlers._on_waitlist_promotion_skipped(
                None, event=_skipped_event(tournament, user, reason)
            )
        send.assert_not_called()

        notification_handlers._on_waitlist_promotion_skipped(
            None,
            event=_skipped_event(
                tournament, user, tournament_waitlist_service.SKIP_NO_TICKET
            ),
        )
        send.assert_called_once_with(
            tournament.id,
            user.id,
            tournament_waitlist_service.SKIP_NO_TICKET,
        )


def test_waitlist_senders_never_raise(make_user, tournament, sent):
    user = make_user()

    with patch.object(
        notif.tournament_repository,
        'get_tournament',
        side_effect=RuntimeError('boom'),
    ):
        notif.send_waitlist_promoted_email(tournament.id, user.id)
        notif.send_waitlist_skipped_email(tournament.id, user.id, 'because')

    assert sent == []


# -- substitution mails ----------------------------------------------

SUBSTITUTE_PAIRS = [
    (name, language_code)
    for name in (
        notif.SNIPPET_NAME_SUBSTITUTE_REQUESTED_BODY,
        notif.SNIPPET_NAME_SUBSTITUTE_REQUESTED_SUBJECT,
        notif.SNIPPET_NAME_SUBSTITUTE_ACTIVATED_BODY,
        notif.SNIPPET_NAME_SUBSTITUTE_ACTIVATED_SUBJECT,
        notif.SNIPPET_NAME_SUBSTITUTE_RETURNED_BODY,
        notif.SNIPPET_NAME_SUBSTITUTE_RETURNED_SUBJECT,
    )
    for language_code in ('en', 'de')
]


def test_substitution_snippets_created_in_both_languages(make_brand, creator):
    brand = make_brand()
    scope = SnippetScope.for_brand(brand.id)

    assert len(SUBSTITUTE_PAIRS) == 12
    assert notif.email_templates_exist(brand) is False
    assert set(SUBSTITUTE_PAIRS) <= set(notif._find_missing_snippets(brand))

    created_match_ready = notif.create_match_ready_email_snippets(
        brand, creator
    )
    notif.create_tournament_request_email_snippets(brand, creator)

    assert created_match_ready is True
    for name, language_code in SUBSTITUTE_PAIRS:
        version = snippet_service.find_current_version_of_snippet_with_name(
            scope, name, language_code
        )
        assert version is not None, (name, language_code)
        assert version.body.strip(), (name, language_code)
    assert notif._find_missing_snippets(brand) == []
    assert notif.email_templates_exist(brand) is True


def test_substitution_snippets_are_added_to_a_brand_set_up_before(
    make_brand, creator
):
    """A brand with every older pair, edited by an admin, is not
    configured until the setup adds the substitution pairs -- and the
    setup leaves the admin's texts alone.
    """
    brand = make_brand()
    scope = SnippetScope.for_brand(brand.id)
    for name, language_code in notif._REQUIRED_SNIPPET_PAIRS:
        if (name, language_code) not in SUBSTITUTE_PAIRS:
            snippet_service.create_snippet(
                scope, name, language_code, creator, 'admin-edited text'
            )

    assert notif.email_templates_exist(brand) is False

    assert notif.create_match_ready_email_snippets(brand, creator) is True
    assert notif.create_tournament_request_email_snippets(brand, creator) is (
        False
    )

    assert notif.email_templates_exist(brand) is True
    kept = snippet_service.find_current_version_of_snippet_with_name(
        scope, notif.SNIPPET_NAME_BODY, 'en'
    )
    assert kept.body.strip() == 'admin-edited text'
    added = snippet_service.find_current_version_of_snippet_with_name(
        scope, notif.SNIPPET_NAME_SUBSTITUTE_RETURNED_BODY, 'de'
    )
    assert added.body.strip() != 'admin-edited text'


@pytest.fixture(scope='module')
def substitute_users(make_user):
    """The captain asks for a substitute for the outgoing member (German),
    the candidate (English) is asked.
    """
    tag = uuid4().hex[:8]
    return SimpleNamespace(
        captain=make_user(f'SubMailCaptain-{tag}', locale=Locale('en')),
        outgoing=make_user(f'SubMailOutgoing-{tag}', locale=Locale('de')),
        candidate=make_user(f'SubMailCandidate-{tag}', locale=Locale('en')),
        reviewer=make_user(f'SubMailReviewer-{tag}', locale=Locale('en')),
    )


def _team_world(party_id, users, *, status=TournamentStatus.REGISTRATION_OPEN):
    """Create a team tournament with one team of the captain and the
    outgoing member.
    """
    tag = uuid4().hex[:8]
    result = tournament_service.create_tournament(
        party_id,
        f'Substitute Mails {tag}',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_players_in_team=3,
    )
    assert result.is_ok(), result.unwrap_err()
    team_tournament, _ = result.unwrap()

    added = tournament_participant_service.admin_add_participant(
        team_tournament.id, users.captain.id
    )
    assert added.is_ok(), added.unwrap_err()
    created = tournament_team_service.create_team(
        team_tournament.id, f'Mail Team {tag}', users.captain.id
    )
    assert created.is_ok(), created.unwrap_err()
    team, _ = created.unwrap()
    added = tournament_participant_service.admin_add_participant(
        team_tournament.id, users.outgoing.id, team_id=team.id
    )
    assert added.is_ok(), added.unwrap_err()

    if status != TournamentStatus.REGISTRATION_OPEN:
        db.session.get(
            DbTournament, team_tournament.id
        ).tournament_status = status.name
        db.session.commit()
    return SimpleNamespace(tournament=team_tournament, team=team)


@pytest.fixture(scope='module')
def substitute_team(tournament, substitute_users):
    return _team_world(tournament.party_id, substitute_users)


def _substitution(team_world, users, *, candidate=None):
    """Store a request of the captain for the outgoing member's place."""
    substitution = tournament_substitute_repository.create_substitution_flush(
        tournament_id=team_world.tournament.id,
        team_id=team_world.team.id,
        outgoing_participant_id=TournamentParticipantID(uuid4()),
        outgoing_user_id=users.outgoing.id,
        outgoing_was_captain=False,
        candidate_user_id=(candidate or users.candidate).id,
        source=SubstitutionSource.REQUEST,
        requested_by=users.captain.id,
        requested_at=datetime.now(UTC),
    )
    assert substitution is not None
    db.session.commit()
    return substitution


def _substitution_event(event_class, substitution):
    return event_class(
        occurred_at=datetime.now(UTC),
        initiator=None,
        tournament_id=substitution.tournament_id,
        substitution_id=substitution.id,
        team_id=substitution.team_id,
        outgoing_user_id=substitution.outgoing_user_id,
        candidate_user_id=substitution.candidate_user_id,
    )


def _address(user):
    return user_service.find_email_address(user.id)


@pytest.mark.parametrize(
    ('locale', 'subject_part', 'body_part'),
    [
        (
            Locale('en'),
            'You were asked to be a substitute',
            'accept or decline',
        ),
        (Locale('de'), 'als Ersatzspieler angefragt', 'annehmen oder ablehnen'),
    ],
)
def test_requested_signal_mails_only_the_candidate_in_their_language(
    make_user,
    substitute_team,
    substitute_users,
    sent,
    locale,
    subject_part,
    body_part,
):
    users = substitute_users
    candidate = make_user(locale=locale)
    substitution = _substitution(substitute_team, users, candidate=candidate)

    signals.substitution_requested.send(
        None,
        event=_substitution_event(
            events.SubstitutionRequestedEvent, substitution
        ),
    )

    assert len(sent) == 1
    message = sent[0]
    assert message.recipients == [_address(candidate)]
    assert substitute_team.tournament.name in message.subject
    assert subject_part in message.subject
    assert body_part in message.body
    assert substitute_team.tournament.name in message.body
    assert substitute_team.team.name in message.body
    assert message.body.rstrip().endswith(f'FOOTER-{locale.language}')
    for other in (users.outgoing, users.captain):
        assert other.screen_name not in message.subject
        assert other.screen_name not in message.body


def test_returned_signal_mails_nobody_while_the_substitute_stays(
    substitute_team, substitute_users, sent
):
    substitution = _substitution(substitute_team, substitute_users)
    event = _substitution_event(events.SubstitutionReturnedEvent, substitution)

    signals.substitution_returned.send(
        None, event=replace(event, substitute_stays=True)
    )

    assert sent == []


@pytest.mark.parametrize(
    ('event_class', 'signal', 'en_part', 'de_part'),
    [
        (
            events.SubstitutionActivatedEvent,
            signals.substitution_activated,
            'A substitution is now active',
            'Eine Einwechslung ist jetzt aktiv',
        ),
        (
            events.SubstitutionReturnedEvent,
            signals.substitution_returned,
            'The original player is back',
            'Der ursprüngliche Spieler ist zurück',
        ),
    ],
)
def test_activated_and_returned_signals_mail_both_in_their_own_language(
    substitute_team,
    substitute_users,
    sent,
    event_class,
    signal,
    en_part,
    de_part,
):
    users = substitute_users
    substitution = _substitution(substitute_team, users)

    signal.send(None, event=_substitution_event(event_class, substitution))

    by_address = {m.recipients[0]: m for m in sent}
    assert len(sent) == 2
    assert set(by_address) == {
        _address(users.candidate),
        _address(users.outgoing),
    }
    to_candidate = by_address[_address(users.candidate)]
    to_outgoing = by_address[_address(users.outgoing)]
    assert en_part in to_candidate.subject
    assert de_part in to_outgoing.subject
    assert to_candidate.body.rstrip().endswith('FOOTER-en')
    assert to_outgoing.body.rstrip().endswith('FOOTER-de')
    for message in sent:
        assert substitute_team.tournament.name in message.subject
        assert substitute_team.tournament.name in message.body
        assert substitute_team.team.name in message.body
        for user in (users.captain, users.outgoing, users.candidate):
            assert user.screen_name not in message.subject
            assert user.screen_name not in message.body


def test_a_failing_recipient_does_not_stop_the_other_mail(
    substitute_team, substitute_users, sent
):
    users = substitute_users
    substitution = _substitution(substitute_team, users)
    find_email_address = user_service.find_email_address

    def fail_for_the_candidate(user_id):
        if user_id == users.candidate.id:
            raise RuntimeError('boom')
        return find_email_address(user_id)

    with patch.object(
        notif.user_service,
        'find_email_address',
        side_effect=fail_for_the_candidate,
    ):
        signals.substitution_activated.send(
            None,
            event=_substitution_event(
                events.SubstitutionActivatedEvent, substitution
            ),
        )

    assert [m.recipients for m in sent] == [[_address(users.outgoing)]]


def test_substitute_senders_never_raise(
    substitute_team, substitute_users, sent
):
    substitution = _substitution(substitute_team, substitute_users)
    args = (substitution.tournament_id, substitution.id)

    with patch.object(
        notif.tournament_repository,
        'get_tournament',
        side_effect=RuntimeError('boom'),
    ):
        notif.send_substitute_requested_email(*args)
        notif.send_substitute_activated_email(*args)
        notif.send_substitute_returned_email(*args)

    assert sent == []


def test_substitute_senders_skip_a_substitution_they_cannot_resolve(
    substitute_team, substitute_users, sent
):
    """An unknown substitution, one of another tournament and one whose
    team is gone are skipped with a warning, not an error.
    """
    substitution = _substitution(substitute_team, substitute_users)
    teamless = _substitution(
        SimpleNamespace(
            tournament=substitute_team.tournament,
            team=SimpleNamespace(id=uuid4()),
        ),
        substitute_users,
    )
    other = tournament_service.create_tournament(
        substitute_team.tournament.party_id, f'Other {uuid4().hex[:8]}'
    )
    assert other.is_ok(), other.unwrap_err()
    other_tournament, _ = other.unwrap()

    with structlog.testing.capture_logs() as logs:
        for send in (
            notif.send_substitute_requested_email,
            notif.send_substitute_activated_email,
            notif.send_substitute_returned_email,
        ):
            send(substitution.tournament_id, uuid4())
            send(other_tournament.id, substitution.id)
            send(teamless.tournament_id, teamless.id)

    assert sent == []
    assert [entry['log_level'] for entry in logs] == ['warning'] * 9


def test_substitute_mails_wait_for_the_brand_templates(
    make_brand, make_email_config, make_party, make_user, creator, sent
):
    """A brand whose setup was not re-run since the substitution pairs
    were added gets no mail, and nothing raises.
    """
    brand = make_brand()
    make_email_config(
        brand.id,
        sender_address=f'{brand.id}@substitute-mails.test',
        sender_name='Substitute Mails',
    )
    party = make_party(
        brand, PartyID(f'sub-mails-{uuid4().hex[:8]}'), 'Substitute Party'
    )
    users = SimpleNamespace(
        captain=make_user(), outgoing=make_user(), candidate=make_user()
    )
    world = _team_world(party.id, users)
    scope = SnippetScope.for_brand(brand.id)
    for name, language_code in notif._REQUIRED_SNIPPET_PAIRS:
        if (name, language_code) not in SUBSTITUTE_PAIRS:
            snippet_service.create_snippet(
                scope, name, language_code, creator, 'text {footer}'
            )
    for language_code in ('en', 'de'):
        snippet_service.create_snippet(
            scope, 'email_footer', language_code, creator, 'FOOTER'
        )
    substitution = _substitution(world, users)

    with structlog.testing.capture_logs() as logs:
        signals.substitution_requested.send(
            None,
            event=_substitution_event(
                events.SubstitutionRequestedEvent, substitution
            ),
        )

    assert notif.email_templates_exist(brand) is False
    assert sent == []
    assert [e['log_level'] for e in logs] == ['error']
    assert 'body snippet not found' in logs[0]['event']


@pytest.fixture
def running_team(tournament, make_ticket_category, make_user, monkeypatch):
    """A running team tournament with a team of a captain and a member."""
    monkeypatch.setattr(
        tournament_invitation_service.jobqueue, 'enqueue', Mock()
    )
    tag = uuid4().hex[:8]
    category = make_ticket_category(
        tournament.party_id, f'Substitute Mails {tag}'
    )
    users = SimpleNamespace(
        captain=make_user(f'FlowCaptain-{tag}', locale=Locale('en')),
        outgoing=make_user(f'FlowOutgoing-{tag}', locale=Locale('de')),
        candidate=make_user(f'FlowCandidate-{tag}', locale=Locale('en')),
        reviewer=make_user(f'FlowReviewer-{tag}', locale=Locale('en')),
    )
    for user in (users.outgoing, users.candidate):
        ticket_creation_service.create_ticket(category, user, user=user)

    world = _team_world(
        tournament.party_id, users, status=TournamentStatus.ONGOING
    )

    yield SimpleNamespace(
        tournament=world.tournament, team=world.team, users=users
    )

    db.session.rollback()
    tournament_service.delete_tournament(world.tournament.id)


def test_only_a_request_an_activation_and_a_return_send_mail(
    running_team, sent, monkeypatch
):
    """Drive the real service: a declined, cancelled or rejected request
    and an accepted request that still awaits review send nothing.
    """
    users = running_team.users
    tournament_id = running_team.tournament.id
    service = tournament_substitute_service
    # This asks one player over and over; the request limits are not at test.
    monkeypatch.setattr(service, '_check_request_limits', lambda *_: Ok(None))

    def request():
        outgoing = tournament_repository.find_participant_by_user(
            tournament_id, users.outgoing.id
        )
        result = service.request_substitute(
            tournament_id,
            outgoing_participant_id=outgoing.id,
            candidate_user_id=users.candidate.id,
            note=None,
            requester=users.captain,
        )
        assert result.is_ok(), result.unwrap_err()
        return result.unwrap()

    def recipients_since(count):
        return [m.recipients[0] for m in sent[count:]]

    candidate_address = _address(users.candidate)
    outgoing_address = _address(users.outgoing)

    declined = request()
    assert recipients_since(0) == [candidate_address]
    assert service.decline_substitution(
        tournament_id, declined.id, candidate=users.candidate, reason=None
    ).is_ok()

    cancelled = request()
    assert service.cancel_substitution_request(
        tournament_id, cancelled.id, requester=users.captain
    ).is_ok()

    rejected = request()
    assert service.accept_substitution(
        tournament_id, rejected.id, candidate=users.candidate
    ).is_ok()
    assert service.reject_substitution(
        tournament_id, rejected.id, reviewer=users.reviewer, reason='no'
    ).is_ok()

    assert recipients_since(0) == [candidate_address] * 3

    approved = request()
    assert service.accept_substitution(
        tournament_id, approved.id, candidate=users.candidate
    ).is_ok()
    assert recipients_since(0) == [candidate_address] * 4

    activated = service.approve_substitution(
        tournament_id, approved.id, reviewer=users.reviewer, reason=None
    )
    assert activated.is_ok(), activated.unwrap_err()
    assert sorted(recipients_since(4)) == sorted(
        [candidate_address, outgoing_address]
    )

    returned = service.return_original(
        tournament_id, approved.id, initiator=users.reviewer, reason='back'
    )
    assert returned.is_ok(), returned.unwrap_err()
    assert sorted(recipients_since(6)) == sorted(
        [candidate_address, outgoing_address]
    )
    assert len(sent) == 8
