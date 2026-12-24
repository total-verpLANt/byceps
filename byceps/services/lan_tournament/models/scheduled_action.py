"""
byceps.services.lan_tournament.models.scheduled_action
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NewType
from uuid import UUID

from .tournament import TournamentID


ScheduledActionID = NewType('ScheduledActionID', UUID)


class ScheduledActionKind(Enum):
    OPEN_REGISTRATION = 1
    CLOSE_REGISTRATION = 2
    REMIND_CHECKIN = 3
    CLOSE_CHECKIN = 4
    REMIND_START = 5


@dataclass(frozen=True, kw_only=True)
class ScheduledAction:
    """An automatic action of a tournament, planned or finished."""

    id: ScheduledActionID
    tournament_id: TournamentID
    kind: ScheduledActionKind
    due_at: datetime
    done_at: datetime | None
    outcome: str | None
