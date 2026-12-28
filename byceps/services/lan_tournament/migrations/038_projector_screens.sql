-- =================================================================
-- Migration 038: Add projector screens for tournaments
-- =================================================================
-- Date: 2026-12-28
-- Description: Stores the named projector screens of a party and their
--   settings.
--
-- Shape notes:
--   - party_id, tournament_ids, bracket_tournament_id and updated_by are
--     snapshots without foreign keys
--   - tournament_ids: JSON array of tournament IDs, NULL means all
--   - views: JSON array of the views of the rotating show
--   - the slug is unique per party, the name too, ignoring case
--
-- Idempotent: IF NOT EXISTS on the table and the index.
-- Apply before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_038.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS lan_tournament_projector_screens (
    id UUID PRIMARY KEY,
    party_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    mode TEXT NOT NULL,
    tournament_ids JSONB,
    views JSONB NOT NULL,
    seconds_per_view INTEGER NOT NULL,
    bracket_tournament_id UUID,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_by UUID NOT NULL,
    CONSTRAINT uq_lan_tournament_projector_screens_slug
        UNIQUE (party_id, slug),
    CONSTRAINT ck_lan_tournament_projector_screens_mode
        CHECK (mode IN ('show', 'matches', 'bracket')),
    CONSTRAINT ck_lan_tournament_projector_screens_seconds
        CHECK (seconds_per_view BETWEEN 5 AND 120),
    CONSTRAINT ck_lan_tournament_projector_screens_name
        CHECK (char_length(name) BETWEEN 1 AND 40),
    CONSTRAINT ck_lan_tournament_projector_screens_revision
        CHECK (revision >= 1)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_projector_screens_name
    ON lan_tournament_projector_screens (party_id, lower(name));

COMMIT;
