-- =================================================================
-- Migration 001: Create announcements
-- =================================================================
-- Description: Stores the announcements of a party with their
--   updates, read marks, templates and audit log. Grants the
--   permissions to the roles `orga` and `brand_admin`, if present.
--
-- Before a party is deleted: purge its message texts (admin, "Delete
--   texts"). The log has no foreign key and keeps them otherwise.
--
-- Idempotent: IF NOT EXISTS on the tables and the indexes,
-- ON CONFLICT DO NOTHING on the grants.
-- Apply before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_001.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS announcements (
    id UUID PRIMARY KEY,
    party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
    origin TEXT NOT NULL,
    title TEXT NOT NULL,
    highlight TEXT NOT NULL,
    body TEXT NOT NULL,
    screen_text TEXT NOT NULL,
    screen_text_revision INTEGER NOT NULL,
    category TEXT NOT NULL,
    priority TEXT NOT NULL,
    sensitive BOOLEAN NOT NULL,
    in_guest_feed BOOLEAN NOT NULL,
    screen_keys JSONB NOT NULL,
    all_screens BOOLEAN NOT NULL,
    display_mode TEXT NOT NULL,
    banner_at_top BOOLEAN NOT NULL,
    accent TEXT NOT NULL,
    seconds_per_round INTEGER NOT NULL,
    is_draft BOOLEAN NOT NULL,
    publish_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    pinned_until TIMESTAMP WITHOUT TIME ZONE,
    hide_after_expiry BOOLEAN NOT NULL,
    resolved_at TIMESTAMP WITHOUT TIME ZONE,
    withdrawn_at TIMESTAMP WITHOUT TIME ZONE,
    text_revision INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    created_by UUID NOT NULL REFERENCES users(id),
    CONSTRAINT ck_announcements_origin
        CHECK (origin IN ('onsite', 'projector')),
    CONSTRAINT ck_announcements_category
        CHECK (category IN ('orga', 'tournaments', 'tech', 'catering')),
    CONSTRAINT ck_announcements_priority
        CHECK (priority IN ('normal', 'important', 'urgent')),
    CONSTRAINT ck_announcements_display_mode
        CHECK (display_mode IN ('banner', 'fullscreen', 'rotation')),
    CONSTRAINT ck_announcements_accent
        CHECK (accent IN ('orange', 'blue', 'green', 'red')),
    CONSTRAINT ck_announcements_pin_in_feed
        CHECK (pinned_until IS NULL OR in_guest_feed),
    CONSTRAINT ck_announcements_revision
        CHECK (revision >= 1)
);

CREATE INDEX IF NOT EXISTS ix_announcements_party_id
    ON announcements (party_id);

CREATE TABLE IF NOT EXISTS announcement_updates (
    id UUID PRIMARY KEY,
    announcement_id UUID NOT NULL
        REFERENCES announcements(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    created_by UUID NOT NULL REFERENCES users(id),
    CONSTRAINT ck_announcement_updates_kind
        CHECK (kind IN ('update', 'resolved', 'reopened', 'addendum'))
);

CREATE INDEX IF NOT EXISTS ix_announcement_updates_announcement_id
    ON announcement_updates (announcement_id);

CREATE TABLE IF NOT EXISTS announcement_reads (
    announcement_id UUID NOT NULL
        REFERENCES announcements(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    text_revision INTEGER NOT NULL,
    PRIMARY KEY (announcement_id, user_id)
);

CREATE TABLE IF NOT EXISTS announcement_templates (
    id UUID PRIMARY KEY,
    party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
    builtin_key TEXT,
    title TEXT NOT NULL,
    highlight TEXT NOT NULL,
    body TEXT NOT NULL,
    accent TEXT NOT NULL,
    display_mode TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    sensitive BOOLEAN NOT NULL,
    hidden BOOLEAN NOT NULL,
    CONSTRAINT uq_announcement_templates_builtin
        UNIQUE (party_id, builtin_key),
    CONSTRAINT ck_announcement_templates_accent
        CHECK (accent IN ('orange', 'blue', 'green', 'red')),
    CONSTRAINT ck_announcement_templates_display_mode
        CHECK (display_mode IN ('banner', 'fullscreen', 'rotation'))
);

CREATE TABLE IF NOT EXISTS announcement_log_entries (
    id UUID PRIMARY KEY,
    occurred_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    party_id TEXT NOT NULL,
    announcement_id UUID,
    operation TEXT NOT NULL,
    revision INTEGER,
    module TEXT NOT NULL,
    initiator_id UUID,
    before JSONB,
    after JSONB
);

CREATE INDEX IF NOT EXISTS ix_announcement_log_entries_party_id
    ON announcement_log_entries (party_id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_announcement_log_entries_automatic
    ON announcement_log_entries (announcement_id, operation, occurred_at)
    WHERE initiator_id IS NULL;

INSERT INTO authz_role_permissions (role_id, permission_id)
SELECT r.id, p.permission_id
FROM authz_roles r
CROSS JOIN (
    VALUES ('announcement.publish'), ('announcement.view_log')
) AS p (permission_id)
WHERE r.id = 'orga'
ON CONFLICT DO NOTHING;

INSERT INTO authz_role_permissions (role_id, permission_id)
SELECT r.id, 'announcement.purge_texts'
FROM authz_roles r
WHERE r.id = 'brand_admin'
ON CONFLICT DO NOTHING;

COMMIT;
