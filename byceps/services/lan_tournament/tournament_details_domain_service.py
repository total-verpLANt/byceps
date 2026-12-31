"""
byceps.services.lan_tournament.tournament_details_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Callable, Mapping
import dataclasses
from datetime import datetime, UTC
from enum import Enum
from functools import partial
from typing import Any

from byceps.services.lan_tournament import (
    tournament_request_domain_service,
    tournament_schedule_domain_service,
    tournament_tmt2_domain_service,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament import Tournament
from byceps.services.lan_tournament.models.tournament_details import (
    Aggregation,
    CheckinMode,
    ENFORCED_DETAIL_FIELDS,
    NoShowRule,
    PUBLIC_DETAIL_FIELDS,
    ResultKind,
    SeedingMethod,
    SeriesScore,
    SideChoice,
    TieRule,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.validation_message import (
    ValidationMessage,
)
from byceps.services.lan_tournament.text_validation import (
    has_unstorable_character,
)
from byceps.util.result import Err, Ok, Result


MAX_SHORT_TEXT_LENGTH = 200
MAX_MAP_POOL_LENGTH = 2_000
MAX_NOTES_LENGTH = 10_000
BEST_OF_CHOICES = (1, 3, 5, 7)
_MAX_TIME_LENGTH = 40

LENGTH_ERROR = 'At most %(max)d characters – currently %(length)d.'
NUMBER_AT_LEAST_ERROR = 'Number must be at least %(min)s.'
AT_MOST_ERROR = 'At most %(max)s.'
UNSTORABLE_CHARACTER_ERROR = (
    'The text contains a character that cannot be stored'
    ' (NUL or an unpaired surrogate).'
)
EXPECTED_TEXT_OR_NULL_ERROR = 'Expected text or null.'
EXPECTED_WHOLE_NUMBER_ERROR = 'Expected a whole number or null.'
EXPECTED_BOOLEAN_ERROR = 'Expected true or false.'
TIME_FORMAT_ERROR = (
    'Expected an ISO 8601 time with a UTC offset, e.g. 2026-10-09T18:00:00Z.'
)
CHOICE_INVALID_ERROR = 'Please choose a valid option.'
BEST_OF_INVALID_ERROR = 'Best of must be 1, 3, 5 or 7.'
TMT2_BEST_OF_ERROR = 'The TMT2 connector plays at most a best of 5.'
END_NOT_AFTER_START_ERROR = 'The end must be after the start.'
END_BEFORE_START_ERROR = 'The end must not be before the start.'

_Parsed = tuple[Any, ValidationMessage | None]


def _message(msgid: str, **params: str | int) -> ValidationMessage:
    return ValidationMessage(msgid, tuple(params.items()))


def _parse_flag(raw: Any) -> _Parsed:
    if type(raw) is bool:
        return raw, None
    return None, _message(EXPECTED_BOOLEAN_ERROR)


def _parse_number(minimum: int, maximum: int, raw: Any) -> _Parsed:
    if type(raw) is not int:
        return None, _message(EXPECTED_WHOLE_NUMBER_ERROR)
    if raw < minimum:
        return None, _message(NUMBER_AT_LEAST_ERROR, min=minimum)
    if raw > maximum:
        return None, _message(AT_MOST_ERROR, max=maximum)
    return raw, None


def _parse_best_of(raw: Any) -> _Parsed:
    if type(raw) is int and raw in BEST_OF_CHOICES:
        return raw, None
    return None, _message(BEST_OF_INVALID_ERROR)


def _parse_choice(enum_class: type[Enum], raw: Any) -> _Parsed:
    if isinstance(raw, enum_class):
        return raw, None
    if isinstance(raw, str) and raw in enum_class.__members__:
        return enum_class[raw], None
    return None, _message(CHOICE_INVALID_ERROR)


def _parse_text(max_length: int, multiline: bool, raw: Any) -> _Parsed:
    if not isinstance(raw, str):
        return None, _message(EXPECTED_TEXT_OR_NULL_ERROR)
    if multiline:
        raw = raw.replace('\r\n', '\n').replace('\r', '\n')
    text = raw.strip()
    if has_unstorable_character(text):
        return None, _message(UNSTORABLE_CHARACTER_ERROR)
    if text and len(raw) > max_length:
        return None, _message(LENGTH_ERROR, max=max_length, length=len(raw))
    return text or None, None


def _parse_time(raw: Any) -> _Parsed:
    """Return naive UTC from a datetime or an ISO 8601 string with offset."""
    value = raw
    try:
        if isinstance(raw, str):
            if len(raw) > _MAX_TIME_LENGTH:
                return None, _message(TIME_FORMAT_ERROR)
            value = datetime.fromisoformat(raw)
            if value.tzinfo is None:
                return None, _message(TIME_FORMAT_ERROR)
        if not isinstance(value, datetime):
            return None, _message(TIME_FORMAT_ERROR)
        value = _to_naive_utc(value)
    except (ValueError, OverflowError):
        return None, _message(TIME_FORMAT_ERROR)

    if not tournament_request_domain_service.is_within_service_datetime_bounds(
        value
    ):
        return None, _message(
            tournament_request_domain_service.YEAR_RANGE_ERROR_MESSAGE
        )
    return value, None


def _to_naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


_short_text = partial(_parse_text, MAX_SHORT_TEXT_LENGTH, False)

_PARSERS: dict[str, Callable[[Any], _Parsed]] = {
    'seeding_method': partial(_parse_choice, SeedingMethod),
    'participation_prizes': _parse_flag,
    'max_substitutes': partial(_parse_number, 0, 32),
    'team_search': _parse_flag,
    'waitlist_enabled': _parse_flag,
    'waitlist_auto_promote': _parse_flag,
    'best_of': _parse_best_of,
    'best_of_semifinal': _parse_best_of,
    'best_of_final': _parse_best_of,
    'best_of_third_place': _parse_best_of,
    'consolation_round': _parse_flag,
    'map_pool': partial(_parse_text, MAX_MAP_POOL_LENGTH, True),
    'side_choice': partial(_parse_choice, SideChoice),
    'map_veto': _parse_flag,
    'tmt2_enabled': _parse_flag,
    'tmt2_series_score': partial(_parse_choice, SeriesScore),
    'tmt2_first_step_minutes': partial(_parse_number, 1, 60),
    'tmt2_step_seconds': partial(_parse_number, 15, 600),
    'tmt2_ready_alert_minutes': partial(_parse_number, 1, 120),
    'result_kind': partial(_parse_choice, ResultKind),
    'attempts': partial(_parse_number, 1, 99),
    'aggregation': partial(_parse_choice, Aggregation),
    'submission_deadline': _parse_time,
    'tie_rule': partial(_parse_choice, TieRule),
    'screenshot_required': _parse_flag,
    'orga_verification': _parse_flag,
    'planned_end': _parse_time,
    'match_minutes': partial(_parse_number, 1, 1440),
    'changeover_minutes': partial(_parse_number, 0, 240),
    'parallel_matches': partial(_parse_number, 1, 1024),
    'playoff_break_minutes': partial(_parse_number, 0, 1440),
    'registration_opens_at': _parse_time,
    'registration_closes_at': _parse_time,
    'checkin_opens_at': _parse_time,
    'checkin_closes_at': _parse_time,
    'checkin_mode': partial(_parse_choice, CheckinMode),
    'no_show_rule': partial(_parse_choice, NoShowRule),
    'late_signup': _parse_flag,
    'reminders': _parse_flag,
    'onsite_only': _parse_flag,
    'contact': _short_text,
    'discord': _short_text,
    'internal_notes': partial(_parse_text, MAX_NOTES_LENGTH, True),
}

_TEAM_ONLY_FIELDS = ('max_substitutes', 'team_search')

_BEST_OF_FIELDS = (
    'best_of',
    'best_of_semifinal',
    'best_of_final',
    'best_of_third_place',
)

_ONE_V_ONE_FIELDS = (
    *_BEST_OF_FIELDS,
    'consolation_round',
    'map_pool',
    'side_choice',
    'map_veto',
    'tmt2_enabled',
    'tmt2_series_score',
    'tmt2_first_step_minutes',
    'tmt2_step_seconds',
    'tmt2_ready_alert_minutes',
)

# Details that the TMT2 connector acts on while it is on.
_TMT2_ENFORCED_FIELDS = (*_BEST_OF_FIELDS, 'map_pool', 'map_veto')

_HIGHSCORE_FIELDS = (
    'result_kind',
    'attempts',
    'aggregation',
    'submission_deadline',
    'tie_rule',
    'screenshot_required',
    'orga_verification',
)

_SINGLE_ELIMINATION_FIELDS = ('best_of_third_place', 'consolation_round')

_WINDOWS = (
    ('registration_opens_at', 'registration_closes_at'),
    ('checkin_opens_at', 'checkin_closes_at'),
)


def normalize_details(
    raw: Mapping[str, Any],
    *,
    start_time: datetime | None,
    contestant_type: ContestantType | None,
    game_format: GameFormat | None,
    elimination_mode: EliminationMode | None = None,
    whole_minutes: bool = False,
) -> Result[TournamentDetails, dict[str, ValidationMessage]]:
    """Normalise submitted details and check them.

    `None` and `''` mean "not set". Fields that do not fit the format,
    elimination mode or contestant type are reset without being checked.
    `whole_minutes` cuts seconds from all times.
    """
    unfit: set[str] = set()
    if contestant_type == ContestantType.SOLO:
        unfit.update(_TEAM_ONLY_FIELDS)
    if game_format is not None and game_format != GameFormat.ONE_V_ONE:
        unfit.update(_ONE_V_ONE_FIELDS)
    if game_format is not None and game_format != GameFormat.HIGHSCORE:
        unfit.update(_HIGHSCORE_FIELDS)
    if _lacks_single_elimination(elimination_mode):
        unfit.update(_SINGLE_ELIMINATION_FIELDS)

    values: dict[str, Any] = {}
    errors: dict[str, ValidationMessage] = {}
    for field, parse in _PARSERS.items():
        value = raw.get(field)
        if field in unfit or value is None or value == '':
            continue
        parsed, error = parse(value)
        if error is not None:
            errors[field] = error
        elif parsed is not None:
            if whole_minutes and isinstance(parsed, datetime):
                parsed = parsed.replace(second=0, microsecond=0)
            values[field] = parsed

    # A captain is a role of teams only.
    if (
        contestant_type == ContestantType.SOLO
        and values.get('checkin_mode') == CheckinMode.CAPTAIN
    ):
        del values['checkin_mode']

    planned_end = values.get('planned_end')
    if (
        planned_end is not None
        and start_time is not None
        and planned_end <= _to_naive_utc(start_time)
    ):
        errors['planned_end'] = _message(END_NOT_AFTER_START_ERROR)

    for opens_field, closes_field in _WINDOWS:
        opens_at = values.get(opens_field)
        closes_at = values.get(closes_field)
        if opens_at and closes_at and closes_at < opens_at:
            errors[closes_field] = _message(END_BEFORE_START_ERROR)

    if values.get('tmt2_enabled'):
        _check_tmt2(values, errors)

    if errors:
        return Err(errors)

    return Ok(TournamentDetails(**values))


def _check_tmt2(
    values: dict[str, Any], errors: dict[str, ValidationMessage]
) -> None:
    """Check the values against what the TMT2 connector can play."""
    # The veto decides the sides with a knife round.
    values.pop('side_choice', None)
    errors.pop('side_choice', None)

    longest = 1
    for field in _BEST_OF_FIELDS:
        best_of = values.get(field, 1)
        if best_of not in tournament_tmt2_domain_service.SERIES_LENGTHS:
            errors[field] = _message(TMT2_BEST_OF_ERROR)
        else:
            longest = max(longest, best_of)

    if 'map_pool' in errors:
        return

    match tournament_tmt2_domain_service.parse_map_pool(values.get('map_pool')):
        case Err(msgid):
            errors['map_pool'] = _message(msgid)
        case Ok(maps) if len(maps) < longest:
            errors['map_pool'] = _message(
                tournament_tmt2_domain_service.MAP_POOL_TOO_SMALL_ERROR
            )


def _lacks_single_elimination(
    elimination_mode: EliminationMode | None,
) -> bool:
    """Tell if a mode other than single elimination is chosen."""
    return elimination_mode not in (None, EliminationMode.SINGLE_ELIMINATION)


def details_to_json(details: TournamentDetails) -> dict[str, Any]:
    """Return the non-default values as a JSON-compatible dict."""
    data: dict[str, Any] = {}
    for field in dataclasses.fields(details):
        value = getattr(details, field.name)
        if value == field.default:
            continue
        if isinstance(value, Enum):
            value = value.name
        elif isinstance(value, datetime):
            value = _to_naive_utc(value).isoformat() + 'Z'
        data[field.name] = value
    return data


PUBLIC_DETAIL_LABELS = {
    'seeding_method': 'Seeding',
    'participation_prizes': 'Participation prizes',
    'max_substitutes': 'Substitutes per team',
    'team_search': 'Team search',
    'waitlist_enabled': 'Waitlist',
    'best_of': 'Best of (preliminary rounds)',
    'best_of_semifinal': 'Best of (semi-final)',
    'best_of_final': 'Best of (final)',
    'best_of_third_place': 'Best of (third place)',
    'consolation_round': 'Consolation round',
    'map_pool': 'Map pool',
    'side_choice': 'Side choice',
    'map_veto': 'Map veto',
    'result_kind': 'Result format',
    'attempts': 'Attempts',
    'aggregation': 'Scoring',
    'submission_deadline': 'Submission deadline',
    'tie_rule': 'In case of a tie',
    'screenshot_required': 'Screenshot required',
    'orga_verification': 'Verification by orga',
    'planned_end': 'Planned end',
    'registration_opens_at': 'Registration opens',
    'registration_closes_at': 'Registration closes',
    'checkin_opens_at': 'Check-in from',
    'checkin_closes_at': 'Check-in until',
    'checkin_mode': 'Check-in',
    'no_show_rule': 'Without check-in',
    'late_signup': 'Late sign-up',
    'onsite_only': 'On-site guests only',
    'contact': 'Contact',
    'discord': 'Discord',
}

PUBLIC_DETAIL_CHOICE_LABELS: dict[Enum, str] = {
    SeedingMethod.RANDOM: 'Random',
    SeedingMethod.MANUAL: 'Manual',
    SeedingMethod.RATING: 'By skill rating',
    SideChoice.LOT: 'By lot',
    SideChoice.HIGHER_SEED: 'Higher seed',
    SideChoice.COIN_TOSS: 'Coin toss',
    ResultKind.POINTS: 'Points',
    ResultKind.TIME: 'Time result',
    ResultKind.DISTANCE: 'Distance',
    ResultKind.COUNT: 'Count',
    ResultKind.PERCENT: 'Percent',
    Aggregation.BEST: 'Best result',
    Aggregation.SUM: 'Sum',
    Aggregation.AVERAGE: 'Average',
    TieRule.EARLIEST: 'Earlier submission wins',
    TieRule.PLAYOFF: 'Tiebreaker match',
    TieRule.SHARED: 'Shared rank',
    CheckinMode.CAPTAIN: 'Team captain',
    CheckinMode.EVERYONE: 'Every player',
    CheckinMode.OFF: 'Disabled',
    NoShowRule.ORGA_DECIDES: 'The orga decides',
    NoShowRule.REMOVE: 'Remove automatically',
}

PUBLIC_DETAIL_FLAG_LABEL = 'Yes'
PUBLIC_DETAIL_OFF_LABEL = 'No'

_DEFAULT_DETAILS = TournamentDetails()


@dataclasses.dataclass(frozen=True)
class PublicDetail:
    """One entry of the public details.

    `label` is a msgid. `value` is a msgid for the kinds `flag` and
    `choice`, else the number, text or naive UTC datetime itself.
    `enforced` tells if the system acts on the value.
    """

    label: str
    value: Any
    kind: str
    enforced: bool = False


def build_public_details(tournament: Tournament) -> list[PublicDetail]:
    """Return the non-default details that may be shown to everyone."""
    details = tournament.details
    hidden = (
        _SINGLE_ELIMINATION_FIELDS
        if _lacks_single_elimination(tournament.elimination_mode)
        else ()
    )
    entries = []
    for field in PUBLIC_DETAIL_FIELDS:
        if field in hidden:
            continue
        label = PUBLIC_DETAIL_LABELS.get(field)
        value = getattr(details, field)
        default = getattr(_DEFAULT_DETAILS, field)
        if label is None or value == default or value is None or value == '':
            continue

        if value is True:
            value, kind = PUBLIC_DETAIL_FLAG_LABEL, 'flag'
        elif value is False:
            value, kind = PUBLIC_DETAIL_OFF_LABEL, 'flag'
        elif isinstance(value, Enum):
            value, kind = PUBLIC_DETAIL_CHOICE_LABELS[value], 'choice'
        elif isinstance(value, datetime):
            kind = 'datetime'
        elif isinstance(value, int):
            kind = 'number'
        else:
            kind = 'text'

        enforced = _is_enforced(tournament, field)
        entries.append(PublicDetail(label, value, kind, enforced))

    return entries


def _is_enforced(tournament: Tournament, field: str) -> bool:
    """Tell if the system acts on this set field of the tournament."""
    if field in _TMT2_ENFORCED_FIELDS:
        return tournament.details.tmt2_enabled

    if field not in ENFORCED_DETAIL_FIELDS:
        return False

    if field in ('checkin_opens_at', 'checkin_closes_at', 'no_show_rule'):
        if not tournament_schedule_domain_service.has_checkin(tournament):
            return False

    # Without an end of the check-in nobody is removed.
    return not (
        field == 'no_show_rule'
        and tournament.details.no_show_rule == NoShowRule.REMOVE
        and tournament.details.checkin_closes_at is None
    )


def details_from_json(data: Mapping[str, Any] | None) -> TournamentDetails:
    """Read stored details, dropping unknown keys and invalid values."""
    if not isinstance(data, Mapping):
        return TournamentDetails()

    values: dict[str, Any] = {}
    for field, parse in _PARSERS.items():
        value = data.get(field)
        if value is None:
            continue
        parsed, error = parse(value)
        if error is None and parsed is not None:
            values[field] = parsed
    return TournamentDetails(**values)
