from blinker import Namespace


lan_tournament_signals = Namespace()


# fmt: off
tournament_created        = lan_tournament_signals.signal('tournament-created')
tournament_updated        = lan_tournament_signals.signal('tournament-updated')
tournament_deleted        = lan_tournament_signals.signal('tournament-deleted')
tournament_status_changed = lan_tournament_signals.signal('tournament-status-changed')
tournament_completed      = lan_tournament_signals.signal('tournament-completed')
tournament_uncompleted    = lan_tournament_signals.signal('tournament-uncompleted')

participant_joined = lan_tournament_signals.signal('participant-joined')
participant_left   = lan_tournament_signals.signal('participant-left')

participant_waitlisted     = lan_tournament_signals.signal('participant-waitlisted')
participant_promoted       = lan_tournament_signals.signal('participant-promoted')
waitlist_promotion_skipped = lan_tournament_signals.signal('waitlist-promotion-skipped')

team_waitlisted        = lan_tournament_signals.signal('team-waitlisted')
team_promoted          = lan_tournament_signals.signal('team-promoted')
team_promotion_skipped = lan_tournament_signals.signal('team-promotion-skipped')

team_invitation_sent     = lan_tournament_signals.signal('team-invitation-sent')
team_invitation_accepted = lan_tournament_signals.signal('team-invitation-accepted')

substitution_requested = lan_tournament_signals.signal('substitution-requested')
substitution_activated = lan_tournament_signals.signal('substitution-activated')
substitution_returned  = lan_tournament_signals.signal('substitution-returned')

team_created            = lan_tournament_signals.signal('team-created')
team_deleted            = lan_tournament_signals.signal('team-deleted')
team_member_joined      = lan_tournament_signals.signal('team-member-joined')
team_member_left        = lan_tournament_signals.signal('team-member-left')
captain_transferred     = lan_tournament_signals.signal('captain-transferred')

match_created      = lan_tournament_signals.signal('match-created')
match_deleted      = lan_tournament_signals.signal('match-deleted')
match_confirmed    = lan_tournament_signals.signal('match-confirmed')
match_unconfirmed  = lan_tournament_signals.signal('match-unconfirmed')
match_ready        = lan_tournament_signals.signal('match-ready')
match_ready_claimed = lan_tournament_signals.signal('match-ready-claimed')
match_both_ready   = lan_tournament_signals.signal('match-both-ready')
match_ready_revoked = lan_tournament_signals.signal('match-ready-revoked')

contestant_advanced = lan_tournament_signals.signal('contestant-advanced')

tournament_orga_assigned = lan_tournament_signals.signal('tournament-orga-assigned')
tournament_orga_revoked  = lan_tournament_signals.signal('tournament-orga-revoked')

tournament_request_submitted = lan_tournament_signals.signal('tournament-request-submitted')
tournament_request_edited    = lan_tournament_signals.signal('tournament-request-edited')
tournament_request_withdrawn = lan_tournament_signals.signal('tournament-request-withdrawn')
tournament_request_accepted  = lan_tournament_signals.signal('tournament-request-accepted')
tournament_request_rejected  = lan_tournament_signals.signal('tournament-request-rejected')
# fmt: on
