-- The names on stored plays, as the reader (ingestion/src/collectors/playbyplay.py) has them now.
SET LOCAL lock_timeout = '5s';

-- Events of a team are nobody's: "Bucks Full timeout" was stored as the player "Bucks Full",
-- "Trail Blazers offensive team rebound" as "Trail Blazers".
UPDATE plays SET player_name = NULL, updated_at = now()
WHERE player_name IS NOT NULL
  AND description ~* '\y(timeout|team rebound|coach''s challenge)$';

-- A name with a small part ("Tristan da Silva") was not read at all.
UPDATE plays SET updated_at = now(), player_name = substring(
    description FROM
    '^([A-Z][a-zA-Z''.-]+(?: (?:(?:da|de|del|della|den|der|di|do|dos|du|la|le|ten|van|von) )*[A-Z][a-zA-Z''.-]+)+)')
WHERE player_name IS NULL
  AND description ~ '^[A-Z][a-zA-Z''.-]+(?: [A-Z][a-zA-Z''.-]+)*(?: (?:da|de|del|della|den|der|di|do|dos|du|la|le|ten|van|von))+ [A-Z]'
  AND description !~* '\y(timeout|team rebound|coach''s challenge)$';
