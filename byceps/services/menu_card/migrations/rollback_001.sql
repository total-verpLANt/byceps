-- =================================================================
-- Rollback: 001_create_menu_cards
-- =================================================================
-- WARNING: This deletes all menu card data. Back up the database first.
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS menu_card_codes;
DROP TABLE IF EXISTS menu_card_items;
DROP TABLE IF EXISTS menu_card_sections;
DROP TABLE IF EXISTS menu_cards;

COMMIT;
