"""A game's copy from ESPN's push: the recorded messages of three real games rebuilt message by
message and compared with ESPN's own summaries of the same moments (tests/fixtures/push)."""

from __future__ import annotations

import json
import re
from datetime import datetime

import pytest

from src.push.document import GameDocument, PatchError, decode_payload, pointed_at
from tests.push_replay import FIX, GAMES, RECORDED, SUMMARIES

RAW = json.loads((FIX / "raw_messages.json").read_text())


def messages(game):
    return [m for m in RECORDED[game]["messages"] if m["op"] != "I"]


def checkpoint(game) -> GameDocument:
    return GameDocument(json.loads(json.dumps(RECORDED[game]["checkpoint"]["data"])))


def replayed(game, until: float = float("inf")) -> GameDocument:
    """The copy at a moment: every message up to it, pointer messages included."""
    doc = checkpoint(game)
    for m in messages(game):
        if m["t"] > until:
            break
        if "checkpoint" in m:
            doc = GameDocument(json.loads(json.dumps(m["checkpoint"])))
        else:
            doc.apply(m["ops"])
    return doc


@pytest.mark.parametrize("game", GAMES)
def test_every_message_of_a_real_game_applies(game):
    """No operation that touches plays fails, whatever its kind (add, replace, remove, copy,
    move), from before tip-off to the final whistle."""
    kinds = {o["op"] for m in messages(game) for o in m.get("ops", [])}
    assert kinds >= {"add", "replace", "remove"}
    doc = replayed(game)
    assert len(doc.play_ids()) == len(set(doc.play_ids())) > 200


def test_a_game_starts_before_tip_off_with_no_plays_and_gets_them_all():
    doc = checkpoint("401910067")
    assert doc.play_ids() == []
    assert doc.summary()["plays"] == []
    assert "copy" in {o["op"] for m in messages("401910067") for o in m.get("ops", [])}


@pytest.mark.parametrize("game", GAMES)
def test_the_copy_has_every_play_espns_summary_has_in_the_same_order(game):
    for summary in SUMMARIES[game]:
        doc = replayed(game, datetime.fromisoformat(summary["captured_et"]).timestamp())
        mine, theirs = doc.play_ids(), [p["id"] for p in summary["plays"]]
        known = set(theirs)
        assert known <= set(mine)
        ordered = [i for i in mine if i in known]
        moved = [a for a, b in zip(ordered, theirs, strict=True) if a != b]
        # ESPN's push lists a block and its rebound the other way round than its summary in one
        # place (BOS @ DAL, first quarter); nothing else moved.
        assert set(moved) <= {"4019100659", "40191006510"}


def test_a_play_comes_with_its_teams_id_not_a_key_and_the_header_is_kept():
    out = checkpoint("401910064").summary()
    header = RECORDED["401910064"]["checkpoint"]["data"]["header"]
    ids = {c["id"] for c in header["competitions"][0]["competitors"]}
    assert out["plays"][0]["team"]["id"] in ids
    assert "$key" not in out["plays"][0]["team"]
    assert out["header"]["competitions"][0]["competitors"]


def test_the_summary_it_builds_is_a_copy_of_its_own():
    doc = checkpoint("401910064")
    doc.summary()["plays"][0]["text"] = "changed outside"
    assert doc.summary()["plays"][0]["text"] != "changed outside"


def test_a_correction_changes_that_play_only():
    """The first correction of a play's type in the recording."""
    path = re.compile(r"/entities/plays/(\d+)/type/text")
    m, op = next(
        (m, o)
        for m in messages("401910064")
        for o in m["ops"]
        if o["op"] == "replace" and path.fullmatch(o["path"])
    )
    key = path.fullmatch(op["path"]).group(1)
    before, after = (
        {p["id"]: p for p in replayed("401910064", t).summary()["plays"]}
        for t in (m["t"] - 0.001, m["t"])
    )
    touched = {x.group(1) for o in m["ops"] if (x := re.match(r"/entities/plays/(\d+)", o["path"]))}
    changed = {k for k in before if before[k] != after[k]}
    assert key in changed <= touched
    assert after[key]["type"]["text"] == op["value"] != before[key]["type"]["text"]


def test_apply_says_whether_the_plays_can_have_changed():
    doc = checkpoint("401910064")
    assert doc.apply([{"op": "replace", "path": "/boxscore/x", "value": 1}]) is False
    m = next(m for m in messages("401910064") if any("/plays/" in o["path"] for o in m["ops"]))
    assert doc.apply(m["ops"]) is True


def test_an_operation_on_a_field_nobody_reads_may_fail():
    doc = replayed("401910064")
    doc.apply([{"op": "replace", "path": "/entities/plays/not-there/shortText", "value": "x"}])
    doc.apply([{"op": "copy", "from": "/nowhere", "path": "/news/0/id"}])
    doc.apply([{"op": "remove", "path": "/header/competitions/0/notes/9"}])


@pytest.mark.parametrize(
    "op",
    [
        {"op": "replace", "path": "/plays/999999", "value": {"$key": "1"}},
        {"op": "add", "path": "/plays/999999", "value": {"$key": "1"}},
        {"op": "remove", "path": "/plays/999999"},
        {"op": "replace", "path": "/entities/plays/not-there/text", "value": "x"},
        {"op": "copy", "path": "/plays/0", "from": "/nowhere"},
        {"op": "move", "path": "/videos", "from": "/entities/plays/not-there"},
        {"op": "remove", "path": ""},
    ],
)
def test_an_operation_on_the_plays_that_does_not_fit_is_refused(op):
    with pytest.raises(PatchError):
        replayed("401910064").apply([op])


def test_copy_move_and_whole_lists_work_as_json_patch_says():
    doc = replayed("401910064")
    first, second = doc.play_ids()[:2]
    doc.apply([{"op": "move", "from": "/plays/0", "path": "/plays/1"}])
    assert doc.play_ids()[:2] == [second, first]
    doc.apply([{"op": "copy", "from": "/plays/1", "path": "/plays/-"}])
    assert doc.play_ids()[-1] == first
    plays = json.loads(json.dumps(doc._plays[:3]))
    doc.apply([{"op": "replace", "path": "/plays", "value": plays}])
    assert len(doc.play_ids()) == 3  # the list itself was replaced, and is what is read now
    doc.apply([{"op": "replace", "path": "", "value": {"header": {}, "plays": []}}])
    assert doc.play_ids() == []


def test_a_play_listed_before_its_data_arrives_is_left_out():
    doc = checkpoint("401910064")
    last = doc.play_ids()[-1]
    doc.apply([{"op": "remove", "path": f"/entities/plays/{last}"}])
    assert last not in doc.play_ids()


def test_a_play_can_be_put_in_the_middle_of_the_list():
    doc = checkpoint("401910064")
    first, second = doc.play_ids()[:2]
    doc.apply([{"op": "add", "path": "/plays/1", "value": {"$key": first}}])
    assert doc.play_ids()[:3] == [first, first, second]
    doc.apply([{"op": "remove", "path": "/plays/1"}])
    assert doc.play_ids()[:2] == [first, second]


def test_a_messages_own_data_is_never_changed_after_it_is_read():
    """Two copies of the same game read the same messages: one must not change the other."""
    a, b = checkpoint("401910064"), checkpoint("401910064")
    for m in messages("401910064"):
        a.apply(m["ops"])
    for m in messages("401910064"):
        b.apply(m["ops"])
    assert a.summary() == b.summary()


@pytest.mark.parametrize("kind", ["plain", "compressed"])
def test_a_payload_is_decoded_as_received(kind):
    raw = RAW[kind]
    assert decode_payload(raw["pl"]) == raw["ops"]


def test_a_message_that_points_at_a_checkpoint_says_where():
    raw = RAW["pointer"]
    assert pointed_at(raw["pl"]) == raw["edgeUrl"]
    assert all(pointed_at(RAW[k]["pl"]) is None for k in ("plain", "compressed"))


def test_a_game_with_no_plays_anywhere_gives_an_empty_summary():
    assert GameDocument({"header": {}}).summary() == {"header": {}, "plays": []}


def test_a_copied_play_is_its_own_after_it_is_copied():
    doc = checkpoint("401910064")
    first = doc.play_ids()[0]
    doc.apply([{"op": "copy", "from": f"/entities/plays/{first}", "path": "/entities/plays/new"}])
    doc.apply([{"op": "replace", "path": "/entities/plays/new/text", "value": "changed"}])
    assert doc._entities[first]["text"] != "changed"
