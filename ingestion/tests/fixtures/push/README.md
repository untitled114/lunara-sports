# ESPN push fixtures

Real recordings from 2026-11-30, gzipped, cut as described below.

| File | What |
|---|---|
| `push_401910064.json.gz` | LAL @ HOU: the checkpoint and every later message |
| `push_401910065.json.gz` | BOS @ DAL: includes two messages that point at a checkpoint (kept with it) |
| `push_401910067.json.gz` | NO @ SAC from before tip-off: its checkpoint has no plays yet, and a message copies an empty list into them |
| `summaries_*.json.gz` | ESPN's own summary of each game at four moments |
| `raw_messages.json` | single messages exactly as received: plain, compressed, and one that points at a checkpoint |

Every operation that touches plays is kept, whatever its kind (add, replace, remove, copy, move),
except those on a play's win-probability fields. Dropped: every operation on the rest of the game,
the win-probability fields, ESPN's commercial fields and other fields the parser does not read.
