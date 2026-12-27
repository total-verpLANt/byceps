"""
byceps.services.lan_tournament.tournament_ruling_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Decide a match without a game.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import secrets

from byceps.services.user import user_service
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_config_domain_service,
    tournament_match_service,
    tournament_repository,
)
from .events import (
    ContestantAdvancedEvent,
    MatchConfirmedEvent,
    MatchCreatedEvent,
    MatchReadyEvent,
    TournamentCompletedEvent,
)
from .models.match_ruling import NewRuling, RulingKind, RulingReason
from .models.tournament import TournamentID
from .models.tournament_match import TournamentMatchID
from .models.tournament_match_to_contestant import TournamentMatchToContestant
from .models.tournament_participant import TournamentParticipantID
from .models.tournament_team import TournamentTeamID


SideID = TournamentParticipantID | TournamentTeamID

# Get the two side IDs; return the subject of the ruling and the winner.
Pick = Callable[[list[SideID]], Result[tuple[SideID, SideID], str]]

MAX_PUBLIC_TEXT_LENGTH = 500
MAX_INTERNAL_NOTE_LENGTH = 1000

# Keep these static msgids; the views translate them.
DECISION_KIND_ERROR = 'Choose a default win or a disqualification.'
TWO_SIDES_ERROR = 'A match can only be decided when it has exactly two sides.'
SUBJECT_ERROR = 'The chosen side does not play in this match.'
PUBLIC_TEXT_REQUIRED_ERROR = 'A public text is required.'
PUBLIC_TEXT_TOO_LONG_ERROR = 'The public text cannot exceed 500 characters.'
INTERNAL_NOTE_TOO_LONG_ERROR = (
    'The internal note cannot exceed 1000 characters.'
)


@dataclass(frozen=True, kw_only=True)
class Decision:
    """A flushed decision and what the owner of the commit still needs.

    `confirmation` holds what `_admin_set_and_confirm_match_impl`
    returned: the events to send after the commit.
    """

    tournament_id: TournamentID
    match_id: TournamentMatchID
    winner_id: SideID
    changed_at: datetime | None
    confirmation: tuple[
        MatchConfirmedEvent,
        TournamentCompletedEvent | None,
        list[ContestantAdvancedEvent],
        list[MatchCreatedEvent],
        list[MatchReadyEvent],
    ]


@dataclass(frozen=True, kw_only=True)
class _Prepared:
    """A checked decision that is not stored yet."""

    winner_id: SideID
    scores: dict[SideID, int]
    ruling: NewRuling


def decide_match(
    match_id: TournamentMatchID,
    initiator_id: UserID,
    *,
    kind: RulingKind,
    subject_id: SideID,
    reason: RulingReason | None = None,
    public_text: str | None = None,
    internal_note: str | None = None,
) -> Result[None, str]:
    """Decide a match by default win or disqualification, atomically."""
    result = _decide(
        match_id,
        initiator_id,
        lambda: _prepare_named(
            match_id,
            initiator_id,
            kind=kind,
            subject_id=subject_id,
            reason=reason,
            public_text=public_text,
            internal_note=internal_note,
        ),
    )
    if result.is_err():
        return Err(result.unwrap_err())
    return Ok(None)


def draw_random_winner(
    match_id: TournamentMatchID, initiator_id: UserID
) -> Result[SideID, str]:
    """Draw the winner between the two sides of a match, atomically."""

    def draw(sides: list[SideID]) -> Result[tuple[SideID, SideID], str]:
        winner_id = secrets.choice(sides)
        return Ok((winner_id, winner_id))

    return _decide(
        match_id,
        initiator_id,
        lambda: _prepare(
            match_id, initiator_id, RulingKind.RANDOM_DEFWIN, draw
        ),
    )


def decide_match_flush(
    match_id: TournamentMatchID,
    initiator_id: UserID,
    *,
    kind: RulingKind,
    subject_id: SideID,
    reason: RulingReason | None = None,
    public_text: str | None = None,
    internal_note: str | None = None,
) -> Result[Decision, str]:
    """Decide a match like `decide_match`, but flush only.

    For an owner with a bigger transaction. It has to roll back on `Err`
    or an exception. Else it finishes like the tail of
    `admin_set_and_confirm_match`: reconcile timing and invitations,
    commit, send the events, try the automatic release.
    """
    prepared = _prepare_named(
        match_id,
        initiator_id,
        kind=kind,
        subject_id=subject_id,
        reason=reason,
        public_text=public_text,
        internal_note=internal_note,
    )
    if prepared.is_err():
        return Err(prepared.unwrap_err())
    decision = prepared.unwrap()
    ruling = decision.ruling

    changed_at = tournament_match_service._begin_operation(ruling.match_id)
    confirmed = tournament_match_service._admin_set_and_confirm_match_impl(
        ruling.match_id,
        initiator_id,
        decision.scores,
        _locks_held=True,
        **tournament_match_service._changed(changed_at),
    )
    if confirmed.is_err():
        return Err(confirmed.unwrap_err())
    confirmation = confirmed.unwrap()

    tournament_match_service._stage_entered_result_flush(
        ruling.match_id,
        initiator_id,
        decision.scores,
        None,  # The card shows the public text; no match comment.
        confirmation[0],
        ruling,
        **tournament_match_service._changed(changed_at),
    )

    return Ok(
        Decision(
            tournament_id=ruling.tournament_id,
            match_id=ruling.match_id,
            winner_id=decision.winner_id,
            changed_at=changed_at,
            confirmation=confirmation,
        )
    )


def _decide(
    match_id: TournamentMatchID,
    initiator_id: UserID,
    prepare: Callable[[], Result[_Prepared, str]],
) -> Result[SideID, str]:
    """Prepare under the locks, then let the engine store and commit."""
    try:
        prepared = prepare()
    except Exception:
        tournament_repository.rollback_session()
        raise

    if prepared.is_err():
        tournament_repository.rollback_session()
        return Err(prepared.unwrap_err())
    decision = prepared.unwrap()

    # Same transaction: the locks and what was read under them still hold.
    confirmed = tournament_match_service.admin_set_and_confirm_match(
        decision.ruling.match_id,
        initiator_id,
        decision.scores,
        ruling=decision.ruling,
    )
    if confirmed.is_err():
        return Err(confirmed.unwrap_err())
    return Ok(decision.winner_id)


def _prepare_named(
    match_id: TournamentMatchID,
    initiator_id: UserID,
    *,
    kind: RulingKind,
    subject_id: SideID,
    reason: RulingReason | None,
    public_text: str | None,
    internal_note: str | None,
) -> Result[_Prepared, str]:
    """Check the input of an orga who names the side, then prepare."""
    if kind not in (RulingKind.DEFWIN, RulingKind.DISQUALIFICATION):
        return Err(DECISION_KIND_ERROR)

    public_text = _normalize_text(public_text)
    internal_note = _normalize_text(internal_note)
    checked = _check_texts(kind, reason, public_text, internal_note)
    if checked.is_err():
        return Err(checked.unwrap_err())

    def pick(sides: list[SideID]) -> Result[tuple[SideID, SideID], str]:
        # A route may hand in the ID as a string.
        chosen = [s for s in sides if str(s) == str(subject_id)]
        if not chosen:
            return Err(SUBJECT_ERROR)
        subject = chosen[0]
        if kind is RulingKind.DEFWIN:
            return Ok((subject, subject))
        (other,) = [s for s in sides if s != subject]
        return Ok((subject, other))

    return _prepare(
        match_id,
        initiator_id,
        kind,
        pick,
        reason=reason,
        public_text=public_text,
        internal_note=internal_note,
    )


def _prepare(
    match_id: TournamentMatchID,
    initiator_id: UserID,
    kind: RulingKind,
    pick: Pick,
    *,
    reason: RulingReason | None = None,
    public_text: str | None = None,
    internal_note: str | None = None,
) -> Result[_Prepared, str]:
    """Lock, check and pick the winner; write nothing."""
    match_id = tournament_match_service._as_match_id(match_id)

    tournament_id = tournament_match_service._lock_reachable_matches(match_id)
    if tournament_id is None:
        return Err('Match not found.')

    allowed = tournament_match_service._refuse_result_change(tournament_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    match = tournament_repository.find_match_fresh(match_id)
    if match is None:
        return Err('Match not found.')

    tournament = tournament_repository.get_tournament(tournament_id, fresh=True)
    if tournament_match_service._decided_by_placements(tournament, match):
        return Err(tournament_match_service.PLACEMENT_FORMAT_CONFIRM_ERROR)

    released = tournament_match_service._refuse_phase1_change_after_release(
        tournament, match
    )
    if released.is_err():
        return Err(released.unwrap_err())

    contestants = {
        side_id: contestant
        for contestant in tournament_repository.get_contestants_for_match(
            match_id
        )
        if (side_id := contestant.team_id or contestant.participant_id)
    }
    if len(contestants) != 2:
        return Err(TWO_SIDES_ERROR)
    if match.confirmed_by is not None:
        return Err('Match is already confirmed.')

    sides = sorted(contestants, key=str)
    picked = pick(sides)
    if picked.is_err():
        return Err(picked.unwrap_err())
    subject_id, winner_id = picked.unwrap()
    subject = contestants[subject_id]

    return Ok(
        _Prepared(
            winner_id=winner_id,
            # The technical score of a decision is 1:0.
            scores={side: int(side == winner_id) for side in sides},
            ruling=NewRuling(
                tournament_id=tournament_id,
                match_id=match_id,
                kind=kind,
                subject_name=_side_name(subject),
                created_by=initiator_id,
                reason_code=reason,
                public_text=public_text,
                internal_note=internal_note,
                subject_participant_id=subject.participant_id,
                subject_team_id=subject.team_id,
            ),
        )
    )


def _check_texts(
    kind: RulingKind,
    reason: RulingReason | None,
    public_text: str | None,
    internal_note: str | None,
) -> Result[None, str]:
    """Check the normalized texts of a decision."""
    if public_text is None and (
        kind is RulingKind.DISQUALIFICATION or reason is RulingReason.OTHER
    ):
        return Err(PUBLIC_TEXT_REQUIRED_ERROR)
    if public_text is not None and len(public_text) > MAX_PUBLIC_TEXT_LENGTH:
        return Err(PUBLIC_TEXT_TOO_LONG_ERROR)
    if (
        internal_note is not None
        and len(internal_note) > MAX_INTERNAL_NOTE_LENGTH
    ):
        return Err(INTERNAL_NOTE_TOO_LONG_ERROR)
    if any(
        tournament_config_domain_service.has_unstorable_character(text)
        for text in (public_text, internal_note)
        if text is not None
    ):
        return Err(tournament_config_domain_service.UNSTORABLE_CHARACTER_ERROR)
    return Ok(None)


def _normalize_text(text: str | None) -> str | None:
    """Strip the text; blank counts as missing.

    A form sends CRLF line breaks, which its length limit counts as one.
    """
    if text is None:
        return None
    return text.replace('\r\n', '\n').strip() or None


def _side_name(contestant: TournamentMatchToContestant) -> str:
    if contestant.team_id is not None:
        return tournament_repository.get_team(contestant.team_id).name
    if contestant.participant_id is None:
        raise ValueError(f'Match contestant "{contestant.id}" has no side')
    participant = tournament_repository.get_participant(
        contestant.participant_id
    )
    user = user_service.get_user(participant.user_id)
    return user.screen_name or str(user.id)
