"""
byceps.services.lan_tournament.tournament_notification_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Email notifications for tournament matches.
"""

from collections.abc import Callable, Collection
from datetime import datetime

from flask_babel import force_locale, format_datetime, gettext
from sqlalchemy.exc import IntegrityError
import structlog

from byceps.database import db
from byceps.services.brand import brand_service
from byceps.services.brand.models import Brand
from byceps.services.email import (
    email_config_service,
    email_footer_service,
    email_service,
)
from byceps.services.email.models import (
    EmailConfig,
    Message,
    NameAndAddress,
)
from byceps.services.party import party_service
from byceps.services.snippet import snippet_service
from byceps.services.snippet.models import SnippetScope
from byceps.services.user import user_service
from byceps.services.user.models import User, UserID
from byceps.util.l10n import get_default_locale
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_participant_service,
    tournament_repository,
    tournament_substitute_repository,
    tournament_waitlist_repository,
)
from .models.match_readiness import ContestantIdentity
from .models.substitution import SubstitutionID
from .models.tournament import Tournament, TournamentID
from .models.tournament_details import CheckinMode, NoShowRule
from .models.tournament_match import TournamentMatch, TournamentMatchID
from .models.tournament_match_to_contestant import TournamentMatchToContestant
from .models.tournament_participant import TournamentParticipant
from .models.tournament_request import TournamentRequest
from .models.tournament_team import TournamentTeam, TournamentTeamID


log = structlog.get_logger()


SNIPPET_NAME_BODY = 'email_match_ready_body'
SNIPPET_NAME_SUBJECT = 'email_match_ready_subject'
SNIPPET_NAME_REQUEST_ACCEPTED_BODY = 'email_tournament_request_accepted_body'
SNIPPET_NAME_REQUEST_ACCEPTED_SUBJECT = (
    'email_tournament_request_accepted_subject'
)
SNIPPET_NAME_REQUEST_REJECTED_BODY = 'email_tournament_request_rejected_body'
SNIPPET_NAME_REQUEST_REJECTED_SUBJECT = (
    'email_tournament_request_rejected_subject'
)
SNIPPET_NAME_OPPONENT_READY_BODY = 'email_match_opponent_ready_body'
SNIPPET_NAME_OPPONENT_READY_SUBJECT = 'email_match_opponent_ready_subject'
SNIPPET_NAME_FFA_LOBBY_BODY = 'email_ffa_lobby_ready_body'
SNIPPET_NAME_FFA_LOBBY_SUBJECT = 'email_ffa_lobby_ready_subject'
SNIPPET_NAME_WAITLIST_PROMOTED_BODY = 'email_waitlist_promoted_body'
SNIPPET_NAME_WAITLIST_PROMOTED_SUBJECT = 'email_waitlist_promoted_subject'
SNIPPET_NAME_WAITLIST_SKIPPED_BODY = 'email_waitlist_skipped_body'
SNIPPET_NAME_WAITLIST_SKIPPED_SUBJECT = 'email_waitlist_skipped_subject'
SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_BODY = 'email_team_waitlist_promoted_body'
SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_SUBJECT = (
    'email_team_waitlist_promoted_subject'
)
SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_BODY = 'email_team_waitlist_skipped_body'
SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_SUBJECT = (
    'email_team_waitlist_skipped_subject'
)
SNIPPET_NAME_TEAM_INVITATION_BODY = 'email_team_invitation_body'
SNIPPET_NAME_TEAM_INVITATION_SUBJECT = 'email_team_invitation_subject'
SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_BODY = (
    'email_team_invitation_accepted_body'
)
SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_SUBJECT = (
    'email_team_invitation_accepted_subject'
)
SNIPPET_NAME_SUBSTITUTE_REQUESTED_BODY = 'email_substitute_requested_body'
SNIPPET_NAME_SUBSTITUTE_REQUESTED_SUBJECT = 'email_substitute_requested_subject'
SNIPPET_NAME_SUBSTITUTE_ACTIVATED_BODY = 'email_substitute_activated_body'
SNIPPET_NAME_SUBSTITUTE_ACTIVATED_SUBJECT = 'email_substitute_activated_subject'
SNIPPET_NAME_SUBSTITUTE_RETURNED_BODY = 'email_substitute_returned_body'
SNIPPET_NAME_SUBSTITUTE_RETURNED_SUBJECT = 'email_substitute_returned_subject'
SNIPPET_NAME_CHECKIN_REMINDER_BODY = 'email_checkin_reminder_body'
SNIPPET_NAME_CHECKIN_REMINDER_SUBJECT = 'email_checkin_reminder_subject'
SNIPPET_NAME_START_REMINDER_BODY = 'email_start_reminder_body'
SNIPPET_NAME_START_REMINDER_SUBJECT = 'email_start_reminder_subject'
SNIPPET_NAME_CHECKIN_REMINDER_REMOVAL_BODY = (
    'email_checkin_reminder_removal_body'
)
SNIPPET_NAME_CHECKIN_REMINDER_OPEN_END_BODY = (
    'email_checkin_reminder_open_end_body'
)
SNIPPET_NAME_TMT2_VETO_OPEN_BODY = 'email_tmt2_veto_open_body'
SNIPPET_NAME_TMT2_VETO_OPEN_SUBJECT = 'email_tmt2_veto_open_subject'
SNIPPET_NAME_TMT2_CONFIRM_READY_BODY = 'email_tmt2_confirm_ready_body'
SNIPPET_NAME_TMT2_CONFIRM_READY_SUBJECT = 'email_tmt2_confirm_ready_subject'
SNIPPET_NAME_TMT2_SERVER_READY_BODY = 'email_tmt2_server_ready_body'
SNIPPET_NAME_TMT2_SERVER_READY_SUBJECT = 'email_tmt2_server_ready_subject'
SNIPPET_NAME_TMT2_ORGA_NEEDED_BODY = 'email_tmt2_orga_needed_body'
SNIPPET_NAME_TMT2_ORGA_NEEDED_SUBJECT = 'email_tmt2_orga_needed_subject'


def build_match_invitation_message(
    tournament_id: TournamentID,
    match_id: TournamentMatchID,
    recipient_id: UserID,
) -> Result[Message, str]:
    """Build one invitation without enqueueing or sending it.

    Only current contestants' recipients are eligible (all active team
    members, not just captains). Lifecycle/pairing locking and delivery
    bookkeeping belong to the caller. Missing mail prerequisites return
    explicit errors; unrelated lookup failures still propagate.
    """
    tournament = tournament_repository.get_tournament(tournament_id)
    match = tournament_repository.get_match(match_id)
    if match.tournament_id != tournament_id:
        return Err('match_tournament_mismatch')

    contestants = tournament_repository.get_contestants_for_match(match_id)
    if len(contestants) != 2:
        return Err('match_requires_two_contestants')

    audiences = [
        _resolve_user_ids_for_contestant(contestant)
        for contestant in contestants
    ]
    recipient_sides = [
        index for index, user_ids in enumerate(audiences)
        if recipient_id in user_ids
    ]
    if len(recipient_sides) != 1:
        return Err('recipient_not_on_unique_match_side')

    party = party_service.get_party(tournament.party_id)
    brand = brand_service.get_brand(party.brand_id)
    try:
        email_config = email_config_service.get_config(party.brand_id)
    except email_config_service.UnknownEmailConfigIdError:
        return Err('email_config_missing')
    if not email_config.sender.address:
        return Err('email_config_missing')

    all_user_ids = {user_id for audience in audiences for user_id in audience}
    seats = tournament_participant_service.get_seats_for_users(
        all_user_ids, tournament.party_id
    )
    opponent = contestants[1 - recipient_sides[0]]
    return _build_match_ready_message(
        user_id=recipient_id,
        sender=email_config.sender,
        brand=brand,
        tournament_name=tournament.name,
        match_round=match.round,
        opponent_name=_build_opponent_display_name(opponent),
        opponent_seat=_get_opponent_seat(opponent, seats),
        your_seat=seats.get(recipient_id, '?'),
    )


def _resolve_user_ids_for_contestant(
    contestant: TournamentMatchToContestant,
) -> list[UserID]:
    """Return all user IDs that should be notified for a contestant."""
    if contestant.team_id is not None:
        participants = tournament_repository.get_participants_for_team(
            contestant.team_id
        )
        return [p.user_id for p in participants]

    if contestant.participant_id is not None:
        participant = tournament_repository.get_participant(
            contestant.participant_id
        )
        return [participant.user_id]

    return []


def _build_opponent_display_name(
    contestant: TournamentMatchToContestant,
) -> str:
    """Return a human-readable name for the opponent."""
    if contestant.team_id is not None:
        team = tournament_repository.get_team(contestant.team_id)
        captain = user_service.get_user(team.captain_user_id)
        captain_name = captain.screen_name or 'Unknown'
        return f'{team.name} (captain: {captain_name})'

    if contestant.participant_id is not None:
        participant = tournament_repository.get_participant(
            contestant.participant_id
        )
        user = user_service.get_user(participant.user_id)
        return user.screen_name or 'Unknown'

    return 'TBD'


def _get_opponent_seat(
    contestant: TournamentMatchToContestant,
    seats: dict[UserID, str],
) -> str:
    """Return a seat label for the opponent side."""
    if contestant.team_id is not None:
        team = tournament_repository.get_team(contestant.team_id)
        return seats.get(team.captain_user_id, '?')

    if contestant.participant_id is not None:
        participant = tournament_repository.get_participant(
            contestant.participant_id
        )
        return seats.get(participant.user_id, '?')

    return '?'


def _fetch_email_content_for_language(
    *,
    brand: Brand,
    scope: SnippetScope,
    body_snippet_name: str,
    subject_snippet_name: str,
    language_code: str,
    notification_label: str,
    log_fields: dict[str, str],
    quiet: bool,
) -> Result[tuple[str, str, str], str]:
    """Fetch the body/subject snippets and footer for one language.

    Returns an error if any of the three is missing for that language, so
    a caller trying several languages never mixes templates from
    different ones within a single email. Failures are logged unless
    `quiet` -- used while a further fallback language is still to be
    tried, so a routine fallback does not read as an error.
    """
    body_result = snippet_service.get_snippet_body(
        scope, body_snippet_name, language_code
    )
    if body_result.is_err():
        if not quiet:
            log.error(
                '%s email body snippet not found, skipping',
                notification_label.capitalize(),
                brand_id=str(brand.id),
                language_code=language_code,
                error=str(body_result.unwrap_err()),
                **log_fields,
            )
        return Err('email_body_snippet_missing')

    subject_result = snippet_service.get_snippet_body(
        scope, subject_snippet_name, language_code
    )
    if subject_result.is_err():
        if not quiet:
            log.error(
                '%s email subject snippet not found, skipping',
                notification_label.capitalize(),
                brand_id=str(brand.id),
                language_code=language_code,
                error=str(subject_result.unwrap_err()),
                **log_fields,
            )
        return Err('email_subject_snippet_missing')

    footer_result = email_footer_service.get_footer(brand, language_code)
    if footer_result.is_err():
        if not quiet:
            log.error(
                'Email footer not found, skipping %s notification',
                notification_label,
                brand_id=str(brand.id),
                language_code=language_code,
                **log_fields,
            )
        return Err('email_footer_missing')

    return Ok(
        (
            body_result.unwrap(),
            subject_result.unwrap(),
            footer_result.unwrap(),
        )
    )


def _build_formatted_message(
    *,
    user_id: UserID,
    sender: NameAndAddress,
    brand: Brand,
    body_snippet_name: str,
    subject_snippet_name: str,
    format_kwargs: dict[str, str],
    notification_label: str,
    extra_log_fields: dict[str, str] | None = None,
) -> Result[Message, str]:
    """Fetch the body/subject snippets and footer for one user, format
    them, and return the resulting email without delivery side effects.

    Shared tail of the match-ready and tournament-request-decision
    email paths. Tries the recipient's own language first, falling
    back once to the app's default locale language if body, subject or
    footer is missing in it; if the fallback is also missing (or is
    the same language), the failure is logged and nothing is sent.
    Catches the exceptions a malformed admin-edited snippet's
    `.format()` call can raise. It does not guard against other,
    unexpected errors (e.g. from user or brand lookups) -- callers
    isolate those per recipient.
    """
    log_fields = extra_log_fields or {}

    email_address = user_service.find_email_address(user_id)
    if email_address is None:
        log.warning(
            'User has no email address, skipping %s notification',
            notification_label,
            user_id=str(user_id),
            **log_fields,
        )
        return Err('email_address_missing')

    locale = user_service.find_locale(user_id) or get_default_locale()
    language_code = locale.language
    default_language_code = get_default_locale().language

    language_codes_to_try = [language_code]
    if default_language_code != language_code:
        language_codes_to_try.append(default_language_code)

    scope = SnippetScope.for_brand(brand.id)

    content_result: Result[tuple[str, str, str], str] = Err(
        'email_body_snippet_missing'
    )
    for index, candidate_language_code in enumerate(language_codes_to_try):
        is_last_attempt = index == len(language_codes_to_try) - 1
        content_result = _fetch_email_content_for_language(
            brand=brand,
            scope=scope,
            body_snippet_name=body_snippet_name,
            subject_snippet_name=subject_snippet_name,
            language_code=candidate_language_code,
            notification_label=notification_label,
            log_fields=log_fields,
            quiet=not is_last_attempt,
        )
        if content_result.is_ok():
            break

    if content_result.is_err():
        return Err(content_result.unwrap_err())

    body_template, subject_template, footer = content_result.unwrap()

    try:
        body = body_template.format(footer=footer, **format_kwargs)
        subject = subject_template.format(footer=footer, **format_kwargs)
    except (
        KeyError,
        ValueError,
        IndexError,
        AttributeError,
        TypeError,
    ) as exc:
        log.error(
            'Failed to format %s email template, skipping',
            notification_label,
            user_id=str(user_id),
            error=str(exc),
            **log_fields,
        )
        return Err('email_template_formatting_failed')

    message = Message(
        sender=sender,
        recipients=[email_address],
        subject=subject,
        body=body,
    )
    return Ok(message)


def _send_formatted_email(
    *,
    user_id: UserID,
    sender: NameAndAddress,
    brand: Brand,
    body_snippet_name: str,
    subject_snippet_name: str,
    format_kwargs: dict[str, str],
    notification_label: str,
    extra_log_fields: dict[str, str] | None = None,
) -> None:
    """Legacy sending contract: log/skip rendering errors, enqueue success."""
    result = _build_formatted_message(
        user_id=user_id,
        sender=sender,
        brand=brand,
        body_snippet_name=body_snippet_name,
        subject_snippet_name=subject_snippet_name,
        format_kwargs=format_kwargs,
        notification_label=notification_label,
        extra_log_fields=extra_log_fields,
    )
    if result.is_ok():
        email_service.enqueue_message(result.unwrap())


def _build_match_ready_message(
    *,
    user_id: UserID,
    sender: NameAndAddress,
    brand: Brand,
    tournament_name: str,
    match_round: int | None,
    opponent_name: str,
    opponent_seat: str,
    your_seat: str,
) -> Result[Message, str]:
    """Assemble one match-ready email for a single user."""
    round_display = str(match_round) if match_round is not None else '?'

    format_kwargs = {
        'tournament_name': tournament_name,
        'match_round': round_display,
        'opponent_name': opponent_name,
        'opponent_seat': opponent_seat,
        'your_seat': your_seat,
    }

    return _build_formatted_message(
        user_id=user_id,
        sender=sender,
        brand=brand,
        body_snippet_name=SNIPPET_NAME_BODY,
        subject_snippet_name=SNIPPET_NAME_SUBJECT,
        format_kwargs=format_kwargs,
        notification_label='match-ready',
    )


def send_request_accepted_email(
    brand: Brand,
    request: TournamentRequest,
) -> None:
    """Notify the proposer by email that their tournament request was
    accepted.
    """
    email_config = email_config_service.get_config(brand.id)

    format_kwargs = {
        'request_name': request.name,
    }

    _send_formatted_email(
        user_id=request.proposer_id,
        sender=email_config.sender,
        brand=brand,
        body_snippet_name=SNIPPET_NAME_REQUEST_ACCEPTED_BODY,
        subject_snippet_name=SNIPPET_NAME_REQUEST_ACCEPTED_SUBJECT,
        format_kwargs=format_kwargs,
        notification_label='request-accepted',
        extra_log_fields={'request_id': str(request.id)},
    )


def send_request_rejected_email(
    brand: Brand,
    request: TournamentRequest,
) -> None:
    """Notify the proposer by email that their tournament request was
    rejected, including the reason given for the rejection.
    """
    email_config = email_config_service.get_config(brand.id)

    format_kwargs = {
        'request_name': request.name,
        'reason': request.rejection_reason or '',
    }

    _send_formatted_email(
        user_id=request.proposer_id,
        sender=email_config.sender,
        brand=brand,
        body_snippet_name=SNIPPET_NAME_REQUEST_REJECTED_BODY,
        subject_snippet_name=SNIPPET_NAME_REQUEST_REJECTED_SUBJECT,
        format_kwargs=format_kwargs,
        notification_label='request-rejected',
        extra_log_fields={'request_id': str(request.id)},
    )


def send_opponent_ready_emails(
    tournament_id: TournamentID,
    match_id: TournamentMatchID,
    ready: ContestantIdentity,
) -> None:
    """Tell the other side of a match that the `ready` side is waiting.

    Fire-and-forget: call only after the commit that recorded the claim.
    Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_opponent_ready_emails(tournament_id, match_id, ready)
    except Exception:
        log.exception(
            'Opponent-ready email failed',
            tournament_id=str(tournament_id),
            match_id=str(match_id),
        )


def send_ffa_lobby_emails(
    tournament_id: TournamentID,
    match_id: TournamentMatchID,
) -> None:
    """Tell every member of a free-for-all lobby who else is in it.

    Fire-and-forget: call only after the commit that made the lobby
    current. Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_ffa_lobby_emails(tournament_id, match_id)
    except Exception:
        log.exception(
            'FFA lobby email failed',
            tournament_id=str(tournament_id),
            match_id=str(match_id),
        )


def send_waitlist_promoted_email(
    tournament_id: TournamentID,
    user_id: UserID,
) -> None:
    """Tell a user that they moved up from the waitlist into the
    tournament.

    Fire-and-forget: call only after the commit that promoted them.
    Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_waitlist_promoted_email(tournament_id, user_id)
    except Exception:
        log.exception(
            'Waitlist-promoted email failed',
            tournament_id=str(tournament_id),
            user_id=str(user_id),
        )


def send_waitlist_skipped_email(
    tournament_id: TournamentID,
    user_id: UserID,
    reason: str,
) -> None:
    """Tell a user why a free slot did not go to them.

    `reason` is the English msgid of the skip reason; it is translated
    into the recipient's language. Fire-and-forget: call only after the
    commit that recorded the skip. Never raises; a failure is logged and
    the mail is lost.
    """
    try:
        _send_waitlist_skipped_email(tournament_id, user_id, reason)
    except Exception:
        log.exception(
            'Waitlist-skipped email failed',
            tournament_id=str(tournament_id),
            user_id=str(user_id),
        )


def send_team_waitlist_promoted_email(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
) -> None:
    """Tell all members that their team moved up from the waitlist.

    Fire-and-forget: call only after the commit that promoted the team.
    Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_team_emails(
            tournament_id,
            team_id,
            notification_label='team-waitlist-promoted',
            body_snippet_name=SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_BODY,
            subject_snippet_name=SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_SUBJECT,
        )
    except Exception:
        log.exception(
            'Team-waitlist-promoted email failed',
            tournament_id=str(tournament_id),
            team_id=str(team_id),
        )


def send_team_waitlist_skipped_email(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    reason: str,
) -> None:
    """Tell all members why a free place did not go to their team.

    `reason` is the English msgid of the general skip reason; it names no
    member and is translated into each recipient's language.
    Fire-and-forget: call only after the commit that recorded the skip.
    Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_team_emails(
            tournament_id,
            team_id,
            notification_label='team-waitlist-skipped',
            body_snippet_name=SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_BODY,
            subject_snippet_name=SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_SUBJECT,
            reason=reason,
        )
    except Exception:
        log.exception(
            'Team-waitlist-skipped email failed',
            tournament_id=str(tournament_id),
            team_id=str(team_id),
        )


def send_team_invitation_email(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    user_id: UserID,
) -> None:
    """Tell the player `user_id` that the team invited them.

    Fire-and-forget: call only after the commit that recorded the
    invitation. Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_team_emails(
            tournament_id,
            team_id,
            notification_label='team-invitation',
            body_snippet_name=SNIPPET_NAME_TEAM_INVITATION_BODY,
            subject_snippet_name=SNIPPET_NAME_TEAM_INVITATION_SUBJECT,
            pick_recipients=lambda team: [user_id],
        )
    except Exception:
        log.exception(
            'Team-invitation email failed',
            tournament_id=str(tournament_id),
            team_id=str(team_id),
            user_id=str(user_id),
        )


def send_team_invitation_accepted_email(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    user_id: UserID,
) -> None:
    """Tell the captain that the player `user_id` accepted the invitation.

    Fire-and-forget: call only after the commit that added the player.
    Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_team_emails(
            tournament_id,
            team_id,
            notification_label='team-invitation-accepted',
            body_snippet_name=SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_BODY,
            subject_snippet_name=SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_SUBJECT,
            pick_recipients=lambda team: [team.captain_user_id],
            player_id=user_id,
        )
    except Exception:
        log.exception(
            'Team-invitation-accepted email failed',
            tournament_id=str(tournament_id),
            team_id=str(team_id),
            user_id=str(user_id),
        )


def send_substitute_requested_email(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
) -> None:
    """Ask the candidate to answer a substitution request.

    Only the candidate is mailed: they can accept or decline on the
    tournament page. Fire-and-forget: call only after the commit that
    recorded the request. Never raises; a failure is logged and the mail
    is lost.
    """
    try:
        _send_substitute_emails(
            tournament_id,
            substitution_id,
            notification_label='substitute-requested',
            body_snippet_name=SNIPPET_NAME_SUBSTITUTE_REQUESTED_BODY,
            subject_snippet_name=SNIPPET_NAME_SUBSTITUTE_REQUESTED_SUBJECT,
            include_outgoing=False,
        )
    except Exception:
        log.exception(
            'Substitute-requested email failed',
            tournament_id=str(tournament_id),
            substitution_id=str(substitution_id),
        )


def send_substitute_activated_email(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
) -> None:
    """Tell the candidate and the outgoing member that the substitute
    has taken the place.

    Fire-and-forget: call only after the commit that activated the
    substitution. Never raises; a failure is logged and the mail is
    lost.
    """
    try:
        _send_substitute_emails(
            tournament_id,
            substitution_id,
            notification_label='substitute-activated',
            body_snippet_name=SNIPPET_NAME_SUBSTITUTE_ACTIVATED_BODY,
            subject_snippet_name=SNIPPET_NAME_SUBSTITUTE_ACTIVATED_SUBJECT,
            include_outgoing=True,
        )
    except Exception:
        log.exception(
            'Substitute-activated email failed',
            tournament_id=str(tournament_id),
            substitution_id=str(substitution_id),
        )


def send_substitute_returned_email(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
) -> None:
    """Tell the candidate and the outgoing member that the original
    player is back.

    Fire-and-forget: call only after the commit that returned the
    original player. Never raises; a failure is logged and the mail is
    lost.
    """
    try:
        _send_substitute_emails(
            tournament_id,
            substitution_id,
            notification_label='substitute-returned',
            body_snippet_name=SNIPPET_NAME_SUBSTITUTE_RETURNED_BODY,
            subject_snippet_name=SNIPPET_NAME_SUBSTITUTE_RETURNED_SUBJECT,
            include_outgoing=True,
        )
    except Exception:
        log.exception(
            'Substitute-returned email failed',
            tournament_id=str(tournament_id),
            substitution_id=str(substitution_id),
        )


def get_checkin_reminder_recipients(
    tournament_id: TournamentID,
) -> list[UserID]:
    """Return who still has to check in: every unchecked player, or in
    captain mode unchecked captains and unchecked players without a team.
    """
    tournament = tournament_repository.get_tournament(tournament_id)
    mode = tournament.details.checkin_mode
    if mode not in (CheckinMode.CAPTAIN, CheckinMode.EVERYONE):
        return []

    participants = [
        participant
        for participant in tournament_repository.get_participants_for_tournament(
            tournament_id
        )
        if participant.checked_in_at is None
    ]
    participants = _without_waiting_teams(tournament_id, participants)
    if mode == CheckinMode.CAPTAIN:
        captains = {
            team.id: team.captain_user_id
            for team in tournament_repository.get_teams_for_tournament(
                tournament_id
            )
        }
        participants = [
            participant
            for participant in participants
            if participant.team_id is None
            or captains.get(participant.team_id) == participant.user_id
        ]

    return [participant.user_id for participant in participants]


def get_start_reminder_recipients(
    tournament_id: TournamentID,
) -> list[UserID]:
    """Return all active participants, without members of waiting teams."""
    participants = tournament_repository.get_participants_for_tournament(
        tournament_id
    )
    return [
        participant.user_id
        for participant in _without_waiting_teams(tournament_id, participants)
    ]


def _without_waiting_teams(
    tournament_id: TournamentID,
    participants: list[TournamentParticipant],
) -> list[TournamentParticipant]:
    waiting_team_ids = tournament_waitlist_repository.get_waiting_team_ids(
        tournament_id
    )
    return [p for p in participants if p.team_id not in waiting_team_ids]


def send_checkin_reminder_emails(
    tournament_id: TournamentID,
    user_ids: Collection[UserID],
) -> None:
    """Remind participants that the check-in is open.

    Fire-and-forget: call only after the commit that recorded the
    reminder. Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_checkin_reminder_emails(tournament_id, user_ids)
    except Exception:
        log.exception(
            'Check-in reminder email failed',
            tournament_id=str(tournament_id),
        )


def send_start_reminder_emails(
    tournament_id: TournamentID,
    user_ids: Collection[UserID],
) -> None:
    """Remind participants that the tournament starts soon.

    Fire-and-forget: call only after the commit that recorded the
    reminder. Never raises; a failure is logged and the mail is lost.
    """
    try:
        _send_start_reminder_emails(tournament_id, user_ids)
    except Exception:
        log.exception(
            'Start reminder email failed',
            tournament_id=str(tournament_id),
        )


def _send_checkin_reminder_emails(
    tournament_id: TournamentID,
    user_ids: Collection[UserID],
) -> None:
    context = _load_tournament_mail_context(tournament_id, 'checkin-reminder')
    if context is None:
        return
    tournament, brand, email_config = context

    details = tournament.details
    closes_at = details.checkin_closes_at
    if closes_at is None:
        body_snippet_name = SNIPPET_NAME_CHECKIN_REMINDER_OPEN_END_BODY
    elif details.no_show_rule == NoShowRule.REMOVE:
        body_snippet_name = SNIPPET_NAME_CHECKIN_REMINDER_REMOVAL_BODY
    else:
        body_snippet_name = SNIPPET_NAME_CHECKIN_REMINDER_BODY

    _send_reminder_emails(
        tournament,
        brand,
        email_config,
        user_ids,
        body_snippet_name=body_snippet_name,
        subject_snippet_name=SNIPPET_NAME_CHECKIN_REMINDER_SUBJECT,
        times={'checkin_end': closes_at},
        notification_label='checkin-reminder',
    )


def _send_start_reminder_emails(
    tournament_id: TournamentID,
    user_ids: Collection[UserID],
) -> None:
    context = _load_tournament_mail_context(tournament_id, 'start-reminder')
    if context is None:
        return
    tournament, brand, email_config = context

    if tournament.start_time is None:
        log.warning(
            'Tournament has no start time, skipping start-reminder '
            'notification',
            tournament_id=str(tournament_id),
        )
        return

    _send_reminder_emails(
        tournament,
        brand,
        email_config,
        user_ids,
        body_snippet_name=SNIPPET_NAME_START_REMINDER_BODY,
        subject_snippet_name=SNIPPET_NAME_START_REMINDER_SUBJECT,
        times={'start_time': tournament.start_time},
        notification_label='start-reminder',
    )


def _send_reminder_emails(
    tournament: Tournament,
    brand: Brand,
    email_config: EmailConfig,
    user_ids: Collection[UserID],
    *,
    body_snippet_name: str,
    subject_snippet_name: str,
    times: dict[str, datetime | None],
    notification_label: str,
) -> None:
    """Mail each active participant among `user_ids` once, with the
    naive UTC `times` shown in local time.
    """
    active_user_ids = {
        participant.user_id
        for participant in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }
    for user_id in sorted(set(user_ids) & active_user_ids, key=str):
        try:
            locale = user_service.find_locale(user_id) or get_default_locale()
            with force_locale(locale):
                formatted_times = {
                    key: format_datetime(value, 'short')
                    for key, value in times.items()
                    if value is not None
                }
            _send_formatted_email(
                user_id=user_id,
                sender=email_config.sender,
                brand=brand,
                body_snippet_name=body_snippet_name,
                subject_snippet_name=subject_snippet_name,
                format_kwargs={
                    'tournament_name': tournament.name,
                    **formatted_times,
                },
                notification_label=notification_label,
                extra_log_fields={'tournament_id': str(tournament.id)},
            )
        except Exception:
            log.exception(
                'Reminder email failed for one recipient',
                notification_label=notification_label,
                tournament_id=str(tournament.id),
                user_id=str(user_id),
            )


def _send_waitlist_promoted_email(
    tournament_id: TournamentID,
    user_id: UserID,
) -> None:
    context = _load_tournament_mail_context(tournament_id, 'waitlist-promoted')
    if context is None:
        return
    tournament, brand, email_config = context

    _send_formatted_email(
        user_id=user_id,
        sender=email_config.sender,
        brand=brand,
        body_snippet_name=SNIPPET_NAME_WAITLIST_PROMOTED_BODY,
        subject_snippet_name=SNIPPET_NAME_WAITLIST_PROMOTED_SUBJECT,
        format_kwargs={'tournament_name': tournament.name},
        notification_label='waitlist-promoted',
        extra_log_fields={'tournament_id': str(tournament_id)},
    )


def _send_waitlist_skipped_email(
    tournament_id: TournamentID,
    user_id: UserID,
    reason: str,
) -> None:
    context = _load_tournament_mail_context(tournament_id, 'waitlist-skipped')
    if context is None:
        return
    tournament, brand, email_config = context

    locale = user_service.find_locale(user_id) or get_default_locale()
    with force_locale(locale):
        reason_text = gettext(reason)

    _send_formatted_email(
        user_id=user_id,
        sender=email_config.sender,
        brand=brand,
        body_snippet_name=SNIPPET_NAME_WAITLIST_SKIPPED_BODY,
        subject_snippet_name=SNIPPET_NAME_WAITLIST_SKIPPED_SUBJECT,
        format_kwargs={
            'tournament_name': tournament.name,
            'reason': reason_text,
        },
        notification_label='waitlist-skipped',
        extra_log_fields={'tournament_id': str(tournament_id)},
    )


def _send_team_emails(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    *,
    notification_label: str,
    body_snippet_name: str,
    subject_snippet_name: str,
    pick_recipients: Callable[[TournamentTeam], list[UserID]] | None = None,
    reason: str | None = None,
    player_id: UserID | None = None,
) -> None:
    """Mail all active members of the team, or those `pick_recipients`
    returns. One failing recipient does not stop the others.
    """
    team = tournament_repository.find_team(team_id)
    if team is None or team.tournament_id != tournament_id:
        log.warning(
            'Team not found, skipping %s notification',
            notification_label,
            tournament_id=str(tournament_id),
            team_id=str(team_id),
        )
        return

    context = _load_tournament_mail_context(tournament_id, notification_label)
    if context is None:
        return
    tournament, brand, email_config = context

    if pick_recipients is None:
        user_ids = [
            p.user_id
            for p in tournament_repository.get_participants_for_team(team_id)
        ]
    else:
        user_ids = pick_recipients(team)

    format_kwargs = {
        'tournament_name': tournament.name,
        'team_name': team.name,
    }
    if player_id is not None:
        player = user_service.get_user(player_id)
        format_kwargs['player_name'] = player.screen_name or 'Unknown'

    for user_id in sorted(user_ids, key=str):
        try:
            if reason is not None:
                locale = (
                    user_service.find_locale(user_id) or get_default_locale()
                )
                with force_locale(locale):
                    format_kwargs['reason'] = gettext(reason)
            _send_formatted_email(
                user_id=user_id,
                sender=email_config.sender,
                brand=brand,
                body_snippet_name=body_snippet_name,
                subject_snippet_name=subject_snippet_name,
                format_kwargs=format_kwargs,
                notification_label=notification_label,
                extra_log_fields={
                    'tournament_id': str(tournament_id),
                    'team_id': str(team_id),
                },
            )
        except Exception:
            log.exception(
                'Team email failed for one recipient',
                notification_label=notification_label,
                team_id=str(team_id),
                user_id=str(user_id),
            )


def _send_substitute_emails(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
    *,
    notification_label: str,
    body_snippet_name: str,
    subject_snippet_name: str,
    include_outgoing: bool,
) -> None:
    """Mail the candidate, and the outgoing member if `include_outgoing`.

    The mail names the team and the tournament only. One failing
    recipient does not stop the other.
    """
    substitution = tournament_substitute_repository.find_substitution(
        tournament_id, substitution_id
    )
    team = (
        tournament_repository.find_team(substitution.team_id)
        if substitution is not None
        else None
    )
    if substitution is None or team is None:
        log.warning(
            'Substitution or team not found, skipping %s notification',
            notification_label,
            tournament_id=str(tournament_id),
            substitution_id=str(substitution_id),
        )
        return

    context = _load_tournament_mail_context(tournament_id, notification_label)
    if context is None:
        return
    tournament, brand, email_config = context

    user_ids = [substitution.candidate_user_id]
    if include_outgoing:
        user_ids.append(substitution.outgoing_user_id)

    for user_id in user_ids:
        try:
            _send_formatted_email(
                user_id=user_id,
                sender=email_config.sender,
                brand=brand,
                body_snippet_name=body_snippet_name,
                subject_snippet_name=subject_snippet_name,
                format_kwargs={
                    'tournament_name': tournament.name,
                    'team_name': team.name,
                },
                notification_label=notification_label,
                extra_log_fields={
                    'tournament_id': str(tournament_id),
                    'substitution_id': str(substitution_id),
                },
            )
        except Exception:
            log.exception(
                'Substitute email failed for one recipient',
                notification_label=notification_label,
                substitution_id=str(substitution_id),
                user_id=str(user_id),
            )


def _send_opponent_ready_emails(
    tournament_id: TournamentID,
    match_id: TournamentMatchID,
    ready: ContestantIdentity,
) -> None:
    context = _load_match_mail_context(
        tournament_id, match_id, 'match-opponent-ready'
    )
    if context is None:
        return
    tournament, match, brand, email_config = context

    contestants = tournament_repository.get_contestants_for_match(match_id)
    ready_indexes = [
        index
        for index, contestant in enumerate(contestants)
        if _is_contestant(contestant, ready)
    ]
    if len(contestants) != 2 or len(ready_indexes) != 1:
        log.warning(
            'Ready contestant not found in a two-sided match, skipping '
            'match-opponent-ready notification',
            tournament_id=str(tournament_id),
            match_id=str(match_id),
        )
        return
    ready_contestant = contestants[ready_indexes[0]]
    other_contestant = contestants[1 - ready_indexes[0]]

    ready_user_ids = set(_resolve_user_ids_for_contestant(ready_contestant))
    other_user_ids = set(_resolve_user_ids_for_contestant(other_contestant))
    recipient_ids = other_user_ids - ready_user_ids
    if not recipient_ids:
        return

    seats = tournament_participant_service.get_seats_for_users(
        ready_user_ids | other_user_ids, tournament.party_id
    )
    opponent_name = _build_opponent_display_name(ready_contestant)
    opponent_seat = _get_opponent_seat(ready_contestant, seats)

    for user_id in sorted(recipient_ids, key=str):
        try:
            _send_formatted_email(
                user_id=user_id,
                sender=email_config.sender,
                brand=brand,
                body_snippet_name=SNIPPET_NAME_OPPONENT_READY_BODY,
                subject_snippet_name=SNIPPET_NAME_OPPONENT_READY_SUBJECT,
                format_kwargs={
                    'tournament_name': tournament.name,
                    'match_round': _round_display(match),
                    'opponent_name': opponent_name,
                    'opponent_seat': opponent_seat,
                    'your_seat': seats.get(user_id, '?'),
                },
                notification_label='match-opponent-ready',
                extra_log_fields={'match_id': str(match_id)},
            )
        except Exception:
            log.exception(
                'Opponent-ready email failed for one recipient',
                match_id=str(match_id),
                user_id=str(user_id),
            )


def _send_ffa_lobby_emails(
    tournament_id: TournamentID,
    match_id: TournamentMatchID,
) -> None:
    context = _load_match_mail_context(
        tournament_id, match_id, 'ffa-lobby-ready'
    )
    if context is None:
        return
    tournament, match, brand, email_config = context

    contestants = tournament_repository.get_contestants_for_match(match_id)
    if len(contestants) < 2:
        return

    # A user is mailed once, on the side of their own contestant.
    own_index_by_user_id: dict[UserID, int] = {}
    for index, contestant in enumerate(contestants):
        for user_id in _resolve_user_ids_for_contestant(contestant):
            own_index_by_user_id.setdefault(user_id, index)
    if not own_index_by_user_id:
        return

    seats = tournament_participant_service.get_seats_for_users(
        set(own_index_by_user_id), tournament.party_id
    )
    member_lines = []
    for contestant in contestants:
        name = _build_opponent_display_name(contestant)
        seat = _get_opponent_seat(contestant, seats)
        member_lines.append(f'- {name} ({seat})')

    for user_id, own_index in own_index_by_user_id.items():
        try:
            lobby_members = '\n'.join(
                line
                for index, line in enumerate(member_lines)
                if index != own_index
            )
            _send_formatted_email(
                user_id=user_id,
                sender=email_config.sender,
                brand=brand,
                body_snippet_name=SNIPPET_NAME_FFA_LOBBY_BODY,
                subject_snippet_name=SNIPPET_NAME_FFA_LOBBY_SUBJECT,
                format_kwargs={
                    'tournament_name': tournament.name,
                    'match_round': _round_display(match),
                    'lobby_members': lobby_members,
                    'member_count': str(len(contestants)),
                    'your_seat': seats.get(user_id, '?'),
                },
                notification_label='ffa-lobby-ready',
                extra_log_fields={'match_id': str(match_id)},
            )
        except Exception:
            log.exception(
                'FFA lobby email failed for one recipient',
                match_id=str(match_id),
                user_id=str(user_id),
            )


def _load_match_mail_context(
    tournament_id: TournamentID,
    match_id: TournamentMatchID,
    notification_label: str,
) -> tuple[Tournament, TournamentMatch, Brand, EmailConfig] | None:
    """Return what the match mails share, or `None` if they must not go
    out (logged).
    """
    tournament = tournament_repository.get_tournament(tournament_id)
    match = tournament_repository.get_match(match_id)
    if match.tournament_id != tournament_id:
        log.warning(
            'Match belongs to another tournament, skipping %s notification',
            notification_label,
            tournament_id=str(tournament_id),
            match_id=str(match_id),
        )
        return None

    party = party_service.get_party(tournament.party_id)
    brand = brand_service.get_brand(party.brand_id)
    try:
        email_config = email_config_service.get_config(party.brand_id)
    except email_config_service.UnknownEmailConfigIdError:
        log.warning(
            'No email config for brand, skipping %s notification',
            notification_label,
            brand_id=str(party.brand_id),
            match_id=str(match_id),
        )
        return None

    return tournament, match, brand, email_config


def _load_tournament_mail_context(
    tournament_id: TournamentID,
    notification_label: str,
) -> tuple[Tournament, Brand, EmailConfig] | None:
    """Return what the tournament-level mails share, or `None` if they
    must not go out (logged).
    """
    tournament = tournament_repository.get_tournament(tournament_id)

    party = party_service.get_party(tournament.party_id)
    brand = brand_service.get_brand(party.brand_id)
    try:
        email_config = email_config_service.get_config(party.brand_id)
    except email_config_service.UnknownEmailConfigIdError:
        log.warning(
            'No email config for brand, skipping %s notification',
            notification_label,
            brand_id=str(party.brand_id),
            tournament_id=str(tournament_id),
        )
        return None

    return tournament, brand, email_config


def _is_contestant(
    contestant: TournamentMatchToContestant,
    identity: ContestantIdentity,
) -> bool:
    """Return whether the match row stands for the identified contestant."""
    contestant_id = {
        'participant': contestant.participant_id,
        'team': contestant.team_id,
    }.get(identity.kind)
    return contestant_id is not None and str(contestant_id) == str(identity.id)


def _round_display(match: TournamentMatch) -> str:
    return str(match.round) if match.round is not None else '?'


# -- snippet setup ---------------------------------------------------


# Single source of truth for every (snippet_name, language_code) pair a
# brand needs for tournament notifications. `email_templates_exist`
# derives from this tuple directly; the two `create_*_email_snippets`
# functions list the same pairs by hand as `contents_by_pair` keys, so
# a unit test pins that the two stay in sync with this tuple.
# fmt: off
_REQUIRED_SNIPPET_PAIRS: tuple[tuple[str, str], ...] = (
    (SNIPPET_NAME_BODY,                     'en'),
    (SNIPPET_NAME_BODY,                     'de'),
    (SNIPPET_NAME_SUBJECT,                  'en'),
    (SNIPPET_NAME_SUBJECT,                  'de'),
    (SNIPPET_NAME_REQUEST_ACCEPTED_BODY,    'en'),
    (SNIPPET_NAME_REQUEST_ACCEPTED_BODY,    'de'),
    (SNIPPET_NAME_REQUEST_ACCEPTED_SUBJECT, 'en'),
    (SNIPPET_NAME_REQUEST_ACCEPTED_SUBJECT, 'de'),
    (SNIPPET_NAME_REQUEST_REJECTED_BODY,    'en'),
    (SNIPPET_NAME_REQUEST_REJECTED_BODY,    'de'),
    (SNIPPET_NAME_REQUEST_REJECTED_SUBJECT, 'en'),
    (SNIPPET_NAME_REQUEST_REJECTED_SUBJECT, 'de'),
    (SNIPPET_NAME_OPPONENT_READY_BODY,      'en'),
    (SNIPPET_NAME_OPPONENT_READY_BODY,      'de'),
    (SNIPPET_NAME_OPPONENT_READY_SUBJECT,   'en'),
    (SNIPPET_NAME_OPPONENT_READY_SUBJECT,   'de'),
    (SNIPPET_NAME_FFA_LOBBY_BODY,           'en'),
    (SNIPPET_NAME_FFA_LOBBY_BODY,           'de'),
    (SNIPPET_NAME_FFA_LOBBY_SUBJECT,        'en'),
    (SNIPPET_NAME_FFA_LOBBY_SUBJECT,        'de'),

    (SNIPPET_NAME_WAITLIST_PROMOTED_BODY,    'en'),
    (SNIPPET_NAME_WAITLIST_PROMOTED_BODY,    'de'),
    (SNIPPET_NAME_WAITLIST_PROMOTED_SUBJECT, 'en'),
    (SNIPPET_NAME_WAITLIST_PROMOTED_SUBJECT, 'de'),
    (SNIPPET_NAME_WAITLIST_SKIPPED_BODY,     'en'),
    (SNIPPET_NAME_WAITLIST_SKIPPED_BODY,     'de'),
    (SNIPPET_NAME_WAITLIST_SKIPPED_SUBJECT,  'en'),
    (SNIPPET_NAME_WAITLIST_SKIPPED_SUBJECT,  'de'),

    (SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_BODY, 'en'),
    (SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_BODY, 'de'),
    (SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_SUBJECT, 'en'),
    (SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_SUBJECT, 'de'),
    (SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_BODY, 'en'),
    (SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_BODY, 'de'),
    (SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_SUBJECT, 'en'),
    (SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_SUBJECT, 'de'),
    (SNIPPET_NAME_TEAM_INVITATION_BODY, 'en'),
    (SNIPPET_NAME_TEAM_INVITATION_BODY, 'de'),
    (SNIPPET_NAME_TEAM_INVITATION_SUBJECT, 'en'),
    (SNIPPET_NAME_TEAM_INVITATION_SUBJECT, 'de'),
    (SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_BODY, 'en'),
    (SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_BODY, 'de'),
    (SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_SUBJECT, 'en'),
    (SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_SUBJECT, 'de'),

    (SNIPPET_NAME_SUBSTITUTE_REQUESTED_BODY,    'en'),
    (SNIPPET_NAME_SUBSTITUTE_REQUESTED_BODY,    'de'),
    (SNIPPET_NAME_SUBSTITUTE_REQUESTED_SUBJECT, 'en'),
    (SNIPPET_NAME_SUBSTITUTE_REQUESTED_SUBJECT, 'de'),
    (SNIPPET_NAME_SUBSTITUTE_ACTIVATED_BODY,    'en'),
    (SNIPPET_NAME_SUBSTITUTE_ACTIVATED_BODY,    'de'),
    (SNIPPET_NAME_SUBSTITUTE_ACTIVATED_SUBJECT, 'en'),
    (SNIPPET_NAME_SUBSTITUTE_ACTIVATED_SUBJECT, 'de'),
    (SNIPPET_NAME_SUBSTITUTE_RETURNED_BODY,     'en'),
    (SNIPPET_NAME_SUBSTITUTE_RETURNED_BODY,     'de'),
    (SNIPPET_NAME_SUBSTITUTE_RETURNED_SUBJECT,  'en'),
    (SNIPPET_NAME_SUBSTITUTE_RETURNED_SUBJECT,  'de'),

    (SNIPPET_NAME_CHECKIN_REMINDER_BODY, 'en'),
    (SNIPPET_NAME_CHECKIN_REMINDER_BODY, 'de'),
    (SNIPPET_NAME_CHECKIN_REMINDER_REMOVAL_BODY, 'en'),
    (SNIPPET_NAME_CHECKIN_REMINDER_REMOVAL_BODY, 'de'),
    (SNIPPET_NAME_CHECKIN_REMINDER_OPEN_END_BODY, 'en'),
    (SNIPPET_NAME_CHECKIN_REMINDER_OPEN_END_BODY, 'de'),
    (SNIPPET_NAME_CHECKIN_REMINDER_SUBJECT, 'en'),
    (SNIPPET_NAME_CHECKIN_REMINDER_SUBJECT, 'de'),
    (SNIPPET_NAME_START_REMINDER_BODY, 'en'),
    (SNIPPET_NAME_START_REMINDER_BODY, 'de'),
    (SNIPPET_NAME_START_REMINDER_SUBJECT, 'en'),
    (SNIPPET_NAME_START_REMINDER_SUBJECT, 'de'),
    (SNIPPET_NAME_TMT2_VETO_OPEN_BODY, 'en'),
    (SNIPPET_NAME_TMT2_VETO_OPEN_BODY, 'de'),
    (SNIPPET_NAME_TMT2_VETO_OPEN_SUBJECT, 'en'),
    (SNIPPET_NAME_TMT2_VETO_OPEN_SUBJECT, 'de'),
    (SNIPPET_NAME_TMT2_CONFIRM_READY_BODY, 'en'),
    (SNIPPET_NAME_TMT2_CONFIRM_READY_BODY, 'de'),
    (SNIPPET_NAME_TMT2_CONFIRM_READY_SUBJECT, 'en'),
    (SNIPPET_NAME_TMT2_CONFIRM_READY_SUBJECT, 'de'),
    (SNIPPET_NAME_TMT2_SERVER_READY_BODY, 'en'),
    (SNIPPET_NAME_TMT2_SERVER_READY_BODY, 'de'),
    (SNIPPET_NAME_TMT2_SERVER_READY_SUBJECT, 'en'),
    (SNIPPET_NAME_TMT2_SERVER_READY_SUBJECT, 'de'),
    (SNIPPET_NAME_TMT2_ORGA_NEEDED_BODY, 'en'),
    (SNIPPET_NAME_TMT2_ORGA_NEEDED_BODY, 'de'),
    (SNIPPET_NAME_TMT2_ORGA_NEEDED_SUBJECT, 'en'),
    (SNIPPET_NAME_TMT2_ORGA_NEEDED_SUBJECT, 'de'),
)
# fmt: on


def _find_missing_snippets(
    brand: Brand,
    pairs: tuple[tuple[str, str], ...] = _REQUIRED_SNIPPET_PAIRS,
) -> list[tuple[str, str]]:
    """Return the `(snippet_name, language_code)` pairs, out of `pairs`,
    that don't yet exist for the brand.

    Fetches every snippet the brand's scope currently has in a single
    call instead of one lookup per pair (20 pairs otherwise means 20
    queries on every admin overview render).
    """
    scope = SnippetScope.for_brand(brand.id)
    existing_snippets = (
        snippet_service.get_snippets_for_scope_with_current_versions(scope)
    )
    existing_pairs = {
        (snippet.name, snippet.language_code)
        for snippet in existing_snippets
    }
    return [pair for pair in pairs if pair not in existing_pairs]


def _create_missing_snippets(
    brand: Brand,
    creator: User,
    contents_by_pair: dict[tuple[str, str], str],
) -> bool:
    """Create whichever of the given snippets don't exist yet.

    Never overwrites or re-versions an existing snippet, so any text an
    admin has already edited is preserved. If two setup requests race
    on the same pair, the loser's `IntegrityError` (the snippets table
    has a unique constraint on scope/name/language) is treated as the
    pair already having been created only once a recheck confirms it
    now exists. Any other cause of the same exception (e.g. a missing
    language row violating a FK) is not a race and re-raises, so a real
    config error surfaces loudly instead of being logged and swallowed.
    Returns whether this call itself created any snippet.
    """
    scope = SnippetScope.for_brand(brand.id)
    missing = _find_missing_snippets(brand, tuple(contents_by_pair))

    created_any = False
    for name, language_code in missing:
        try:
            snippet_service.create_snippet(
                scope,
                name,
                language_code,
                creator,
                contents_by_pair[(name, language_code)],
            )
            created_any = True
        except IntegrityError:
            db.session.rollback()
            already_created = (
                snippet_service.find_current_version_of_snippet_with_name(
                    scope, name, language_code
                )
                is not None
            )
            if already_created:
                log.info(
                    'Snippet was already created by a concurrent setup, '
                    'skipping',
                    brand_id=str(brand.id),
                    snippet_name=name,
                    language_code=language_code,
                )
            else:
                log.error(
                    'Snippet creation failed and the pair is still '
                    'missing',
                    brand_id=str(brand.id),
                    snippet_name=name,
                    language_code=language_code,
                )
                raise

    return created_any


def create_match_ready_email_snippets(
    brand: Brand,
    creator: User,
) -> bool:
    """Idempotently create default email snippets for the match-ready,
    opponent-ready, FFA-lobby, waitlist, team, substitution, reminder and
    automatic match notifications.

    Returns True if snippets were created, False if they already exist.
    """
    contents_by_pair = {
        (SNIPPET_NAME_BODY, 'en'): (
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\U0001f3c1 MATCH READY\n'
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\n'
            'Your match in {tournament_name} is ready.\n'
            '\n'
            'Round: {match_round}\n'
            '\n'
            '\U0001f464 Opponent: {opponent_name}\n'
            '\U0001fa91 Your seat: {your_seat}\n'
            '\U0001f4cd Opponent\'s seat: {opponent_seat}\n'
            '\n'
            'Coordinate with your opponent and contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_BODY, 'de'): (
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\U0001f3c1 MATCH BEREIT\n'
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\n'
            'Dein Match in {tournament_name} ist jetzt bereit.\n'
            '\n'
            'Runde: {match_round}\n'
            '\n'
            '\U0001f464 Gegner: {opponent_name}\n'
            '\U0001fa91 Dein Platz: {your_seat}\n'
            '\U0001f4cd Platz deines Gegners: {opponent_seat}\n'
            '\n'
            'Stimme dich mit deinem Gegner ab und wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_SUBJECT, 'en'): (
            '[{tournament_name}] Your match (round {match_round}) is ready! \U0001f3c1'
        ),
        (SNIPPET_NAME_SUBJECT, 'de'): (
            '[{tournament_name}] Dein Match (Runde {match_round}) ist bereit! \U0001f3c1'
        ),
        (SNIPPET_NAME_OPPONENT_READY_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f514 OPPONENT READY\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Your opponent in {tournament_name} is ready and waiting for you.\n'
            '\n'
            'Round: {match_round}\n'
            '\n'
            '\U0001f464 Opponent: {opponent_name}\n'
            '\U0001fa91 Your seat: {your_seat}\n'
            "\U0001f4cd Opponent's seat: {opponent_seat}\n"
            '\n'
            'Please get ready too and contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_OPPONENT_READY_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f514 GEGNER BEREIT\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Dein Gegner in {tournament_name} ist bereit und wartet auf dich.\n'
            '\n'
            'Runde: {match_round}\n'
            '\n'
            '\U0001f464 Gegner: {opponent_name}\n'
            '\U0001fa91 Dein Platz: {your_seat}\n'
            '\U0001f4cd Platz deines Gegners: {opponent_seat}\n'
            '\n'
            'Mach dich bitte ebenfalls bereit und wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_OPPONENT_READY_SUBJECT, 'en'): (
            '[{tournament_name}] Your opponent is ready (round {match_round})'
        ),
        (SNIPPET_NAME_OPPONENT_READY_SUBJECT, 'de'): (
            '[{tournament_name}] Dein Gegner ist bereit (Runde {match_round})'
        ),
        (SNIPPET_NAME_FFA_LOBBY_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f3ae LOBBY READY\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Your lobby in {tournament_name} is ready.\n'
            '\n'
            'Round: {match_round}\n'
            'Players in the lobby: {member_count}\n'
            '\n'
            '\U0001f464 The other players:\n'
            '{lobby_members}\n'
            '\n'
            '\U0001fa91 Your seat: {your_seat}\n'
            '\n'
            'Contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_FFA_LOBBY_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f3ae LOBBY BEREIT\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Deine Lobby in {tournament_name} ist jetzt bereit.\n'
            '\n'
            'Runde: {match_round}\n'
            'Spieler in der Lobby: {member_count}\n'
            '\n'
            '\U0001f464 Die anderen Spieler:\n'
            '{lobby_members}\n'
            '\n'
            '\U0001fa91 Dein Platz: {your_seat}\n'
            '\n'
            'Wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_FFA_LOBBY_SUBJECT, 'en'): (
            '[{tournament_name}] Your lobby is ready (round {match_round})'
        ),
        (SNIPPET_NAME_FFA_LOBBY_SUBJECT, 'de'): (
            '[{tournament_name}] Deine Lobby ist bereit (Runde {match_round})'
        ),
        (SNIPPET_NAME_WAITLIST_PROMOTED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f389 YOU ARE IN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'A slot became free in {tournament_name} and you moved up from '
            'the waitlist. You are now registered as a participant.\n'
            '\n'
            'Check the tournament page for the next steps and contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_WAITLIST_PROMOTED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f389 DU BIST DABEI\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Im Turnier {tournament_name} ist ein Platz frei geworden und '
            'du bist von der Warteliste nachgerückt. Du bist jetzt als '
            'Teilnehmer angemeldet.\n'
            '\n'
            'Die nächsten Schritte findest du auf der Turnierseite. Wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_WAITLIST_PROMOTED_SUBJECT, 'en'): (
            '[{tournament_name}] You moved up from the waitlist! \U0001f389'
        ),
        (SNIPPET_NAME_WAITLIST_PROMOTED_SUBJECT, 'de'): (
            '[{tournament_name}] Du bist von der Warteliste nachgerückt! \U0001f389'
        ),
        (SNIPPET_NAME_WAITLIST_SKIPPED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f3 STILL ON THE WAITLIST\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'A slot is available in {tournament_name}, but we could not '
            'move you up from the waitlist.\n'
            '\n'
            'Reason: {reason}\n'
            '\n'
            'Your entry stays on the waitlist. Once the problem is resolved, you can move up the next time a slot is available. Contact the tournament staff if you have any questions.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_WAITLIST_SKIPPED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f3 WEITERHIN AUF DER WARTELISTE\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Im Turnier {tournament_name} ist ein Platz verfügbar, wir '
            'konnten dich aber nicht von der Warteliste nachrücken '
            'lassen.\n'
            '\n'
            'Grund: {reason}\n'
            '\n'
            'Dein Eintrag bleibt auf der Warteliste. Sobald das Problem behoben ist, kannst du beim nächsten freien Platz nachrücken. Bei Fragen wende dich an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_WAITLIST_SKIPPED_SUBJECT, 'en'): (
            '[{tournament_name}] We could not move you up from the waitlist'
        ),
        (SNIPPET_NAME_WAITLIST_SKIPPED_SUBJECT, 'de'): (
            '[{tournament_name}] Wir konnten dich nicht von der Warteliste nachrücken lassen'
        ),
        (SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f389 YOUR TEAM IS IN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'A place became free in {tournament_name} and your team '
            '{team_name} moved up from the waitlist. The team is now '
            'registered.\n'
            '\n'
            'Check the tournament page for the next steps and contact the '
            'tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_SUBJECT, 'en'): (
            '[{tournament_name}] Your team {team_name} moved up from the waitlist! \U0001f389'
        ),
        (SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f389 DEIN TEAM IST DABEI\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Im Turnier {tournament_name} ist ein Platz frei geworden und '
            'dein Team {team_name} ist von der Warteliste nachgerückt. Das '
            'Team ist jetzt angemeldet.\n'
            '\n'
            'Die nächsten Schritte findest du auf der Turnierseite. Wende '
            'dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TEAM_WAITLIST_PROMOTED_SUBJECT, 'de'): (
            '[{tournament_name}] Dein Team {team_name} ist von der Warteliste nachgerückt! \U0001f389'
        ),
        (SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f3 STILL ON THE WAITLIST\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'A place is available in {tournament_name}, but we could not '
            'move your team {team_name} up from the waitlist.\n'
            '\n'
            'Reason: {reason}\n'
            '\n'
            'Your team keeps its place on the waitlist. Once the problem is '
            'resolved, it can move up the next time a place is available. '
            'Contact the tournament staff if you have any questions.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_SUBJECT, 'en'): (
            '[{tournament_name}] We could not move your team {team_name} up from the waitlist'
        ),
        (SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f3 WEITERHIN AUF DER WARTELISTE\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Im Turnier {tournament_name} ist ein Platz verfügbar, wir '
            'konnten dein Team {team_name} aber nicht von der Warteliste '
            'nachrücken lassen.\n'
            '\n'
            'Grund: {reason}\n'
            '\n'
            'Dein Team behält seinen Platz auf der Warteliste. Sobald das '
            'Problem behoben ist, kann es beim nächsten freien Platz '
            'nachrücken. Bei Fragen wende dich an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TEAM_WAITLIST_SKIPPED_SUBJECT, 'de'): (
            '[{tournament_name}] Wir konnten dein Team {team_name} nicht nachrücken lassen'
        ),
        (SNIPPET_NAME_TEAM_INVITATION_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f4e8 TEAM INVITATION\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Team {team_name} in {tournament_name} invites you to join.\n'
            '\n'
            'Open the tournament page to accept or decline. Nothing changes '
            'until you accept. Contact the tournament staff if you have any '
            'questions.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TEAM_INVITATION_SUBJECT, 'en'): (
            '[{tournament_name}] Team {team_name} invites you'
        ),
        (SNIPPET_NAME_TEAM_INVITATION_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f4e8 EINLADUNG INS TEAM\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Das Team {team_name} im Turnier {tournament_name} lädt dich '
            'ein.\n'
            '\n'
            'Auf der Turnierseite kannst du die Einladung annehmen oder '
            'ablehnen. Solange du nicht zusagst, ändert sich nichts. Bei '
            'Fragen wende dich an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TEAM_INVITATION_SUBJECT, 'de'): (
            '[{tournament_name}] Das Team {team_name} lädt dich ein'
        ),
        (SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u2705 INVITATION ACCEPTED\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            '{player_name} accepted your invitation and is now a member of '
            'your team {team_name} in {tournament_name}.\n'
            '\n'
            'Open the tournament page to see the current team. Contact the '
            'tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_SUBJECT, 'en'): (
            '[{tournament_name}] {player_name} joined your team'
        ),
        (SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u2705 EINLADUNG ANGENOMMEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            '{player_name} hat deine Einladung angenommen und gehört jetzt '
            'zu deinem Team {team_name} im Turnier {tournament_name}.\n'
            '\n'
            'Das aktuelle Team siehst du auf der Turnierseite. Wende dich '
            'bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TEAM_INVITATION_ACCEPTED_SUBJECT, 'de'): (
            '[{tournament_name}] {player_name} ist deinem Team beigetreten'
        ),
        (SNIPPET_NAME_SUBSTITUTE_REQUESTED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f64b SUBSTITUTE REQUEST\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Team {team_name} in {tournament_name} asks you to step in '
            'as a substitute for a player who dropped out.\n'
            '\n'
            'Open the tournament page to accept or decline. Nothing changes until you accept. Contact the tournament staff if you have any questions.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_SUBSTITUTE_REQUESTED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f64b ANFRAGE ALS ERSATZSPIELER\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Das Team {team_name} im Turnier {tournament_name} fragt dich '
            'als Ersatzspieler für einen ausgefallenen Spieler an.\n'
            '\n'
            'Auf der Turnierseite kannst du die Anfrage annehmen oder ablehnen. Solange du nicht zusagst, ändert sich nichts. Bei Fragen wende dich an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_SUBSTITUTE_REQUESTED_SUBJECT, 'en'): (
            '[{tournament_name}] You were asked to be a substitute'
        ),
        (SNIPPET_NAME_SUBSTITUTE_REQUESTED_SUBJECT, 'de'): (
            '[{tournament_name}] Du wurdest als Ersatzspieler angefragt'
        ),
        (SNIPPET_NAME_SUBSTITUTE_ACTIVATED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f504 SUBSTITUTION ACTIVE\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'A substitution in team {team_name} in {tournament_name} is '
            'now active: the substitute has taken the place of the '
            'player who dropped out.\n'
            '\n'
            'The substitute plays for the team until the original player is returned. Open the tournament page to see the current team.\n'
            '\n'
            'Contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_SUBSTITUTE_ACTIVATED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f504 EINWECHSLUNG AKTIV\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Eine Einwechslung im Team {team_name} im Turnier '
            '{tournament_name} ist jetzt aktiv: Der Ersatzspieler hat den '
            'Platz des ausgefallenen Spielers übernommen.\n'
            '\n'
            'Der Ersatzspieler spielt für das Team, bis der ursprüngliche Spieler zurückgeholt wird. Das aktuelle Team siehst du auf der Turnierseite.\n'
            '\n'
            'Wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_SUBSTITUTE_ACTIVATED_SUBJECT, 'en'): (
            '[{tournament_name}] A substitution is now active'
        ),
        (SNIPPET_NAME_SUBSTITUTE_ACTIVATED_SUBJECT, 'de'): (
            '[{tournament_name}] Eine Einwechslung ist jetzt aktiv'
        ),
        (SNIPPET_NAME_SUBSTITUTE_RETURNED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f519 ORIGINAL PLAYER BACK\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'The original player of team {team_name} in '
            '{tournament_name} is back. The substitution has ended and '
            'the substitute no longer plays for the team.\n'
            '\n'
            'Open the tournament page to see the current team. Contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_SUBSTITUTE_RETURNED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f519 URSPRÜNGLICHER SPIELER ZURÜCK\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Der ursprüngliche Spieler des Teams {team_name} im Turnier '
            '{tournament_name} ist wieder da. Die Einwechslung ist '
            'beendet, der Ersatzspieler spielt nicht mehr für das Team.\n'
            '\n'
            'Das aktuelle Team siehst du auf der Turnierseite. Wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_SUBSTITUTE_RETURNED_SUBJECT, 'en'): (
            '[{tournament_name}] The original player is back'
        ),
        (SNIPPET_NAME_SUBSTITUTE_RETURNED_SUBJECT, 'de'): (
            '[{tournament_name}] Der ursprüngliche Spieler ist zurück'
        ),
        (SNIPPET_NAME_CHECKIN_REMINDER_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f0 CHECK-IN OPEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'The check-in for {tournament_name} is open.\n'
            '\n'
            'Check-in ends: {checkin_end}\n'
            '\n'
            'Please check in on the tournament page. Contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_CHECKIN_REMINDER_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f0 CHECK-IN OFFEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Der Check-in für {tournament_name} ist offen.\n'
            '\n'
            'Ende des Check-ins: {checkin_end}\n'
            '\n'
            'Bitte checke auf der Turnierseite ein. Wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_CHECKIN_REMINDER_REMOVAL_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f0 CHECK-IN OPEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'The check-in for {tournament_name} is open.\n'
            '\n'
            'Check-in ends: {checkin_end}\n'
            '\n'
            'Players and teams that have not checked in by then are removed from the tournament.\n'
            '\n'
            'Please check in on the tournament page. Contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_CHECKIN_REMINDER_REMOVAL_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f0 CHECK-IN OFFEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Der Check-in für {tournament_name} ist offen.\n'
            '\n'
            'Ende des Check-ins: {checkin_end}\n'
            '\n'
            'Wer bis dahin nicht eingecheckt ist, wird aus dem Turnier entfernt. Das gilt auch für Teams.\n'
            '\n'
            'Bitte checke auf der Turnierseite ein. Wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_CHECKIN_REMINDER_OPEN_END_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f0 CHECK-IN OPEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'The check-in for {tournament_name} is open.\n'
            '\n'
            'Please check in on the tournament page. Contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_CHECKIN_REMINDER_OPEN_END_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\u23f0 CHECK-IN OFFEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Der Check-in für {tournament_name} ist offen.\n'
            '\n'
            'Bitte checke auf der Turnierseite ein. Wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_CHECKIN_REMINDER_SUBJECT, 'en'): (
            '[{tournament_name}] Check in now'
        ),
        (SNIPPET_NAME_CHECKIN_REMINDER_SUBJECT, 'de'): (
            '[{tournament_name}] Jetzt einchecken'
        ),
        (SNIPPET_NAME_START_REMINDER_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f3c1 STARTING SOON\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            '{tournament_name} starts soon.\n'
            '\n'
            'Start: {start_time}\n'
            '\n'
            'Please be ready in time. Contact the tournament staff if you run into any problems.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_START_REMINDER_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\U0001f3c1 GLEICH GEHT ES LOS\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            '{tournament_name} beginnt bald.\n'
            '\n'
            'Start: {start_time}\n'
            '\n'
            'Bitte halte dich rechtzeitig bereit. Wende dich bei Problemen an die Turnier-Orga.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_START_REMINDER_SUBJECT, 'en'): (
            '[{tournament_name}] Starting soon'
        ),
        (SNIPPET_NAME_START_REMINDER_SUBJECT, 'de'): (
            '[{tournament_name}] Gleich geht es los'
        ),
        (SNIPPET_NAME_TMT2_VETO_OPEN_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '🗳️ MAP VETO OPEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'The map veto for your match in {tournament_name} is open.\n'
            '\n'
            'Round: {match_round}\n'
            '👤 Opponent: {opponent_name}\n'
            '🎲 Starting: {starting_name} (drawn by lot)\n'
            '\n'
            'For your first step you have {first_step_minutes} minutes, after that {step_seconds} seconds each. When the time is up, the lot decides.\n'
            '\n'
            'Vote here:\n'
            '{match_url}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TMT2_VETO_OPEN_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '🗳️ MAP-VETO OFFEN\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Das Map-Veto für euer Match in {tournament_name} ist offen.\n'
            '\n'
            'Runde: {match_round}\n'
            '👤 Gegner: {opponent_name}\n'
            '🎲 Es beginnt: {starting_name} (ausgelost)\n'
            '\n'
            'Für euren ersten Schritt habt ihr {first_step_minutes} Minuten, danach jeweils {step_seconds} Sekunden. Läuft die Zeit ab, entscheidet das Los.\n'
            '\n'
            'Hier abstimmen:\n'
            '{match_url}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TMT2_VETO_OPEN_SUBJECT, 'en'): (
            '[{tournament_name}] The map veto is open (round {match_round})'
        ),
        (SNIPPET_NAME_TMT2_VETO_OPEN_SUBJECT, 'de'): (
            '[{tournament_name}] Das Map-Veto ist offen (Runde {match_round})'
        ),
        (SNIPPET_NAME_TMT2_CONFIRM_READY_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '✅ MAPS ARE SET\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'The maps for your match in {tournament_name} are set.\n'
            '\n'
            '🗺️ Maps:\n'
            '{map_list}\n'
            '👤 Opponent: {opponent_name}\n'
            '\n'
            'Confirm that you are ready as soon as everyone is seated. The server comes only when both sides are ready.\n'
            '\n'
            'Confirm here:\n'
            '{match_url}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TMT2_CONFIRM_READY_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '✅ MAPS STEHEN FEST\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Die Maps für euer Match in {tournament_name} stehen fest.\n'
            '\n'
            '🗺️ Maps:\n'
            '{map_list}\n'
            '👤 Gegner: {opponent_name}\n'
            '\n'
            'Meldet euch bereit, sobald alle am Platz sitzen. Der Server kommt erst, wenn beide Teams bereit sind.\n'
            '\n'
            'Hier bereit melden:\n'
            '{match_url}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TMT2_CONFIRM_READY_SUBJECT, 'en'): (
            '[{tournament_name}] The maps are set, please confirm that you are ready (round {match_round})'
        ),
        (SNIPPET_NAME_TMT2_CONFIRM_READY_SUBJECT, 'de'): (
            '[{tournament_name}] Maps stehen fest, bitte bereit melden (Runde {match_round})'
        ),
        (SNIPPET_NAME_TMT2_SERVER_READY_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '🎮 SERVER READY\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'The server for your match in {tournament_name} is ready.\n'
            '\n'
            'Round: {match_round}\n'
            '👤 Opponent: {opponent_name}\n'
            '🗺️ First map: {first_map}\n'
            '\n'
            'All lines to copy are on the match page:\n'
            '{match_url}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TMT2_SERVER_READY_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '🎮 SERVER BEREIT\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Der Server für euer Match in {tournament_name} ist bereit.\n'
            '\n'
            'Runde: {match_round}\n'
            '👤 Gegner: {opponent_name}\n'
            '🗺️ Erste Map: {first_map}\n'
            '\n'
            'Alle Zeilen zum Kopieren stehen auf der Match-Seite:\n'
            '{match_url}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TMT2_SERVER_READY_SUBJECT, 'en'): (
            '[{tournament_name}] Your server is ready (round {match_round})'
        ),
        (SNIPPET_NAME_TMT2_SERVER_READY_SUBJECT, 'de'): (
            '[{tournament_name}] Euer Server ist bereit (Runde {match_round})'
        ),
        (SNIPPET_NAME_TMT2_ORGA_NEEDED_BODY, 'en'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '⚠️ MATCH NEEDS THE ORGA\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'A match in {tournament_name} does not continue by itself.\n'
            '\n'
            'Round: {match_round}\n'
            '👥 {name_a} vs. {name_b}\n'
            'Reason: {problem}\n'
            '\n'
            'Decide here:\n'
            '{match_url}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TMT2_ORGA_NEEDED_BODY, 'de'): (
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '⚠️ PARTIE BRAUCHT DIE ORGA\n'
            '━━━━━━━━━━━━━━━━━━━━━━\n'
            '\n'
            'Eine Partie in {tournament_name} läuft nicht von selbst weiter.\n'
            '\n'
            'Runde: {match_round}\n'
            '👥 {name_a} gegen {name_b}\n'
            'Grund: {problem}\n'
            '\n'
            'Hier entscheiden:\n'
            '{match_url}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_TMT2_ORGA_NEEDED_SUBJECT, 'en'): (
            '[{tournament_name}] A match needs you (round {match_round})'
        ),
        (SNIPPET_NAME_TMT2_ORGA_NEEDED_SUBJECT, 'de'): (
            '[{tournament_name}] Eine Partie braucht dich (Runde {match_round})'
        ),
    }

    return _create_missing_snippets(brand, creator, contents_by_pair)


def create_tournament_request_email_snippets(
    brand: Brand,
    creator: User,
) -> bool:
    """Idempotently create default email snippets for tournament-request
    accept/reject decisions.

    Returns True if snippets were created, False if they already exist.
    """
    contents_by_pair = {
        (SNIPPET_NAME_REQUEST_ACCEPTED_BODY, 'en'): (
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\U0001f389 TOURNAMENT REQUEST ACCEPTED\n'
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\n'
            'Your tournament request "{request_name}" has been accepted.\n'
            '\n'
            'The admin team will now set up the tournament. You can follow '
            'its status on the "My tournament requests" page.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_REQUEST_ACCEPTED_BODY, 'de'): (
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\U0001f389 TURNIERANFRAGE ANGENOMMEN\n'
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\n'
            'Deine Turnieranfrage "{request_name}" wurde angenommen.\n'
            '\n'
            'Das Admin-Team richtet das Turnier nun ein. Den Status kannst '
            'du auf der Seite "Meine Turnieranfragen" verfolgen.\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_REQUEST_ACCEPTED_SUBJECT, 'en'): (
            '[{request_name}] Your tournament request was accepted! \U0001f389'
        ),
        (SNIPPET_NAME_REQUEST_ACCEPTED_SUBJECT, 'de'): (
            '[{request_name}] Deine Turnieranfrage wurde angenommen! \U0001f389'
        ),
        (SNIPPET_NAME_REQUEST_REJECTED_BODY, 'en'): (
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            'TOURNAMENT REQUEST REJECTED\n'
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\n'
            'Your tournament request "{request_name}" has been rejected.\n'
            '\n'
            'Reason: {reason}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_REQUEST_REJECTED_BODY, 'de'): (
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            'TURNIERANFRAGE ABGELEHNT\n'
            '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n'
            '\n'
            'Deine Turnieranfrage "{request_name}" wurde abgelehnt.\n'
            '\n'
            'Grund: {reason}\n'
            '\n'
            '{footer}'
        ),
        (SNIPPET_NAME_REQUEST_REJECTED_SUBJECT, 'en'): (
            '[{request_name}] Your tournament request was rejected'
        ),
        (SNIPPET_NAME_REQUEST_REJECTED_SUBJECT, 'de'): (
            '[{request_name}] Deine Turnieranfrage wurde abgelehnt'
        ),
    }

    return _create_missing_snippets(brand, creator, contents_by_pair)


def email_templates_exist(brand: Brand) -> bool:
    """Check whether every required tournament-notification email
    snippet -- match-ready, opponent-ready, FFA-lobby, waitlist, team,
    substitution, reminder and request-decision, en and de -- exists for the
    brand. A single missing pair makes this False.
    """
    return not _find_missing_snippets(brand)
