"""
byceps.services.lan_tournament.models.tournament_details
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import auto, Enum


class SeedingMethod(Enum):
    RANDOM = auto()
    MANUAL = auto()
    RATING = auto()


class SideChoice(Enum):
    LOT = auto()
    HIGHER_SEED = auto()
    COIN_TOSS = auto()


class ResultKind(Enum):
    POINTS = auto()
    TIME = auto()
    DISTANCE = auto()
    COUNT = auto()
    PERCENT = auto()


class Aggregation(Enum):
    BEST = auto()
    SUM = auto()
    AVERAGE = auto()


class TieRule(Enum):
    EARLIEST = auto()
    PLAYOFF = auto()
    SHARED = auto()


class CheckinMode(Enum):
    CAPTAIN = auto()
    EVERYONE = auto()
    OFF = auto()


class NoShowRule(Enum):
    ORGA_DECIDES = auto()
    REMOVE = auto()


class SeriesScore(Enum):
    """What the stored score of a best-of series counts."""

    MAPS = auto()
    ROUNDS = auto()


# Apply while the matching TMT2 setting is unset.
DEFAULT_FIRST_STEP_MINUTES = 5
DEFAULT_STEP_SECONDS = 60
DEFAULT_READY_ALERT_MINUTES = 10


@dataclass(frozen=True, kw_only=True)
class TournamentDetails:
    """Further settings and facts of a tournament.

    The system acts on `ENFORCED_DETAIL_FIELDS`; all others are shown as
    information. Datetimes are naive UTC.
    """

    # Format
    seeding_method: SeedingMethod | None = None
    participation_prizes: bool = False

    # Participation
    max_substitutes: int | None = None
    team_search: bool = False
    waitlist_enabled: bool = True
    waitlist_auto_promote: bool = True

    # Rules, 1v1
    best_of: int | None = None
    best_of_semifinal: int | None = None
    best_of_final: int | None = None
    best_of_third_place: int | None = None
    consolation_round: bool = False
    map_pool: str | None = None
    side_choice: SideChoice | None = None
    map_veto: bool = False

    # TMT2 connector, 1v1
    tmt2_enabled: bool = False
    tmt2_series_score: SeriesScore | None = None
    tmt2_first_step_minutes: int | None = None
    tmt2_step_seconds: int | None = None
    tmt2_ready_alert_minutes: int | None = None

    # Rules, Highscore
    result_kind: ResultKind | None = None
    attempts: int | None = None
    aggregation: Aggregation | None = None
    submission_deadline: datetime | None = None
    tie_rule: TieRule | None = None
    screenshot_required: bool = False
    orga_verification: bool = False

    # Schedule
    planned_end: datetime | None = None
    match_minutes: int | None = None
    changeover_minutes: int | None = None
    parallel_matches: int | None = None
    playoff_break_minutes: int | None = None
    registration_opens_at: datetime | None = None
    registration_closes_at: datetime | None = None
    checkin_opens_at: datetime | None = None
    checkin_closes_at: datetime | None = None
    checkin_mode: CheckinMode | None = None
    no_show_rule: NoShowRule | None = None
    late_signup: bool = False
    reminders: bool = False
    onsite_only: bool = False

    # Organisation
    contact: str | None = None
    discord: str | None = None
    internal_notes: str | None = None


# The fields that the schedule, check-in, sign-up and team services act on.
ENFORCED_DETAIL_FIELDS = (
    'registration_opens_at',
    'registration_closes_at',
    'late_signup',
    'checkin_opens_at',
    'checkin_closes_at',
    'checkin_mode',
    'no_show_rule',
    'onsite_only',
    'reminders',
    'max_substitutes',
    'team_search',
    'waitlist_enabled',
    'waitlist_auto_promote',
)


# Explicit, so that a new field is private until someone adds it here.
PUBLIC_DETAIL_FIELDS = (
    'seeding_method',
    'participation_prizes',
    'max_substitutes',
    'team_search',
    'waitlist_enabled',
    'best_of',
    'best_of_semifinal',
    'best_of_final',
    'best_of_third_place',
    'consolation_round',
    'map_pool',
    'side_choice',
    'map_veto',
    'result_kind',
    'attempts',
    'aggregation',
    'submission_deadline',
    'tie_rule',
    'screenshot_required',
    'orga_verification',
    'planned_end',
    'registration_opens_at',
    'registration_closes_at',
    'checkin_opens_at',
    'checkin_closes_at',
    'checkin_mode',
    'no_show_rule',
    'late_signup',
    'onsite_only',
    'contact',
    'discord',
)
