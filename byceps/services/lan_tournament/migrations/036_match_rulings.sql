-- =================================================================
-- Migration 036: Add match rulings, disqualifications and load limits
-- =================================================================
-- Date: 2026-12-26
-- Description: Records why an orga decided a match or why a player left a
--   tournament, holds the dispute of a result, and stores the load overview
--   thresholds of a party.
--
-- Shape notes:
--   - lan_tournament_match_rulings: one row per dispute or decision of a
--     match. The subject columns are a snapshot without a foreign key.
--     resolution is NULL exactly when closed_at is NULL. One open dispute
--     (uq_lan_tournament_match_rulings_open_dispute) and one active
--     decision (uq_lan_tournament_match_rulings_active_decision) per match
--   - lan_tournament_disqualifications: one active row per player and
--     tournament (uq_lan_tournament_disqualifications_active). match_id is
--     a snapshot without a foreign key
--   - the foreign keys to the tournament and the match cascade, those to
--     users do not
--   - lan_tournament_load_party_thresholds: a party without a row uses the
--     default. party_id has no foreign key
--   - lan_tournament_matches.confirmed_at: nullable, no backfill
--   - timestamps are naive TIMESTAMP, as in the dbmodels
--
-- Idempotent: IF NOT EXISTS on the column, tables and indexes.
-- Apply before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_036.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE lan_tournament_matches
    ADD COLUMN IF NOT EXISTS confirmed_at TIMESTAMP NULL;

CREATE TABLE IF NOT EXISTS lan_tournament_match_rulings (
    id                     UUID      NOT NULL,
    tournament_id          UUID      NOT NULL,
    match_id               UUID      NOT NULL,
    kind                   TEXT      NOT NULL,
    reason_code            TEXT      NULL,
    public_text            TEXT      NULL,
    internal_note          TEXT      NULL,
    subject_participant_id UUID      NULL,
    subject_team_id        UUID      NULL,
    subject_name           TEXT      NOT NULL,
    created_at             TIMESTAMP NOT NULL,
    created_by             UUID      NOT NULL,
    closed_at              TIMESTAMP NULL,
    closed_by              UUID      NULL,
    resolution             TEXT      NULL,
    resolution_text        TEXT      NULL,
    CONSTRAINT pk_lan_tournament_match_rulings PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_match_rulings_tournament_id
        FOREIGN KEY (tournament_id) REFERENCES lan_tournaments (id)
        ON DELETE CASCADE,
    CONSTRAINT fk_lan_tournament_match_rulings_match_id
        FOREIGN KEY (match_id) REFERENCES lan_tournament_matches (id)
        ON DELETE CASCADE,
    CONSTRAINT fk_lan_tournament_match_rulings_created_by
        FOREIGN KEY (created_by) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_match_rulings_kind
        CHECK (kind IN (
            'dispute', 'defwin', 'random_defwin', 'disqualification')),
    CONSTRAINT ck_lan_tournament_match_rulings_resolution
        CHECK ((resolution IS NULL) = (closed_at IS NULL)
            AND (resolution IS NULL OR resolution IN (
                'upheld', 'corrected', 'withdrawn', 'superseded')))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_match_rulings_open_dispute
    ON lan_tournament_match_rulings (match_id)
    WHERE kind = 'dispute' AND closed_at IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS
    uq_lan_tournament_match_rulings_active_decision
    ON lan_tournament_match_rulings (match_id)
    WHERE kind <> 'dispute' AND closed_at IS NULL;

CREATE INDEX IF NOT EXISTS
    ix_lan_tournament_match_rulings_tournament_kind_closed
    ON lan_tournament_match_rulings (tournament_id, kind, closed_at);

CREATE TABLE IF NOT EXISTS lan_tournament_disqualifications (
    id            UUID      NOT NULL,
    tournament_id UUID      NOT NULL,
    user_id       UUID      NOT NULL,
    team_name     TEXT      NULL,
    match_id      UUID      NULL,
    public_text   TEXT      NOT NULL,
    internal_note TEXT      NULL,
    created_at    TIMESTAMP NOT NULL,
    created_by    UUID      NOT NULL,
    lifted_at     TIMESTAMP NULL,
    lifted_by     UUID      NULL,
    CONSTRAINT pk_lan_tournament_disqualifications PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_disqualifications_tournament_id
        FOREIGN KEY (tournament_id) REFERENCES lan_tournaments (id)
        ON DELETE CASCADE,
    CONSTRAINT fk_lan_tournament_disqualifications_user_id
        FOREIGN KEY (user_id) REFERENCES users (id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_disqualifications_active
    ON lan_tournament_disqualifications (tournament_id, user_id)
    WHERE lifted_at IS NULL;

CREATE TABLE IF NOT EXISTS lan_tournament_load_party_thresholds (
    party_id     TEXT      NOT NULL,
    yellow_count INTEGER   NOT NULL,
    red_count    INTEGER   NOT NULL,
    revision     INTEGER   NOT NULL DEFAULT '1',
    updated_at   TIMESTAMP NOT NULL,
    updated_by   UUID      NOT NULL,
    CONSTRAINT pk_lan_tournament_load_party_thresholds PRIMARY KEY (party_id),
    CONSTRAINT ck_lan_tournament_load_party_thresholds_yellow_min
        CHECK (yellow_count >= 1),
    CONSTRAINT ck_lan_tournament_load_party_thresholds_order
        CHECK (yellow_count < red_count),
    CONSTRAINT ck_lan_tournament_load_party_thresholds_red_max
        CHECK (red_count <= 100)
);

COMMIT;
