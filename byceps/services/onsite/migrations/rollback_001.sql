-- =================================================================
-- Rollback: 001_create_onsite
-- =================================================================
-- WARNING: This deletes all onsite data. Back up the database first.
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

DELETE FROM authz_role_permissions
WHERE permission_id IN ('onsite.view', 'onsite.manage');

DROP TABLE IF EXISTS onsite_notes;
DROP TABLE IF EXISTS onsite_servers;
DROP TABLE IF EXISTS onsite_schedule_entries;
DROP TABLE IF EXISTS onsite_settings;

COMMIT;
