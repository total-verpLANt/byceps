-- Reverse migration 034: drop the team waitlist and the team search.
--
-- Refuses to run while a team waits: move it up or remove it first. Without
-- team_id its entry would read as a waiting player.
--
-- Irreversible: the team search posts, the invitations and the closed
-- waitlist entries of teams are lost. 'WAITLISTED' coin movements stay, but
-- read as 'LEFT'.
--
-- Run it only after the application no longer uses the new objects.

BEGIN;
SET LOCAL lock_timeout = '5s';

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
            AND table_name = 'lan_tournament_waitlist_entries'
            AND column_name = 'team_id'
    ) THEN
        LOCK TABLE lan_tournament_waitlist_entries IN ACCESS EXCLUSIVE MODE;
        IF EXISTS (
            SELECT 1 FROM lan_tournament_waitlist_entries
            WHERE team_id IS NOT NULL AND closed_at IS NULL
        ) THEN
            RAISE EXCEPTION
                'rollback 034 refused: a team is still on a waitlist';
        END IF;
        DELETE FROM lan_tournament_waitlist_entries
        WHERE team_id IS NOT NULL;
    END IF;
END
$$;

DROP INDEX IF EXISTS uq_lan_tournament_waitlist_entries_open_team;
DROP INDEX IF EXISTS uq_lan_tournament_waitlist_entries_open_user;

-- Drops the foreign key with the column.
ALTER TABLE lan_tournament_waitlist_entries DROP COLUMN IF EXISTS team_id;

CREATE UNIQUE INDEX uq_lan_tournament_waitlist_entries_open_user
    ON lan_tournament_waitlist_entries (tournament_id, user_id)
    WHERE closed_at IS NULL;

DROP TABLE IF EXISTS lan_tournament_team_search_posts;
DROP TABLE IF EXISTS lan_tournament_team_invitations;

UPDATE lan_tournament_coin_movements SET kind = 'LEFT'
WHERE kind = 'WAITLISTED';

ALTER TABLE lan_tournament_coin_movements
    DROP CONSTRAINT IF EXISTS ck_lan_tournament_coin_movements_kind,
    ADD CONSTRAINT ck_lan_tournament_coin_movements_kind
        CHECK (kind IN (
            'BOUND', 'COST_CHANGED', 'ELIMINATED', 'LEFT',
            'TOURNAMENT_ENDED', 'TOURNAMENT_DELETED'));

COMMIT;
