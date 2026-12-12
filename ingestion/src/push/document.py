"""One game's copy of what ESPN pushes, kept up to date from its JSON patches.

ESPN sends a checkpoint (the whole game) and then patches to it, with every kind of JSON patch
operation. The whole game is kept, because a change may copy from any part of it, but only the
plays are read: ``summary()`` gives them in the shape of ESPN's game summary, which the play
collector already reads. An operation that does not fit raises ``PatchError`` only when it is
about something that is read; the rest of the game (news, win probabilities, ESPN's other extras) may
be anything.
"""

from __future__ import annotations

import base64
import copy
import json
import zlib

# The fields of a play the collector reads, and ``type``'s category (see ``_summary_team``).
READ = frozenset(
    (
        "id",
        "text",
        "type",
        "period",
        "clock",
        "team",
        "scoreValue",
        "scoringPlay",
        "sequenceNumber",
        "homeScore",
        "awayScore",
        "wallclock",
    )
)


class PatchError(Exception):
    """An operation that does not fit the plays: the copy is out of step with ESPN."""


def pointed_at(payload: str) -> str | None:
    """The address of the checkpoint a message points at, instead of carrying a patch."""
    body = json.loads(payload)
    return body["edgeUrl"] if "pl" not in body and "edgeUrl" in body else None


def decode_payload(payload: str) -> list[dict]:
    """The operations in a message's payload, plain or zlib-compressed in base64."""
    body = json.loads(payload)
    ops = body["pl"]
    if body.get("~c"):
        return json.loads(zlib.decompress(base64.b64decode(ops)))
    return json.loads(ops) if isinstance(ops, str) else ops


def _parts(path: str) -> list[str]:
    if path in ("", "/"):
        return []
    return [k.replace("~1", "/").replace("~0", "~") for k in path.lstrip("/").split("/")]


def _is_read(parts: list[str]) -> bool:
    """Whether an operation at this path can change what ``summary()`` gives."""
    if not parts or parts[0] == "plays" or parts == ["entities"]:
        return True
    if parts[:2] != ["entities", "plays"]:
        return False
    return len(parts) <= 3 or parts[3] in READ


class GameDocument:
    def __init__(self, checkpoint: dict) -> None:
        self._doc = checkpoint
        self._header = checkpoint["header"]  # the teams, which do not change in a game

    @property
    def _plays(self) -> list[dict]:
        return self._doc.get("plays") or []

    @property
    def _entities(self) -> dict[str, dict]:
        return (self._doc.get("entities") or {}).get("plays") or {}

    def apply(self, ops: list[dict]) -> bool:
        """Apply a message's operations; True if any of them can change the plays.

        ``PatchError`` leaves the copy as far along as it got: the caller must replace it.
        """
        changed = False
        for op in ops:
            # A copy only reads its source; a move also empties it.
            read = _is_read(_parts(op["path"])) or (
                op["op"] == "move" and _is_read(_parts(op["from"]))
            )
            try:
                self._apply_one(op)
            except (KeyError, IndexError, ValueError, TypeError) as exc:
                if read:
                    raise PatchError(f"{op['op']} {op['path']}: {exc!r}") from exc
            else:
                changed = changed or read
        return changed

    def _apply_one(self, op: dict) -> None:
        kind = op["op"]
        if kind in ("copy", "move"):
            value = copy.deepcopy(self._at(_parts(op["from"])))
            if kind == "move":
                self._change("remove", _parts(op["from"]), None)
            self._change("add", _parts(op["path"]), value)
        else:
            self._change(kind, _parts(op["path"]), copy.deepcopy(op.get("value")))

    def _at(self, parts: list[str]):
        found = self._doc
        for key in parts:
            found = found[int(key)] if isinstance(found, list) else found[key]
        return found

    def _change(self, kind: str, parts: list[str], value) -> None:
        if not parts:
            if kind == "remove":
                raise ValueError("the whole game was removed")
            self._doc = value
            return
        parent, last = self._at(parts[:-1]), parts[-1]
        if isinstance(parent, list):
            if kind == "add" and last == "-":
                parent.append(value)
            elif kind == "add":
                if int(last) > len(parent):
                    raise IndexError(last)
                parent.insert(int(last), value)
            elif kind == "remove":
                del parent[int(last)]
            else:
                parent[int(last)] = value
        elif kind == "remove":
            del parent[last]
        elif kind == "replace" and last not in parent:
            raise KeyError(last)
        else:
            parent[last] = value

    def play_ids(self) -> list[str]:
        entities = self._entities
        return [str(p["$key"]) for p in self._plays if str(p["$key"]) in entities]

    def _summary_team(self, play: dict) -> str:
        """The team ESPN's summary gives a play: the push names the player who acted (a blocker, a
        stealer), the summary the other side (the shooter, the player who lost the ball)."""
        team = str(play["team"]["$key"])
        category = (play["type"].get("category") or {}).get("slug")
        if category not in ("block", "steal"):
            return team
        teams = [str(c["id"]) for c in self._header["competitions"][0]["competitors"]]
        return next((t for t in teams if t != team), team)

    def summary(self) -> dict:
        """ESPN's summary shape: the header and the plays in order, each with its own data."""
        plays, entities = [], self._entities
        for key in self.play_ids():
            play = copy.deepcopy(entities[key])
            if "$key" in (play.get("team") or {}):
                play["team"] = {"id": self._summary_team(play)}
            plays.append(play)
        return {"header": copy.deepcopy(self._header), "plays": plays}
