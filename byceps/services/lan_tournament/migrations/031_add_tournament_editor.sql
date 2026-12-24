-- =================================================================
-- Migration 031: Add the tournament editor storage
-- =================================================================
-- Date: 2026-12-24
-- Description: Adds the information-only details document to
--   lan_tournaments and creates the two tables of the tournament
--   editor: templates (owned by a brand) and drafts (owned by a
--   party).
--
-- Shape notes:
--   - lan_tournaments.details: nullable JSONB, NULL or a JSON object
--     (ck_lan_tournaments_details_object). Existing rows stay NULL
--   - lan_tournament_templates: form_values is a JSON object
--     (ck_lan_tournament_templates_form_values); brand_id, creator_id
--     and the nullable image_id are foreign keys;
--     ix_lan_tournament_templates_brand_id serves the list per brand
--   - lan_tournament_drafts: as above, per party
--     (ix_lan_tournament_drafts_party_id); kind is TOURNAMENT or
--     TEMPLATE (ck_lan_tournament_drafts_kind); version counts the
--     saves and guards against overwriting a newer draft
--   - deleting an image empties image_id of templates and drafts
--     (ON DELETE SET NULL); no other foreign key cascades
--   - created_at and updated_at are TIMESTAMP WITH TIME ZONE, as the
--     dbmodels write aware datetimes
--
-- Idempotent: IF NOT EXISTS on the tables, indexes and the column; the
-- new tables carry their constraints inline. PostgreSQL has no
-- ADD CONSTRAINT IF NOT EXISTS, so the constraint added to
-- lan_tournaments is guarded by a pg_constraint lookup that is scoped
-- to its relation.
-- Transaction-wrapped. lan_tournaments is altered last, so its
-- ACCESS EXCLUSIVE lock is held for the shortest time; a blocked
-- statement fails after 5 seconds.
-- Rollback: rollback_031.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS lan_tournament_templates (
    id          UUID                     NOT NULL,
    brand_id    TEXT                     NOT NULL,
    name        TEXT                     NOT NULL,
    form_values JSONB                    NOT NULL,
    image_id    UUID                     NULL,
    created_at  TIMESTAMP WITH TIME ZONE NOT NULL,
    creator_id  UUID                     NOT NULL,
    CONSTRAINT pk_lan_tournament_templates PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_templates_brand_id
        FOREIGN KEY (brand_id) REFERENCES brands (id),
    CONSTRAINT fk_lan_tournament_templates_image_id
        FOREIGN KEY (image_id) REFERENCES lan_tournament_images (id)
        ON DELETE SET NULL,
    CONSTRAINT fk_lan_tournament_templates_creator_id
        FOREIGN KEY (creator_id) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_templates_form_values
        CHECK (jsonb_typeof(form_values) = 'object')
);

CREATE INDEX IF NOT EXISTS ix_lan_tournament_templates_brand_id
    ON lan_tournament_templates (brand_id);

CREATE TABLE IF NOT EXISTS lan_tournament_drafts (
    id            UUID                     NOT NULL,
    party_id      TEXT                     NOT NULL,
    kind          TEXT                     NOT NULL,
    title         TEXT                     NOT NULL,
    form_values   JSONB                    NOT NULL,
    step          SMALLINT                 NOT NULL,
    image_id      UUID                     NULL,
    version       INTEGER                  NOT NULL DEFAULT 1,
    created_at    TIMESTAMP WITH TIME ZONE NOT NULL,
    creator_id    UUID                     NOT NULL,
    updated_at    TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_by_id UUID                     NOT NULL,
    CONSTRAINT pk_lan_tournament_drafts PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_drafts_party_id
        FOREIGN KEY (party_id) REFERENCES parties (id),
    CONSTRAINT fk_lan_tournament_drafts_image_id
        FOREIGN KEY (image_id) REFERENCES lan_tournament_images (id)
        ON DELETE SET NULL,
    CONSTRAINT fk_lan_tournament_drafts_creator_id
        FOREIGN KEY (creator_id) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_drafts_updated_by_id
        FOREIGN KEY (updated_by_id) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_drafts_kind
        CHECK (kind IN ('TOURNAMENT', 'TEMPLATE')),
    CONSTRAINT ck_lan_tournament_drafts_form_values
        CHECK (jsonb_typeof(form_values) = 'object')
);

CREATE INDEX IF NOT EXISTS ix_lan_tournament_drafts_party_id
    ON lan_tournament_drafts (party_id);

ALTER TABLE lan_tournaments
    ADD COLUMN IF NOT EXISTS details JSONB NULL;

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = to_regclass('lan_tournaments')
          AND conname = 'ck_lan_tournaments_details_object'
    ) THEN
        ALTER TABLE lan_tournaments
            ADD CONSTRAINT ck_lan_tournaments_details_object
            CHECK (jsonb_typeof(details) = 'object');
    END IF;
END;
$migration$;

COMMIT;
