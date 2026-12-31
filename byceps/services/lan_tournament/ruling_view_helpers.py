"""
byceps.services.lan_tournament.ruling_view_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

How pages show the result of a match, ruled or not, the form that decides
a match without a game, and the cards and forms of a disputed result.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import cast

from flask import abort, g
from flask_babel import gettext

from byceps.services.authn.session.models import CurrentUser
from byceps.services.user import user_service
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_disqualification_service,
    tournament_domain_service,
    tournament_match_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_ruling_service,
)
from .models.bracket import Bracket
from .models.elimination_mode import EliminationMode
from .models.match_ruling import (
    DisputeResolution,
    PublicMatchRulings,
    PublicRuling,
    RulingKind,
    RulingReason,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_match import (
    CorrectionCase,
    TournamentMatch,
    TournamentMatchID,
)
from .models.tournament_match_to_contestant import TournamentMatchToContestant
from .models.tournament_participant import TournamentParticipant
from .models.tournament_status import TournamentStatus


RULED_KINDS = frozenset(
    kind.value for kind in RulingKind if kind is not RulingKind.DISPUTE
)

_DECISION_KINDS = frozenset(
    {
        RulingKind.DEFWIN,
        RulingKind.RANDOM_DEFWIN,
        RulingKind.DISQUALIFICATION,
    }
)
_SCOPES = ('match', 'tournament')
_RESOLUTIONS = ('uphold', 'correct')
_CRITICAL_CASES = frozenset(
    {
        CorrectionCase.CONFIRMED_DOWNSTREAM,
        CorrectionCase.BRACKET_RESET_DELETION,
    }
)

# Keep these static msgids; the views translate them.
SIDE_REQUIRED_ERROR = 'Please choose a side.'
DRAW_CONFIRMATION_ERROR = 'Please confirm the draw.'

_DRAFT_KEY = 'lan_tournament_decision_draft'
_DISPUTE_DRAFT_KEY = 'lan_tournament_dispute_draft'
_RESOLUTION_DRAFT_KEY = 'lan_tournament_resolution_draft'
_CORRECTION_DRAFT_KEY = 'lan_tournament_correction_draft'

_REASON_LABELS: dict[RulingReason, Callable[[], str]] = {
    RulingReason.OTHER_TOURNAMENT: lambda: gettext(
        'Playing in another tournament'
    ),
    RulingReason.NOT_READY: lambda: gettext('Not ready in time'),
    RulingReason.GAVE_UP: lambda: gettext('Gave up'),
    RulingReason.OTHER: lambda: gettext('Other reason'),
}

# `word` for lists and small cards, `long_word` for match page and bracket.
_WORDS: dict[str, tuple[Callable[[], str], Callable[[], str]]] = {
    'defwin': (lambda: gettext('Defwin'), lambda: gettext('Defwin')),
    'random_defwin': (
        lambda: gettext('Defwin'),
        lambda: gettext('Random defwin'),
    ),
    'disqualification': (
        lambda: gettext('Disqualified'),
        lambda: gettext('Disqualified'),
    ),
    'bye': (lambda: gettext('Bye'), lambda: gettext('Bye')),
}


@dataclass(frozen=True, kw_only=True)
class MatchRef:
    """A match named in a sentence, for example the one under review."""

    id: TournamentMatchID
    label: str


@dataclass(frozen=True, kw_only=True)
class ResultDisplay:
    """What a page shows instead of, or beside, the score of a match.

    `kind` is 'score', 'bye', 'defwin', 'random_defwin',
    'disqualification' or 'none'. `winner_side` is the participant or team
    ID of the winner of a ruled match or a bye. No score of a ruled match
    may be shown; there is no field for the internal note.
    """

    kind: str
    word: str | None = None
    long_word: str | None = None
    status: str | None = None
    winner_side: str | None = None
    disputed: bool = False
    locked_by: MatchRef | None = None

    @property
    def is_ruled(self) -> bool:
        return self.kind in RULED_KINDS


@dataclass(frozen=True, kw_only=True)
class DecisionCard:
    """What the match page says about a match decided without a game."""

    kind: str
    title: str
    winner_name: str | None
    loser_name: str | None
    reason: str | None
    public_text: str | None
    decided_by: str
    # Naive UTC.
    decided_at: datetime
    whole_tournament: bool
    # Only set for admins and the orgas of the tournament.
    internal_note: str | None


@dataclass(frozen=True, kw_only=True)
class SideOption:
    side_id: str
    name: str


@dataclass(frozen=True, kw_only=True)
class DecisionForm:
    """The offer to decide a match, with the input of a refused submit."""

    sides: tuple[SideOption, ...]
    reasons: tuple[tuple[str, str], ...]
    offers_tournament_scope: bool
    names_losers_bracket: bool
    values: Mapping[str, str] = field(default_factory=dict)

    @property
    def is_open(self) -> bool:
        return bool(self.values)


@dataclass(frozen=True, kw_only=True)
class DisputeForm:
    """The offer to dispute a reported result, to the other side."""

    reporter_name: str | None  # `None`: entered by the server
    score: str
    # Naive UTC; `None`: until a following match has a result.
    until: datetime | None
    locks_matches: bool
    values: Mapping[str, str] = field(default_factory=dict)

    @property
    def is_open(self) -> bool:
        return bool(self.values)


@dataclass(frozen=True, kw_only=True)
class DisputeCard:
    """What the match page says while the result is under review."""

    disputer_name: str
    # Naive UTC.
    created_at: datetime
    # Only set for the players of the two sides.
    reason: str | None
    sent_by_user: bool
    may_withdraw: bool
    locks_matches: bool


@dataclass(frozen=True, kw_only=True)
class ResolvedCard:
    """The orga's decision on a dispute about the current result."""

    corrected: bool
    public_text: str
    # Naive UTC.
    decided_at: datetime


@dataclass(frozen=True, kw_only=True)
class LockCard:
    """The disputed match that a match waits for."""

    match_id: TournamentMatchID
    label: str
    may_report_ready: bool


@dataclass(frozen=True, kw_only=True)
class ScoreField:
    side_id: str
    name: str
    score: int | None


@dataclass(frozen=True, kw_only=True)
class ResolutionForm:
    """The orga's decision of an open dispute."""

    disputer_name: str
    # Naive UTC.
    created_at: datetime
    age: str
    reporter_name: str | None  # `None`: entered by the server
    score: str
    reason: str
    sides: tuple[ScoreField, ...]
    locked_labels: tuple[str, ...]
    locks_all_playoffs: bool
    # The msgid why the result cannot be corrected now.
    correction_refusal: str | None
    released: bool
    # Only set where a correction has to be acknowledged.
    critical_case: str | None
    affected_matches: tuple[TournamentMatch, ...]
    ack_match_ids: str
    max_score: int
    values: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class RulingPanel:
    """Everything the match page needs about rulings."""

    result: ResultDisplay | None = None
    card: DecisionCard | None = None
    form: DecisionForm | None = None
    dispute_form: DisputeForm | None = None
    dispute: DisputeCard | None = None
    resolved: ResolvedCard | None = None
    resolution: ResolutionForm | None = None
    lock: LockCard | None = None
    # The input of a refused result correction.
    correction: Mapping[str, str] = field(default_factory=dict)

    @property
    def is_ruled(self) -> bool:
        return self.result is not None and self.result.is_ruled


@dataclass(frozen=True, kw_only=True)
class DecisionRequest:
    """A submitted decision, read from the form."""

    kind: RulingKind
    # `None` for a draw.
    subject: TournamentMatchToContestant | None = None
    whole_tournament: bool = False
    reason: RulingReason | None = None
    public_text: str | None = None
    internal_note: str | None = None


@dataclass(frozen=True, kw_only=True)
class ResolutionRequest:
    """A submitted decision on a dispute, read from the form."""

    correct: bool
    public_text: str
    scores: dict[tournament_ruling_service.SideID, int] = field(
        default_factory=dict
    )
    acknowledged: bool = False
    acknowledged_match_ids: Sequence[TournamentMatchID] = ()


def build_ruling_panel(
    match: TournamentMatch,
    tournament: Tournament,
    user: CurrentUser,
    *,
    is_orga: bool,
) -> RulingPanel:
    """Return the ruling context of the match page.

    `is_orga` allows the internal note and the orga's forms. A form is
    only there when the services would take its input.
    """
    contestants = tournament_match_service.get_contestants_for_match(match.id)
    rulings = tournament_ruling_repository.get_public_rulings_for_matches(
        [match.id]
    )
    locks = get_locks(tournament.id) if match.confirmed_by is None else {}
    result = build_result_displays(
        tournament,
        [match],
        {match.id: contestants},
        locked_by_match_id=locks,
        rulings=rulings,
    ).get(match.id)

    sides = [c for c in contestants if _side_id(c) is not None]
    entry = rulings.get(match.id)
    decision = entry.decision if entry else None

    card = None
    if decision is not None:
        card = _build_card(tournament, match, sides, decision, is_orga=is_orga)

    form = None
    if (
        is_orga
        and user.authenticated
        and match.id not in locks
        and _takes_decision(tournament, match, sides)
    ):
        form = _build_form(tournament, match, sides)

    dispute_form = None
    if (
        user.authenticated
        and match.confirmed_by is not None
        and decision is None
        and len(sides) == 2
    ):
        dispute_form = _build_dispute_form(match, sides, user)

    dispute = None
    resolved = None
    resolution = None
    ruling = entry.dispute if entry else None
    if result is not None and result.disputed and ruling is not None:
        waiting = _find_waiting_matches(match)
        dispute = _build_dispute_card(match, sides, ruling, user, waiting)
        if is_orga and user.authenticated:
            resolution = _build_resolution(
                tournament, match, sides, ruling, waiting
            )
    elif ruling is not None:
        resolved = _build_resolved_card(match, ruling)

    lock = None
    if result is not None and result.locked_by is not None:
        lock = LockCard(
            match_id=result.locked_by.id,
            label=result.locked_by.label,
            may_report_ready=len(sides) == 2
            and _find_own_side(match, sides, user) is not None,
        )

    return RulingPanel(
        result=result,
        card=card,
        form=form,
        dispute_form=dispute_form,
        dispute=dispute,
        resolved=resolved,
        resolution=resolution,
        lock=lock,
        correction=_take_input(_CORRECTION_DRAFT_KEY, match.id),
    )


def parse_decision_form(
    form: Mapping[str, str],
    contestants: Sequence[TournamentMatchToContestant],
) -> Result[DecisionRequest, str]:
    """Read a submitted decision.

    A value that the page does not offer is a `400`. Fields that do not
    belong to the kind are ignored.
    """
    try:
        kind = RulingKind(form.get('kind', ''))
    except ValueError:
        abort(400)
    if kind not in _DECISION_KINDS:
        abort(400)

    if kind is RulingKind.RANDOM_DEFWIN:
        if not form.get('confirm_draw'):
            return Err(DRAW_CONFIRMATION_ERROR)
        return Ok(DecisionRequest(kind=kind))

    sides = {
        side_id: c for c in contestants if (side_id := _side_id(c)) is not None
    }
    chosen = form.get('side', '')
    if chosen and chosen not in sides:
        abort(400)

    reason = None
    whole_tournament = False
    if kind is RulingKind.DEFWIN:
        value = form.get('reason', '')
        if value:
            try:
                reason = RulingReason(value)
            except ValueError:
                abort(400)
    else:
        scope = form.get('scope') or 'match'
        if scope not in _SCOPES:
            abort(400)
        whole_tournament = scope == 'tournament'

    if not chosen:
        return Err(SIDE_REQUIRED_ERROR)

    return Ok(
        DecisionRequest(
            kind=kind,
            subject=sides[chosen],
            whole_tournament=whole_tournament,
            reason=reason,
            public_text=form.get('public_text'),
            internal_note=form.get('internal_note'),
        )
    )


def submit_decision(
    match: TournamentMatch,
    tournament: Tournament,
    request: DecisionRequest,
    initiator: CurrentUser,
    *,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
) -> Result[str, str]:
    """Hand the decision to its service; return the text of success.

    The error is the msgid of the service. The coin fields only count
    for a disqualification from the tournament.
    """
    subject = request.subject
    if subject is None:
        drawn = tournament_ruling_service.draw_random_winner(
            match.id, initiator.id
        )
        if drawn.is_err():
            return Err(drawn.unwrap_err())
        contestants = tournament_match_service.get_contestants_for_match(
            match.id
        )
        name = _resolve_names(tournament, contestants)[str(drawn.unwrap())]
        return Ok(gettext('The draw is done. %(name)s wins.', name=name))

    if request.whole_tournament:
        side_id = _side_id(subject) or ''
        name = _resolve_names(tournament, [subject])[side_id]
        disqualified = tournament_disqualification_service.disqualify(
            tournament.id,
            participant_id=subject.participant_id,
            team_id=subject.team_id,
            public_text=request.public_text or '',
            internal_note=request.internal_note,
            initiator=initiator,
            match_id=match.id,
            ack_coin_overbook=ack_coin_overbook,
            coin_overbook_reason=coin_overbook_reason,
        )
        if disqualified.is_err():
            return Err(disqualified.unwrap_err())
        return Ok(
            gettext(
                '%(name)s has been disqualified from the tournament.',
                name=name,
            )
        )

    decided = tournament_ruling_service.decide_match(
        match.id,
        initiator.id,
        kind=request.kind,
        # A side of the form always has one of the two IDs.
        subject_id=cast(
            tournament_ruling_service.SideID,
            subject.team_id or subject.participant_id,
        ),
        reason=request.reason,
        public_text=request.public_text,
        internal_note=request.internal_note,
    )
    if decided.is_err():
        return Err(decided.unwrap_err())
    return Ok(gettext('The match has been decided.'))


def parse_resolution_form(
    form: Mapping[str, str],
    tournament: Tournament,
    contestants: list[TournamentMatchToContestant],
) -> Result[ResolutionRequest, str]:
    """Read a submitted decision on a dispute.

    The error is translated already, as that of the score parser. A
    value that the page does not offer is a `400`.
    """
    # Lazy: the view helpers import this module.
    from . import lan_tournament_view_helpers as view_helpers

    decision = form.get('decision', '')
    if not decision:
        return Err(gettext('Please choose a decision.'))
    if decision not in _RESOLUTIONS:
        abort(400)

    public_text = form.get('public_text', '')
    if decision == 'uphold':
        return Ok(ResolutionRequest(correct=False, public_text=public_text))

    parsed = view_helpers.parse_submitted_contestant_scores(
        contestants,
        tournament,
        form,
        field_prefix='corrected_score_',
        allow_all_blank=False,
    )
    if parsed.is_err():
        return Err(parsed.unwrap_err())

    return Ok(
        ResolutionRequest(
            correct=True,
            public_text=public_text,
            scores=parsed.unwrap(),
            acknowledged=bool(form.get('ack_critical')),
            acknowledged_match_ids=view_helpers.parse_match_ids(
                form.get('ack_match_ids', '')
            ),
        )
    )


def submit_resolution(
    match_id: TournamentMatchID,
    request: ResolutionRequest,
    initiator: CurrentUser,
    *,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
) -> Result[str, str]:
    """Hand the decision to the dispute service; return the text of success.

    The error is the msgid of the service. The coin fields only count
    for a correction.
    """
    # Lazy, as in `get_locks`.
    from . import tournament_dispute_service

    if not request.correct:
        upheld = tournament_dispute_service.uphold_result(
            match_id, initiator.id, request.public_text
        )
        if upheld.is_err():
            return Err(upheld.unwrap_err())
        return Ok(gettext('The result stays. The dispute is closed.'))

    corrected = tournament_dispute_service.correct_disputed_result(
        match_id,
        initiator.id,
        request.scores,
        request.public_text,
        acknowledged=request.acknowledged,
        acknowledged_match_ids=request.acknowledged_match_ids,
        ack_coin_overbook=ack_coin_overbook,
        coin_overbook_reason=coin_overbook_reason,
    )
    if corrected.is_err():
        return Err(corrected.unwrap_err())
    return Ok(gettext('The result has been corrected. The dispute is closed.'))


def keep_decision_input(
    match_id: TournamentMatchID, form: Mapping[str, str]
) -> None:
    """Keep what the orga entered, so a refusal does not lose it."""
    _keep_input(_DRAFT_KEY, match_id, form)


def keep_dispute_input(
    match_id: TournamentMatchID, form: Mapping[str, str]
) -> None:
    """Keep what the player entered, so a refusal does not lose it."""
    _keep_input(_DISPUTE_DRAFT_KEY, match_id, form)


def keep_resolution_input(
    match_id: TournamentMatchID, form: Mapping[str, str]
) -> None:
    """Keep the orga's decision of a dispute, so a refusal does not lose it."""
    _keep_input(_RESOLUTION_DRAFT_KEY, match_id, form)


def keep_correction_input(
    match_id: TournamentMatchID, form: Mapping[str, str]
) -> None:
    """Keep the orga's result correction, so a refusal does not lose it."""
    _keep_input(_CORRECTION_DRAFT_KEY, match_id, form)


def _keep_input(
    key: str, match_id: TournamentMatchID, form: Mapping[str, str]
) -> None:
    # For this request only: the session cookie cannot hold long texts.
    setattr(g, key, (str(match_id), dict(form.items())))


def _take_input(key: str, match_id: TournamentMatchID) -> dict[str, str]:
    kept_match_id, fields = g.pop(key, (None, {}))
    return fields if kept_match_id == str(match_id) else {}


def _takes_decision(
    tournament: Tournament,
    match: TournamentMatch,
    sides: Sequence[TournamentMatchToContestant],
) -> bool:
    """Tell if the services would take a decision; the locks aside."""
    # Lazy: the view helpers import this module.
    from . import lan_tournament_view_helpers as view_helpers

    return (
        match.confirmed_by is None
        and len(sides) == 2
        and tournament_match_service.allows_result_changes(tournament)
        and not view_helpers.match_uses_placements(tournament, match)
        and tournament_match_service._refuse_phase1_change_after_release(
            tournament, match
        ).is_ok()
    )


def _build_form(
    tournament: Tournament,
    match: TournamentMatch,
    sides: Sequence[TournamentMatchToContestant],
) -> DecisionForm:
    names = _resolve_names(tournament, sides)
    mode = tournament_domain_service.elimination_mode_for_phase(
        tournament, match.phase
    )

    return DecisionForm(
        sides=tuple(
            SideOption(side_id=side_id, name=names[side_id])
            for side_id in (str(c.team_id or c.participant_id) for c in sides)
        ),
        reasons=tuple(
            (reason.value, label()) for reason, label in _REASON_LABELS.items()
        ),
        # The disqualification service refuses an ended tournament.
        offers_tournament_scope=tournament.tournament_status
        not in (TournamentStatus.COMPLETED, TournamentStatus.CANCELLED),
        names_losers_bracket=match.bracket is Bracket.WINNERS
        and mode is EliminationMode.DOUBLE_ELIMINATION,
        values=_take_input(_DRAFT_KEY, match.id),
    )


def _build_dispute_form(
    match: TournamentMatch,
    sides: Sequence[TournamentMatchToContestant],
    user: CurrentUser,
) -> DisputeForm | None:
    # Lazy, as in `get_locks`.
    from . import tournament_dispute_service

    allowed = tournament_dispute_service.dispute_gate(match, user.id)
    if allowed.is_err():
        return None
    side = allowed.unwrap()

    return DisputeForm(
        reporter_name=side.reporter_name,
        score=_score_text(sides),
        until=side.until,
        locks_matches=bool(_find_waiting_matches(match)),
        values=_take_input(_DISPUTE_DRAFT_KEY, match.id),
    )


def _build_dispute_card(
    match: TournamentMatch,
    sides: Sequence[TournamentMatchToContestant],
    dispute: PublicRuling,
    user: CurrentUser,
    waiting: Sequence[TournamentMatch],
) -> DisputeCard:
    own_side = _find_own_side(match, sides, user)
    may_withdraw = own_side is not None and own_side == _subject_side_id(
        dispute
    )

    return DisputeCard(
        disputer_name=dispute.subject_name,
        created_at=dispute.created_at,
        reason=dispute.public_text if own_side is not None else None,
        sent_by_user=may_withdraw and dispute.created_by == user.id,
        may_withdraw=may_withdraw,
        locks_matches=bool(waiting),
    )


def _build_resolved_card(
    match: TournamentMatch, dispute: PublicRuling
) -> ResolvedCard | None:
    """Return the orga's decision, unless a later result replaced it."""
    if (
        dispute.resolution
        not in (DisputeResolution.UPHELD, DisputeResolution.CORRECTED)
        or dispute.closed_at is None
        or dispute.resolution_text is None
        or match.confirmed_by is None
        or (
            match.confirmed_at is not None
            and match.confirmed_at > dispute.closed_at
        )
    ):
        return None

    return ResolvedCard(
        corrected=dispute.resolution is DisputeResolution.CORRECTED,
        public_text=dispute.resolution_text,
        decided_at=dispute.closed_at,
    )


def _build_resolution(
    tournament: Tournament,
    match: TournamentMatch,
    sides: Sequence[TournamentMatchToContestant],
    dispute: PublicRuling,
    waiting: Sequence[TournamentMatch],
) -> ResolutionForm:
    # Lazy: these import this module or, as `get_locks`, its users.
    from . import dashboard_view_helpers, tournament_dispute_service

    names = _resolve_names(tournament, sides)
    reporter_name: str | None = None
    if match.reported_by_side_id is not None or not (
        tournament_dispute_service.is_automatic_result(tournament, match)
    ):
        reporter_name = next(
            (
                name
                for side_id, name in names.items()
                if side_id != _subject_side_id(dispute)
            ),
            '',
        )
    age = tournament_repository.get_operation_time() - dispute.created_at
    locks_all_playoffs = match.phase == 1 and any(m.phase == 2 for m in waiting)

    released = tournament_match_service._refuse_phase1_change_after_release(
        tournament, match
    ).is_err()
    refusal = None
    if released:
        refusal = tournament_dispute_service.RELEASED_ERROR
    elif not tournament_match_service.allows_result_changes(tournament):
        refusal = tournament_match_service.RESULT_STATUS_ERROR
    elif len(sides) != 2:
        refusal = (
            'A walkover cannot be corrected: the match has fewer than '
            '2 contestants.'
        )

    critical_case: CorrectionCase | None = None
    affected: list[TournamentMatch] = []
    if refusal is None:
        critical_case, affected = _find_critical_impact(match)

    return ResolutionForm(
        disputer_name=dispute.subject_name,
        created_at=dispute.created_at,
        age=dashboard_view_helpers.format_active_duration(
            age // timedelta(microseconds=1)
        ),
        reporter_name=reporter_name,
        score=_score_text(sides),
        reason=dispute.public_text or '',
        sides=tuple(
            ScoreField(
                side_id=str(c.team_id or c.participant_id),
                name=names[str(c.team_id or c.participant_id)],
                score=c.score,
            )
            for c in sides
        ),
        locked_labels=()
        if locks_all_playoffs
        else tuple(_match_label(tournament, m) for m in waiting),
        locks_all_playoffs=locks_all_playoffs,
        correction_refusal=refusal,
        released=released,
        critical_case=critical_case.value if critical_case else None,
        affected_matches=tuple(affected),
        ack_match_ids=','.join(
            str(match_id)
            for match_id in (
                tournament_match_service.acknowledgement_match_ids(
                    critical_case, affected
                )
                if critical_case
                else []
            )
        ),
        max_score=tournament_match_service.MAX_MATCH_SCORE,
        values=_take_input(_RESOLUTION_DRAFT_KEY, match.id),
    )


def _find_critical_impact(
    match: TournamentMatch,
) -> tuple[CorrectionCase | None, list[TournamentMatch]]:
    """Return the case and matches a correction has to acknowledge."""
    classified = tournament_match_service.classify_result_correction(match.id)
    if classified.is_err():
        return None, []
    case, affected_ids = classified.unwrap()
    if case not in _CRITICAL_CASES:
        return None, []

    by_id = {
        m.id: m
        for m in tournament_match_service.get_matches_by_ids(affected_ids)
    }
    return case, [by_id[i] for i in affected_ids if i in by_id]


def _find_waiting_matches(match: TournamentMatch) -> list[TournamentMatch]:
    """Return the matches without a result that wait for this one."""
    # Lazy, as in `get_locks`.
    from . import tournament_dispute_service

    following = tournament_dispute_service.following_matches(
        match,
        tournament_repository.get_matches_for_tournament_ordered_fresh(
            match.tournament_id
        ),
        tournament_repository.get_contestants_for_tournament(
            match.tournament_id
        ),
    )
    return [m for m in following if m.confirmed_by is None]


def _find_own_side(
    match: TournamentMatch,
    sides: Sequence[TournamentMatchToContestant],
    user: CurrentUser,
) -> str | None:
    """Return the side of the match that the user plays for."""
    if not user.authenticated:
        return None

    participant = tournament_repository.find_participant_by_user(
        match.tournament_id, user.id
    )
    if participant is None:
        return None

    return next(
        (_side_id(c) for c in sides if _plays_for(participant, c)), None
    )


def _plays_for(
    participant: TournamentParticipant,
    contestant: TournamentMatchToContestant,
) -> bool:
    if contestant.team_id is not None:
        return contestant.team_id == participant.team_id
    return contestant.participant_id == participant.id


def _score_text(sides: Sequence[TournamentMatchToContestant]) -> str:
    return ' : '.join(
        str(c.score) if c.score is not None else '\u2013' for c in sides
    )


def _match_label(tournament: Tournament, match: TournamentMatch) -> str:
    # Lazy: the view helpers import this module.
    from . import lan_tournament_view_helpers as view_helpers

    return view_helpers.build_site_match_list_label(
        match, tournament=tournament
    )


def _build_card(
    tournament: Tournament,
    match: TournamentMatch,
    sides: Sequence[TournamentMatchToContestant],
    decision: PublicRuling,
    *,
    is_orga: bool,
) -> DecisionCard:
    names = _resolve_names(tournament, sides)
    subject_id = _subject_side_id(decision)
    other_name = next(
        (name for side_id, name in names.items() if side_id != subject_id),
        None,
    )

    disqualified = decision.kind is RulingKind.DISQUALIFICATION
    winner_name: str | None = decision.subject_name
    loser_name = other_name
    if disqualified:
        winner_name, loser_name = other_name, decision.subject_name

    whole_tournament = disqualified and any(
        d.match_id == match.id
        for d in tournament_ruling_repository.get_active_for_tournament(
            tournament.id
        )
    )

    author = user_service.find_user(decision.created_by)
    note = None
    if is_orga:
        note = tournament_ruling_repository.find_internal_note(match.id)

    reason = None
    if decision.reason_code is not None:
        reason = _REASON_LABELS[decision.reason_code]()

    return DecisionCard(
        kind=decision.kind.value,
        title=_WORDS[decision.kind.value][1](),
        winner_name=winner_name,
        loser_name=loser_name,
        reason=reason,
        public_text=decision.public_text,
        decided_by=(author.screen_name if author else None)
        or str(decision.created_by),
        decided_at=decision.created_at,
        whole_tournament=whole_tournament,
        internal_note=note,
    )


def flag_label(display: ResultDisplay) -> str | None:
    """Return the word that replaces a match's state label, if any."""
    if display.disputed:
        return gettext('Review required')
    if display.locked_by is not None:
        return gettext('Locked')
    if display.is_ruled:
        return display.long_word
    return None


def get_locks(
    tournament_id: TournamentID,
) -> dict[TournamentMatchID, TournamentMatchID]:
    """Return locked match ID to the disputed match that locks it."""
    from . import tournament_dispute_service

    return tournament_dispute_service.get_locks_for_tournament(tournament_id)


def build_result_displays(
    tournament: Tournament,
    matches: Sequence[TournamentMatch],
    contestants_by_match_id: Mapping[
        TournamentMatchID, list[TournamentMatchToContestant]
    ],
    *,
    locked_by_match_id: Mapping[TournamentMatchID, TournamentMatchID]
    | None = None,
    rulings: Mapping[TournamentMatchID, PublicMatchRulings] | None = None,
) -> dict[TournamentMatchID, ResultDisplay]:
    """Return how each of the matches is shown.

    All rulings of the tournament are loaded with one query. The locks are
    only asked for while a dispute is open. Both can be passed in instead.
    """
    if not matches:
        return {}

    if rulings is None:
        rulings = (
            tournament_ruling_repository.get_public_rulings_for_tournament(
                tournament.id
            )
        )

    if locked_by_match_id is None:
        has_open_dispute = any(
            r.dispute is not None and r.dispute.is_open
            for r in rulings.values()
        )
        locked_by_match_id = (
            get_locks(tournament.id) if has_open_dispute else {}
        )

    # Only an unconfirmed match waits for the review of an earlier one.
    locks = {
        match.id: locked_by_match_id[match.id]
        for match in matches
        if match.confirmed_by is None and match.id in locked_by_match_id
    }
    refs = _build_match_refs(tournament, matches, set(locks.values()))
    disqualification_winners = _find_disqualification_winners(
        matches, contestants_by_match_id, rulings
    )
    winner_names = _resolve_names(
        tournament, list(disqualification_winners.values())
    )

    displays = {}
    for match in matches:
        contestants = contestants_by_match_id.get(match.id, [])
        real = [c for c in contestants if _side_id(c) is not None]
        entry = rulings.get(match.id)
        decision = entry.decision if entry else None
        winner_side = None
        winner_name = None

        if decision is not None:
            kind = decision.kind.value
            if decision.kind is RulingKind.DISQUALIFICATION:
                winner = disqualification_winners.get(match.id)
                if winner is not None:
                    winner_side = _side_id(winner)
                    winner_name = winner_names.get(winner_side or '')
            else:
                winner_side = _subject_side_id(decision)
                winner_name = decision.subject_name
        elif match.confirmed_by is not None and len(real) < 2:
            kind = 'bye'
            if real:
                winner_side = _side_id(real[0])
        elif match.confirmed_by is not None or any(
            c.score is not None for c in real
        ):
            kind = 'score'
        else:
            kind = 'none'

        disputed = _is_disputed(match, entry)
        locked_by = refs.get(locks[match.id]) if match.id in locks else None

        if disputed:
            status = gettext('Review required')
        elif locked_by is not None:
            status = gettext('Locked')
        elif kind == 'random_defwin' and winner_name:
            status = gettext('%(name)s wins by draw', name=winner_name)
        elif kind in RULED_KINDS and winner_name:
            status = gettext('%(name)s wins', name=winner_name)
        else:
            status = None

        word, long_word = _WORDS.get(kind, (None, None))
        displays[match.id] = ResultDisplay(
            kind=kind,
            word=word() if word else None,
            long_word=long_word() if long_word else None,
            status=status,
            winner_side=winner_side,
            disputed=disputed,
            locked_by=locked_by,
        )

    return displays


def _side_id(contestant: TournamentMatchToContestant) -> str | None:
    side = contestant.team_id or contestant.participant_id
    return str(side) if side else None


def _subject_side_id(ruling: PublicRuling) -> str | None:
    side = ruling.subject_team_id or ruling.subject_participant_id
    return str(side) if side else None


def _is_disputed(
    match: TournamentMatch, rulings: PublicMatchRulings | None
) -> bool:
    """Tell if an open dispute is about the current result of the match."""
    dispute = rulings.dispute if rulings else None
    if dispute is None or not dispute.is_open or match.confirmed_by is None:
        return False
    # An older dispute was about an earlier result.
    return (
        match.confirmed_at is None or dispute.created_at >= match.confirmed_at
    )


def _find_disqualification_winners(
    matches: Sequence[TournamentMatch],
    contestants_by_match_id: Mapping[
        TournamentMatchID, list[TournamentMatchToContestant]
    ],
    rulings: Mapping[TournamentMatchID, PublicMatchRulings],
) -> dict[TournamentMatchID, TournamentMatchToContestant]:
    """Return, per disqualification, the side that was not thrown out."""
    winners = {}
    for match in matches:
        entry = rulings.get(match.id)
        decision = entry.decision if entry else None
        if decision is None or decision.kind is not RulingKind.DISQUALIFICATION:
            continue
        subject = _subject_side_id(decision)
        for contestant in contestants_by_match_id.get(match.id, []):
            side = _side_id(contestant)
            if side is not None and side != subject:
                winners[match.id] = contestant
                break

    return winners


def _resolve_names(
    tournament: Tournament,
    contestants: Sequence[TournamentMatchToContestant],
) -> dict[str, str]:
    """Return the names of those sides, keyed by side ID."""
    contestants = list(contestants)
    if not contestants:
        return {}

    # Lazy: the view helpers import this module.
    from . import lan_tournament_view_helpers as view_helpers

    teams_by_id, participants_by_id = (
        view_helpers.build_contestant_name_lookups(tournament.id, [contestants])
    )
    resolve = view_helpers._resolve_contestant_name
    return {
        str(c.team_id or c.participant_id): resolve(
            c, teams_by_id, participants_by_id
        )
        for c in contestants
    }


def _build_match_refs(
    tournament: Tournament,
    matches: Sequence[TournamentMatch],
    disputed_match_ids: set[TournamentMatchID],
) -> dict[TournamentMatchID, MatchRef]:
    """Name the disputed matches that lock some of the matches."""
    if not disputed_match_ids:
        return {}

    # Lazy: the view helpers import this module.
    from . import lan_tournament_view_helpers as view_helpers

    by_id = {match.id: match for match in matches}
    refs = {}
    for match_id in disputed_match_ids:
        match = by_id.get(match_id) or tournament_repository.find_match(
            match_id
        )
        if match is not None:
            refs[match_id] = MatchRef(
                id=match_id,
                label=view_helpers.build_site_match_list_label(
                    match, tournament=tournament
                ),
            )

    return refs
