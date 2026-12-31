-- =================================================================
-- Migration 001: Create onsite
-- =================================================================
-- Description: Stores the opening window, timetable, server
--   addresses and venue information of a party, and grants the
--   onsite permissions to the role `orga`.
--
-- Idempotent: IF NOT EXISTS on the tables, indexes and columns,
--   ON CONFLICT DO NOTHING on the grants.
-- Apply before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_001.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS onsite_settings (
    party_id TEXT PRIMARY KEY REFERENCES parties(id) ON DELETE CASCADE,
    mode TEXT NOT NULL,
    opens_at TIMESTAMP WITHOUT TIME ZONE,
    closes_at TIMESTAMP WITHOUT TIME ZONE,
    CONSTRAINT ck_onsite_settings_mode
        CHECK (mode IN ('auto', 'open', 'closed')),
    CONSTRAINT ck_onsite_settings_window
        CHECK (closes_at > opens_at)
);

CREATE TABLE IF NOT EXISTS onsite_schedule_entries (
    id UUID PRIMARY KEY,
    party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    place TEXT NOT NULL,
    starts_at TIMESTAMP WITHOUT TIME ZONE,
    ends_at TIMESTAMP WITHOUT TIME ZONE,
    original_starts_at TIMESTAMP WITHOUT TIME ZONE,
    original_ends_at TIMESTAMP WITHOUT TIME ZONE,
    tournament_id UUID,
    revision INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT ck_onsite_schedule_entries_times
        CHECK (tournament_id IS NOT NULL
            OR (starts_at IS NOT NULL AND ends_at IS NOT NULL)),
    CONSTRAINT ck_onsite_schedule_entries_end
        CHECK (ends_at > starts_at)
);

CREATE INDEX IF NOT EXISTS ix_onsite_schedule_entries_party_id
    ON onsite_schedule_entries (party_id);

CREATE TABLE IF NOT EXISTS onsite_servers (
    id UUID PRIMARY KEY,
    party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    kind TEXT NOT NULL,
    hidden BOOLEAN NOT NULL,
    position INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT ck_onsite_servers_kind
        CHECK (kind IN ('game', 'voice', 'server'))
);

CREATE INDEX IF NOT EXISTS ix_onsite_servers_party_id
    ON onsite_servers (party_id);

CREATE TABLE IF NOT EXISTS onsite_notes (
    id UUID PRIMARY KEY,
    party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    position INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS ix_onsite_notes_party_id
    ON onsite_notes (party_id);

-- For databases where an earlier version of this script has run.
ALTER TABLE onsite_schedule_entries
    ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE onsite_servers
    ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE onsite_notes
    ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1;

INSERT INTO authz_role_permissions (role_id, permission_id)
SELECT r.id, p.permission_id
FROM authz_roles r
CROSS JOIN (VALUES ('onsite.view'), ('onsite.manage')) AS p (permission_id)
WHERE r.id = 'orga'
ON CONFLICT DO NOTHING;

COMMIT;
