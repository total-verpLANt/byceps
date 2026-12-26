-- =================================================================
-- Migration 035: Allow log entries without a tournament
-- =================================================================
-- Date: 2026-12-26
-- Description: Template and coin setting changes concern no single
--   tournament. Their audit entries have no tournament_id.
--
-- Idempotent: DROP NOT NULL on a nullable column changes nothing.
-- Apply after 013 and before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_035.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE lan_tournament_log_entries
    ALTER COLUMN tournament_id DROP NOT NULL;

COMMIT;
