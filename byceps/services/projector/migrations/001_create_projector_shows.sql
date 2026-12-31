-- =================================================================
-- Migration 001: Create projector shows
-- =================================================================
-- Description: Stores the combined shows of a party with the screens
--   they play, and grants the projector permissions to the role
--   "orga".
--
-- Idempotent: IF NOT EXISTS on the tables, ON CONFLICT DO NOTHING on
--   the grants.
-- Apply before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_001.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS projector_shows (
    id UUID PRIMARY KEY,
    party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    orientation TEXT NOT NULL,
    announcements_only BOOLEAN NOT NULL,
    revision INTEGER NOT NULL,
    CONSTRAINT uq_projector_shows_slug
        UNIQUE (party_id, slug),
    CONSTRAINT ck_projector_shows_orientation
        CHECK (orientation IN ('landscape', 'portrait')),
    CONSTRAINT ck_projector_shows_revision
        CHECK (revision >= 1)
);

CREATE TABLE IF NOT EXISTS projector_show_items (
    show_id UUID NOT NULL
        REFERENCES projector_shows(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    source_key TEXT NOT NULL,
    seconds INTEGER NOT NULL,
    PRIMARY KEY (show_id, position),
    CONSTRAINT ck_projector_show_items_seconds
        CHECK (seconds BETWEEN 5 AND 300)
);

-- A missing role is skipped, not an error.
INSERT INTO authz_role_permissions (role_id, permission_id)
SELECT r.id, p.permission_id
FROM authz_roles r
CROSS JOIN (
    VALUES ('projector.view'), ('projector.manage')
) AS p (permission_id)
WHERE r.id = 'orga'
ON CONFLICT DO NOTHING;

COMMIT;
