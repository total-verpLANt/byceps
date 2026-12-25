"""
byceps.services.lan_tournament.tournament_schedule_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Plan the automatic actions of a tournament and run the due ones.

The table is the plan; a queued job only says "look now".
"""

from datetime import datetime, timedelta, UTC
import logging

from sqlalchemy.exc import SQLAlchemyError

from byceps.byceps_app import get_current_byceps_app
from byceps.services.user.models import UserID
from byceps.util import jobqueue

from . import (
    tournament_checkin_service,
    tournament_coin_history_service,
    tournament_log_service,
    tournament_notification_service,
    tournament_repository,
    tournament_schedule_domain_service as schedule_domain,
    tournament_schedule_repository as schedule_repository,
)
from .models.scheduled_action import ScheduledAction, ScheduledActionKind
from .models.tournament import Tournament, TournamentID
from .models.tournament_details import NoShowRule
from .models.tournament_status import TournamentStatus


log = logging.getLogger(__name__)

# How long a failed action waits until the next try.
RETRY_DELAY = timedelta(minutes=1)

# How long an action may be overdue before its job counts as lost.
LOST_JOB_GRACE = timedelta(minutes=2)

# Has no expiry: if it is missing, Redis lost its data and so the jobs.
QUEUED_FLAG_KEY = 'lan_tournament:schedule:queued'
OVERDUE_CHECK_KEY = 'lan_tournament:schedule:overdue-check'
OVERDUE_CHECK_SECONDS = 60

LOG_EVENT = 'scheduled-action-run'

OUTCOME_DONE = 'done'
OUTCOME_SKIPPED_STATUS = 'skipped_status'
OUTCOME_SKIPPED_MATCHES = 'skipped_matches'
OUTCOME_SKIPPED_LATE = 'skipped_late'
OUTCOME_ORGA_DECIDES = 'orga_decides'
OUTCOME_REFUSED = 'refused'
OUTCOME_PARTLY_FAILED = 'partly_failed'

_EPOCH = datetime.min.replace(tzinfo=UTC)

_PRE_START_STATUSES = frozenset(
    {TournamentStatus.REGISTRATION_OPEN, TournamentStatus.REGISTRATION_CLOSED}
)
_PLANNING_STATUSES = _PRE_START_STATUSES | {None, TournamentStatus.DRAFT}


def plans_actions(tournament: Tournament, now: datetime) -> bool:
    """Tell if a new tournament gets planned actions."""
    return tournament.tournament_status in _PLANNING_STATUSES and bool(
        schedule_domain.planned_actions(
            tournament.details, tournament.start_time, now
        )
    )


def has_configured_times(tournament: Tournament) -> bool:
    """Tell if any time is set up, also a past one.

    Only such a tournament can have open actions.
    """
    return bool(_configured_times(tournament))


def sync_flush(tournament: Tournament, now: datetime) -> None:
    """Make the open actions match the times of the tournament.

    Flush only: the caller holds the tournament lock (or has just
    created the tournament), commits, then calls `enqueue_next`.

    An action whose time did not change stays, also when overdue. A
    changed time moves or drops it. From the start on, nothing new is
    planned.
    """
    configured = _configured_times(tournament)
    open_actions = {
        action.kind: action
        for action in schedule_repository.get_open_actions(tournament.id)
    }
    may_plan = tournament.tournament_status in _PLANNING_STATUSES

    for kind in ScheduledActionKind:
        due_at = configured.get(kind)
        action = open_actions.get(kind)
        if action is not None and action.due_at == due_at:
            continue

        # A time that ran already is not planned again, even if this
        # host's clock still sees it ahead.
        new_due_at = None
        if (
            due_at is not None
            and due_at > now
            and not schedule_repository.has_finished_action(
                tournament.id, kind, due_at
            )
        ):
            new_due_at = due_at

        if action is None:
            if new_due_at is not None and may_plan:
                schedule_repository.insert_action_flush(
                    tournament.id, kind, new_due_at
                )
        elif new_due_at is not None:
            schedule_repository.set_due_at_flush(action.id, new_due_at)
        else:
            schedule_repository.delete_action_flush(action.id)


def enqueue_next(tournament_id: TournamentID) -> None:
    """Queue a run at the time of the next open action.

    Call it after the commit. An overdue action is tried again after
    `RETRY_DELAY`, not at once. Never raises.
    """
    try:
        actions = schedule_repository.get_open_actions(tournament_id)
        if not actions:
            return

        now = _now()
        # The scheduler counts whole seconds; round up to not run early.
        run_at = min(
            _ceil_to_second(a.due_at) if a.due_at > now else now + RETRY_DELAY
            for a in actions
        )
        jobqueue.enqueue_at(run_at, run_due, tournament_id)
    except Exception:
        log.exception(
            'Could not queue the scheduled actions of tournament %s',
            tournament_id,
        )


def run_due(tournament_id: TournamentID) -> None:
    """Run the due actions of the tournament in order of their time.

    It commits and rolls back the session, so call it without pending
    changes or row locks. A failed action stays open and does not stop
    the others.
    """
    _run_due_actions(tournament_id)
    enqueue_next(tournament_id)


def run_overdue(tournament_id: TournamentID) -> None:
    """Run the due actions in place of a lost job.

    An action that still fails is left to the next repair, so repeated
    repairs do not add up to more and more jobs.
    """
    if not _has_due_action(tournament_id):
        return

    _run_due_actions(tournament_id)
    if not _has_due_action(tournament_id):
        enqueue_next(tournament_id)


def repair_queue() -> None:
    """Queue the open actions again whose jobs got lost.

    Page views call it. If Redis was emptied, it queues all open actions
    at once. Otherwise it looks for overdue ones, at most once a minute.
    Never raises.
    """
    try:
        redis_client = get_current_byceps_app().redis_client
        if redis_client.set(QUEUED_FLAG_KEY, '1', nx=True):
            ids = schedule_repository.get_tournament_ids_with_open_actions()
            for tournament_id in ids:
                enqueue_next(tournament_id)
        elif redis_client.set(
            OVERDUE_CHECK_KEY, '1', nx=True, ex=OVERDUE_CHECK_SECONDS
        ):
            ids = schedule_repository.get_tournament_ids_with_open_actions(
                due_before=_now() - LOST_JOB_GRACE
            )
            for tournament_id in ids:
                jobqueue.enqueue(run_overdue, tournament_id)
    except Exception as e:
        if isinstance(e, SQLAlchemyError):
            tournament_repository.rollback_session()
        log.exception('Could not repair the queue of scheduled actions')


def _has_due_action(tournament_id: TournamentID) -> bool:
    now = _now()
    return any(
        action.due_at <= now
        for action in schedule_repository.get_open_actions(tournament_id)
    )


def _run_due_actions(tournament_id: TournamentID) -> None:
    with schedule_repository.tournament_run_lock(tournament_id):
        tried = set()
        while True:
            now = _now()
            due = [
                action
                for action in schedule_repository.get_open_actions(
                    tournament_id
                )
                if action.due_at <= now and action.id not in tried
            ]
            if not due:
                break

            action = due[0]
            tried.add(action.id)
            try:
                _run_action(tournament_id, action)
            except Exception:
                tournament_repository.rollback_session()
                log.exception(
                    'Scheduled action %s of tournament %s failed',
                    action.kind.name,
                    tournament_id,
                )

    tournament_coin_history_service.record_all()


def remind_promoted(
    tournament_id: TournamentID, user_id: UserID, promoted_at: datetime
) -> None:
    """Send the check-in reminder to a player who moved up while the
    check-in is open.

    Without a start time of the check-in nothing is sent. Call it after
    the commit of the promotion. Never raises.
    """
    try:
        tournament = tournament_repository.get_tournament(
            tournament_id, fresh=True
        )
        if (
            not tournament.details.reminders
            or tournament.details.checkin_opens_at is None
            or schedule_domain.checkin_refusal(tournament, _now()) is not None
            or user_id
            not in tournament_notification_service.get_checkin_reminder_recipients(
                tournament_id
            )
            or _reminder_run_covers(tournament_id, promoted_at)
        ):
            return

        tournament_notification_service.send_checkin_reminder_emails(
            tournament_id, [user_id]
        )
    except Exception:
        tournament_repository.rollback_session()
        log.exception(
            'Could not remind promoted user %s of tournament %s',
            user_id,
            tournament_id,
        )


def get_open_actions(tournament_id: TournamentID) -> list[ScheduledAction]:
    """Return the unfinished actions in order of their time."""
    return schedule_repository.get_open_actions(tournament_id)


def get_actions(tournament_id: TournamentID) -> list[ScheduledAction]:
    """Return all actions, also the finished ones."""
    return schedule_repository.get_actions(tournament_id)


def _reminder_run_covers(
    tournament_id: TournamentID, promoted_at: datetime
) -> bool:
    """Tell if the planned check-in reminder mails the promoted player.

    It reads its recipients and finishes under the tournament lock, so a
    run that finished after the promotion saw the player.
    """
    for action in schedule_repository.get_actions(tournament_id):
        if action.kind != ScheduledActionKind.REMIND_CHECKIN:
            continue

        if action.done_at is None:
            # Still to come, unless it is too late to send.
            if _now() - action.due_at <= schedule_domain.REMINDER_GRACE:
                return True
        elif action.outcome == OUTCOME_DONE and action.done_at >= promoted_at:
            return True

    return False


def _now() -> datetime:
    return datetime.now(UTC)


def _ceil_to_second(moment: datetime) -> datetime:
    floored = moment.replace(microsecond=0)
    return floored if floored == moment else floored + timedelta(seconds=1)


def _configured_times(
    tournament: Tournament,
) -> dict[ScheduledActionKind, datetime]:
    """Return the times of all actions that are set up, past ones too."""
    return schedule_domain.planned_actions(
        tournament.details, tournament.start_time, _EPOCH
    )


def _lock_due_action(
    tournament_id: TournamentID, action: ScheduledAction
) -> ScheduledAction | None:
    """Lock tournament and row; `None` if the action changed meanwhile."""
    tournament_repository.lock_tournament_for_update(tournament_id)
    current = schedule_repository.find_action_for_update(action.id)
    if (
        current is None
        or current.done_at is not None
        or current.due_at != action.due_at
    ):
        tournament_repository.rollback_session()
        return None

    return current


def _run_action(tournament_id: TournamentID, action: ScheduledAction) -> None:
    if _lock_due_action(tournament_id, action) is None:
        return

    tournament = tournament_repository.get_tournament(tournament_id, fresh=True)
    match action.kind:
        case ScheduledActionKind.OPEN_REGISTRATION:
            _open_registration(tournament, action)
        case ScheduledActionKind.CLOSE_REGISTRATION:
            _close_registration(tournament, action)
        case ScheduledActionKind.CLOSE_CHECKIN:
            _close_checkin(tournament, action)
        case ScheduledActionKind.REMIND_CHECKIN:
            _remind_checkin(tournament, action)
        case ScheduledActionKind.REMIND_START:
            _remind_start(tournament, action)


def _close(
    tournament_id: TournamentID, action: ScheduledAction, outcome: str
) -> bool:
    """Finish the action with its audit entry and commit."""
    if _lock_due_action(tournament_id, action) is None:
        return False

    schedule_repository.close_action_flush(
        action.id, done_at=_now(), outcome=outcome
    )
    # No initiator: the entry stands for the schedule.
    tournament_log_service.create_log_entry(
        LOG_EVENT,
        tournament_id,
        None,
        data={
            'kind': action.kind.name,
            'due_at': action.due_at.astimezone(UTC).isoformat(),
            'outcome': outcome,
        },
        commit=False,
    )
    tournament_repository.commit_session()

    return True


def _change_status(
    tournament: Tournament,
    action: ScheduledAction,
    target: TournamentStatus,
) -> None:
    # Imported here: the tournament service imports this module.
    from . import tournament_service

    # The lock of this pass is held until the change commits.
    result = tournament_service.change_status(tournament.id, target)
    if result.is_err():
        log.warning(
            'Scheduled status change of tournament %s refused: %s',
            tournament.id,
            result.unwrap_err(),
        )
    _close(
        tournament.id,
        action,
        OUTCOME_DONE if result.is_ok() else OUTCOME_REFUSED,
    )


def _open_registration(tournament: Tournament, action: ScheduledAction) -> None:
    status = tournament.tournament_status
    if status == TournamentStatus.REGISTRATION_OPEN:
        _close(tournament.id, action, OUTCOME_DONE)
        return

    if status != TournamentStatus.DRAFT and not (
        status == TournamentStatus.REGISTRATION_CLOSED
        and not tournament_repository.get_matches_for_tournament(tournament.id)
    ):
        _close(tournament.id, action, OUTCOME_SKIPPED_STATUS)
        return

    # Too late if the closing time passed and no close follows.
    closes_at = _configured_times(tournament).get(
        ScheduledActionKind.CLOSE_REGISTRATION
    )
    if (
        closes_at is not None
        and action.due_at <= closes_at <= _now()
        and not any(
            a.kind == ScheduledActionKind.CLOSE_REGISTRATION
            for a in schedule_repository.get_open_actions(tournament.id)
        )
    ):
        _close(tournament.id, action, OUTCOME_SKIPPED_LATE)
        return

    _change_status(tournament, action, TournamentStatus.REGISTRATION_OPEN)


def _close_registration(
    tournament: Tournament, action: ScheduledAction
) -> None:
    match tournament.tournament_status:
        case TournamentStatus.REGISTRATION_OPEN:
            _change_status(
                tournament, action, TournamentStatus.REGISTRATION_CLOSED
            )
        case TournamentStatus.REGISTRATION_CLOSED:
            _close(tournament.id, action, OUTCOME_DONE)
        case _:
            _close(tournament.id, action, OUTCOME_SKIPPED_STATUS)


def _close_checkin(tournament: Tournament, action: ScheduledAction) -> None:
    if tournament.details.no_show_rule != NoShowRule.REMOVE:
        outcome = OUTCOME_ORGA_DECIDES
    elif tournament.tournament_status not in _PRE_START_STATUSES:
        outcome = OUTCOME_SKIPPED_STATUS
    elif tournament_repository.get_matches_for_tournament(tournament.id):
        outcome = OUTCOME_SKIPPED_MATCHES
    else:
        # Commits per player; a repeat after a crash finds the rest.
        failed = []
        tournament_checkin_service.remove_no_shows(
            tournament.id, action.due_at, failed
        )
        outcome = OUTCOME_PARTLY_FAILED if failed else OUTCOME_DONE

    _close(tournament.id, action, outcome)


def _reminder_skip(
    tournament: Tournament, action: ScheduledAction
) -> str | None:
    if tournament.tournament_status not in _PRE_START_STATUSES:
        return OUTCOME_SKIPPED_STATUS
    if _now() - action.due_at > schedule_domain.REMINDER_GRACE:
        return OUTCOME_SKIPPED_LATE
    return None


def _remind_checkin(tournament: Tournament, action: ScheduledAction) -> None:
    skip = _reminder_skip(tournament, action)
    closes_at = _configured_times(tournament).get(
        ScheduledActionKind.CLOSE_CHECKIN
    )
    if skip is None and closes_at is not None and closes_at <= _now():
        skip = OUTCOME_SKIPPED_LATE
    if skip is not None:
        _close(tournament.id, action, skip)
        return

    # Read before the commit: a failure here leaves the action open.
    # Mail after it: nobody is mailed twice.
    user_ids = tournament_notification_service.get_checkin_reminder_recipients(
        tournament.id
    )
    if _close(tournament.id, action, OUTCOME_DONE):
        tournament_notification_service.send_checkin_reminder_emails(
            tournament.id, user_ids
        )


def _remind_start(tournament: Tournament, action: ScheduledAction) -> None:
    skip = _reminder_skip(tournament, action)
    if skip is not None:
        _close(tournament.id, action, skip)
        return

    user_ids = tournament_notification_service.get_start_reminder_recipients(
        tournament.id
    )
    if _close(tournament.id, action, OUTCOME_DONE):
        tournament_notification_service.send_start_reminder_emails(
            tournament.id, user_ids
        )
