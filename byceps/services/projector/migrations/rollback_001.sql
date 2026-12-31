-- =================================================================
-- Rollback: 001_create_projector_shows
-- =================================================================
-- WARNING: This deletes all projector shows. Back up the database
--   first.
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

DELETE FROM authz_role_permissions
WHERE permission_id IN ('projector.view', 'projector.manage');

DROP TABLE IF EXISTS projector_show_items;
DROP TABLE IF EXISTS projector_shows;

COMMIT;
