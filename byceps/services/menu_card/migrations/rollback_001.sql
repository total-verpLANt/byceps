-- =================================================================
-- Rollback: 001_create_menu_cards
-- =================================================================
-- WARNING: This deletes all menu card data. Back up the database first.
--
-- The published image files stay public: the web server serves them
-- without the application. Before the rollback, take back all menus in
-- the admin. Else delete the folders `data/parties/*/menus/`.
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS menu_card_codes;
DROP TABLE IF EXISTS menu_card_items;
DROP TABLE IF EXISTS menu_card_sections;
DROP TABLE IF EXISTS menu_cards;

COMMIT;
