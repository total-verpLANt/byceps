"""
byceps.services.lan_tournament.tournament_load_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

How many tournaments the players of a party are in, and the warning
thresholds of the load overview.
"""

from collections import Counter, defaultdict
from datetime import datetime
import logging

from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_domain_service as domain_service,
    tournament_elimination_domain_service as elimination_domain,
    tournament_elimination_service,
    tournament_load_repository,
    tournament_repository,
)
from .models.contestant_type import ContestantType
from .models.tournament import Tournament, TournamentID
from .models.tournament_load import PartyLoadThresholds, PlayerLoad
from .models.tournament_match import TournamentMatch, TournamentMatchID
from .models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
)
from .models.tournament_status import TournamentStatus
from .tournament_dashboard_settings_service import _usable_version
from .tournament_elimination_domain_service import OutReason
from .tournament_load_repository import LoadParticipation


DEFAULT_YELLOW_COUNT = 3
DEFAULT_RED_COUNT = 5
MAX_THRESHOLD_COUNT = 100

INVALID_YELLOW_COUNT_ERROR = (
    'The yellow threshold must be a whole number from 1 to 100.'
)
INVALID_RED_COUNT_ERROR = (
    'The red threshold must be a whole number from 1 to 100.'
)
INVALID_COUNT_ORDER_ERROR = 'Red must be greater than yellow.'
LOAD_THRESHOLDS_STALE_ERROR = 'load_thresholds_stale'

_ACTIVE_STATUSES = frozenset(
    {
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
    }
)

logger = logging.getLogger(__name__)


def get_load(party_id: PartyID) -> list[PlayerLoad]:
    """Return the load of every player of the party, in three queries.

    Draft tournaments do not count. A registration is active while its
    tournament is open, closed, running or paused and the player is not
    eliminated; every other registration is finished.
    """
    participations = [
        p
        for p in tournament_load_repository.get_participations(party_id)
        if p.tournament.tournament_status not in (None, TournamentStatus.DRAFT)
    ]
    if not participations:
        return []

    matches, sides, active_team_ids = (
        tournament_repository.get_matches_and_sides_for_party(party_id)
    )
    decisions = tournament_load_repository.get_ffa_decision_orders(party_id)

    by_tournament: dict[TournamentID, list[LoadParticipation]] = defaultdict(
        list
    )
    for participation in participations:
        by_tournament[participation.tournament.id].append(participation)

    by_user: dict[UserID, list[tuple[Tournament, bool, int]]] = defaultdict(
        list
    )
    for tournament_id, rows in by_tournament.items():
        for user_id, entry in _entries(
            rows,
            [m for m in matches if m.tournament_id == tournament_id],
            sides,
            active_team_ids,
            decisions.get(tournament_id, {}),
        ):
            by_user[user_id].append(entry)

    screen_names = {
        p.participant.user_id: p.screen_name for p in participations
    }
    loads = [
        _player_load(user_id, screen_names[user_id], entries)
        for user_id, entries in by_user.items()
    ]
    loads.sort(key=lambda p: ((p.screen_name or '').casefold(), str(p.user_id)))
    return loads


def _entries(
    rows: list[LoadParticipation],
    matches: list[TournamentMatch],
    sides: dict[TournamentMatchID, list[TournamentMatchToContestant]],
    active_team_ids: frozenset[str],
    decisions: dict[str, tuple[tuple[str, ...], ...]],
):
    """Yield `(user_id, (tournament, is_active, open_matches))` for the
    participations of one tournament.
    """
    tournament = rows[0].tournament
    running = tournament.tournament_status in _ACTIVE_STATUSES
    is_team = (
        domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )

    def key_of(participation: LoadParticipation) -> str | None:
        participant = participation.participant
        if not is_team:
            return str(participant.id)
        team_id = participant.team_id
        return None if team_id is None else str(team_id)

    out_states: dict[str, OutReason] = {}
    open_matches: Counter[str] = Counter()
    if running:
        keys = {key for key in map(key_of, rows) if key is not None}
        out_states = tournament_elimination_service.judge_contestants(
            tournament,
            keys,
            matches,
            sides,
            active_ids=keys | active_team_ids if is_team else keys,
            decisions=decisions,
        )
        for match in matches:
            if match.confirmed_by is not None:
                continue
            taken = [
                domain_service.contestant_id(c)
                for c in sides.get(match.id, [])
                if c.participant_id is not None or c.team_id is not None
            ]
            if len(taken) > 1:
                open_matches.update(taken)

    for row in rows:
        key = key_of(row)
        contestant_out = (
            OutReason.NOT_OUT
            if key is None
            else out_states.get(key, OutReason.NOT_OUT)
        )
        is_active = running and (
            elimination_domain.participant_out_reason(
                tournament, row.participant, contestant_out
            )
            is OutReason.NOT_OUT
        )
        yield (
            row.participant.user_id,
            (
                tournament,
                is_active,
                open_matches[key] if is_active and key is not None else 0,
            ),
        )


def _player_load(
    user_id: UserID,
    screen_name: str | None,
    entries: list[tuple[Tournament, bool, int]],
) -> PlayerLoad:
    active = sorted(
        (t for t, is_active, _ in entries if is_active),
        key=lambda t: (t.position, t.name.casefold(), str(t.id)),
    )
    return PlayerLoad(
        user_id=user_id,
        screen_name=screen_name,
        registered=len(entries),
        active=len(active),
        finished=len(entries) - len(active),
        open_matches=sum(count for _, _, count in entries),
        active_tournament_names=tuple(t.name for t in active),
    )


# -------------------------------------------------------------------- #
# thresholds
# -------------------------------------------------------------------- #


def get_party_load_thresholds(
    party_id: PartyID,
) -> PartyLoadThresholds | None:
    """Return the party override, or `None` if there is none."""
    return tournament_load_repository.find_party_load_thresholds(party_id)


def get_effective_load_thresholds(party_id: PartyID) -> tuple[int, int]:
    """Return the `(yellow, red)` counts that apply to the party."""
    override = get_party_load_thresholds(party_id)
    if override is None:
        return DEFAULT_YELLOW_COUNT, DEFAULT_RED_COUNT

    return override.yellow_count, override.red_count


def set_party_load_thresholds(
    party_id: PartyID,
    *,
    yellow_count: int,
    red_count: int,
    expected_revision: int,
    expected_updated_at: datetime | None,
    initiator_id: UserID,
) -> Result[PartyLoadThresholds, str]:
    """Store the override of the party if it is still the one that was read.

    The override is identified by its revision and its `updated_at`, as
    a reset and a new save restart the revision. Both are 0 and `None`
    if the party has no override yet.
    """
    validated = _validate_counts(yellow_count, red_count)
    if validated.is_err():
        return Err(validated.unwrap_err())

    expected_version = _usable_version(expected_revision, expected_updated_at)
    if expected_version is None:
        return Err(LOAD_THRESHOLDS_STALE_ERROR)

    old = get_party_load_thresholds(party_id)
    if _version_of(old) != expected_version:
        return Err(LOAD_THRESHOLDS_STALE_ERROR)

    try:
        saved = tournament_load_repository.set_party_load_thresholds_flush(
            party_id,
            yellow_count=yellow_count,
            red_count=red_count,
            expected_revision=expected_revision,
            expected_updated_at=None if old is None else old.updated_at,
            updated_at=tournament_repository.get_operation_time(),
            updated_by=initiator_id,
        )
        if saved is None:
            tournament_repository.rollback_session()
            return Err(LOAD_THRESHOLDS_STALE_ERROR)

        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    logger.info(
        'Load thresholds of party %r set by %s: old %s, new %d/%d'
        ' (revision %d).',
        party_id,
        initiator_id,
        _describe(old),
        yellow_count,
        red_count,
        saved.revision,
    )

    return Ok(saved)


def reset_party_load_thresholds(
    party_id: PartyID,
    *,
    expected_revision: int,
    expected_updated_at: datetime | None,
    initiator_id: UserID,
) -> Result[None, str]:
    """Remove the override of the party if it is still the one that was read.

    The default applies afterwards. A party without an override, with
    revision 0 and `updated_at` `None`, is already reset.
    """
    expected_version = _usable_version(expected_revision, expected_updated_at)
    if expected_version is None:
        return Err(LOAD_THRESHOLDS_STALE_ERROR)

    old = get_party_load_thresholds(party_id)
    if _version_of(old) != expected_version:
        return Err(LOAD_THRESHOLDS_STALE_ERROR)

    if old is None:
        return Ok(None)

    try:
        deleted = tournament_load_repository.delete_party_load_thresholds_flush(
            party_id,
            expected_revision=expected_revision,
            expected_updated_at=old.updated_at,
        )
        if not deleted:
            tournament_repository.rollback_session()
            return Err(LOAD_THRESHOLDS_STALE_ERROR)

        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    logger.info(
        'Load thresholds of party %r reset by %s: old %s.',
        party_id,
        initiator_id,
        _describe(old),
    )

    return Ok(None)


def _validate_counts(yellow_count: int, red_count: int) -> Result[None, str]:
    def in_range(value: int) -> bool:
        return type(value) is int and 1 <= value <= MAX_THRESHOLD_COUNT

    if not in_range(yellow_count):
        return Err(INVALID_YELLOW_COUNT_ERROR)

    if not in_range(red_count):
        return Err(INVALID_RED_COUNT_ERROR)

    if yellow_count >= red_count:
        return Err(INVALID_COUNT_ORDER_ERROR)

    return Ok(None)


def _version_of(
    thresholds: PartyLoadThresholds | None,
) -> tuple[int, datetime | None]:
    if thresholds is None:
        return (0, None)

    return (thresholds.revision, thresholds.updated_at)


def _describe(thresholds: PartyLoadThresholds | None) -> str:
    if thresholds is None:
        return 'default'

    return f'{thresholds.yellow_count}/{thresholds.red_count}'
