-- =================================================================
-- Rollback: 001_create_announcements
-- =================================================================
-- WARNING: This deletes all announcement data, incl. the audit log.
--   Back up the database first.
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

DELETE FROM authz_role_permissions
WHERE permission_id IN (
    'announcement.publish',
    'announcement.view_log',
    'announcement.purge_texts'
);

DROP TABLE IF EXISTS announcement_log_entries;
DROP TABLE IF EXISTS announcement_templates;
DROP TABLE IF EXISTS announcement_reads;
DROP TABLE IF EXISTS announcement_updates;
DROP TABLE IF EXISTS announcements;

COMMIT;
