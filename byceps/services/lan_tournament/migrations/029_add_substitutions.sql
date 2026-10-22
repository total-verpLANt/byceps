-- =================================================================
-- Migration 029: Add tournament substitutions
-- =================================================================
-- Date: 2026-10-21
-- Description: Creates lan_tournament_substitutions, the record of a
--   member of a LAN tournament team swapped for a substitute (PRD
--   F-12). A row stays in the table after the swap ends, so the
--   history of who requested, who consented, who approved and who
--   returned survives.
--
-- Shape notes:
--   - UUID primary key (application-generated uuid7), unnamed, so
--     PostgreSQL names it lan_tournament_substitutions_pkey
--   - FK to lan_tournaments.id (tournament_id) and FKs to users.id for
--     outgoing_user_id, candidate_user_id and requested_by; reviewed_by
--     and returned_by are nullable FKs to users.id
--   - team_id, outgoing_participant_id, candidate_previous_team_id and
--     substitute_participant_id carry NO FK on purpose: a team of a
--     restarted tournament can be hard-deleted, and that must not fail
--     because a substitution still names it
--   - status is 'requested' (awaiting the candidate), 'accepted'
--     (awaiting review), 'declined' (the candidate said no),
--     'rejected' (review said no), 'active', 'returned' (the original
--     is back) or 'cancelled' (the requester withdrew);
--     ck_lan_tournament_substitutions_status allows exactly these
--   - source is 'request' (a captain or the member asked) or
--     'admin_direct' (an admin made the offer);
--     ck_lan_tournament_substitutions_source allows exactly these
--   - outgoing_was_captain snapshots whether the outgoing member held
--     the captaincy, so returning the original can restore it;
--     candidate_previous_team_id snapshots the team the candidate left
--     (their participant row is moved, never duplicated)
--   - requested_at, candidate_responded_at, reviewed_at and returned_at
--     are TIMESTAMP WITH TIME ZONE, as the dbmodel writes aware
--     datetimes
--   - uq_lan_tournament_substitutions_open_slot is a partial unique
--     index: an outgoing participant has at most one substitution in
--     'requested', 'accepted' or 'active', and any number of closed
--     ones
--   - ix_lan_tournament_substitutions_tournament_id, _team_id and
--     _candidate_user_id serve the lookups per tournament, per team and
--     per candidate
--
-- BYCEPS convention: NO CASCADE behaviors. Substitutions are removed
-- explicitly at the application service layer before the tournament
-- row is deleted.
--
-- Idempotent: IF NOT EXISTS on the table and all four indexes; the
-- table carries all constraints inline, so an existing table is left
-- untouched.
-- Transaction-wrapped.
-- Rollback: rollback_029.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS lan_tournament_substitutions (
    id                         UUID                     NOT NULL,
    tournament_id              UUID                     NOT NULL,
    team_id                    UUID                     NOT NULL,
    outgoing_participant_id    UUID                     NOT NULL,
    outgoing_user_id           UUID                     NOT NULL,
    outgoing_was_captain       BOOLEAN                  NOT NULL DEFAULT FALSE,
    candidate_user_id          UUID                     NOT NULL,
    candidate_previous_team_id UUID                     NULL,
    substitute_participant_id  UUID                     NULL,
    status                     TEXT                     NOT NULL,
    source                     TEXT                     NOT NULL,
    note                       TEXT                     NULL,
    requested_by               UUID                     NOT NULL,
    requested_at               TIMESTAMP WITH TIME ZONE NOT NULL,
    candidate_responded_at     TIMESTAMP WITH TIME ZONE NULL,
    decline_reason             TEXT                     NULL,
    reviewed_by                UUID                     NULL,
    reviewed_at                TIMESTAMP WITH TIME ZONE NULL,
    review_reason              TEXT                     NULL,
    returned_by                UUID                     NULL,
    returned_at                TIMESTAMP WITH TIME ZONE NULL,
    return_reason              TEXT                     NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_substitutions_tournament_id
        FOREIGN KEY (tournament_id) REFERENCES lan_tournaments (id),
    CONSTRAINT fk_lan_tournament_substitutions_outgoing_user_id
        FOREIGN KEY (outgoing_user_id) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_substitutions_candidate_user_id
        FOREIGN KEY (candidate_user_id) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_substitutions_requested_by
        FOREIGN KEY (requested_by) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_substitutions_reviewed_by
        FOREIGN KEY (reviewed_by) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_substitutions_returned_by
        FOREIGN KEY (returned_by) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_substitutions_status
        CHECK (status IN
            ('requested', 'accepted', 'declined', 'rejected',
             'active', 'returned', 'cancelled')),
    CONSTRAINT ck_lan_tournament_substitutions_source
        CHECK (source IN ('request', 'admin_direct'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_substitutions_open_slot
    ON lan_tournament_substitutions (outgoing_participant_id)
    WHERE status IN ('requested', 'accepted', 'active');

CREATE INDEX IF NOT EXISTS ix_lan_tournament_substitutions_tournament_id
    ON lan_tournament_substitutions (tournament_id);

CREATE INDEX IF NOT EXISTS ix_lan_tournament_substitutions_team_id
    ON lan_tournament_substitutions (team_id);

CREATE INDEX IF NOT EXISTS ix_lan_tournament_substitutions_candidate_user_id
    ON lan_tournament_substitutions (candidate_user_id);

COMMIT;
