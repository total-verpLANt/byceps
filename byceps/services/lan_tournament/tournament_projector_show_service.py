"""
byceps.services.lan_tournament.tournament_projector_show_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Load the data of a projector screen in batches and build its pages.

Reads only. The number of queries does not grow with the number of
matches.
"""

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import replace
from datetime import datetime, UTC
from functools import partial
from uuid import UUID

from flask_babel import gettext
from sqlalchemy.exc import SQLAlchemyError
import structlog

from byceps.services.user import user_service

from . import (
    projector_pages,
    tournament_dispute_service,
    tournament_match_service,
    tournament_projector_repository,
    tournament_repository,
    tournament_ruling_repository,
    tournament_score_service,
    tournament_service,
)
from .lan_tournament_view_helpers import (
    build_ffa_standings,
    build_live_scores,
    build_round_robin_standings,
    match_display_sort_key,
    order_leaderboard,
)
from .models.bracket import Bracket
from .models.contestant_type import ContestantType
from .models.elimination_mode import EliminationMode
from .models.game_format import GameFormat
from .models.match_readiness import (
    derive_match_readiness,
    ReadinessDisplayStatus,
)
from .models.projector_screen import (
    ProjectorScreen,
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
from .models.score_submission import ScoreSubmission
from .models.tournament import Tournament, TournamentID
from .models.tournament_status import TournamentStatus
from .projector_pages import ScreenPage, StandingsTable, TournamentData
from .ruling_view_helpers import build_result_displays

from .tournament_domain_service import (
    elimination_mode_for_phase,
    game_format_for_phase,
)
from .tournament_schedule_domain_service import checkin_refusal


log = structlog.get_logger()

_HIDDEN = (None, TournamentStatus.DRAFT, TournamentStatus.CANCELLED)
_RUNNING = (TournamentStatus.ONGOING, TournamentStatus.PAUSED)
_ELIMINATION = (
    EliminationMode.SINGLE_ELIMINATION,
    EliminationMode.DOUBLE_ELIMINATION,
)


def build_pages(screen: ProjectorScreen, now: datetime) -> list[ScreenPage]:
    """Return the pages the screen shows at `now` (aware UTC)."""
    loader = _Loader(screen, now)
    builders: dict[ScreenView, Callable[[], list[ScreenPage]]] = {
        ScreenView.NOW: loader.build_now,
        ScreenView.RESULTS: loader.build_results,
        ScreenView.STARTS: loader.build_starts,
        ScreenView.WINNERS: loader.build_winners,
        ScreenView.STANDINGS: loader.build_standings,
    }

    parts: dict[ScreenView, list[ScreenPage]] = {}
    for view in loader.views:
        try:
            parts[view] = builders[view]()
        except SQLAlchemyError:
            raise
        except Exception:
            log.exception(
                'Projector view left out',
                screen_id=str(screen.id),
                view=view.value,
            )

    idle = projector_pages.build_idle_page(loader.tournaments, now)
    return projector_pages.assemble_pages(screen.settings, parts, idle)


class _Loader:
    """What the views of one screen need, loaded once for all of them."""

    def __init__(self, screen: ProjectorScreen, now: datetime) -> None:
        settings = screen.settings
        self.now = now
        self.views = _views(settings)

        visible = [
            t
            for t in tournament_repository.get_tournaments_for_party(
                screen.party_id
            )
            if t.tournament_status not in _HIDDEN
        ]
        if settings.mode == ScreenMode.BRACKET:
            # The chosen tournament, whatever the selection of the show is.
            standings = [
                t for t in visible if t.id == settings.bracket_tournament_id
            ]
        else:
            if settings.tournament_ids is not None:
                selected = set(settings.tournament_ids)
                visible = [t for t in visible if t.id in selected]
            standings = [t for t in visible if t.tournament_status in _RUNNING]
        self.tournaments = visible

        ongoing = _with_status(visible, TournamentStatus.ONGOING)
        completed = _with_status(visible, TournamentStatus.COMPLETED)
        third_place: list[Tournament] = []
        if ScreenView.NOW in self.views:
            third_place = [t for t in completed if _may_owe_third_place(t)]
        elif settings.mode == ScreenMode.BRACKET:
            third_place = [t for t in standings if _may_owe_third_place(t)]
        third_place_ids = {t.id for t in third_place}
        scopes = {
            ScreenView.NOW: ongoing + third_place,
            ScreenView.RESULTS: visible,
            ScreenView.STARTS: [],
            ScreenView.WINNERS: completed,
            ScreenView.STANDINGS: standings,
        }
        self.ongoing_ids = [t.id for t in ongoing]
        self.completed_ids = [t.id for t in completed]
        self.standing_ids = [t.id for t in standings]

        live_views = {ScreenView.NOW, ScreenView.STANDINGS}
        disputable = self.ongoing_ids + self.completed_ids
        self.disputed_ids: set[TournamentID] = set()
        if disputable and {*live_views, ScreenView.WINNERS} & set(self.views):
            self.disputed_ids = {
                dispute.tournament_id
                for dispute in (
                    tournament_ruling_repository.get_open_disputes_for_scope(
                        screen.party_id, disputable
                    )
                )
            }
        locked: dict[TournamentID, frozenset] = {}
        if live_views & set(self.views):
            locked = {
                i: frozenset(
                    tournament_dispute_service.get_locks_for_tournament(i)
                )
                for i in [*self.ongoing_ids, *third_place_ids]
                if i in self.disputed_ids
            }

        matches = tournament_repository.get_matches_for_tournaments(
            {t.id for view in self.views for t in scopes[view]}
        )
        self.contestants = tournament_repository.get_contestants_for_matches(
            [m.id for m in matches]
        )
        self.names: dict[str, str] = {}
        self._load_names(
            {c.team_id for cs in self.contestants.values() for c in cs},
            {c.participant_id for cs in self.contestants.values() for c in cs},
        )

        self.rulings = (
            tournament_ruling_repository.get_public_rulings_for_tournaments(
                [t.id for t in visible]
                if ScreenView.RESULTS in self.views
                else self.standing_ids
            )
            if {ScreenView.RESULTS, ScreenView.STANDINGS} & set(self.views)
            else {}
        )

        counted = {
            ScreenView.STARTS,
            ScreenView.WINNERS,
            ScreenView.STANDINGS,
        }
        counts: dict[TournamentID, int] = {}
        team_counts: dict[TournamentID, int] = {}
        if counted & set(self.views):
            ids = [t.id for t in visible]
            counts = (
                tournament_repository.get_participant_counts_for_tournaments(
                    ids
                )
            )
            team_counts = tournament_repository.get_team_counts_for_tournaments(
                ids
            )

        ended_at: dict[TournamentID, datetime] = {}
        ended_ids = (
            self.completed_ids
            if ScreenView.WINNERS in self.views
            else list(third_place_ids)
        )
        if ended_ids:
            ended_at = tournament_projector_repository.get_completion_log_times(
                ended_ids
            )

        matches_by_tournament: dict[TournamentID, list] = {}
        for match in matches:
            matches_by_tournament.setdefault(match.tournament_id, []).append(
                match
            )

        self.data: dict[TournamentID, TournamentData] = {}
        for t in visible:
            own = sorted(
                matches_by_tournament.get(t.id, []),
                key=partial(match_display_sort_key, tournament=t),
            )
            ended = None
            if t.tournament_status == TournamentStatus.COMPLETED:
                # Automatic endings write no log entry.
                times = [_utc(m.confirmed_at) for m in own if m.confirmed_at]
                if t.id in ended_at:
                    times.append(_utc(ended_at[t.id]))
                ended = max(times, default=None)
            entrants = (
                team_counts
                if t.contestant_type == ContestantType.TEAM
                else counts
            )
            self.data[t.id] = TournamentData(
                tournament=t,
                matches=tuple(own),
                contestants_by_match=self.contestants,
                names=self.names,
                results={},
                ready_match_ids=frozenset(),
                entrant_count=entrants.get(t.id, 0),
                check_in_open=checkin_refusal(t, self.now) is None,
                ended_at=ended,
                podium=(None, None, None),
                tables=(),
                locked_match_ids=locked.get(t.id, frozenset()),
                third_place_open=t.id in third_place_ids
                and ended is not None
                and self.now - ended < projector_pages.WINNER_DURATION,
            )

    def build_now(self) -> list[ScreenPage]:
        parts = [
            data
            for data in self.data.values()
            if data.tournament.tournament_status == TournamentStatus.ONGOING
            or data.third_place_open
        ]
        pairings = tournament_repository.get_match_pairings_for_matches(
            [m.id for data in parts for m in data.matches]
        )
        live = build_live_scores(
            [data.tournament for data in parts],
            [m for data in parts for m in data.matches],
        )
        ready_parts = []
        for data in parts:
            tournament = data.tournament
            ready = frozenset(
                m.id
                for m in data.matches
                if derive_match_readiness(
                    m,
                    self.contestants.get(m.id, []),
                    pairing=pairings.get(m.id),
                    supports_readiness=game_format_for_phase(
                        tournament, m.phase
                    )
                    is GameFormat.ONE_V_ONE,
                ).status
                is ReadinessDisplayStatus.BOTH_READY
            )
            ready_parts.append(
                replace(data, ready_match_ids=ready, live=live)
            )

        return projector_pages.build_now_pages(ready_parts)

    def build_results(self) -> list[ScreenPage]:
        page = projector_pages.build_results_page(
            [self._with_results(data) for data in self.data.values()]
        )
        return [] if page is None else [page]

    def build_starts(self) -> list[ScreenPage]:
        groups = projector_pages.build_start_groups(
            list(self.data.values()), self.now
        )
        return projector_pages.build_start_pages(groups)

    def build_winners(self) -> list[ScreenPage]:
        recent = [
            data
            for i in self.completed_ids
            if i not in self.disputed_ids
            and (data := self.data[i]).ended_at is not None
            and self.now - data.ended_at < projector_pages.WINNER_DURATION
        ]
        winners = tournament_service.get_winner_display_names(
            [data.tournament for data in recent]
        )

        parts = []
        for data in recent:
            first = winners.get(data.tournament.id)
            if first is None:
                podium = self._load_podium_without_winner(data)
                parts.append(replace(data, podium=podium))
                continue
            rest = tournament_service.resolve_podium_display_names(
                data.tournament
            )
            parts.append(
                replace(
                    data,
                    podium=(first, rest['runner_up'], rest['bronze']),
                )
            )

        return projector_pages.build_winner_pages(parts, self.now)

    def _load_podium_without_winner(
        self, data: TournamentData
    ) -> tuple[str | None, str | None, str | None]:
        """Return the best three of a tournament ended by hand.

        A knockout bracket or a double elimination of lobbies that ended
        before its final has no winner.
        """
        tournament = data.tournament
        nobody = None, None, None
        if tournament.winner_team_id or tournament.winner_participant_id:
            return nobody

        phase = 2 if tournament.has_playoffs else 1
        game_format = game_format_for_phase(tournament, phase)
        if game_format is GameFormat.FREE_FOR_ALL:
            places = self._ffa_places(data, phase)
        elif tournament_match_service.is_plain_round_robin(tournament):
            places = self._round_robin_places(data)
        elif (
            game_format is GameFormat.HIGHSCORE and not tournament.has_playoffs
        ):
            places = self._leaderboard_places(tournament)
        else:
            return nobody

        self._load_contestant_names(
            tournament, [i for ids in places.values() for i in ids]
        )
        missing = (
            gettext('Deleted team')
            if tournament.contestant_type == ContestantType.TEAM
            else gettext('Deleted participant')
        )
        first, second, third = (
            ' / '.join(self.names.get(i, missing) for i in places[place])
            if places.get(place)
            else None
            for place in (1, 2, 3)
        )
        return first, second, third

    def _load_contestant_names(
        self, tournament: Tournament, contestant_ids: Sequence[str]
    ) -> None:
        ids = {UUID(i) for i in contestant_ids if i not in self.names}
        if tournament.contestant_type == ContestantType.TEAM:
            self._load_names(ids, set())
        else:
            self._load_names(set(), ids)

    def _leaderboard_places(
        self, tournament: Tournament
    ) -> dict[int, list[str]]:
        entries = tournament_score_service.get_leaderboard(
            tournament.id
        ).unwrap_or([])
        disqualified = tournament_service.get_disqualified_contestant_ids(
            tournament
        )
        best = [
            contestant_id
            for e in entries
            if (contestant_id := str(e.team_id or e.participant_id))
            not in disqualified
        ]
        return {place: [i] for place, i in enumerate(best[:3], 1)}

    def _round_robin_places(self, data: TournamentData) -> dict[int, list[str]]:
        """Return the places of the ranking; shared ranks stay together."""
        if len({m.group_order for m in data.matches}) > 1:
            return {}

        played = {
            str(c.team_id or c.participant_id)
            for m in data.matches
            if m.confirmed_by is not None
            for c in self.contestants.get(m.id, [])
        }
        standing = tournament_match_service.plain_round_robin_standing(
            data.tournament
        )
        disqualified = tournament_service.get_disqualified_contestant_ids(
            data.tournament
        )
        entries = [
            e
            for e in standing.ranking.entries
            if e.contestant_id in played and e.contestant_id not in disqualified
        ]

        places: dict[int, list[str]] = {}
        for entry in entries:
            place = 1 + sum(other.rank < entry.rank for other in entries)
            places.setdefault(place, []).append(entry.contestant_id)
        return places

    def _ffa_places(
        self, data: TournamentData, phase: int
    ) -> dict[int, list[str]]:
        """Return the places of a lone last lobby, else of the point table."""
        matches = [m for m in data.matches if m.phase == phase]
        confirmed = [m for m in matches if m.confirmed_by is not None]
        if not confirmed:
            return {}

        disqualified = tournament_service.get_disqualified_contestant_ids(
            data.tournament
        )
        finals = [m for m in confirmed if m.bracket == Bracket.GRAND_FINAL]
        if not finals:
            if any(m.bracket == Bracket.LOSERS for m in matches):
                return {}
            last_round = max(m.round or 0 for m in confirmed)
            finals = [m for m in matches if (m.round or 0) == last_round]

        if len(finals) == 1:
            placed = sorted(
                (c.placement, str(c.team_id or c.participant_id))
                for c in self.contestants.get(finals[0].id, [])
                if c.placement is not None
            )
            # The places behind a disqualified side close up.
            best = [i for _, i in placed if i not in disqualified]
            return {place: [i] for place, i in enumerate(best[:3], 1)}

        table = [
            row
            for row in build_ffa_standings(
                _match_data(replace(data, matches=tuple(matches))),
                disqualified_ids=disqualified,
            )
            if not row['disqualified']
        ]
        if not table:
            return {}

        top = table[0]['total_points']
        places = {
            1: [r['contestant_id'] for r in table if r['total_points'] == top]
        }
        for place, row in enumerate(table[:3], 1):
            if row['total_points'] != top:
                places[place] = [row['contestant_id']]
        return places

    def build_standings(self) -> list[ScreenPage]:
        parts = [self.data[i] for i in self.standing_ids]

        leaderboards: dict[TournamentID, list[ScoreSubmission]] = {}
        for data in parts:
            tournament = data.tournament
            if (
                game_format_for_phase(tournament, _shown_phase(tournament))
                is GameFormat.HIGHSCORE
            ):
                result = tournament_score_service.get_leaderboard(tournament.id)
                leaderboards[tournament.id] = result.unwrap_or([])
        entries = [e for es in leaderboards.values() for e in es]
        self._load_names(
            {e.team_id for e in entries},
            {e.participant_id for e in entries},
        )

        return [
            page
            for data in parts
            for page in self._build_tournament_pages(
                data, leaderboards.get(data.tournament.id, [])
            )
        ]

    def _build_tournament_pages(
        self, data: TournamentData, leaderboard: list[ScoreSubmission]
    ) -> list[ScreenPage]:
        tournament = data.tournament
        phase = _shown_phase(tournament)
        game_format = game_format_for_phase(tournament, phase)
        mode = elimination_mode_for_phase(tournament, phase)
        data = replace(
            data, matches=tuple(m for m in data.matches if m.phase == phase)
        )

        if game_format is GameFormat.ONE_V_ONE and mode in _ELIMINATION:
            return projector_pages.build_bracket_pages(
                self._with_results(data),
                game_format=game_format,
                elimination_mode=mode,
            )

        if game_format is GameFormat.HIGHSCORE:
            tables = _leaderboard_tables(data, leaderboard)
        elif game_format is GameFormat.FREE_FOR_ALL:
            tables = _ffa_tables(data)
        elif mode is EliminationMode.ROUND_ROBIN:
            tables = _round_robin_tables(data, phase)
        else:
            tables = ()

        return projector_pages.build_table_pages(replace(data, tables=tables))

    def _with_results(self, data: TournamentData) -> TournamentData:
        results = build_result_displays(
            data.tournament,
            data.matches,
            self.contestants,
            locked_by_match_id={},
            rulings=self.rulings,
        )
        return replace(data, results=results)

    def _load_names(self, team_ids: set, participant_ids: set) -> None:
        """Add the names of those contestants, removed ones included."""
        teams = tournament_repository.get_teams_by_ids(
            {i for i in team_ids if i and str(i) not in self.names}
        )
        for team in teams:
            self.names[str(team.id)] = team.name

        participants = tournament_repository.get_participants_by_ids(
            {i for i in participant_ids if i and str(i) not in self.names}
        )
        users = user_service.get_users_indexed_by_id(
            {p.user_id for p in participants}
        )
        for participant in participants:
            user = users.get(participant.user_id)
            if user is not None and user.screen_name:
                self.names[str(participant.id)] = user.screen_name


def _views(settings: ScreenSettings) -> tuple[ScreenView, ...]:
    if settings.mode == ScreenMode.MATCHES:
        return (ScreenView.NOW,)
    if settings.mode == ScreenMode.BRACKET:
        return (ScreenView.STANDINGS,)
    return tuple(v for v in ScreenView if v in settings.views)


def _with_status(
    tournaments: Iterable[Tournament], status: TournamentStatus
) -> list[Tournament]:
    return [t for t in tournaments if t.tournament_status == status]


def _may_owe_third_place(tournament: Tournament) -> bool:
    """Return `True` if a match for third place can outlive the end."""
    phase = 2 if tournament.has_playoffs else 1
    return (
        (tournament.winner_team_id or tournament.winner_participant_id)
        is not None
        and game_format_for_phase(tournament, phase) is GameFormat.ONE_V_ONE
        and elimination_mode_for_phase(tournament, phase)
        is EliminationMode.SINGLE_ELIMINATION
    )


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _shown_phase(tournament: Tournament) -> int:
    """Return the phase whose bracket or table the public sees."""
    released = tournament.playoff_released_at is not None
    return 2 if tournament.has_playoffs and released else 1


# -------------------------------------------------------------------- #
# tables


def _ranked_table(
    data: TournamentData,
    ranked: Sequence[tuple[str, tuple[str, ...]]],
    *,
    columns: tuple[str, ...],
    disqualified: Collection[str],
    heading: str | None = None,
    qualified_count: int = 0,
) -> StandingsTable:
    """Number the rows; `ranked` has the disqualified ones last."""
    team = data.tournament.contestant_type == ContestantType.TEAM
    missing = (
        gettext('Deleted team') if team else gettext('Deleted participant')
    )
    rows = tuple(
        (
            '\u2013' if contestant_id in disqualified else str(rank),
            data.names.get(contestant_id, missing),
            *cells,
        )
        for rank, (contestant_id, cells) in enumerate(ranked, 1)
    )
    return StandingsTable(
        heading=heading,
        columns=('', gettext('Team') if team else gettext('Player'), *columns),
        rows=rows,
        qualified_count=qualified_count,
    )


def _leaderboard_tables(
    data: TournamentData, leaderboard: list[ScoreSubmission]
) -> tuple[StandingsTable, ...]:
    if not leaderboard:
        return ()

    tournament = data.tournament
    disqualified = tournament_service.get_disqualified_contestant_ids(
        tournament
    )
    table = _ranked_table(
        data,
        [
            (str(e.team_id or e.participant_id), (str(e.score),))
            for e in order_leaderboard(leaderboard, disqualified)
        ],
        columns=(gettext('Score'),),
        disqualified=disqualified,
        qualified_count=tournament.playoff_qualifier_count or 0,
    )
    return (table,)


def _match_data(data: TournamentData) -> list[dict]:
    return [
        {'match': m, 'contestants': data.contestants_by_match.get(m.id, [])}
        for m in data.matches
    ]


def _ffa_tables(data: TournamentData) -> tuple[StandingsTable, ...]:
    if not data.matches:
        return ()

    disqualified = tournament_service.get_disqualified_contestant_ids(
        data.tournament
    )
    standings = build_ffa_standings(
        _match_data(data), disqualified_ids=disqualified
    )
    if not standings:
        return ()

    table = _ranked_table(
        data,
        [
            (
                row['contestant_id'],
                (str(row['rounds_played']), str(row['total_points'])),
            )
            for row in standings
        ],
        columns=(gettext('Rounds Played'), gettext('Points')),
        disqualified=disqualified,
    )
    return (table,)


def _round_robin_tables(
    data: TournamentData, phase: int
) -> tuple[StandingsTable, ...]:
    """Return one table per group, listing entrants without results too."""
    if not data.matches:
        return ()

    tournament = data.tournament
    disqualified = tournament_service.get_disqualified_contestant_ids(
        tournament
    )
    groups: dict[int, list[dict]] = {}
    for entry in _match_data(data):
        groups.setdefault(entry['match'].group_order or 0, []).append(entry)

    qualified = 0
    if tournament.has_playoffs and phase == 1:
        qualified = (
            tournament.playoff_qualifiers_per_group
            or tournament.playoff_qualifier_count
            or 0
        )

    tables = []
    for group, entries in sorted(groups.items()):
        standings = build_round_robin_standings(
            entries, disqualified_ids=disqualified
        )
        ranked = [
            (
                row.contestant_id,
                (
                    str(row.wins + row.draws + row.losses),
                    f'{row.score_for}:{row.score_against}',
                    str(row.points),
                ),
            )
            for row in standings
        ]
        listed = {contestant_id for contestant_id, _ in ranked}
        waiting = {
            str(c.team_id or c.participant_id)
            for entry in entries
            for c in entry['contestants']
            if c.team_id or c.participant_id
        } - listed
        ranked += [
            (contestant_id, ('0', '0:0', '0'))
            for contestant_id in sorted(
                waiting,
                key=lambda i: (data.names.get(i, '').casefold(), i),
            )
        ]
        ranked.sort(key=lambda row: row[0] in disqualified)

        heading = None
        if len(groups) > 1:
            heading = gettext('Group %(letter)s', letter=chr(ord('A') + group))
        tables.append(
            _ranked_table(
                data,
                ranked,
                columns=(
                    gettext('Matches played'),
                    gettext('Goals'),
                    gettext('Points'),
                ),
                disqualified=disqualified,
                heading=heading,
                qualified_count=qualified,
            )
        )

    return tuple(tables)
