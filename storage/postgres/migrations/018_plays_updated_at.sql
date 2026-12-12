-- When a play's row last changed. ESPN corrects plays after posting them; the API sends the
-- rows that changed to the people watching. Ingestion sets it whenever it changes a row.
-- (A default that is the same for every row needs no rewrite. If a long query holds the table, the
-- migration fails after 5 s and can be run again, rather than holding up every reader behind it.)
SET LOCAL lock_timeout = '5s';
ALTER TABLE plays ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE INDEX IF NOT EXISTS idx_plays_game_updated ON plays (game_id, updated_at);
