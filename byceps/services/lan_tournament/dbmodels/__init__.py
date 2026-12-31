from .match import DbTournamentMatch as DbTournamentMatch
from .match_comment import (
    DbTournamentMatchComment as DbTournamentMatchComment,
)
from .match_contestant import (
    DbTournamentMatchToContestant as DbTournamentMatchToContestant,
)
from .participant import (
    DbTournamentParticipant as DbTournamentParticipant,
)
from .team import DbTournamentTeam as DbTournamentTeam
from .tmt2 import (
    DbTmt2Event as DbTmt2Event,
    DbTmt2Health as DbTmt2Health,
    DbTmt2PartySettings as DbTmt2PartySettings,
    DbTmt2Session as DbTmt2Session,
    DbTmt2SimMatch as DbTmt2SimMatch,
)
from .tournament import DbTournament as DbTournament

# Target of a foreign key of `DbTournament`. Without it, a job cannot
# write a tournament, because a worker loads no blueprint.
from .tournament_image import DbTournamentImage as DbTournamentImage
