"""
byceps.services.lan_tournament.projector_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Turn loaded tournament data into the pages of a projector screen.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, UTC
from itertools import groupby
from math import ceil

from flask_babel import gettext, to_user_timezone

from . import match_feeder_labels
from .lan_tournament_view_helpers import (
    build_match_label,
    build_site_match_list_label,
    LiveScore,
    match_display_sort_key,
    match_uses_placements,
)
from .models.bracket import Bracket
from .models.contestant_type import ContestantType
from .models.elimination_mode import EliminationMode
from .models.game_format import GameFormat
from .models.projector_screen import ScreenMode, ScreenSettings, ScreenView
from .models.tournament import Tournament
from .models.tournament_match import TournamentMatch, TournamentMatchID
from .models.tournament_match_to_contestant import TournamentMatchToContestant
from .models.tournament_status import TournamentStatus
from .ruling_view_helpers import ResultDisplay
from .tournament_domain_service import determine_match_winner


NOW_PAGE_SIZE = 8
RESULT_COUNT = 6
UPCOMING_MINIMUM = 4
START_PAGE_SIZE = 6
STARTED_GRACE = timedelta(hours=2)
WINNER_DURATION = timedelta(hours=12)
BRACKET_ROUNDS = 3
BRACKET_COLUMN_SIZE = 8
GROUPS_PER_PAGE = 4
TABLE_PAGE_SIZE = 10
TABLE_MAX_PAGES = 2
FEW_PLACES = 5


@dataclass(frozen=True, kw_only=True)
class ScreenPage:
    key: str
    kind: str
    title: str
    subtitle: str | None
    body: object


@dataclass(frozen=True, kw_only=True)
class NowMatch:
    tournament: str
    label: str
    sides: tuple[str, ...]
    player_count: int | None
    both_ready: bool
    live: LiveScore | None = None


@dataclass(frozen=True, kw_only=True)
class ResultRow:
    at: datetime
    tournament: str
    left: str
    right: str
    left_score: int | None
    right_score: int | None
    winner: str | None
    word: str | None
    disputed: bool

    def days_ago(self, now: datetime) -> int:
        return _local_days(self.at, now)


@dataclass(frozen=True, kw_only=True)
class StartEntry:
    name: str
    mode: str
    state: str
    tone: str | None


@dataclass(frozen=True, kw_only=True)
class StartGroup:
    at: datetime
    entries: tuple[StartEntry, ...]

    def days_ahead(self, now: datetime) -> int:
        return _local_days(now, self.at)


@dataclass(frozen=True, kw_only=True)
class Podium:
    tournament: str
    first: str
    second: str | None
    third: str | None
    entrants: int


@dataclass(frozen=True, kw_only=True)
class BracketSide:
    name: str
    score: int | None
    state: str


@dataclass(frozen=True, kw_only=True)
class BracketMatch:
    sides: tuple[BracketSide, BracketSide]
    live: bool
    word: str | None
    joins_next: bool
    is_third_place: bool = False
    is_dead: bool = False
    is_unfed: bool = False


@dataclass(frozen=True, kw_only=True)
class BracketColumn:
    heading: str
    matches: tuple[BracketMatch, ...]


@dataclass(frozen=True, kw_only=True)
class StandingsTable:
    heading: str | None
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    qualified_count: int


@dataclass(frozen=True, kw_only=True)
class Idle:
    starts_at: datetime | None
    names: tuple[str, ...]

    def days_ahead(self, now: datetime) -> int:
        return _local_days(now, _utc(self.starts_at))


@dataclass(frozen=True, kw_only=True)
class TournamentData:
    """What the builders need to know about one tournament."""

    tournament: Tournament
    matches: tuple[TournamentMatch, ...]
    contestants_by_match: Mapping[
        TournamentMatchID, list[TournamentMatchToContestant]
    ]
    names: Mapping[str, str]
    results: Mapping[TournamentMatchID, ResultDisplay]
    ready_match_ids: frozenset[TournamentMatchID]
    entrant_count: int
    check_in_open: bool
    ended_at: datetime | None
    podium: tuple[str | None, str | None, str | None]
    tables: tuple[StandingsTable, ...]
    locked_match_ids: frozenset[TournamentMatchID] = frozenset()
    # completed only recently: the third-place match may still be played
    third_place_open: bool = False
    live: Mapping[TournamentMatchID, LiveScore] = field(default_factory=dict)


def chunk_pages(items: Sequence, size: int) -> list[tuple[tuple, str | None]]:
    """Cut the items into pages and number them if there are several."""
    chunks = [tuple(items[i : i + size]) for i in range(0, len(items), size)]
    return [
        (chunk, _page_number(number, len(chunks)))
        for number, chunk in enumerate(chunks, 1)
    ]


def select_current_matches(
    matches: Sequence[TournamentMatch],
    contestants_by_match: Mapping[
        TournamentMatchID, list[TournamentMatchToContestant]
    ],
    *,
    tournament: Tournament,
    locked_match_ids: frozenset[TournamentMatchID] = frozenset(),
) -> list[TournamentMatch]:
    """Return the open matches that can be played now."""
    # A match with a missing side does not block: an unconfirmed bye would
    # otherwise hide every later match of its entrant.
    playable = []
    for match in sorted(
        matches,
        key=lambda m: match_display_sort_key(m, tournament=tournament),
    ):
        if match.confirmed_by is not None:
            continue
        sides = _sides(contestants_by_match.get(match.id, []))
        if match_uses_placements(tournament, match):
            complete = len(sides) >= 2
        else:
            complete = len(sides) == 2
        if complete:
            playable.append((match, [_side_key(c) for c in sides]))

    first_open: dict[str, TournamentMatchID] = {}
    for match, keys in playable:
        for key in keys:
            first_open.setdefault(key, match.id)

    return [
        match
        for match, keys in playable
        if match.id not in locked_match_ids
        and all(first_open[key] == match.id for key in keys)
    ]


def select_live_matches(data: TournamentData) -> list[TournamentMatch]:
    """Return the matches of a tournament that are due now."""
    matches: Sequence[TournamentMatch]
    if data.tournament.tournament_status == TournamentStatus.ONGOING:
        matches = data.matches
    elif data.third_place_open:
        matches = [m for m in data.matches if m.bracket == Bracket.THIRD_PLACE]
    else:
        return []

    return select_current_matches(
        matches,
        data.contestants_by_match,
        tournament=data.tournament,
        locked_match_ids=data.locked_match_ids,
    )


def build_now_pages(parts: Sequence[TournamentData]) -> list[ScreenPage]:
    """Build the pages of the matches that are due."""
    entries = []
    for data in _by_position(parts):
        for match in select_live_matches(data):
            sides = _sides(data.contestants_by_match.get(match.id, []))
            lobby = match_uses_placements(data.tournament, match)
            live = data.live.get(match.id)
            entries.append(
                NowMatch(
                    tournament=data.tournament.name,
                    label=_match_label(data, match),
                    sides=() if lobby else tuple(_name(data, c) for c in sides),
                    player_count=len(sides) if lobby else None,
                    both_ready=match.id in data.ready_match_ids,
                    live=None if live is None else live.for_sides(sides),
                )
            )

    return [
        ScreenPage(
            key=f'now:{number}',
            kind='now',
            title=gettext('Up now'),
            subtitle=subtitle,
            body=chunk,
        )
        for number, (chunk, subtitle) in enumerate(
            chunk_pages(entries, NOW_PAGE_SIZE), 1
        )
    ]


def build_results_page(parts: Sequence[TournamentData]) -> ScreenPage | None:
    """Build the page of the latest confirmed results."""
    confirmed = []
    for data in parts:
        for match in data.matches:
            if match.confirmed_by is None or match.confirmed_at is None:
                continue
            display = data.results.get(match.id)
            sides = _sides(data.contestants_by_match.get(match.id, []))
            if display is None:
                if len(sides) < 2:
                    continue
            elif display.kind == 'bye':
                continue
            confirmed.append((_utc(match.confirmed_at), data, match, display))

    confirmed.sort(key=lambda r: (r[0], str(r[2].id)), reverse=True)
    rows = tuple(_result_row(*r) for r in confirmed[:RESULT_COUNT])
    if not rows:
        return None

    return ScreenPage(
        key='results:1',
        kind='results',
        title=gettext('Latest results'),
        subtitle=None,
        body=rows,
    )


def select_upcoming(
    tournaments: Sequence[Tournament], now: datetime
) -> list[tuple[Tournament, ...]]:
    """Return the next tournaments, grouped by their start time."""
    upcoming = sorted(
        (
            t
            for t in tournaments
            if t.tournament_status
            in (
                TournamentStatus.REGISTRATION_OPEN,
                TournamentStatus.REGISTRATION_CLOSED,
            )
            and t.start_time is not None
            and _utc(t.start_time) > now - STARTED_GRACE
        ),
        key=lambda t: (_utc(t.start_time), t.position, t.name, str(t.id)),
    )

    groups: list[tuple[Tournament, ...]] = []
    listed = 0
    for _, group in groupby(upcoming, key=lambda t: _utc(t.start_time)):
        if listed >= UPCOMING_MINIMUM:
            break
        groups.append(tuple(group))
        listed += len(groups[-1])

    return groups


def build_start_groups(
    parts: Sequence[TournamentData], now: datetime
) -> list[StartGroup]:
    """Describe the next tournaments, grouped by their start time."""
    by_id = {data.tournament.id: data for data in parts}
    return [
        StartGroup(
            at=_utc(group[0].start_time),
            entries=tuple(_start_entry(by_id[t.id]) for t in group),
        )
        for group in select_upcoming([d.tournament for d in parts], now)
    ]


def build_start_pages(groups: Sequence[StartGroup]) -> list[ScreenPage]:
    """Fill pages with start times, keeping each one together."""
    pages: list[list[StartGroup]] = []
    room = 0
    for group in groups:
        for i in range(0, len(group.entries), START_PAGE_SIZE):
            part = replace(group, entries=group.entries[i:][:START_PAGE_SIZE])
            if len(part.entries) > room:
                pages.append([])
                room = START_PAGE_SIZE
            pages[-1].append(part)
            room -= len(part.entries)

    return [
        ScreenPage(
            key=f'starts:{number}',
            kind='starts',
            title=gettext('Next starts'),
            subtitle=_page_number(number, len(pages))
            or gettext('Sign-up and check-in on the website'),
            body=tuple(page),
        )
        for number, page in enumerate(pages, 1)
    ]


def build_winner_pages(
    parts: Sequence[TournamentData], now: datetime
) -> list[ScreenPage]:
    """Build one page for each tournament that ended recently."""
    ended = [
        data
        for data in _by_position(parts)
        if data.tournament.tournament_status == TournamentStatus.COMPLETED
        and data.ended_at is not None
        and now - _utc(data.ended_at) < WINNER_DURATION
        and data.podium[0] is not None
    ]
    ended.sort(key=lambda d: _utc(d.ended_at), reverse=True)

    return [
        ScreenPage(
            key=f'winners:{data.tournament.id}',
            kind='winners',
            title=gettext('Winners'),
            subtitle=data.tournament.name,
            body=Podium(
                tournament=data.tournament.name,
                first=str(data.podium[0]),
                second=data.podium[1],
                third=data.podium[2],
                entrants=data.entrant_count,
            ),
        )
        for data in ended
    ]


def select_round_window(rounds: Sequence[Sequence[bool]]) -> slice:
    """Choose the rounds to show; a round lists if its matches are open."""
    last_start = max(len(rounds) - BRACKET_ROUNDS, 0)
    start = next(
        (i for i, matches in enumerate(rounds) if any(matches)), last_start
    )
    start = min(start, last_start)
    return slice(start, start + BRACKET_ROUNDS)


def build_bracket_pages(
    data: TournamentData,
    *,
    game_format: GameFormat | None,
    elimination_mode: EliminationMode | None,
) -> list[ScreenPage]:
    """Build the tree pages of an elimination bracket of 1v1 matches."""
    if game_format != GameFormat.ONE_V_ONE:
        return []

    if elimination_mode == EliminationMode.SINGLE_ELIMINATION:
        trees: list[tuple[str, tuple[Bracket | None, ...], str | None]] = [
            ('WB', (None, Bracket.WINNERS), None)
        ]
    elif elimination_mode == EliminationMode.DOUBLE_ELIMINATION:
        trees = [
            (
                'WB',
                (Bracket.WINNERS, Bracket.GRAND_FINAL),
                gettext('Winners bracket'),
            ),
            ('LB', (Bracket.LOSERS,), gettext('Losers bracket')),
        ]
    else:
        return []

    double = elimination_mode == EliminationMode.DOUBLE_ELIMINATION
    tree = _Tree(data, double)
    pages = []
    for key, brackets, name in trees:
        rounds = _rounds([m for m in data.matches if m.bracket in brackets])
        if not rounds:
            continue
        headings = _headings(rounds, double)
        window = select_round_window(
            [[m.id in tree.unplayed for m in r] for r in rounds]
        )
        third = (
            []
            if double
            else [m for m in data.matches if m.bracket == Bracket.THIRD_PLACE]
        )
        columns = rounds[window]
        split = _split_by_subtree(columns)
        for number, page_columns in enumerate(split, 1):
            body = []
            for index, matches in enumerate(page_columns):
                following = (
                    {m.id for m in page_columns[index + 1]}
                    if index + 1 < len(page_columns)
                    else set()
                )
                previous = page_columns[index - 1] if index else None
                shown = list(matches)
                if third and rounds[-1][0] in matches:
                    shown += third
                body.append(
                    BracketColumn(
                        heading=headings[window.start + index],
                        matches=tuple(
                            tree.describe(
                                m, m.next_match_id in following, previous
                            )
                            for m in shown
                        ),
                    )
                )
            subtitle: list[str | None] = [
                name or _entrants(data, data.entrant_count)
            ]
            subtitle.append(_page_number(number, len(split)))
            pages.append(
                ScreenPage(
                    key=f'bracket:{data.tournament.id}:{key}:{number}',
                    kind='bracket',
                    title=data.tournament.name,
                    subtitle=', '.join(filter(None, subtitle)),
                    body=tuple(body),
                )
            )

    return pages


def build_table_pages(data: TournamentData) -> list[ScreenPage]:
    """Cut the standings of a tournament into pages."""
    if len(data.tables) > 1:
        tables = [
            _slice_table(table, 0, TABLE_PAGE_SIZE) for table in data.tables
        ]
        advancing = {table.qualified_count for table in data.tables}
        note = _advance_note(advancing.pop()) if len(advancing) == 1 else None
        bodies = [
            (chunk, [note, number])
            for chunk, number in chunk_pages(tables, GROUPS_PER_PAGE)
        ]
    elif data.tables and data.tables[0].rows:
        table = data.tables[0]
        total = len(table.rows)
        count = min(ceil(total / TABLE_PAGE_SIZE), TABLE_MAX_PAGES)
        bodies = [
            (
                (_slice_table(table, i * TABLE_PAGE_SIZE, TABLE_PAGE_SIZE),),
                [
                    _advance_note(table.qualified_count),
                    _entrants(data, total) if total > TABLE_PAGE_SIZE else None,
                    _page_number(i + 1, count),
                ],
            )
            for i in range(count)
        ]
    else:
        bodies = []

    return [
        ScreenPage(
            key=f'table:{data.tournament.id}:{number}',
            kind='table',
            title=data.tournament.name,
            subtitle=', '.join(filter(None, subtitle)) or None,
            body=body,
        )
        for number, (body, subtitle) in enumerate(bodies, 1)
    ]


def build_idle_page(
    tournaments: Sequence[Tournament], now: datetime
) -> ScreenPage:
    """Build the standby page that names the next start."""
    groups = select_upcoming(tournaments, now)
    first = groups[0] if groups else ()
    return ScreenPage(
        key='idle',
        kind='idle',
        title='',
        subtitle=None,
        body=Idle(
            starts_at=_utc(first[0].start_time) if first else None,
            names=tuple(t.name for t in first),
        ),
    )


def assemble_pages(
    settings: ScreenSettings,
    parts: Mapping[ScreenView, Sequence[ScreenPage]],
    idle: ScreenPage,
) -> list[ScreenPage]:
    """Put the pages of the screen's views in the order of the show."""
    if settings.mode == ScreenMode.MATCHES:
        views: tuple[ScreenView, ...] = (ScreenView.NOW,)
    elif settings.mode == ScreenMode.BRACKET:
        views = (ScreenView.STANDINGS,)
    else:
        views = tuple(v for v in ScreenView if v in settings.views)

    return [page for view in views for page in parts.get(view, ())] or [idle]


# -------------------------------------------------------------------- #
# helpers


def _utc(value: datetime | None) -> datetime:
    if value is None:
        raise ValueError('A time is missing.')

    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _local_days(earlier: datetime, later: datetime) -> int:
    """Count the calendar days between two times in the site's time zone."""
    return (
        to_user_timezone(later).date() - to_user_timezone(earlier).date()
    ).days


def _page_number(number: int, pages: int) -> str | None:
    if pages < 2:
        return None

    return gettext('Page %(page)d of %(pages)d', page=number, pages=pages)


def _by_position(parts: Sequence[TournamentData]) -> list[TournamentData]:
    return sorted(
        parts,
        key=lambda d: (
            d.tournament.position,
            d.tournament.name,
            str(d.tournament.id),
        ),
    )


def _sides(
    contestants: Sequence[TournamentMatchToContestant],
) -> list[TournamentMatchToContestant]:
    """Return the real contestants, side A first."""
    return sorted(
        (c for c in contestants if c.team_id or c.participant_id),
        key=lambda c: (c.created_at, str(c.id)),
    )


def _side_key(contestant: TournamentMatchToContestant) -> str:
    return str(contestant.team_id or contestant.participant_id)


def _name(data: TournamentData, contestant: TournamentMatchToContestant) -> str:
    name = data.names.get(_side_key(contestant))
    if name is not None:
        return name

    if contestant.team_id:
        return gettext('Deleted team')

    return gettext('Deleted participant')


def _match_label(data: TournamentData, match: TournamentMatch) -> str:
    if match.bracket != Bracket.THIRD_PLACE:
        return build_site_match_list_label(match, tournament=data.tournament)

    # The shared helper asks the database about this one match.
    decides_second = any(
        m.next_match_id is None and m.loser_next_match_id == match.id
        for m in data.matches
    )
    label = (
        gettext('Match for places 2 and 3')
        if decides_second
        else gettext('Third-place match')
    )
    if match.phase == 2:
        return gettext('Playoffs \u00b7 %(label)s', label=label)

    return label


def _winner_key(
    display: ResultDisplay | None,
    sides: Sequence[TournamentMatchToContestant],
) -> str | None:
    if display is not None and (display.is_ruled or display.kind == 'bye'):
        return display.winner_side

    result = determine_match_winner(list(sides))
    winner = result.unwrap() if result.is_ok() else None
    return None if winner is None else _side_key(winner)


def _result_row(
    at: datetime,
    data: TournamentData,
    match: TournamentMatch,
    display: ResultDisplay | None,
) -> ResultRow:
    sides = _sides(data.contestants_by_match.get(match.id, []))
    disputed = display is not None and display.disputed
    ruling = display if display is not None and display.is_ruled else None
    ruled = ruling is not None
    if disputed:
        word = gettext('Under review')
    else:
        word = ruling.word if ruling else None

    left_score = right_score = winner = None
    if match_uses_placements(data.tournament, match):
        key = ruling.winner_side if ruling else None
        first = next(
            (c for c in sides if _side_key(c) == key),
            next((c for c in sides if c.placement == 1), None),
        )
        left = gettext('Unknown') if first is None else _name(data, first)
        right = _entrants(data, len(sides))
        if first and not disputed:
            winner = 'left'
    else:
        names = [_name(data, c) for c in sides]
        names += [gettext('Unknown')] * (2 - len(names))
        left, right = names[:2]
        if not disputed:
            key = _winner_key(display, sides)
            keys = [_side_key(c) for c in sides]
            if key in keys[:2]:
                winner = ('left', 'right')[keys.index(key)]
            if not ruled and len(sides) >= 2:
                left_score, right_score = sides[0].score, sides[1].score

    return ResultRow(
        at=at,
        tournament=data.tournament.name,
        left=left,
        right=right,
        left_score=left_score,
        right_score=right_score,
        winner=winner,
        word=word,
        disputed=disputed,
    )


def _is_team(tournament: Tournament) -> bool:
    return tournament.contestant_type == ContestantType.TEAM


def _entrants(data: TournamentData, count: int) -> str:
    if _is_team(data.tournament):
        return gettext('%(count)s teams', count=count)

    return gettext('%(count)s players', count=count)


def _start_entry(data: TournamentData) -> StartEntry:
    tournament = data.tournament
    team = _is_team(tournament)
    maximum = tournament.max_teams if team else tournament.max_players
    state, tone = _start_state(data, maximum)

    mode = []
    size = tournament.max_players_in_team
    if tournament.game_format == GameFormat.FREE_FOR_ALL:
        mode.append(gettext('FFA'))
    elif tournament.game_format == GameFormat.HIGHSCORE:
        mode.append(gettext('Leaderboard'))
    elif tournament.game_format == GameFormat.ONE_V_ONE:
        if not team:
            mode.append(gettext('1 vs 1'))
        elif size:
            mode.append(gettext('%(size)s vs %(size)s', size=size))
    if maximum:
        if team:
            mode.append(gettext('up to %(count)s teams', count=maximum))
        else:
            mode.append(gettext('up to %(count)s players', count=maximum))

    return StartEntry(
        name=tournament.name, mode=', '.join(mode), state=state, tone=tone
    )


def _start_state(
    data: TournamentData, maximum: int | None
) -> tuple[str, str | None]:
    if data.check_in_open:
        return gettext('Check-in open'), 'hot'

    status = data.tournament.tournament_status
    if status == TournamentStatus.REGISTRATION_CLOSED:
        return gettext('Registration closed'), None

    if maximum:
        free = maximum - data.entrant_count
        if free <= 0:
            return gettext('Full'), None
        if free == 1:
            return gettext('1 place left'), 'warn'
        if free <= FEW_PLACES:
            return gettext('%(count)s places left', count=free), 'warn'

    return gettext('Open for registration'), 'ok'


def _rounds(
    matches: Sequence[TournamentMatch],
) -> list[list[TournamentMatch]]:
    """Group the matches into columns, a grand final last."""

    def column(match: TournamentMatch) -> tuple[bool, int]:
        final = match.bracket == Bracket.GRAND_FINAL
        return final, 0 if final else match.round or 0

    ordered = sorted(
        matches,
        key=lambda m: (*column(m), m.round or 0, m.match_order or 0),
    )
    return [list(group) for _, group in groupby(ordered, key=column)]


def _headings(
    rounds: Sequence[Sequence[TournamentMatch]], double: bool
) -> list[str]:
    headings = []
    for index, matches in enumerate(rounds):
        from_end = len(rounds) - 1 - index
        if matches[0].bracket == Bracket.GRAND_FINAL:
            heading = gettext('Grand Final')
        elif not double and from_end == 0:
            heading = gettext('Final')
        elif not double and from_end == 1:
            heading = gettext('Semifinal')
        elif not double and from_end == 2:
            heading = gettext('Quarterfinal')
        else:
            heading = gettext('Round %(n)s', n=(matches[0].round or 0) + 1)
        headings.append(heading)

    return headings


def _split_by_subtree(
    columns: Sequence[Sequence[TournamentMatch]],
) -> list[list[list[TournamentMatch]]]:
    """Split columns that are too long along the branches of the tree."""
    wanted = ceil(max(len(c) for c in columns) / BRACKET_COLUMN_SIZE)
    roots = columns[-1]
    if wanted < 2 or len(roots) < 2:
        return [[list(c) for c in columns]]

    size = ceil(len(roots) / wanted)
    page_of_root = {m.id: i // size for i, m in enumerate(roots)}
    by_id = {m.id: m for c in columns for m in c}

    def page_of(match: TournamentMatch) -> int:
        while match.id not in page_of_root:
            if match.next_match_id not in by_id:
                return 0
            match = by_id[match.next_match_id]
        return page_of_root[match.id]

    return [
        [[m for m in column if page_of(m) == page] for column in columns]
        for page in range(ceil(len(roots) / size))
    ]


class _Tree:
    """What all matches of one bracket need to be described."""

    def __init__(self, data: TournamentData, double: bool) -> None:
        self.data = data
        self.unplayed = match_feeder_labels.unplayed_match_ids(
            data.matches, data.contestants_by_match
        )
        self.live = {m.id for m in select_live_matches(data)}

        main = _rounds(
            [m for m in data.matches if m.bracket != Bracket.THIRD_PLACE]
        )
        short_names = {}
        if not double:
            for heading, matches in zip(
                _headings(main, double), main, strict=True
            ):
                for m in matches:
                    short_names[m.id] = (
                        f'{heading} {(m.match_order or 0) + 1}'
                        if len(matches) > 1
                        else heading
                    )
        self.slot_labels = match_feeder_labels.open_slot_labels(
            data.matches,
            data.contestants_by_match,
            lambda m: short_names.get(m.id) or build_match_label(m),
        )
        # No entrant, and no open feeder that could still bring one.
        self.dead = {
            m.id
            for m in data.matches
            if str(m.id) not in self.slot_labels
            and not _sides(data.contestants_by_match.get(m.id, []))
        }

    def describe(
        self,
        match: TournamentMatch,
        joins_next: bool,
        previous: Sequence[TournamentMatch] | None,
    ) -> BracketMatch:
        data = self.data
        contestants = _sides(data.contestants_by_match.get(match.id, []))[:2]
        display = data.results.get(match.id)
        disputed = display is not None and display.disputed
        decided = match.confirmed_by is not None and not disputed
        ruling = display if display is not None and display.is_ruled else None
        winner = _winner_key(display, contestants) if decided else None

        sides = []
        for contestant in contestants:
            state = 'open'
            if winner is not None:
                state = 'win' if _side_key(contestant) == winner else 'lose'
            sides.append(
                BracketSide(
                    name=_name(data, contestant),
                    score=contestant.score
                    if decided and ruling is None
                    else None,
                    state=state,
                )
            )

        labels = list(self.slot_labels.get(str(match.id), []))
        while len(sides) < 2:
            if labels:
                name = labels.pop(0)
            else:
                name = gettext('Bye')
            sides.append(BracketSide(name=name, score=None, state='open'))

        words: list[str | None] = []
        if match.bracket == Bracket.THIRD_PLACE:
            words.append(gettext('Third place match'))
        if disputed:
            words.append(gettext('Under review'))
        elif ruling:
            words.append(ruling.word)

        # The engine does not link a dead match to a following one.
        unfed = previous is not None and not any(
            m.next_match_id == match.id and m.id not in self.dead
            for m in previous
        )

        return BracketMatch(
            sides=(sides[0], sides[1]),
            live=match.id in self.live,
            word=' \u00b7 '.join(filter(None, words)) or None,
            joins_next=joins_next,
            is_third_place=match.bracket == Bracket.THIRD_PLACE,
            is_dead=match.id in self.dead,
            is_unfed=unfed,
        )


def _slice_table(
    table: StandingsTable, start: int, size: int
) -> StandingsTable:
    rows = table.rows[start : start + size]
    return replace(
        table,
        rows=rows,
        qualified_count=min(max(table.qualified_count - start, 0), len(rows)),
    )


def _advance_note(count: int) -> str | None:
    if count < 1:
        return None

    if count == 1:
        return gettext('First place advances')

    return gettext('The top %(count)s advance', count=count)
