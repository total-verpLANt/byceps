"""Connect lan_tournament signals to notification service."""

from __future__ import annotations

import structlog

from byceps.services.brand import brand_service
from byceps.services.party import party_service

from .models.tmt2 import Tmt2State
from .models.tournament_status import TournamentStatus
from .signals import (
    match_both_ready,
    match_confirmed,
    match_deleted,
    match_ready,
    match_ready_revoked,
    match_unconfirmed,
    participant_promoted,
    substitution_activated,
    substitution_requested,
    substitution_returned,
    team_invitation_accepted,
    team_invitation_sent,
    team_promoted,
    team_promotion_skipped,
    tournament_deleted,
    tournament_request_accepted,
    tournament_request_rejected,
    tournament_status_changed,
    waitlist_promotion_skipped,
)
from . import (
    tournament_invitation_service,
    tournament_lobby_mail_service,
    tournament_notification_service,
    tournament_repository,
    tournament_request_repository,
    tournament_schedule_service,
    tournament_tmt2_reconcile_service,
    tournament_tmt2_repository,
    tournament_tmt2_session_service,
    tournament_waitlist_service,
)

log = structlog.get_logger()


def _on_match_ready(sender, *, event=None) -> None:
    """Leave the recipient work of a ready match to the emitting writer.

    Every emitter reconciles its matches in its own transaction and queues the
    ids after the commit. The one exception, the FFA grand final, has no
    one-versus-one audience, so there is nothing for a catch-up to find.
    """


def _on_tournament_status_changed(sender, *, event=None) -> None:
    """Catch up stuck work on a start or resume.

    `tournament_service.change_status` has already reconciled every match in
    its own transaction and dispatches the ids after the commit. Only the sweep
    for rows a crash or a lost retry left behind is left to do.
    """
    if event is None:
        return
    if event.new_status != TournamentStatus.ONGOING:
        return
    try:
        result = tournament_invitation_service.enqueue_tournament_sweep(
            event.tournament_id,
        )
        if result.is_err():
            log.warning(
                'Invitation catch-up deferred',
                tournament_id=str(event.tournament_id),
                error=result.unwrap_err(),
            )
    except Exception:
        log.warning(
            'Invitation catch-up deferred',
            tournament_id=str(event.tournament_id),
            error='invitation_sweep_failed',
        )
    try:
        tournament_lobby_mail_service.announce_ffa_lobbies(
            event.tournament_id,
        )
    except Exception:
        log.warning(
            'FFA lobby announcement deferred',
            tournament_id=str(event.tournament_id),
        )


def _on_tournament_request_accepted(sender, *, event=None) -> None:
    if event is None:
        return
    try:
        request = tournament_request_repository.find_request(
            event.request_id
        )
        if request is None:
            log.warning(
                'Tournament request not found, skipping accepted email',
                request_id=str(event.request_id),
            )
            return

        party = party_service.get_party(event.party_id)
        brand = brand_service.get_brand(party.brand_id)

        tournament_notification_service.send_request_accepted_email(
            brand, request,
        )
    except Exception:
        log.exception(
            'Failed to send tournament-request-accepted email',
            request_id=str(event.request_id),
        )


def _on_tournament_request_rejected(sender, *, event=None) -> None:
    if event is None:
        return
    try:
        request = tournament_request_repository.find_request(
            event.request_id
        )
        if request is None:
            log.warning(
                'Tournament request not found, skipping rejected email',
                request_id=str(event.request_id),
            )
            return

        party = party_service.get_party(event.party_id)
        brand = brand_service.get_brand(party.brand_id)

        tournament_notification_service.send_request_rejected_email(
            brand, request,
        )
    except Exception:
        log.exception(
            'Failed to send tournament-request-rejected email',
            request_id=str(event.request_id),
        )


def _on_participant_promoted(sender, *, event=None) -> None:
    if event is None:
        return
    tournament_notification_service.send_waitlist_promoted_email(
        event.tournament_id, event.user_id
    )
    tournament_schedule_service.remind_promoted(
        event.tournament_id, event.user_id, event.occurred_at
    )


def _on_waitlist_promotion_skipped(sender, *, event=None) -> None:
    """Mail the skip reason, unless the reason is one nobody is told."""
    if event is None:
        return
    if event.reason in tournament_waitlist_service._INTERNAL_SKIP_REASONS:
        return
    tournament_notification_service.send_waitlist_skipped_email(
        event.tournament_id, event.user_id, event.reason
    )


def _on_team_promoted(sender, *, event=None) -> None:
    if event is None:
        return
    tournament_notification_service.send_team_waitlist_promoted_email(
        event.tournament_id, event.team_id
    )
    try:
        members = tournament_repository.get_participants_for_team(event.team_id)
    except Exception:
        log.exception(
            'Could not remind the promoted team',
            tournament_id=str(event.tournament_id),
            team_id=str(event.team_id),
        )
        return
    for member in members:
        tournament_schedule_service.remind_promoted(
            event.tournament_id, member.user_id, event.occurred_at
        )


def _on_team_promotion_skipped(sender, *, event=None) -> None:
    """Mail the skip reason, unless the reason is one nobody is told."""
    if event is None:
        return
    if event.reason in tournament_waitlist_service._INTERNAL_SKIP_REASONS:
        return
    tournament_notification_service.send_team_waitlist_skipped_email(
        event.tournament_id, event.team_id, event.reason
    )


def _on_team_invitation_sent(sender, *, event=None) -> None:
    """Send the invitation email after a committed invitation."""
    if event is None:
        return
    tournament_notification_service.send_team_invitation_email(
        event.tournament_id, event.team_id, event.user_id
    )


def _on_team_invitation_accepted(sender, *, event=None) -> None:
    """Tell the captain after a committed acceptance."""
    if event is None:
        return
    tournament_notification_service.send_team_invitation_accepted_email(
        event.tournament_id, event.team_id, event.user_id
    )


def _on_substitution_requested(sender, *, event=None) -> None:
    if event is None:
        return
    tournament_notification_service.send_substitute_requested_email(
        event.tournament_id, event.substitution_id
    )


def _on_substitution_activated(sender, *, event=None) -> None:
    if event is None:
        return
    tournament_notification_service.send_substitute_activated_email(
        event.tournament_id, event.substitution_id
    )


def _on_substitution_returned(sender, *, event=None) -> None:
    # The mail says that the substitute no longer plays for the team.
    if event is None or event.substitute_stays:
        return
    tournament_notification_service.send_substitute_returned_email(
        event.tournament_id, event.substitution_id
    )


def _on_match_both_ready(sender, *, event=None) -> None:
    """Open a server session once both sides are ready."""
    if event is None:
        return
    try:
        result = tournament_tmt2_session_service.start_if_ready(event.match_id)
        if result.is_err():
            log.warning(
                'tmt2_start_refused',
                match_id=str(event.match_id),
                error=result.unwrap_err(),
            )
    except Exception as exc:
        _log_tmt2_failure('tmt2_start_failed', event.match_id, exc)


def _on_match_ready_revoked(sender, *, event=None) -> None:
    if event is None:
        return
    tournament_tmt2_session_service.on_revoked(event.match_id, event.side)


def _on_match_confirmed(sender, *, event=None) -> None:
    if event is None:
        return
    try:
        session = tournament_tmt2_repository.find_open_session_for_match(
            event.match_id
        )
    except Exception as exc:
        _log_tmt2_failure('tmt2_on_confirmed_failed', event.match_id, exc)
        return
    if session is None:
        return

    # The reconciler compares a finished result with the entered one. It
    # also gets here while it enters that result itself.
    if session.state == Tmt2State.FINISHED:
        tournament_tmt2_reconcile_service.request_reconcile(session.id)
        return

    tournament_tmt2_session_service.on_match_gone(
        event.match_id, tournament_tmt2_reconcile_service.CLOSED_CONFIRMED
    )


def _on_match_unconfirmed(sender, *, event=None) -> None:
    if event is None:
        return
    tournament_tmt2_session_service.on_match_gone(event.match_id, 'unconfirmed')


def _on_match_deleted(sender, *, event=None) -> None:
    if event is None:
        return
    tournament_tmt2_session_service.on_match_gone(
        event.match_id, tournament_tmt2_reconcile_service.CLOSED_MATCH_GONE
    )


def _on_tournament_status_changed_for_servers(sender, *, event=None) -> None:
    if event is None:
        return
    if event.new_status != TournamentStatus.ONGOING:
        tournament_tmt2_session_service.on_tournament_stopped(
            event.tournament_id, event.new_status, defer_assigned=True
        )
        return

    # A pause may have ended the tick chain.
    try:
        tournament = tournament_repository.find_tournament(event.tournament_id)
    except Exception as exc:
        _log_tmt2_failure('tmt2_on_resume_failed', event.tournament_id, exc)
        return
    if tournament is not None and tournament.details.tmt2_enabled:
        tournament_tmt2_reconcile_service.ensure_tick(tournament.party_id)


def _on_tournament_deleted(sender, *, event=None) -> None:
    if event is None:
        return
    tournament_tmt2_session_service.on_tournament_stopped(
        event.tournament_id, None
    )


def _log_tmt2_failure(name: str, subject_id: object, exc: Exception) -> None:
    tournament_repository.rollback_session()
    # A database error quotes its parameters, among them secrets.
    log.error(name, subject_id=str(subject_id), error=type(exc).__name__)


def enable_match_notifications() -> None:
    """Register signal handlers for match notifications, for
    tournament-request accept/reject decisions, for waitlist promotions,
    for substitutions and for the server connector.

    A declined, rejected or cancelled substitution has no signal and
    sends no mail.
    """
    match_ready.connect(_on_match_ready)
    tournament_status_changed.connect(_on_tournament_status_changed)
    tournament_request_accepted.connect(_on_tournament_request_accepted)
    tournament_request_rejected.connect(_on_tournament_request_rejected)
    participant_promoted.connect(_on_participant_promoted)
    waitlist_promotion_skipped.connect(_on_waitlist_promotion_skipped)
    substitution_requested.connect(_on_substitution_requested)
    substitution_activated.connect(_on_substitution_activated)
    substitution_returned.connect(_on_substitution_returned)
    team_promoted.connect(_on_team_promoted)
    team_promotion_skipped.connect(_on_team_promotion_skipped)
    team_invitation_sent.connect(_on_team_invitation_sent)
    team_invitation_accepted.connect(_on_team_invitation_accepted)
    match_both_ready.connect(_on_match_both_ready)
    match_ready_revoked.connect(_on_match_ready_revoked)
    match_confirmed.connect(_on_match_confirmed)
    match_unconfirmed.connect(_on_match_unconfirmed)
    match_deleted.connect(_on_match_deleted)
    tournament_status_changed.connect(_on_tournament_status_changed_for_servers)
    tournament_deleted.connect(_on_tournament_deleted)
