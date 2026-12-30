-- =================================================================
-- Migration 001: Create menu cards
-- =================================================================
-- Description: Stores the menus of a party with their sections,
--   items and code legend.
--
-- Idempotent: IF NOT EXISTS on the tables and the indexes.
-- Apply before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_001.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS menu_cards (
    id UUID PRIMARY KEY,
    party_id TEXT NOT NULL REFERENCES parties(id) ON DELETE CASCADE,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    ribbon_text TEXT NOT NULL,
    theme TEXT NOT NULL,
    compact_header BOOLEAN NOT NULL,
    legend_for_extras BOOLEAN NOT NULL,
    notice TEXT NOT NULL,
    published BOOLEAN NOT NULL,
    position INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    CONSTRAINT uq_menu_cards_slug
        UNIQUE (party_id, slug),
    CONSTRAINT ck_menu_cards_theme
        CHECK (theme IN ('blue', 'green', 'red')),
    CONSTRAINT ck_menu_cards_revision
        CHECK (revision >= 1)
);

CREATE TABLE IF NOT EXISTS menu_card_sections (
    id UUID PRIMARY KEY,
    card_id UUID NOT NULL REFERENCES menu_cards(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    icon TEXT,
    size_note TEXT NOT NULL,
    deposit_note TEXT NOT NULL,
    has_deposit BOOLEAN NOT NULL,
    hidden BOOLEAN NOT NULL,
    position INTEGER NOT NULL,
    CONSTRAINT ck_menu_card_sections_kind
        CHECK (kind IN ('list', 'extras'))
);

CREATE INDEX IF NOT EXISTS ix_menu_card_sections_card_id
    ON menu_card_sections (card_id);

CREATE TABLE IF NOT EXISTS menu_card_items (
    id UUID PRIMARY KEY,
    section_id UUID NOT NULL
        REFERENCES menu_card_sections(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    price NUMERIC(5, 2) NOT NULL,
    remark TEXT NOT NULL,
    is_virgin BOOLEAN NOT NULL,
    is_vegan BOOLEAN NOT NULL,
    has_deposit BOOLEAN NOT NULL,
    codes JSONB NOT NULL,
    hidden BOOLEAN NOT NULL,
    sold_out_at TIMESTAMP WITHOUT TIME ZONE,
    position INTEGER NOT NULL,
    CONSTRAINT ck_menu_card_items_price
        CHECK (price >= 0 AND price < 1000)
);

CREATE INDEX IF NOT EXISTS ix_menu_card_items_section_id
    ON menu_card_items (section_id);

CREATE TABLE IF NOT EXISTS menu_card_codes (
    card_id UUID NOT NULL REFERENCES menu_cards(id) ON DELETE CASCADE,
    code INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (card_id, code),
    CONSTRAINT ck_menu_card_codes_code
        CHECK (code BETWEEN 1 AND 99)
);

COMMIT;
