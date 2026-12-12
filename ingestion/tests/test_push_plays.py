"""Plays from a game's copy, on the recorded games of tests/fixtures/push."""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from src.collectors.playbyplay import PlayByPlayCollector
from src.push.document import GameDocument
from src.push.plays import PushPlays
from tests.push_replay import GAMES, RECORDED, SUMMARIES

FIELDS = (
    "sequence_number",
    "quarter",
    "clock",
    "event_type",
    "description",
    "team",
    "player_name",
    "home_score",
    "away_score",
    "scoring_play",
    "score_value",
    "espn_order",
)


def new(game) -> tuple[GameDocument, PushPlays]:
    doc = GameDocument(json.loads(json.dumps(RECORDED[game]["checkpoint"]["data"])))
    return doc, PushPlays(game, settings=None, sink=None, http=AsyncMock())


def replay(game, until: float = float("inf")) -> list[dict]:
    """Every play the push reports while the recording plays, in order, up to a moment."""
    doc, plays = new(game)
    out = list(plays.changed(doc))
    for m in RECORDED[game]["messages"]:
        if m["t"] > until:
            break
        if "checkpoint" in m:
            doc = GameDocument(json.loads(json.dumps(m["checkpoint"])))
        elif m["op"] == "I" or not doc.apply(m["ops"]):
            continue
        out.extend(plays.changed(doc))
    return out


def final_plays(game) -> list[dict]:
    """ESPN's last summary of the game, read by the poll's own parser."""
    return PlayByPlayCollector(None, None, game, AsyncMock()).changed_plays(SUMMARIES[game][-1])


@pytest.mark.parametrize("game", GAMES)
def test_the_last_reported_state_of_each_play_is_espns(game):
    """At the moment of ESPN's last summary, every field of every play the summary has."""
    summary = SUMMARIES[game][-1]
    last = {
        p["play_id"]: p
        for p in replay(game, datetime.fromisoformat(summary["captured_et"]).timestamp())
    }
    final = {p["play_id"]: p for p in final_plays(game)}
    assert len(final) > 50 and set(final) <= set(last)
    fields = [f for f in FIELDS if f != "espn_order"]
    assert {k: [last[k][f] for f in fields] for k in final} == {
        k: [final[k][f] for f in fields] for k in final
    }
    moved = [k for k in final if last[k]["espn_order"] != final[k]["espn_order"]]
    # one swap ESPN's push has (a block and its rebound, BOS @ DAL); settled by the reconcile
    assert set(moved) <= {"4019100659", "40191006510"}


@pytest.mark.parametrize("game", GAMES)
def test_a_play_is_reported_once_until_it_changes(game):
    seen: dict[str, tuple] = {}
    for r in replay(game):
        state = tuple(r[f] for f in FIELDS)
        assert seen.get(r["play_id"]) != state, "the same play was reported unchanged"
        seen[r["play_id"]] = state


def test_the_first_look_at_a_game_is_the_whole_checkpoint():
    doc, plays = new("401910064")
    first = plays.changed(doc)
    assert [r["play_id"] for r in first] == doc.play_ids()
    assert all(r["game_id"] == "401910064" for r in first)


def test_nothing_is_reported_before_tip_off():
    doc, plays = new("401910067")
    assert plays.changed(doc) == []


def test_forgetting_reports_everything_again():
    doc, plays = new("401910064")
    first = plays.changed(doc)
    assert plays.changed(doc) == []
    plays.forget()
    assert [p["play_id"] for p in plays.changed(doc)] == [p["play_id"] for p in first]
    assert set(plays.fingerprints) == {p["play_id"] for p in first}


def test_a_play_that_does_not_parse_is_read_when_it_does():
    """Its first version has no sequence number; a later message completes it (the operation is
    applied to a real play)."""
    doc, plays = new("401910064")
    key = doc.play_ids()[0]
    number = doc._doc["entities"]["plays"][key].pop("sequenceNumber")
    doc._doc["entities"]["plays"][key]["sequenceNumber"] = None
    assert key not in {p["play_id"] for p in plays.changed(doc)}
    doc.apply([{"op": "replace", "path": f"/entities/plays/{key}/sequenceNumber", "value": number}])
    assert key in {p["play_id"] for p in plays.changed(doc)}


@pytest.mark.parametrize("game", GAMES[:2])
def test_a_block_or_a_steal_carries_the_summarys_team(game):
    """ESPN's push files these under the player who acted, its summary under the other side."""
    doc = new(game)[0]
    for m in RECORDED[game]["messages"]:
        if "checkpoint" in m:
            doc = GameDocument(json.loads(json.dumps(m["checkpoint"])))
        elif m["op"] != "I":
            doc.apply(m["ops"])
    mine = {p["id"]: p["team"]["id"] for p in doc.summary()["plays"] if p.get("team")}
    acted = {
        k: v["team"]["$key"]
        for k, v in doc._entities.items()
        if v.get("team") and v["type"].get("category", {}).get("slug") in ("block", "steal")
    }
    theirs = {p["id"]: p["team"]["id"] for p in SUMMARIES[game][-1]["plays"] if p.get("team")}
    checked = set(acted) & set(theirs)
    assert len(checked) >= 20
    assert all(mine[k] == theirs[k] != acted[k] for k in checked)
